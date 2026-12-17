"""AI 工具注册表：只读工具默认可用，写工具必须前端二次确认 + 权限校验。

工具按 scope 分三类，避免绕过既有鉴权：
- trip：行程级读写，复用 app.api.v1.deps.assert_trip_permission（owner/admin 直通，
  成员按 Permission 矩阵判定）；
- user：用户级（列行程 / 新建行程 / 读取 AI 与提醒配置），只需登录；
- admin：实例级设置（AI 工具开关、提醒调度），仅 owner / admin。

破坏性操作分两类，都需要在通用写确认之外再由前端注入 args.confirm == "yes"：
不可逆删除（删除行程 / 行程日 / 条目 / 瞬间、移除成员、撤销邀请或分享）与
对外公开、批量修改（创建公开分享、把瞬间设为公开、批量重排时间、重设权限矩阵）。
该参数由前端确认卡注入，模型不得伪造。把瞬间改回私有属于缩小公开范围，只走
通用写确认，不要求「是/否」。工具入参统一校验并抛中文 AppError，供对话层回灌
模型自我纠正。

开关语义保持不变：ai.tools_enabled 总开关；security.ai_tools_enabled 控制写工具；
ai.tool_overrides 单工具覆盖。tool_call / tool_result 均落 ai_audit_logs。
"""
from __future__ import annotations

import json
import logging
import math
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from pydantic import ValidationError
from sqlalchemy import DateTime, String, Text, or_

from app.core.config_store import get_config_store
from app.core.errors import AppError, ErrorCode
from app.core.security import new_id
from app.services.ai.audit import record
from app.services.map.poi_adapter import search_poi

_SKIP_COLUMNS = ("created_at", "updated_at", "deleted_at")
# 没有行程上下文也能工作的行程级工具（按城市查天气 / 纯地点搜索）
_TRIP_OPTIONAL = frozenset({"search_poi", "get_weather"})
_YES_VALUES = ("yes", "y", "true", "1", "是", "确认")

_logger = logging.getLogger(__name__)


def _has_coords(args: dict) -> bool:
    try:
        return args.get("lng") is not None and args.get("lat") is not None and float(args["lng"]) != 0.0 and float(args["lat"]) != 0.0
    except (TypeError, ValueError):
        return False


def _spec(description: str, properties: dict[str, Any], *, required: tuple[str, ...] = (),
          write: bool = False, permission: str | None = None, scope: str = "trip",
          destructive: bool = False, group: str = "查询",
          read_permission: str | None = "trip:read",
          additional: bool = False) -> dict[str, Any]:
    """统一构造工具定义，保证 scope / 权限 / 分组 / 破坏性标记不遗漏。"""
    parameters: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        parameters["required"] = list(required)
    parameters["additionalProperties"] = additional
    return {
        "description": description,
        "parameters": parameters,
        "write": write,
        "permission": permission,
        "scope": scope,
        "destructive": destructive,
        "group": group,
        "read_permission": None if write else read_permission,
    }


TOOL_DEFS: dict[str, dict[str, Any]] = {
    # ---------------------------------------------------------------- 行程查询
    "list_trips": _spec(
        "列出/筛选当前用户的行程（只读）。可按关键词、状态、日期区间过滤；"
        "回复时给出行程 id、标题、目的地与日期。",
        {
            "keyword": {"type": "string", "description": "按标题或目的地模糊匹配"},
            "status": {"type": "string", "description": "all / planned / ongoing / completed / archived / active"},
            "date_from": {"type": "string", "description": "起始日期 YYYY-MM-DD（筛选日期区间有交集的行程）"},
            "date_to": {"type": "string", "description": "结束日期 YYYY-MM-DD"},
            "limit": {"type": "integer"},
        },
        scope="user", read_permission=None, group="查询",
    ),
    "get_trip": _spec(
        "读取单个行程的详情：标题、目的地、日期、状态、人数、预算、币种（只读）",
        {"trip_id": {"type": "string"}},
        group="行程",
    ),
    "get_plan": _spec(
        "读取指定行程的行程安排条目（只读）。可用 day_id 只看某天、keyword 过滤、"
        "unplanned=true 只看待规划池。",
        {
            "trip_id": {"type": "string"},
            "day_id": {"type": "string"},
            "keyword": {"type": "string"},
            "unplanned": {"type": "boolean"},
            "limit": {"type": "integer"},
        },
        group="日程",
    ),
    "get_trip_days": _spec(
        "读取指定行程的日期范围与全部行程日（含 day_id、day_index、日期），用于按天排程",
        {"trip_id": {"type": "string"}},
        group="日程",
    ),
    "get_plan_conflicts": _spec(
        "检查行程中同一天内的时间冲突，返回重叠条目与原因（只读）",
        {"trip_id": {"type": "string"}},
        group="日程",
    ),
    "get_plan_route": _spec(
        "读取行程地点连线摘要（只读）：每天的点数、起终点与直线距离。默认只返回摘要；"
        "需要某天完整 GeoJSON（点标记 + 连线）时传 day_id 或 day_index（第几天，1 起算）。",
        {
            "trip_id": {"type": "string"},
            "day_id": {"type": "string"},
            "day_index": {"type": "integer", "description": "第几天（1 起算）"},
        },
        group="地图",
    ),
    "get_expenses": _spec(
        "读取指定行程的费用记录（只读）",
        {"trip_id": {"type": "string"}},
        group="预算",
    ),
    "get_budget": _spec(
        "读取行程总预算、分类预算与可用分类（只读）",
        {"trip_id": {"type": "string"}},
        group="预算",
    ),
    "search_poi": _spec(
        "按关键词搜索地点，返回已归一化为 WGS84 的 POI（只读）",
        {
            "q": {"type": "string", "description": "搜索关键词"},
            "city": {"type": "string"},
            "provider": {"type": "string"},
        },
        required=("q",), read_permission=None, group="地图",
    ),
    "get_weather": _spec(
        "查询城市天气与出行建议（只读；未给 city 时用行程目的地）",
        {"city": {"type": "string"}, "days": {"type": "integer"}, "provider": {"type": "string"}},
        group="查询",
    ),
    # ---------------------------------------------------------------- 其他只读
    "get_bookings": _spec(
        "读取指定行程的预订（机票/酒店/门票等）记录（只读）",
        {"trip_id": {"type": "string"}, "limit": {"type": "integer"}},
        group="行程",
    ),
    "get_transports": _spec(
        "读取指定行程的交通段落（只读）",
        {"trip_id": {"type": "string"}, "limit": {"type": "integer"}},
        group="行程",
    ),
    "get_packing": _spec(
        "读取指定行程的行李清单及条目（只读）",
        {"trip_id": {"type": "string"}},
        group="行程",
    ),
    "get_moments": _spec(
        "读取当前用户可见的旅途瞬间（本人全部 + 他人公开的，只读）",
        {"trip_id": {"type": "string"}, "limit": {"type": "integer"}},
        group="内容",
    ),
    "get_trip_attachments": _spec(
        "读取行程已上传的附件与图片（id、文件名、类型、大小），用于把图片关联到瞬间（只读）",
        {"trip_id": {"type": "string"}, "limit": {"type": "integer"}},
        group="内容",
    ),
    "get_shares": _spec(
        "读取指定行程的公开分享链接列表（不含 token，只读）",
        {"trip_id": {"type": "string"}},
        read_permission="member:manage", group="分享",
    ),
    "list_members": _spec(
        "读取行程协作者列表与各自权限（只读）",
        {"trip_id": {"type": "string"}},
        group="协作",
    ),
    "list_invites": _spec(
        "读取行程的邀请记录（不含 token，只读）",
        {"trip_id": {"type": "string"}},
        read_permission="member:manage", group="协作",
    ),
    # ---------------------------------------------------------------- 设置读取
    "get_ai_config": _spec(
        "读取 AI 配置摘要：各供应商是否就绪、当前模型、工具总开关与单工具开关（不含密钥）",
        {},
        scope="user", read_permission=None, group="设置",
    ),
    "get_reminder_config": _spec(
        "读取旅行每日天气提醒的开关、时间与天气服务就绪状态（不含密钥）",
        {},
        scope="user", read_permission=None, group="提醒",
    ),
    # ---------------------------------------------------------------- 行程写入
    "create_trip": _spec(
        "新建行程（写操作，需前端确认）。给出 title 与 start_date/end_date（或 duration_days）时"
        "会自动创建对应行程日；创建后把 trip_id 用于后续排程。",
        {
            "title": {"type": "string"},
            "destination": {"type": "string"},
            "start_date": {"type": "string", "description": "YYYY-MM-DD"},
            "end_date": {"type": "string", "description": "YYYY-MM-DD"},
            "duration_days": {"type": "integer", "description": "与 start_date 二选一推算结束日期"},
            "traveler_count": {"type": "integer"},
            "has_children": {"type": "boolean"},
            "children_count": {"type": "integer"},
            "currency": {"type": "string"},
            "timezone": {"type": "string"},
            "status": {"type": "string", "description": "planned / ongoing / completed / archived"},
            "total_budget": {"type": "number"},
            "cover_url": {"type": "string"},
        },
        required=("title",), write=True, permission="trip:settings", scope="user",
        group="行程",
    ),
    "update_trip": _spec(
        "修改行程信息（写操作，需前端确认，权限 trip:settings）：标题、目的地、日期/天数、"
        "人数、币种、状态、预算等。缩短日期时若返回 preview，需要用户确认后带 confirm_shrink=true 重试。",
        {
            "title": {"type": "string"}, "destination": {"type": "string"},
            "start_date": {"type": "string"}, "end_date": {"type": "string"},
            "duration_days": {"type": "integer"},
            "confirm_shrink": {"type": "boolean", "description": "缩短日期需用户确认后置 true"},
            "traveler_count": {"type": "integer"},
            "has_children": {"type": "boolean"}, "children_count": {"type": "integer"},
            "currency": {"type": "string"}, "timezone": {"type": "string"},
            "status": {"type": "string"}, "total_budget": {"type": "number"},
            "cover_url": {"type": "string"},
        },
        write=True, permission="trip:settings", group="行程", additional=True,
    ),
    "archive_trip": _spec(
        "归档行程（写操作，需前端确认，权限 trip:settings）；归档后仍可通过 list_trips 查看",
        {"trip_id": {"type": "string"}},
        write=True, permission="trip:settings", group="行程",
    ),
    "delete_trip": _spec(
        "删除（软删）行程，不可逆，需要用户回答是/否二次确认（confirm=yes）；权限 trip:settings",
        {"confirm": {"type": "string", "description": "用户二次确认，必须为 yes 才会执行"},
         "trip_id": {"type": "string"}},
        required=("confirm",), write=True, permission="trip:settings", destructive=True, group="行程",
    ),
    # ---------------------------------------------------------------- 日程写入
    "create_trip_day": _spec(
        "新增行程日（写操作，需前端确认，权限 plan:write）。不传 day_index 时追加到最后一天；"
        "跨天数排程前先补足行程日。",
        {
            "day_index": {"type": "integer", "description": "第几天（1 起算）"},
            "date": {"type": "string", "description": "YYYY-MM-DD"},
            "title": {"type": "string"}, "note": {"type": "string"},
        },
        write=True, permission="plan:write", group="日程",
    ),
    "update_trip_day": _spec(
        "修改行程日的日期/序号/标题/备注（写操作，需前端确认，权限 plan:write）",
        {
            "day_id": {"type": "string"}, "day_index": {"type": "integer"},
            "date": {"type": "string"}, "title": {"type": "string"}, "note": {"type": "string"},
        },
        required=("day_id",), write=True, permission="plan:write", group="日程",
    ),
    "delete_trip_day": _spec(
        "删除行程日（写操作，不可逆，需 confirm=yes，权限 plan:write）；该天条目会移入待规划池",
        {
            "confirm": {"type": "string", "description": "必须为 yes"},
            "day_id": {"type": "string"},
        },
        required=("confirm", "day_id"), write=True, permission="plan:write",
        destructive=True, group="日程",
    ),
    "add_plan_item": _spec(
        "新增一个行程安排条目（写操作，需前端确认，权限 plan:write）。"
        "排程时必须指定落点：优先用 day_id，其次用 day_index（第几天，1 起算），"
        "再次用 date（YYYY-MM-DD）；行程日信息可用 get_trip_days 查询。"
        "多天行程必须把条目分散到不同天，不要全部落在同一天。"
        "地点类条目请尽量提供精确的 name（或 title/address），有 WGS84 经纬度时"
        "一并传 lng/lat 与 coord_system='WGS84'；若只给名称，后端会自动地理编码补全坐标。",
        {
            "title": {"type": "string"}, "name": {"type": "string"},
            "type": {"type": "string", "description": "place / hotel / transport / activity / note"},
            "day_id": {"type": "string"},
            "day_index": {"type": "integer", "description": "第几天（1 起算）；与 day_id 二选一"},
            "date": {"type": "string", "description": "该条目所在日期 YYYY-MM-DD"},
            "start_time": {"type": "string", "description": "开始时间 ISO 8601"},
            "end_time": {"type": "string", "description": "结束时间 ISO 8601"},
            "duration_min": {"type": "integer"},
            "bucket": {"type": "string"}, "sort_key": {"type": "string"},
            "lng": {"type": "number"}, "lat": {"type": "number"},
            "coord_system": {"type": "string"}, "note": {"type": "string"},
            "address": {"type": "string"}, "category": {"type": "string"},
        },
        write=True, permission="plan:write", group="日程", additional=True,
    ),
    "update_plan_item": _spec(
        "修改行程条目（写操作，需前端确认，权限 plan:write）：标题、类型、时间、地点、备注等",
        {
            "item_id": {"type": "string"}, "title": {"type": "string"},
            "type": {"type": "string"}, "subtitle": {"type": "string"},
            "address": {"type": "string"}, "category": {"type": "string"},
            "lng": {"type": "number"}, "lat": {"type": "number"},
            "coord_system": {"type": "string"},
            "start_time": {"type": "string"}, "end_time": {"type": "string"},
            "duration_min": {"type": "integer"}, "note": {"type": "string"},
            "day_id": {"type": "string"}, "bucket": {"type": "string"},
            "sort_key": {"type": "string"},
        },
        required=("item_id",), write=True, permission="plan:write", group="日程",
    ),
    "delete_plan_item": _spec(
        "删除行程条目（写操作，不可逆，需 confirm=yes，权限 plan:write）",
        {"confirm": {"type": "string", "description": "必须为 yes"},
         "item_id": {"type": "string"}},
        required=("confirm", "item_id"), write=True, permission="plan:write",
        destructive=True, group="日程",
    ),
    "move_plan_item": _spec(
        "移动/重排一个行程安排条目（写操作，需前端确认，权限 plan:write）",
        {
            "item_id": {"type": "string"}, "day_id": {"type": "string"},
            "sort_key": {"type": "string"}, "bucket": {"type": "string"},
        },
        required=("item_id",), write=True, permission="plan:write", group="日程",
    ),
    "rearrange_plan_times": _spec(
        "自动重排某一天计划项的时间以消除冲突（批量修改，需 confirm=yes，权限 plan:write）",
        {
            "confirm": {"type": "string", "description": "用户二次确认，必须为 yes 才会执行"},
            "day_id": {"type": "string"}, "use_ai": {"type": "boolean"},
        },
        required=("day_id",), write=True, permission="plan:write", destructive=True, group="日程",
    ),
    "create_booking": _spec(
        "新增一条预订（写操作，需前端确认，权限 booking:write）",
        {
            "type": {"type": "string"}, "vendor": {"type": "string"},
            "booking_no": {"type": "string"}, "start_at": {"type": "string"},
            "end_at": {"type": "string"}, "amount": {"type": "number"},
            "currency": {"type": "string"}, "note": {"type": "string"},
            "day_id": {"type": "string"}, "plan_item_id": {"type": "string"},
        },
        write=True, permission="booking:write", group="行程", additional=True,
    ),
    # ---------------------------------------------------------------- 协作写入
    "create_invite": _spec(
        "创建行程邀请链接（写操作，需前端确认，权限 member:manage）。会返回一次性 inviteUrl，"
        "请完整转告用户；权限点取值见 list_members 的 permissions。",
        {
            "channel": {"type": "string", "description": "username / email / phone"},
            "target_value": {"type": "string", "description": "对方用户名/邮箱/手机号"},
            "permission_keys": {"type": "array", "items": {"type": "string"}},
            "expires_days": {"type": "integer"}, "max_uses": {"type": "integer"},
            "nickname": {"type": "string"}, "email": {"type": "string"},
        },
        required=("channel", "target_value"), write=True, permission="member:manage", group="协作",
    ),
    "revoke_invite": _spec(
        "撤销一条未使用的邀请（写操作，不可逆，需 confirm=yes，权限 member:manage）",
        {"confirm": {"type": "string", "description": "必须为 yes"},
         "invite_id": {"type": "string"}},
        required=("confirm", "invite_id"), write=True, permission="member:manage",
        destructive=True, group="协作",
    ),
    "update_member_permissions": _spec(
        "重设某位协作者的权限矩阵（批量修改，需 confirm=yes，权限 member:manage）。"
        "permissions 传对象（如 {\"plan:write\": true}）或 true 的键数组；未列出的权限点会被收回。",
        {
            "confirm": {"type": "string", "description": "用户二次确认，必须为 yes 才会执行"},
            "member_id": {"type": "string"},
            "permissions": {"type": "object", "additionalProperties": {"type": "boolean"}},
            "permission_keys": {"type": "array", "items": {"type": "string"}},
        },
        required=("member_id",), write=True, permission="member:manage", group="协作",
        destructive=True, additional=True,
    ),
    "remove_member": _spec(
        "移除行程协作者（写操作，不可逆，需 confirm=yes，权限 member:manage）；不能移除所有者",
        {"confirm": {"type": "string", "description": "必须为 yes"},
         "member_id": {"type": "string"}},
        required=("confirm", "member_id"), write=True, permission="member:manage",
        destructive=True, group="协作",
    ),
    # ---------------------------------------------------------------- 瞬间写入
    "create_moment": _spec(
        "发布旅途瞬间（写操作，需前端确认，权限 moment:write）。可带文字、心情、坐标与图片；"
        "图片用 get_trip_attachments 拿到的 attachment id 放入 media 数组。",
        {
            "content": {"type": "string"}, "mood": {"type": "string"},
            "media": {"type": "array", "items": {"type": "string"},
                      "description": "已上传图片的附件 id 列表"},
            "lng": {"type": "number"}, "lat": {"type": "number"},
            "taken_at": {"type": "string", "description": "ISO 8601"},
            "is_public": {"type": "boolean", "description": "是否允许出现在公开分享页"},
            "day_id": {"type": "string"}, "plan_item_id": {"type": "string"},
        },
        write=True, permission="moment:write", group="内容", additional=True,
    ),
    "update_moment": _spec(
        "修改旅途瞬间的文字、心情、图片或可见性（写操作，需前端确认，权限 moment:write）",
        {
            "moment_id": {"type": "string"}, "content": {"type": "string"},
            "mood": {"type": "string"},
            "media": {"type": "array", "items": {"type": "string"}},
            "lng": {"type": "number"}, "lat": {"type": "number"},
            "taken_at": {"type": "string"}, "is_public": {"type": "boolean"},
        },
        required=("moment_id",), write=True, permission="moment:write", group="内容",
        additional=True,
    ),
    "delete_moment": _spec(
        "删除一条旅途瞬间（写操作，不可逆，需 confirm=yes，权限 moment:write）",
        {"confirm": {"type": "string", "description": "必须为 yes"},
         "moment_id": {"type": "string"}},
        required=("confirm", "moment_id"), write=True, permission="moment:write",
        destructive=True, group="内容",
    ),
    "set_moment_public": _spec(
        "设置某条旅途瞬间是否对外公开（写操作，需前端确认，权限 moment:write）。"
        "设为公开会出现在分享页，需要用户回答「是」（confirm=yes）；改为私有不需要。",
        {
            "confirm": {"type": "string", "description": "设为公开时必须为 yes"},
            "moment_id": {"type": "string"}, "is_public": {"type": "boolean"},
        },
        required=("moment_id", "is_public"), write=True, permission="moment:write",
        group="内容",
    ),
    # ---------------------------------------------------------------- 分享写入
    "create_share": _spec(
        "创建行程公开分享链接（写操作，需 confirm=yes，权限 member:manage）。会返回一次性 url，"
        "请完整转告用户，并说明包含哪些数据。",
        {
            "confirm": {"type": "string", "description": "必须为 yes"},
            "title": {"type": "string"}, "expires_days": {"type": "integer"},
            "include_transports": {"type": "boolean"}, "include_bookings": {"type": "boolean"},
            "include_packing": {"type": "boolean"}, "include_expenses": {"type": "boolean"},
            "include_moments": {"type": "boolean"},
        },
        required=("confirm",), write=True, permission="member:manage", destructive=True,
        group="分享",
    ),
    "revoke_share": _spec(
        "撤销行程分享链接（写操作，不可逆，需 confirm=yes，权限 member:manage）",
        {"confirm": {"type": "string", "description": "必须为 yes"},
         "share_id": {"type": "string"}},
        required=("confirm", "share_id"), write=True, permission="member:manage",
        destructive=True, group="分享",
    ),
    # ---------------------------------------------------------------- 预算 / 费用
    "update_budget": _spec(
        "设置行程总预算与分类预算（写操作，需前端确认，权限 trip:settings）。"
        "分类用 food/lodging/transport/ticket/shopping/other。",
        {
            "total_budget": {"type": "number", "description": "总预算；不传表示保持原值"},
            "categories": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "category": {"type": "string"},
                        "amount": {"type": "number"},
                        "note": {"type": "string"},
                    },
                    "required": ["category", "amount"],
                },
            },
        },
        write=True, permission="trip:settings", group="预算", additional=True,
    ),
    "create_expense": _spec(
        "新增一条费用记录并自动分账（写操作，需前端确认，权限 expense:write）",
        {
            "amount": {"type": "number"}, "category": {"type": "string"},
            "currency": {"type": "string"}, "note": {"type": "string"},
            "paid_by": {"type": "string"}, "occurred_at": {"type": "string"},
            "split_mode": {"type": "string"},
            "day_id": {"type": "string"}, "plan_item_id": {"type": "string"},
        },
        required=("amount",), write=True, permission="expense:write", group="预算",
        additional=True,
    ),
    # ---------------------------------------------------------------- 提醒 / AI 设置
    "update_reminder_config": _spec(
        "设置旅行每日天气提醒的开关与时间（写操作，需前端确认，仅 owner/admin）",
        {
            "daily_reminder_enabled": {"type": "boolean"},
            "daily_reminder_time": {"type": "string", "description": "HH:MM，24 小时制"},
        },
        write=True, scope="admin", group="提醒",
    ),
    "send_trip_reminder": _spec(
        "立即给行程默认收件人发送天气与出行建议邮件（写操作，需前端确认，权限 trip:settings）",
        {"city": {"type": "string"}, "advice": {"type": "string"}},
        write=True, permission="trip:settings", group="提醒",
    ),
    "update_ai_tools_config": _spec(
        "修改 AI 工具总开关或单工具开关（写操作，仅 owner/admin）。"
        "tools 传 {\"工具名\": true/false}，enabled 为总开关。",
        {
            "enabled": {"type": "boolean"},
            "tools": {"type": "object", "additionalProperties": {"type": "boolean"}},
        },
        write=True, scope="admin", group="设置", additional=True,
    ),
}

READ_TOOLS = tuple(name for name, spec in TOOL_DEFS.items() if not spec["write"])
WRITE_TOOLS = tuple(name for name, spec in TOOL_DEFS.items() if spec["write"])
TOOL_GROUPS = tuple(dict.fromkeys(spec.get("group") or "其他" for spec in TOOL_DEFS.values()))


def is_destructive(name: str, args: dict | None = None) -> bool:
    """该次调用是否需要用户回答「是」（confirm=yes）。

    两类：不可逆删除 / 撤销 / 移除（delete_*、revoke_*、remove_member、撤销分享）
    与对外公开、批量修改（创建公开分享、批量重排时间、重设权限矩阵）。
    set_moment_public 按方向判定 —— 设为公开要确认，改回私有属于缩小公开范围，
    只要通用写确认。
    """
    spec = TOOL_DEFS.get(name)
    if spec is None:
        return False
    if spec.get("destructive"):
        return True
    if name == "set_moment_public":
        return _as_bool((args or {}).get("is_public"))
    return False


DESTRUCTIVE_TOOLS = tuple(
    name for name, spec in TOOL_DEFS.items() if spec.get("destructive")
)


def _cfg(cfg: dict | None) -> dict:
    return cfg if cfg is not None else get_config_store().load()


def tools_enabled(cfg: dict | None = None) -> bool:
    """总开关：只由 /ai/tools/config 写入的 ai.tools_enabled 控制，缺省开启。"""
    ai = (_cfg(cfg).get("ai") or {})
    if "tools_enabled" in ai:
        return bool(ai["tools_enabled"])
    return True


def write_tools_enabled(cfg: dict | None = None) -> bool:
    """写工具开关：总开关开启，且向导 security.ai_tools_enabled 为真。"""
    cfg = _cfg(cfg)
    if not tools_enabled(cfg):
        return False
    for section in ("security", "preferences"):
        value = (cfg.get(section) or {}).get("ai_tools_enabled")
        if value is not None:
            return bool(value)
    return True


def _tool_enabled(cfg: dict, name: str) -> bool:
    overrides = (cfg.get("ai") or {}).get("tool_overrides") or {}
    if name in overrides:
        return bool(overrides[name])
    return True


# ---------------------------------------------------------------- 参数与行转换

def _row_dict(row: Any) -> dict:
    """把 ORM 行按表列导出为可 JSON 序列化的字典（不依赖具体模型字段）。"""
    out: dict[str, Any] = {}
    for column in row.__table__.columns:
        value = getattr(row, column.name, None)
        if isinstance(value, (datetime, date)):
            value = value.isoformat()
        elif isinstance(value, Decimal):
            value = float(value)
        elif isinstance(value, bytes):
            continue
        out[column.name] = value
    return out


def _coerce_value(value: Any, column: Any) -> Any:
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(column.type, DateTime) and isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return value


def _coerce(model: Any, arguments: dict, extra: dict) -> dict:
    """只使用模型真实存在的列构造行，避免写工具依赖不确定的模型字段。"""
    columns = {c.name: c for c in model.__table__.columns}
    data: dict[str, Any] = {}
    for key, value in {**arguments, **extra}.items():
        if key in columns and key not in _SKIP_COLUMNS:
            data[key] = _coerce_value(value, columns[key])
    for name, column in columns.items():
        if name in data or name in _SKIP_COLUMNS:
            continue
        if not column.nullable and column.default is None and column.server_default is None:
            if isinstance(column.type, (String, Text)):
                data[name] = ""
    return data


def _yes(value: Any) -> bool:
    return str(value or "").strip().lower() in _YES_VALUES


def _as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "是")
    return bool(value)


def _limit_arg(args: dict, default: int = 100) -> int:
    """安全解析工具参数里的 limit，避免非法值把对话打成 500。"""
    try:
        return max(1, min(int(args.get("limit") or default), 200))
    except (TypeError, ValueError):
        return default


def _pick_fields(args: dict, model: Any) -> dict:
    """只保留 schema 声明的字段，防止模型传入的无关键污染写入。"""
    names = set(getattr(model, "model_fields", {}))
    return {key: value for key, value in (args or {}).items() if key in names}


def _field_error(exc: ValidationError) -> str:
    errors = exc.errors()
    if not errors:
        return "参数不合法"
    first = errors[0]
    location = ".".join(str(part) for part in first.get("loc") or ())
    message = str(first.get("msg") or "参数不合法")
    return f"参数 {location or '未知'} 不合法：{message}"


def _validate(model: Any, fields: dict) -> Any:
    try:
        return model(**fields)
    except ValidationError as exc:
        raise AppError(ErrorCode.VALIDATION, _field_error(exc)) from None


def _require_text(args: dict, key: str, label: str) -> str:
    value = str(args.get(key) or "").strip()
    if not value:
        raise AppError(ErrorCode.VALIDATION, f"请提供 {label}（{key}）")
    return value


def _parse_iso_date(value: Any, label: str) -> date | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise AppError(ErrorCode.VALIDATION, f"{label} 必须是 YYYY-MM-DD 格式") from None


def _trip_view(trip: Any) -> dict:
    from app.services import trip_duration_service

    data = _row_dict(trip)
    data["duration_days"] = trip_duration_service.duration_days(trip.start_date, trip.end_date)
    return data


def _ensure_plan_item_coordinates(args: dict, trip_id: str, db, cfg) -> None:
    """add_plan_item 缺少 lng/lat 时，用名称/地址 + 行程目的地做 POI 搜索补全 WGS84 坐标。"""
    if _has_coords(args):
        args.setdefault("coord_system", "WGS84")
        return
    query = (
        str(args.get("name") or "").strip()
        or str(args.get("title") or "").strip()
        or str(args.get("address") or "").strip()
    )
    if not query:
        return
    city = None
    try:
        from app.models.trip import Trip

        trip = db.get(Trip, trip_id) if trip_id else None
        city = getattr(trip, "destination", None) if trip else None
    except Exception:  # noqa: BLE001
        city = None
    try:
        results = search_poi(query, city=city or "", cfg=cfg)
    except Exception as exc:  # noqa: BLE001  地理编码不可用时降级，不打断写入
        _logger.warning("add_plan_item geocode failed for %r: %s", query, exc)
        return
    if not results:
        return
    poi = results[0]
    try:
        args["lng"] = float(poi.get("lng"))
        args["lat"] = float(poi.get("lat"))
        args["coord_system"] = str(poi.get("coord_system") or "WGS84")
        if not args.get("address") and poi.get("address"):
            args["address"] = poi.get("address")
    except (TypeError, ValueError):
        return


def _query(db, model, where: dict, limit: int, order_by: Any = None) -> list[dict]:
    columns = {c.name for c in model.__table__.columns}
    query = db.query(model)
    for key, value in where.items():
        if key in columns:
            query = query.filter(getattr(model, key) == value)
    if order_by is not None:
        query = query.order_by(order_by)
    return [_row_dict(row) for row in query.limit(limit).all()]


def _haversine_km(lng1: float, lat1: float, lng2: float, lat2: float) -> float:
    """两点球面直线距离（公里），只用于摘要里的量级参考。"""
    radius = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = phi2 - phi1
    d_lambda = math.radians(lng2 - lng1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(a))


def _route_summary(db, trip_id: str) -> dict:
    """路线摘要：只给每天点数、起终点与直线距离，避免整份 GeoJSON 灌进上下文。

    某天的点与连线由 get_plan_route(day_id/day_index) 按需读取。
    """
    from app.models.plan import PlanItem
    from app.models.trip import TripDay

    days = (
        db.query(TripDay)
        .filter(TripDay.trip_id == trip_id, TripDay.deleted_at.is_(None))
        .order_by(TripDay.day_index)
        .all()
    )
    items = (
        db.query(PlanItem)
        .filter(
            PlanItem.trip_id == trip_id,
            PlanItem.deleted_at.is_(None),
            PlanItem.lng.isnot(None),
            PlanItem.lat.isnot(None),
        )
        .all()
    )
    by_day: dict[str, list[Any]] = {}
    loose: list[Any] = []
    for item in items:
        if item.day_id:
            by_day.setdefault(str(item.day_id), []).append(item)
        else:
            loose.append(item)

    rows: list[dict[str, Any]] = []
    for day in days:
        points = sorted(by_day.get(day.id, []), key=lambda row: str(row.sort_key or ""))
        if not points:
            continue
        distance = sum(
            _haversine_km(float(a.lng), float(a.lat), float(b.lng), float(b.lat))
            for a, b in zip(points, points[1:], strict=False)
        )
        rows.append({
            "day_id": day.id,
            "day_index": day.day_index,
            "date": day.date.isoformat() if day.date else None,
            "points": len(points),
            "first": points[0].title,
            "last": points[-1].title,
            "distance_km": round(distance, 2),
        })
    return {
        "trip_id": trip_id,
        "total_located_points": len(items),
        "days": rows,
        "unplanned_located_points": len(loose),
        "hint": "这是摘要；需要某天的点标记与连线时用 get_plan_route(day_id=… 或 day_index=…) 读取。",
    }


class ToolRegistry:
    def __init__(self, cfg: dict | None = None, db=None, user=None, trip_id: str | None = None) -> None:
        self.cfg = _cfg(cfg)
        self.db = db
        self.user = user
        self.trip_id = trip_id

    @staticmethod
    def config(cfg: dict | None = None) -> dict:
        """GET /ai/tools：工具清单与开关状态（不含任何密钥）。"""
        cfg = _cfg(cfg)
        return {
            "enabled": tools_enabled(cfg),
            "requiresConfirmation": True,
            "writeEnabled": write_tools_enabled(cfg),
            "groups": list(TOOL_GROUPS),
            "readTools": [n for n in READ_TOOLS if _tool_enabled(cfg, n)],
            "writeTools": [n for n in WRITE_TOOLS if _tool_enabled(cfg, n)],
            "destructiveTools": list(DESTRUCTIVE_TOOLS),
            "tools": [
                {
                    "name": name,
                    "description": spec["description"],
                    "write": spec["write"],
                    "permission": spec["permission"],
                    "scope": spec.get("scope", "trip"),
                    "group": spec.get("group"),
                    "destructive": bool(spec.get("destructive")),
                    "enabled": _tool_enabled(cfg, name) and tools_enabled(cfg)
                    and (not spec["write"] or write_tools_enabled(cfg)),
                }
                for name, spec in TOOL_DEFS.items()
            ],
        }

    @staticmethod
    def set_config(payload: dict) -> dict:
        """PUT /ai/tools/config：整体开关 + 单工具覆盖，写入 config.json（原子写）。"""
        store = get_config_store()
        cfg = store.load()
        ai = dict(cfg.get("ai") or {})
        if "enabled" in payload:
            enabled = bool(payload["enabled"])
            ai["tools_enabled"] = enabled
            security = dict(cfg.get("security") or {})
            security["ai_tools_enabled"] = enabled
            cfg["security"] = security
        tools = payload.get("tools")
        if isinstance(tools, dict):
            overrides = dict(ai.get("tool_overrides") or {})
            for name, enabled in tools.items():
                if name in TOOL_DEFS:
                    overrides[name] = bool(enabled)
            ai["tool_overrides"] = overrides
        cfg["ai"] = ai
        store.save(cfg)
        return ToolRegistry.config(cfg)

    def definitions(self) -> list[dict]:
        """OpenAI tools 参数；总开关关闭返回空；写工具未开启时不提供给模型。"""
        if not tools_enabled(self.cfg):
            return []
        writes_on = write_tools_enabled(self.cfg)
        return [
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": spec["description"],
                    "parameters": spec["parameters"],
                },
            }
            for name, spec in TOOL_DEFS.items()
            if _tool_enabled(self.cfg, name) and (writes_on or not spec["write"])
        ]

    # ------------------------------------------------------------ 权限
    def _user_id(self) -> str | None:
        return getattr(self.user, "id", None) if self.user is not None else None

    def _require_user(self) -> None:
        if self.user is None or not self._user_id():
            raise AppError(ErrorCode.UNAUTHORIZED, "请先登录后再使用该操作")

    def _target_trip(self, args: dict) -> str | None:
        value = str((args or {}).get("trip_id") or self.trip_id or "").strip()
        return value or None

    def _assert_admin(self) -> None:
        from app.api.v1.deps import is_admin

        self._require_user()
        if not is_admin(self.user):
            raise AppError(ErrorCode.FORBIDDEN, "该操作仅 owner / admin 可用")

    def _assert_permission(self, key: str, trip_id: str | None) -> None:
        """复用与人工写端点完全相同的行程级权限判定。"""
        from app.api.v1.deps import assert_trip_permission

        self._require_user()
        if not trip_id:
            raise AppError(ErrorCode.VALIDATION, "缺少行程上下文：请先打开目标行程，或在参数中提供 trip_id")
        assert_trip_permission(self.db, self.user, trip_id, key)

    def _authorize(self, spec: dict, args: dict, trip_id: str | None) -> None:
        scope = spec.get("scope", "trip")
        if scope == "admin":
            self._assert_admin()
            return
        self._require_user()
        if scope == "user":
            return
        if spec["write"]:
            self._assert_permission(str(spec.get("permission") or ""), trip_id)
        else:
            read_key = spec.get("read_permission")
            if read_key and trip_id:
                self._assert_permission(str(read_key), trip_id)

    # ------------------------------------------------------------ 执行
    def execute(self, name: str, arguments: Any = None, *, confirmed: bool = False) -> dict:
        """执行单个工具；写工具未确认时返回 needConfirm，由前端弹确认卡后重放。"""
        if not tools_enabled(self.cfg):
            raise AppError(ErrorCode.AI_TOOLS_DISABLED, "AI 工具已在设置中关闭")
        spec = TOOL_DEFS.get(name)
        if spec is None:
            raise AppError(ErrorCode.VALIDATION, f"未知工具：{name}")
        if not _tool_enabled(self.cfg, name):
            raise AppError(ErrorCode.AI_TOOLS_DISABLED, f"工具 {name} 已被禁用")
        if spec["write"] and not write_tools_enabled(self.cfg):
            raise AppError(ErrorCode.AI_TOOLS_DISABLED, "AI 写工具未开启：可在安装设置或工具设置中开启")
        args = arguments or {}
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {}
        if not isinstance(args, dict):
            args = {}

        user_id = self._user_id()
        record(self.db, user_id=user_id, trip_id=self.trip_id, action="tool_call",
               payload={"tool": name, "arguments": args, "confirmed": bool(confirmed)})

        if spec["write"] and not confirmed:
            destructive = is_destructive(name, args)
            return {
                "needConfirm": True,
                "tool": name,
                "arguments": args,
                "permission": spec["permission"],
                "destructive": destructive,
                "message": ("该操作不可逆或会对外公开、批量修改数据，请回答「是」确认"
                            if destructive else "该操作会修改行程数据，请在前端确认后执行"),
            }

        trip_id = self._target_trip(args)
        if (spec.get("scope", "trip") == "trip" and name not in _TRIP_OPTIONAL
                and trip_id is None):
            raise AppError(ErrorCode.VALIDATION, "缺少行程上下文：请先打开目标行程，或在参数中提供 trip_id")

        self._authorize(spec, args, trip_id)

        if is_destructive(name, args) and confirmed and not _yes(args.get("confirm")):
            raise AppError(
                ErrorCode.VALIDATION,
                f"「{name}」属于不可逆删除、对外公开或批量修改操作，需要用户明确确认（confirm 必须为 yes）后才能执行",
            )

        result = self._dispatch(name, args)
        record(self.db, user_id=user_id, trip_id=trip_id or self.trip_id, action="tool_result",
               payload={"tool": name, "arguments": args, "result": result})
        return {"tool": name, "result": result}

    def _days(self, trip_id: str) -> list[Any]:
        """按天序返回行程日（排除软删）。"""
        from app.models.trip import TripDay

        if not trip_id:
            return []
        return (
            self.db.query(TripDay)
            .filter(TripDay.trip_id == trip_id, TripDay.deleted_at.is_(None))
            .order_by(TripDay.day_index)
            .all()
        )

    def _resolve_target_day(self, args: dict, trip_id: str | None) -> str | None:
        """解析条目应落在哪一天。

        优先级：day_id > day_index（1 起算，不足自动补建）> date / start_time 日期 >
        未指定时在已有行程日之间轮转，保证一次新增多条不会全部落在同一天。
        """
        days = self._days(trip_id or "")
        if not days:
            return None
        by_id = {d.id: d for d in days}

        explicit_day_id = str(args.get("day_id") or "").strip()
        if explicit_day_id:
            return explicit_day_id if explicit_day_id in by_id else None

        raw_index = args.get("day_index", args.get("day"))
        if raw_index is not None:
            try:
                index = int(raw_index)
            except (TypeError, ValueError):
                index = 0
            if index > 0:
                for missing_index in range(1, index + 1):
                    self._ensure_day(trip_id, missing_index)
                days = self._days(trip_id)
                matched = next((d for d in days if d.day_index == index), None)
                return matched.id if matched else None

        raw_date = args.get("date") or args.get("start_date")
        if not raw_date:
            start_time = args.get("start_time")
            if isinstance(start_time, str) and start_time.strip():
                raw_date = start_time.strip()[:10]
        if raw_date:
            raw_target = str(raw_date).strip()
            try:
                target_date = date.fromisoformat(raw_target)
            except ValueError as exc:
                raise AppError(ErrorCode.VALIDATION, "日期必须是有效的 YYYY-MM-DD") from exc
            if target_date.isoformat() != raw_target:
                raise AppError(ErrorCode.VALIDATION, "日期必须使用 YYYY-MM-DD 格式")
            matched = next((d for d in days if d.date == target_date), None)
            if matched:
                return matched.id

            from app.models.trip import Trip

            trip = self.db.get(Trip, trip_id) if trip_id else None
            anchor = trip.start_date if trip else None
            anchor_index = 1
            if anchor is None:
                dated_days = [d for d in days if d.date is not None]
                if dated_days:
                    first = min(dated_days, key=lambda d: d.date)
                    anchor, anchor_index = first.date, first.day_index
                else:
                    last = max(days, key=lambda d: d.day_index)
                    anchor, anchor_index = target_date, last.day_index + 1
                    if trip:
                        trip.start_date = target_date - timedelta(days=last.day_index)
                        for day in days:
                            day.date = trip.start_date + timedelta(days=day.day_index - 1)
            target_index = anchor_index + (target_date - anchor).days
            if target_index < 1:
                shift = 1 - target_index
                for offset, day in enumerate(days, start=1):
                    day.day_index = -offset
                self.db.flush()
                for day in days:
                    day.day_index = abs(day.day_index) + shift
                    day.sort_key = f"d{day.day_index:06d}"
                    day.date = target_date + timedelta(days=day.day_index - 1)
                if trip:
                    trip.start_date = target_date
                target_index = 1
                self.db.commit()
            occupied = next((d for d in days if d.day_index == target_index), None)
            if occupied and occupied.date != target_date:
                later_days = [d for d in days if d.day_index >= target_index]
                for offset, day in enumerate(later_days, start=1):
                    day.day_index = -offset
                self.db.flush()
                for day in later_days:
                    old_date = day.date
                    day.day_index = abs(day.day_index) + target_index
                    day.sort_key = f"d{day.day_index:06d}"
                    if old_date:
                        day.date = old_date + timedelta(days=1)
                if trip and trip.end_date:
                    trip.end_date += timedelta(days=1)
            for missing_index in range(1, target_index + 1):
                self._ensure_day(trip_id, missing_index)
            days = self._days(trip_id or "")
            matched = next((d for d in days if d.day_index == target_index), None)
            if matched:
                matched.date = target_date
                if trip and (trip.end_date is None or trip.end_date < target_date):
                    trip.end_date = target_date
                self.db.commit()
                return matched.id

        self._day_cursor = getattr(self, "_day_cursor", -1) + 1
        return days[self._day_cursor % len(days)].id

    def _ensure_day(self, trip_id: str | None, day_index: int) -> str | None:
        """行程日不足时按需补建第 day_index 天，并同步行程结束日期。"""
        from app.models.trip import Trip, TripDay

        if not trip_id:
            return None
        trip = self.db.get(Trip, trip_id)
        if trip is None:
            return None
        days = self._days(trip_id)
        existing = next((d for d in days if d.day_index == day_index), None)
        if existing:
            return existing.id
        day_date = None
        if trip.start_date:
            day_date = trip.start_date + timedelta(days=day_index - 1)
        day = TripDay(
            id=new_id(),
            trip_id=trip_id,
            day_index=day_index,
            sort_key=f"d{day_index:06d}",
            date=day_date,
        )
        self.db.add(day)
        if day_date and (trip.end_date is None or trip.end_date < day_date):
            trip.end_date = day_date
        self.db.commit()
        return day.id

    # ------------------------------------------------------------ 行程辅助
    def _ensure_days_for_trip(self, trip: Any) -> int:
        """按 start_date/end_date 补建行程日（新建行程后立即具备可排程的 day_id）。"""
        from app.models.trip import TripDay

        if trip is None or trip.start_date is None or trip.end_date is None:
            return 0
        if trip.end_date < trip.start_date:
            raise AppError(ErrorCode.VALIDATION, "结束日期不能早于开始日期")
        total = (trip.end_date - trip.start_date).days + 1
        existing = {day.day_index: day for day in self._days(trip.id)}
        created = 0
        for index in range(1, total + 1):
            day_date = trip.start_date + timedelta(days=index - 1)
            day = existing.get(index)
            if day is None:
                self.db.add(TripDay(
                    id=new_id(), trip_id=trip.id, day_index=index,
                    sort_key=f"d{index:06d}", date=day_date,
                ))
                created += 1
            elif day.date != day_date:
                day.date = day_date
        return created

    def _trip_or_404(self, trip_id: str) -> Any:
        from app.models.trip import Trip

        trip = self.db.get(Trip, trip_id)
        if trip is None:
            raise AppError(ErrorCode.NOT_FOUND, "行程不存在，请先用 list_trips 确认行程 id")
        return trip

    def _day_or_404(self, trip_id: str, day_id: str) -> Any:
        from app.models.trip import TripDay

        day = self.db.get(TripDay, day_id)
        if day is None or day.trip_id != trip_id:
            raise AppError(ErrorCode.NOT_FOUND, "行程日不存在或不属于当前行程")
        return day

    @staticmethod
    def _public_default(db, user_id: str | None) -> bool:
        if user_id is None:
            return False
        try:
            from app.models.config import UserPreferences

            pref = db.get(UserPreferences, user_id)
            return bool(getattr(pref, "moment_default_public", False))
        except Exception:  # noqa: BLE001  偏好表未迁移时安全降级为私有
            return False

    def _validate_media(self, trip_id: str, media: Any) -> list[str]:
        """校验瞬间图片附件属于当前行程，返回去重后的 id 列表。"""
        if media is None:
            return []
        if isinstance(media, str):
            media = [media]
        if not isinstance(media, list):
            raise AppError(ErrorCode.VALIDATION, "media 必须是附件 id 数组")
        ids: list[str] = []
        for item in media:
            value = item.get("attachment_id") or item.get("id") if isinstance(item, dict) else item
            text = str(value or "").strip()
            if text and text not in ids:
                ids.append(text)
        if not ids:
            return []
        from app.models.attachment import Attachment

        rows = self.db.query(Attachment).filter(Attachment.id.in_(ids)).all()
        by_id = {row.id: row for row in rows}
        missing = [item for item in ids if item not in by_id]
        foreign = [item for item in ids if item in by_id and by_id[item].trip_id != trip_id]
        if missing or foreign:
            raise AppError(
                ErrorCode.VALIDATION,
                "以下附件不存在或不属于当前行程：" + "、".join(missing + foreign)
                + "；可用 get_trip_attachments 查询可用附件 id",
            )
        return ids

    def _validate_links(self, trip_id: str, day_id: Any, plan_item_id: Any) -> None:
        from app.models.plan import PlanItem
        from app.models.trip import TripDay

        if day_id:
            day = self.db.get(TripDay, str(day_id))
            if day is None or day.trip_id != trip_id:
                raise AppError(ErrorCode.VALIDATION, "所选行程日不属于当前行程")
        if plan_item_id:
            item = self.db.get(PlanItem, str(plan_item_id))
            if item is None or item.trip_id != trip_id:
                raise AppError(ErrorCode.VALIDATION, "所选计划项不属于当前行程")

    # ------------------------------------------------------------ 分发
    def _dispatch(self, name: str, args: dict) -> Any:
        db = self.db
        if db is None:
            raise AppError(ErrorCode.INTERNAL, "工具执行缺少数据库会话")
        trip_id = self._target_trip(args)

        # ------------------------------------------------ 用户级只读
        if name == "list_trips":
            from app.models.trip import Trip

            status = str(args.get("status") or "all").strip()
            if status not in ("all", "planned", "ongoing", "completed", "archived", "active"):
                raise AppError(ErrorCode.VALIDATION, "status 仅支持 all / planned / ongoing / completed / archived / active")
            query = db.query(Trip).filter(Trip.owner_id == self._user_id())
            if status == "active":
                query = query.filter(Trip.status.in_(("planned", "ongoing")))
            elif status != "all":
                query = query.filter(Trip.status == status)
            keyword = str(args.get("keyword") or "").strip()
            if keyword:
                like = f"%{keyword}%"
                query = query.filter(or_(Trip.title.like(like), Trip.destination.like(like)))
            date_from = _parse_iso_date(args.get("date_from"), "date_from")
            date_to = _parse_iso_date(args.get("date_to"), "date_to")
            if date_from:
                query = query.filter(or_(Trip.end_date.is_(None), Trip.end_date >= date_from))
            if date_to:
                query = query.filter(or_(Trip.start_date.is_(None), Trip.start_date <= date_to))
            rows = query.order_by(Trip.start_date, Trip.created_at).limit(_limit_arg(args, 50)).all()
            return [_trip_view(row) for row in rows]

        if name == "get_ai_config":
            from app.services.ai.providers import list_ai_providers

            return {
                "providers": list_ai_providers(self.cfg),
                "tools": ToolRegistry.config(self.cfg),
            }

        if name == "get_reminder_config":
            from app.services import weather_service

            cfg = weather_service.get_weather_config()
            return {
                "enabled": bool(cfg.get("daily_reminder_enabled")),
                "time": cfg.get("daily_reminder_time"),
                "weather_provider": cfg.get("provider"),
                "has_map_key": bool(cfg.get("has_amap_key")),
                "has_qweather_key": bool(cfg.get("has_qweather_key")),
            }

        # ------------------------------------------------ 行程级只读
        if name == "get_trip":
            trip = self._trip_or_404(str(trip_id))
            data = _trip_view(trip)
            data["days_count"] = len(self._days(str(trip_id)))
            return data

        if name == "get_plan":
            from app.models.plan import PlanItem

            query = db.query(PlanItem).filter(PlanItem.trip_id == trip_id)
            day_id = str(args.get("day_id") or "").strip()
            if day_id:
                query = query.filter(PlanItem.day_id == day_id)
            if _as_bool(args.get("unplanned")):
                query = query.filter(PlanItem.day_id.is_(None))
            keyword = str(args.get("keyword") or "").strip()
            if keyword:
                like = f"%{keyword}%"
                query = query.filter(or_(PlanItem.title.like(like), PlanItem.address.like(like)))
            rows = query.order_by(PlanItem.day_id, PlanItem.sort_key).limit(_limit_arg(args)).all()
            return [_row_dict(row) for row in rows]

        if name == "get_plan_conflicts":
            from app.services import plan_service

            return plan_service.conflicts_for_trip(db, str(trip_id))

        if name == "get_plan_route":
            from app.services import plan_service

            day_id = str(args.get("day_id") or "").strip()
            if not day_id and args.get("day_index") is not None:
                try:
                    index = int(args["day_index"])
                except (TypeError, ValueError):
                    raise AppError(ErrorCode.VALIDATION, "day_index 必须是整数（第几天，1 起算）") from None
                day_id = next(
                    (day.id for day in self._days(str(trip_id)) if day.day_index == index), ""
                )
                if not day_id:
                    raise AppError(
                        ErrorCode.NOT_FOUND,
                        f"第 {index} 天不存在，请先用 get_trip_days 确认行程日",
                    )
            if day_id:
                self._day_or_404(str(trip_id), day_id)
                return plan_service.build_route(db, str(trip_id), day_id=day_id)
            return _route_summary(db, str(trip_id))

        if name == "get_trip_days":
            from app.models.trip import Trip

            trip = db.get(Trip, trip_id) if trip_id else None
            days = self._days(str(trip_id)) if trip_id else []
            return {
                "trip_id": trip_id,
                "title": getattr(trip, "title", None),
                "start_date": trip.start_date.isoformat() if trip and trip.start_date else None,
                "end_date": trip.end_date.isoformat() if trip and trip.end_date else None,
                "total_days": len(days),
                "days": [
                    {
                        "day_id": day.id,
                        "day_index": day.day_index,
                        "date": day.date.isoformat() if day.date else None,
                        "title": day.title,
                    }
                    for day in days
                ],
            }

        if name == "get_expenses":
            from app.models.expense import Expense

            return _query(db, Expense, {"trip_id": trip_id}, _limit_arg(args),
                          order_by=Expense.occurred_at.desc())

        if name == "get_budget":
            from app.services import budget_service

            return budget_service.get_budget(db, str(trip_id))

        if name == "search_poi":
            q = str(args.get("q") or "").strip()
            if not q:
                raise AppError(ErrorCode.VALIDATION, "搜索关键词不能为空")
            pois = search_poi(q, provider=args.get("provider"), city=str(args.get("city") or ""), cfg=self.cfg)
            return pois[:10]

        if name == "get_bookings":
            from app.models.booking import Booking

            return _query(db, Booking, {"trip_id": trip_id}, _limit_arg(args),
                          order_by=Booking.created_at.desc())

        if name == "get_transports":
            from app.models.transport import Transport

            return _query(db, Transport, {"trip_id": trip_id}, _limit_arg(args),
                          order_by=Transport.sort_key)

        if name == "get_packing":
            from app.models.packing import PackingItem, PackingList

            lists = (
                db.query(PackingList)
                .filter(PackingList.trip_id == trip_id)
                .order_by(PackingList.sort_key)
                .all()
            )
            out: list[dict] = []
            for packing_list in lists:
                items = (
                    db.query(PackingItem)
                    .filter(PackingItem.list_id == packing_list.id)
                    .order_by(PackingItem.sort_key)
                    .all()
                )
                out.append({
                    "list": {"id": packing_list.id, "name": packing_list.name},
                    "items": [
                        {"id": item.id, "name": item.name,
                         "qty": int(item.qty or 1), "checked": bool(item.checked),
                         "assignee_id": item.assignee_id}
                        for item in items
                    ],
                })
            return out

        if name == "get_moments":
            from app.models.moment import Moment

            viewer_id = self._user_id()
            query = db.query(Moment).filter(Moment.trip_id == trip_id)
            if viewer_id:
                query = query.filter(or_(Moment.author_id == viewer_id, Moment.is_public.is_(True)))
            else:
                query = query.filter(Moment.is_public.is_(True))
            return [
                _row_dict(row)
                for row in query.order_by(Moment.taken_at.desc()).limit(_limit_arg(args)).all()
            ]

        if name == "get_trip_attachments":
            from app.models.attachment import Attachment

            rows = (
                db.query(Attachment)
                .filter(Attachment.trip_id == trip_id)
                .order_by(Attachment.created_at.desc())
                .limit(_limit_arg(args, 30))
                .all()
            )
            return [
                {
                    "id": row.id, "filename": row.filename, "mime": row.mime,
                    "size": int(row.size or 0), "kind": row.kind,
                    "url": f"/api/v1/uploads/{row.id}",
                }
                for row in rows
            ]

        if name == "get_shares":
            from app.services import share_service

            return share_service.list_shares(db, trip_id) if trip_id else []

        if name == "list_members":
            from app.models.collab import Permission, TripMember

            rows = (
                db.query(TripMember)
                .filter(TripMember.trip_id == trip_id)
                .order_by(TripMember.joined_at.asc())
                .all()
            )
            users: dict[str, Any] = {}
            if rows:
                from app.models.user import User

                user_ids = [row.user_id for row in rows if row.user_id]
                if user_ids:
                    users = {user.id: user for user in db.query(User).filter(User.id.in_(user_ids)).all()}
            perms: dict[str, dict[str, bool]] = {}
            if rows:
                for perm in db.query(Permission).filter(
                    Permission.trip_member_id.in_([row.id for row in rows])
                ).all():
                    perms.setdefault(perm.trip_member_id, {})[perm.permission_key] = bool(perm.granted)
            out = []
            for row in rows:
                user = users.get(row.user_id)
                out.append({
                    "id": row.id,
                    "user_id": row.user_id,
                    "role": row.role,
                    "name": row.nickname or getattr(user, "display_name", None) or getattr(user, "username", None),
                    "email": row.email or getattr(user, "email", None),
                    "joined_at": row.joined_at.isoformat() if row.joined_at else None,
                    "permissions": perms.get(row.id, {}),
                })
            return out

        if name == "list_invites":
            from app.services import invite_service

            return invite_service.list_invitations(db, trip_id) if trip_id else []

        if name == "get_weather":
            from app.services import weather_service

            city = str(args.get("city") or "").strip()
            if not city and trip_id:
                from app.models.trip import Trip

                trip = db.get(Trip, trip_id)
                city = str(getattr(trip, "destination", None) or "").strip()
            if not city:
                raise AppError(ErrorCode.VALIDATION, "请提供城市名称或为行程设置目的地")
            try:
                return weather_service.fetch_weather(
                    city,
                    days=int(args.get("days") or 7),
                    provider=args.get("provider") or None,
                    db=db,
                )
            except AppError:
                raise
            except Exception as exc:  # noqa: BLE001  天气不可用降级为可读提示，不打断对话
                return {"ok": False, "city": city,
                        "message": f"天气服务暂不可用：{type(exc).__name__}"}

        # ------------------------------------------------ 行程写入
        if name == "create_trip":
            from app.models.trip import Trip
            from app.schemas.trip import TripCreate, normalize_people

            payload = _validate(TripCreate, _pick_fields(args, TripCreate))
            data = payload.model_dump()
            duration = args.get("duration_days")
            if duration is not None:
                try:
                    duration_days = int(duration)
                except (TypeError, ValueError):
                    raise AppError(ErrorCode.VALIDATION, "duration_days 必须是正整数") from None
                if duration_days <= 0:
                    raise AppError(ErrorCode.VALIDATION, "duration_days 必须是正整数")
                if not data.get("start_date") and not data.get("end_date"):
                    raise AppError(ErrorCode.VALIDATION, "duration_days 需要配合 start_date 或 end_date 才能推算日期")
                if data.get("start_date") and not data.get("end_date"):
                    data["end_date"] = data["start_date"] + timedelta(days=duration_days - 1)
                elif data.get("end_date") and not data.get("start_date"):
                    data["start_date"] = data["end_date"] - timedelta(days=duration_days - 1)
            traveler_count, children_count = normalize_people(
                data["traveler_count"], data["has_children"], data["children_count"]
            )
            data["traveler_count"], data["children_count"] = traveler_count, children_count
            trip = Trip(id=new_id(), owner_id=self._user_id(), **data)
            db.add(trip)
            db.flush()
            created_days = self._ensure_days_for_trip(trip)
            db.commit()
            result = _trip_view(trip)
            result["created_days"] = created_days
            return result

        if name == "update_trip":
            from app.schemas.trip import TripUpdate, normalize_people
            from app.services import trip_duration_service

            trip = self._trip_or_404(str(trip_id))
            payload = _validate(TripUpdate, _pick_fields(args, TripUpdate))
            changes = payload.model_dump(exclude_unset=True)
            duration_input = changes.pop("duration_days", None)
            confirm_shrink = bool(changes.pop("confirm_shrink", False))
            if "destination" in changes and changes["destination"] != trip.destination:
                changes.setdefault("destination_lng", None)
                changes.setdefault("destination_lat", None)
            date_keys = ("start_date", "end_date")
            traveler_count, children_count = normalize_people(
                changes.get("traveler_count", trip.traveler_count),
                changes.get("has_children", trip.has_children),
                changes.get("children_count", trip.children_count),
            )
            changes["traveler_count"] = traveler_count
            changes["children_count"] = children_count
            for key, value in changes.items():
                if key in date_keys:
                    continue
                setattr(trip, key, value)

            merged_dates = {key: value for key, value in changes.items() if key in date_keys}
            if duration_input is not None:
                merged_dates["duration_days"] = duration_input
            if not merged_dates and not confirm_shrink:
                db.commit()
                return _trip_view(trip)

            start, end, target_days = trip_duration_service.compute_date_range(trip, merged_dates)
            result = trip_duration_service.apply_duration(
                db, trip, start, end, target_days,
                confirm_shrink=confirm_shrink, user_id=self._user_id(),
            )
            if result.get("preview"):
                db.rollback()
                trip = self._trip_or_404(str(trip_id))
                data = _trip_view(trip)
                data["duration_change"] = result
                data["message"] = "缩短行程会移除末尾行程日并移动相关条目，请向用户确认后再带 confirm_shrink=true 重试"
                return data
            data = _trip_view(trip)
            data["duration_change"] = result
            return data

        if name == "archive_trip":
            trip = self._trip_or_404(str(trip_id))
            trip.status = "archived"
            db.commit()
            return _trip_view(trip)

        if name == "delete_trip":
            trip = self._trip_or_404(str(trip_id))
            trip.deleted_at = datetime.now(UTC)
            db.commit()
            return {"id": trip.id, "deleted": True, "title": trip.title}

        # ------------------------------------------------ 日程写入
        if name == "create_trip_day":
            from app.models.trip import TripDay
            from app.schemas.trip import TripDayCreate

            self._trip_or_404(str(trip_id))
            payload = _validate(TripDayCreate, _pick_fields(args, TripDayCreate))
            day_index = payload.day_index
            if day_index is None:
                current = self._days(str(trip_id))
                day_index = max((day.day_index for day in current), default=0) + 1
            if any(day.day_index == day_index for day in self._days(str(trip_id))):
                raise AppError(ErrorCode.CONFLICT, f"第 {day_index} 天已存在，请改用 update_trip_day 修改")
            data = payload.model_dump(exclude={"day_index", "sort_key"})
            day = TripDay(
                id=new_id(), trip_id=trip_id, day_index=day_index,
                sort_key=payload.sort_key or f"d{day_index:06d}", **data,
            )
            db.add(day)
            db.commit()
            return _row_dict(day)

        if name == "update_trip_day":
            from app.schemas.trip import TripDayUpdate

            day = self._day_or_404(str(trip_id), _require_text(args, "day_id", "行程日 id"))
            payload = _validate(TripDayUpdate, _pick_fields(args, TripDayUpdate))
            changes = payload.model_dump(exclude_unset=True)
            new_index = changes.get("day_index")
            if new_index is not None and new_index != day.day_index:
                clash = next((item for item in self._days(str(trip_id))
                              if item.day_index == new_index and item.id != day.id), None)
                if clash is not None:
                    raise AppError(ErrorCode.CONFLICT, f"第 {new_index} 天已存在")
            for key, value in changes.items():
                if key == "sort_key" and not value:
                    continue
                setattr(day, key, value)
            db.commit()
            return _row_dict(day)

        if name == "delete_trip_day":
            from app.models.plan import PlanItem

            day = self._day_or_404(str(trip_id), _require_text(args, "day_id", "行程日 id"))
            for item in db.query(PlanItem).filter(
                PlanItem.trip_id == trip_id, PlanItem.day_id == day.id
            ).all():
                item.day_id = None
            day.deleted_at = datetime.now(UTC)
            db.commit()
            return {"id": day.id, "deleted": True, "message": "该天条目已移入待规划池"}

        if name == "add_plan_item":
            from app.schemas.plan import PlanItemCreate
            from app.services import plan_service

            _ensure_plan_item_coordinates(args, str(trip_id), db, self.cfg)
            fields = _pick_fields(args, PlanItemCreate)
            if not str(fields.get("title") or "").strip() and args.get("name"):
                fields["title"] = str(args["name"])
            if not str(fields.get("title") or "").strip():
                raise AppError(ErrorCode.VALIDATION, "新增条目需要 title 或 name（地点名称）")
            for key in ("lng", "lat"):
                if fields.get(key) is not None:
                    try:
                        fields[key] = float(fields[key])
                    except (TypeError, ValueError):
                        raise AppError(ErrorCode.VALIDATION, f"{key} 必须是数字") from None
            if fields.get("lng") is not None and not -180 <= fields["lng"] <= 180:
                raise AppError(ErrorCode.VALIDATION, "lng 必须在 -180 到 180 之间")
            if fields.get("lat") is not None and not -90 <= fields["lat"] <= 90:
                raise AppError(ErrorCode.VALIDATION, "lat 必须在 -90 到 90 之间")
            fields["day_id"] = self._resolve_target_day(args, str(trip_id))
            payload = _validate(PlanItemCreate, fields)
            item = plan_service.create_item(db, str(trip_id), payload, self._user_id())
            return _row_dict(item)

        if name == "update_plan_item":
            from app.schemas.plan import PlanItemUpdate
            from app.services import plan_service

            item_id = _require_text(args, "item_id", "行程条目 id")
            payload = _validate(PlanItemUpdate, _pick_fields(args, PlanItemUpdate))
            if not payload.model_dump(exclude_unset=True):
                raise AppError(ErrorCode.VALIDATION, "没有需要更新的字段")
            item = plan_service.update_item(db, str(trip_id), item_id, payload)
            return _row_dict(item)

        if name == "delete_plan_item":
            from app.services import plan_service

            item_id = _require_text(args, "item_id", "行程条目 id")
            plan_service.delete_item(db, str(trip_id), item_id)
            return {"id": item_id, "deleted": True}

        if name == "move_plan_item":
            from app.models.plan import PlanItem

            item = db.get(PlanItem, _require_text(args, "item_id", "行程条目 id"))
            if item is None or item.trip_id != trip_id:
                raise AppError(ErrorCode.NOT_FOUND, "行程条目不存在或不属于当前行程")
            day_id = str(args.get("day_id") or "").strip()
            if day_id:
                self._day_or_404(str(trip_id), day_id)
                item.day_id = day_id
            sort_key = str(args.get("sort_key") or "").strip()
            if sort_key:
                item.sort_key = sort_key
            bucket = str(args.get("bucket") or "").strip()
            if bucket:
                item.bucket = bucket
            db.commit()
            return _row_dict(item)

        if name == "rearrange_plan_times":
            from app.services import plan_service

            day_id = str(args.get("day_id") or "") or None
            return plan_service.auto_arrange(
                db, str(trip_id), day_id, use_ai=_as_bool(args.get("use_ai"))
            )

        if name == "create_booking":
            from app.models.booking import Booking

            day_id = args.get("day_id") or args.get("dayId")
            plan_item_id = args.get("plan_item_id") or args.get("planItemId")
            self._validate_links(str(trip_id), day_id, plan_item_id)
            args = {**args, "day_id": day_id, "plan_item_id": plan_item_id}
            data = _coerce(Booking, args, {"trip_id": trip_id, "id": new_id()})
            booking = Booking(**data)
            db.add(booking)
            db.commit()
            return _row_dict(booking)

        # ------------------------------------------------ 协作写入
        if name == "create_invite":
            from app.services import invite_service

            channel = _require_text(args, "channel", "邀请渠道（username/email/phone）")
            target = _require_text(args, "target_value", "邀请目标（用户名/邮箱/手机号）")
            keys = args.get("permission_keys") or args.get("permissionKeys")
            if keys is not None and not isinstance(keys, list):
                raise AppError(ErrorCode.VALIDATION, "permission_keys 必须是权限点数组")
            try:
                expires_days = int(args.get("expires_days") or 7)
                max_uses = int(args.get("max_uses") or 1)
            except (TypeError, ValueError):
                raise AppError(ErrorCode.VALIDATION, "expires_days / max_uses 必须是整数") from None
            return invite_service.create_invitation(
                db, trip_id=str(trip_id), channel=channel, target_value=target,
                permission_keys=keys, expires_days=expires_days, max_uses=max_uses,
                created_by=self._user_id(), nickname=args.get("nickname"), email=args.get("email"),
            )

        if name == "revoke_invite":
            from app.services import invite_service

            invite_id = _require_text(args, "invite_id", "邀请 id")
            return invite_service.revoke_invitation(db, str(trip_id), invite_id, self._user_id())

        if name == "update_member_permissions":
            from app.api.v1.deps import PERMISSION_KEYS
            from app.models.collab import Permission, TripMember

            member_id = _require_text(args, "member_id", "成员 id")
            member = db.get(TripMember, member_id)
            if member is None or member.trip_id != trip_id:
                raise AppError(ErrorCode.NOT_FOUND, "成员不存在或不属于当前行程")
            incoming = args.get("permissions")
            if isinstance(incoming, list):
                incoming = {key: True for key in incoming}
            elif not isinstance(incoming, dict):
                raw_keys = args.get("permission_keys")
                incoming = {key: True for key in raw_keys} if isinstance(raw_keys, list) else {}
            unknown = [key for key in incoming if key not in PERMISSION_KEYS]
            if unknown:
                raise AppError(ErrorCode.VALIDATION, f"未知权限点：{'、'.join(map(str, unknown))}")
            if not incoming:
                raise AppError(ErrorCode.VALIDATION, "请提供 permissions（权限点 -> 是否授予）")
            for key in PERMISSION_KEYS:
                granted = bool(incoming.get(key, False))
                record_row = (
                    db.query(Permission)
                    .filter(Permission.trip_member_id == member.id, Permission.permission_key == key)
                    .first()
                )
                if record_row is None:
                    db.add(Permission(trip_member_id=member.id, permission_key=key,
                                      granted=granted, granted_by=self._user_id()))
                else:
                    record_row.granted = granted
                    record_row.granted_by = self._user_id()
            db.commit()
            return {"member_id": member_id,
                    "permissions": {key: bool(incoming.get(key, False)) for key in PERMISSION_KEYS}}

        if name == "remove_member":
            from app.models.collab import Permission, TripMember

            member_id = _require_text(args, "member_id", "成员 id")
            member = db.get(TripMember, member_id)
            if member is None or member.trip_id != trip_id:
                raise AppError(ErrorCode.NOT_FOUND, "成员不存在或不属于当前行程")
            if member.role in ("owner", "admin"):
                raise AppError(ErrorCode.FORBIDDEN, "不能移除行程所有者或管理员")
            now = datetime.now(UTC)
            member.deleted_at = now
            for record_row in db.query(Permission).filter(Permission.trip_member_id == member.id).all():
                record_row.deleted_at = now
            db.commit()
            return {"id": member_id, "deleted": True}

        # ------------------------------------------------ 瞬间写入
        if name == "create_moment":
            from app.models.moment import Moment
            from app.services.sync_service import apply_payload, emit

            content = str(args.get("content") or "").strip()
            media_ids = self._validate_media(str(trip_id), args.get("media"))
            if not content and not media_ids:
                raise AppError(ErrorCode.VALIDATION, "旅途瞬间至少需要文字内容或一张图片")
            day_id = args.get("day_id")
            plan_item_id = args.get("plan_item_id")
            self._validate_links(str(trip_id), day_id, plan_item_id)
            body = {
                key: args[key] for key in
                ("content", "mood", "lng", "lat", "coord_system", "taken_at", "day_id", "plan_item_id")
                if key in args
            }
            body["is_public"] = _as_bool(args.get("is_public"), self._public_default(db, self._user_id()))
            if media_ids:
                body["media_json"] = json.dumps(media_ids, ensure_ascii=False)
            moment = Moment(trip_id=trip_id, author_id=self._user_id())
            apply_payload(moment, body)
            db.add(moment)
            db.commit()
            data = _row_dict(moment)
            emit(str(trip_id), "moment.created", data, self._user_id())
            return data

        if name == "update_moment":
            from app.models.moment import Moment
            from app.services.sync_service import apply_payload, emit

            moment_id = _require_text(args, "moment_id", "瞬间 id")
            moment = db.get(Moment, moment_id)
            if moment is None or moment.trip_id != trip_id:
                raise AppError(ErrorCode.NOT_FOUND, "瞬间不存在或不属于当前行程")
            body = {
                key: args[key] for key in
                ("content", "mood", "lng", "lat", "coord_system", "taken_at")
                if key in args
            }
            if "media" in args:
                media_ids = self._validate_media(str(trip_id), args.get("media"))
                body["media_json"] = json.dumps(media_ids, ensure_ascii=False)
            if "is_public" in args:
                body["is_public"] = _as_bool(args.get("is_public"))
            if not body:
                raise AppError(ErrorCode.VALIDATION, "没有需要更新的字段")
            apply_payload(moment, body)
            db.commit()
            data = _row_dict(moment)
            emit(str(trip_id), "moment.updated", data, self._user_id())
            return data

        if name == "delete_moment":
            from app.models.moment import Moment
            from app.services.sync_service import emit

            moment_id = _require_text(args, "moment_id", "瞬间 id")
            moment = db.get(Moment, moment_id)
            if moment is None or moment.trip_id != trip_id:
                raise AppError(ErrorCode.NOT_FOUND, "瞬间不存在或不属于当前行程")
            moment.deleted_at = datetime.now(UTC)
            db.commit()
            emit(str(trip_id), "moment.deleted", {"id": moment_id}, self._user_id())
            return {"id": moment_id, "deleted": True}

        if name == "set_moment_public":
            from app.models.moment import Moment

            moment = db.get(Moment, _require_text(args, "moment_id", "瞬间 id"))
            if moment is None or (trip_id and moment.trip_id != trip_id):
                raise AppError(ErrorCode.NOT_FOUND, "瞬间不存在或不属于当前行程")
            moment.is_public = _as_bool(args.get("is_public"))
            db.commit()
            return _row_dict(moment)

        # ------------------------------------------------ 分享写入
        if name == "create_share":
            from app.services import share_service

            try:
                expires_days = int(args.get("expires_days") or 30)
            except (TypeError, ValueError):
                raise AppError(ErrorCode.VALIDATION, "expires_days 必须是整数天数") from None
            if expires_days < 1 or expires_days > 3650:
                raise AppError(ErrorCode.VALIDATION, "expires_days 必须在 1 到 3650 天之间")
            return share_service.create_share(
                db, str(trip_id),
                title=str(args.get("title") or ""),
                include_transports=_as_bool(args.get("include_transports"), True),
                include_bookings=_as_bool(args.get("include_bookings"), True),
                include_packing=_as_bool(args.get("include_packing"), True),
                include_expenses=_as_bool(args.get("include_expenses")),
                include_moments=_as_bool(args.get("include_moments")),
                expires_days=expires_days,
                created_by=self._user_id(),
            )

        if name == "revoke_share":
            from app.services import share_service

            share_id = _require_text(args, "share_id", "分享 id")
            return share_service.revoke_share(db, str(trip_id), share_id)

        # ------------------------------------------------ 预算 / 费用
        if name == "update_budget":
            from app.schemas.budget import BudgetUpdateIn
            from app.services import budget_service

            if "total_budget" not in args and "categories" not in args:
                raise AppError(ErrorCode.VALIDATION, "请提供 total_budget 或 categories")
            payload = _validate(BudgetUpdateIn, _pick_fields(args, BudgetUpdateIn))
            return budget_service.set_budget(db, str(trip_id), payload)

        if name == "create_expense":
            from app.models.expense import Expense
            from app.models.trip import Trip
            from app.services import expense_service

            if args.get("amount") is None:
                raise AppError(ErrorCode.VALIDATION, "费用金额不能为空")
            try:
                if float(args["amount"]) <= 0:
                    raise AppError(ErrorCode.VALIDATION, "费用金额必须大于 0")
            except (TypeError, ValueError):
                raise AppError(ErrorCode.VALIDATION, "费用金额必须是数字") from None
            day_id = args.get("day_id")
            plan_item_id = args.get("plan_item_id")
            self._validate_links(str(trip_id), day_id, plan_item_id)
            data = _coerce(Expense, args, {"trip_id": trip_id, "id": new_id()})
            expense = Expense(**data)
            db.add(expense)
            db.flush()
            trip = db.get(Trip, trip_id) if trip_id else None
            if trip is not None:
                try:
                    expense_service.normalize_split(expense, trip)
                except AppError:
                    raise
                except Exception:  # noqa: BLE001  分账异常不阻断费用落库
                    pass
            db.commit()
            return _row_dict(expense)

        # ------------------------------------------------ 提醒 / AI 设置
        if name == "update_reminder_config":
            from app.services import weather_service

            payload = {
                key: args[key] for key in ("daily_reminder_enabled", "daily_reminder_time")
                if key in args
            }
            if not payload:
                raise AppError(ErrorCode.VALIDATION, "请提供 daily_reminder_enabled 或 daily_reminder_time")
            weather_service.save_weather_config(payload)
            cfg = weather_service.get_weather_config()
            return {
                "enabled": bool(cfg.get("daily_reminder_enabled")),
                "time": cfg.get("daily_reminder_time"),
            }

        if name == "send_trip_reminder":
            from app.services import mail_service, weather_service

            trip = self._trip_or_404(str(trip_id))
            city = str(args.get("city") or trip.destination or "").strip()
            if not city:
                raise AppError(ErrorCode.VALIDATION, "请提供城市名称，或先为行程设置目的地")
            try:
                weather = weather_service.fetch_weather(city, db=db)
            except AppError:
                raise
            except Exception as exc:  # noqa: BLE001  天气不可用时仍发送可读提示
                return {"sent": 0, "failed": 0, "city": city,
                        "message": f"天气服务暂不可用：{type(exc).__name__}"}
            advice = str(args.get("advice") or "").strip() or mail_service.build_default_advice(weather)
            trip_payload = {
                "trip_id": trip.id,
                "title": trip.title,
                "destination": trip.destination or "",
                "start_date": trip.start_date.isoformat() if trip.start_date else "",
                "end_date": trip.end_date.isoformat() if trip.end_date else "",
            }
            result = mail_service.send_weather_advice(
                db, trip_payload, advice=advice, weather=weather
            )
            data = {"sent": result.get("sent", 0), "failed": result.get("failed", 0),
                    "advice": advice, "city": city}
            if not data["sent"] and not data["failed"]:
                data["message"] = "未找到默认收件人：请在设置-邮件中配置默认收件人邮箱"
            return data

        if name == "update_ai_tools_config":
            if "enabled" not in args and not isinstance(args.get("tools"), dict):
                raise AppError(ErrorCode.VALIDATION, "请提供 enabled 或 tools（工具名 -> 开关）")
            payload: dict[str, Any] = {}
            if "enabled" in args:
                payload["enabled"] = _as_bool(args["enabled"], True)
            if isinstance(args.get("tools"), dict):
                payload["tools"] = {str(key): _as_bool(value) for key, value in args["tools"].items()}
            return ToolRegistry.set_config(payload)

        raise AppError(ErrorCode.VALIDATION, f"工具 {name} 未实现")
