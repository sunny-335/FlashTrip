"""AI 工具注册表：注册不变量、权限矩阵、破坏性确认与关键写入链路。

全部使用内存 SQLite；外部依赖（POI 地理编码、协作事件广播）monkeypatch 掉，
不发起任何网络请求，也不触碰真实 data 目录。
"""
from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.v1.deps import PERMISSION_KEYS
from app.core.errors import AppError, ErrorCode
from app.db.base import Base
from app.models.attachment import Attachment
from app.models.collab import Permission, TripMember
from app.models.plan import PlanItem
from app.models.trip import Trip, TripDay
from app.models.user import User
from app.services import sync_service
from app.services.ai import tools as tools_module
from app.services.ai.prompts import SYSTEM_PROMPT
from app.services.ai.tools import (
    DESTRUCTIVE_TOOLS,
    TOOL_DEFS,
    TOOL_GROUPS,
    WRITE_TOOLS,
    ToolRegistry,
    is_destructive,
)

_ADMIN_TOOLS = {"update_ai_tools_config", "update_reminder_config"}
# 不可逆删除 / 撤销 / 移除 + 对外公开 + 批量修改都需要「是/否」；set_moment_public 按方向单独判定
_EXPECTED_DESTRUCTIVE = {
    "delete_trip", "delete_trip_day", "delete_plan_item", "delete_moment",
    "revoke_invite", "revoke_share", "remove_member",
    "create_share", "rearrange_plan_times", "update_member_permissions",
}


@pytest.fixture()
def db(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()
    # 外部副作用隔离：POI 搜索与协作广播都不在单测里发起
    monkeypatch.setattr(tools_module, "search_poi", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(sync_service, "emit", lambda *_args, **_kwargs: None)
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _seed(db) -> SimpleNamespace:
    owner = User(id="u-owner", username="owner", password_hash="x", role="owner", is_active=True)
    member = User(id="u-member", username="member", password_hash="x", role="member", is_active=True)
    stranger = User(id="u-stranger", username="stranger", password_hash="x", role="member", is_active=True)
    admin = User(id="u-admin", username="admin", password_hash="x", role="admin", is_active=True)
    trip = Trip(
        id="trip-1", owner_id=owner.id, title="苏州三日游", destination="苏州",
        start_date=date(2026, 1, 1), end_date=date(2026, 1, 3),
    )
    db.add_all([owner, member, stranger, admin, trip])
    for index in range(1, 4):
        db.add(TripDay(
            id=f"day-{index}", trip_id=trip.id, day_index=index,
            sort_key=f"d{index:06d}", date=date(2026, 1, index),
        ))
    db.add_all([
        TripMember(id="tm-owner", trip_id=trip.id, user_id=owner.id, role="owner",
                   joined_at=datetime(2026, 1, 1, tzinfo=UTC)),
        TripMember(id="tm-member", trip_id=trip.id, user_id=member.id, role="member",
                   joined_at=datetime(2026, 1, 2, tzinfo=UTC)),
        Permission(trip_member_id="tm-member", permission_key="trip:read", granted=True),
    ])
    db.commit()
    return SimpleNamespace(owner=owner, member=member, stranger=stranger, admin=admin, trip=trip)


def _registry(db, user: User, trip_id: str | None = "trip-1", cfg: dict | None = None) -> ToolRegistry:
    return ToolRegistry(cfg=cfg or {"ai": {}, "security": {"ai_tools_enabled": True}},
                        db=db, user=user, trip_id=trip_id)


# ---------------------------------------------------------------- 注册不变量

def test_tool_registry_invariants():
    assert len(TOOL_DEFS) == len(set(TOOL_DEFS))
    assert set(DESTRUCTIVE_TOOLS) == _EXPECTED_DESTRUCTIVE
    assert "行程" in TOOL_GROUPS and "日程" in TOOL_GROUPS and "设置" in TOOL_GROUPS
    for name, spec in TOOL_DEFS.items():
        assert spec["group"], name
        assert spec["scope"] in ("trip", "user", "admin"), name
        assert isinstance(spec["write"], bool), name
        if spec.get("destructive"):
            assert spec["write"], f"{name} 破坏性工具必须同时是写工具"
        if spec["scope"] == "trip" and spec["write"]:
            assert spec["permission"] in PERMISSION_KEYS, name
        if spec["scope"] == "admin":
            assert name in _ADMIN_TOOLS, name
        if not spec["write"] and spec["scope"] == "trip":
            assert spec.get("read_permission") in (None, *PERMISSION_KEYS), name
    # 新能力已注册
    for name in ("create_trip", "update_trip", "create_trip_day", "update_plan_item",
                 "create_invite", "update_member_permissions", "create_moment",
                 "create_share", "update_budget", "update_ai_tools_config"):
        assert name in TOOL_DEFS


def test_tool_config_exposes_groups_destructive_and_write_gate():
    cfg = {"ai": {}, "security": {"ai_tools_enabled": False}}
    registry = ToolRegistry(cfg=cfg)
    names = {item["function"]["name"] for item in registry.definitions()}
    assert "get_trip" in names and "list_invites" in names
    assert "create_trip" not in names and "delete_plan_item" not in names
    config = ToolRegistry.config(cfg)
    assert config["enabled"] is True
    assert config["writeEnabled"] is False
    assert set(config["destructiveTools"]) == _EXPECTED_DESTRUCTIVE
    assert config["groups"] and "行程" in config["groups"]
    item = next(row for row in config["tools"] if row["name"] == "create_share")
    assert item["destructive"] is True and item["group"] == "分享"
    # 删除类同样要求「是/否」
    assert next(row for row in config["tools"] if row["name"] == "delete_trip")["destructive"] is True
    # 提示词覆盖新工具组与权限边界，避免模型只会用旧的 handful 工具
    assert "协作" in SYSTEM_PROMPT and "update_member_permissions" in SYSTEM_PROMPT
    assert "update_ai_tools_config" in SYSTEM_PROMPT


# ---------------------------------------------------------------- 权限矩阵

def test_permission_matrix_read_write_and_stranger(db):
    seed = _seed(db)
    member_reg = _registry(db, seed.member)
    # 只读成员可读
    assert member_reg.execute("get_trip", {}, confirmed=False)["result"]["id"] == seed.trip.id
    # 无 plan:write：写被拒绝
    with pytest.raises(AppError) as exc:
        member_reg.execute("create_trip_day", {"day_index": 4}, confirmed=True)
    assert exc.value.code == ErrorCode.FORBIDDEN
    # 非成员连只读都不可
    with pytest.raises(AppError) as exc:
        _registry(db, seed.stranger).execute("get_plan", {}, confirmed=False)
    assert exc.value.code == ErrorCode.FORBIDDEN
    # 成员被授予 plan:write 后可以写
    db.add(Permission(trip_member_id="tm-member", permission_key="plan:write", granted=True))
    db.commit()
    created = member_reg.execute("create_trip_day", {"day_index": 4}, confirmed=True)["result"]
    assert created["day_index"] == 4


def test_cross_trip_access_is_checked_against_target_trip(db):
    seed = _seed(db)
    other = Trip(id="trip-2", owner_id="u-owner", title="杭州", destination="杭州")
    db.add(other)
    db.commit()
    registry = _registry(db, seed.member)
    # 成员对 trip-1 有读权限，但显式指定 trip-2 时按目标行程重新校验
    with pytest.raises(AppError) as exc:
        registry.execute("get_trip", {"trip_id": "trip-2"}, confirmed=False)
    assert exc.value.code == ErrorCode.FORBIDDEN


def test_admin_only_tools_reject_non_admin_and_allow_owner(db, monkeypatch):
    seed = _seed(db)
    with pytest.raises(AppError) as exc:
        _registry(db, seed.member, trip_id=None).execute(
            "update_ai_tools_config", {"enabled": False}, confirmed=True
        )
    assert exc.value.code == ErrorCode.FORBIDDEN
    with pytest.raises(AppError) as exc:
        _registry(db, seed.member, trip_id=None).execute(
            "update_reminder_config", {"daily_reminder_enabled": True}, confirmed=True
        )
    assert exc.value.code == ErrorCode.FORBIDDEN

    monkeypatch.setattr(
        ToolRegistry, "set_config",
        staticmethod(lambda payload: {"applied": payload}),
    )
    result = _registry(db, seed.owner, trip_id=None).execute(
        "update_ai_tools_config", {"enabled": True, "tools": {"get_weather": False}}, confirmed=True
    )["result"]
    assert result["applied"]["tools"] == {"get_weather": False}


# ---------------------------------------------------------------- 行程与日程

def test_create_trip_creates_days_and_supports_filters(db):
    seed = _seed(db)
    registry = _registry(db, seed.owner, trip_id=None)
    result = registry.execute("create_trip", {
        "title": "南京两日游", "destination": "南京",
        "start_date": "2026-02-01", "end_date": "2026-02-02",
    }, confirmed=True)["result"]
    assert result["id"] and result["created_days"] == 2 and result["duration_days"] == 2
    days = db.query(TripDay).filter(TripDay.trip_id == result["id"]).all()
    assert [day.date for day in days] == [date(2026, 2, 1), date(2026, 2, 2)]

    listed = registry.execute("list_trips", {"keyword": "南京"}, confirmed=False)["result"]
    assert [row["title"] for row in listed] == ["南京两日游"]

    with pytest.raises(AppError) as exc:
        registry.execute("create_trip", {"title": "缺日期", "duration_days": 2}, confirmed=True)
    assert "start_date" in exc.value.message and "end_date" in exc.value.message

    with pytest.raises(AppError) as exc:
        registry.execute("create_trip", {"destination": "无标题"}, confirmed=True)
    assert exc.value.code == ErrorCode.VALIDATION


def test_plan_item_lifecycle_and_write_confirmation(db):
    seed = _seed(db)
    registry = _registry(db, seed.owner)
    item = registry.execute("add_plan_item", {
        "title": "拙政园", "day_index": 2, "lng": 120.63, "lat": 31.32,
    }, confirmed=True)["result"]
    assert item["day_id"] == "day-2"

    updated = registry.execute("update_plan_item", {
        "item_id": item["id"], "title": "拙政园（已预约）",
    }, confirmed=True)["result"]
    assert updated["title"] == "拙政园（已预约）"

    renamed = registry.execute("update_trip", {"title": "苏州四日游"}, confirmed=True)["result"]
    assert renamed["title"] == "苏州四日游"
    archived = registry.execute("archive_trip", {}, confirmed=True)["result"]
    assert archived["status"] == "archived"

    # 删除条目是不可逆操作：未带 confirm=yes 时拒绝，确认后才执行
    pending = registry.execute("delete_plan_item", {"item_id": item["id"]}, confirmed=False)
    assert pending["needConfirm"] is True and pending["destructive"] is True
    with pytest.raises(AppError) as exc:
        registry.execute("delete_plan_item", {"item_id": item["id"]}, confirmed=True)
    assert exc.value.code == ErrorCode.VALIDATION and "confirm" in exc.value.message
    registry.execute("delete_plan_item", {
        "item_id": item["id"], "confirm": "yes",
    }, confirmed=True)
    assert registry.execute("get_plan", {}, confirmed=False)["result"] == []


def test_update_trip_shrink_requires_preview_then_confirm(db):
    seed = _seed(db)
    registry = _registry(db, seed.owner)
    item = registry.execute("add_plan_item", {
        "title": "第三天行程", "day_index": 3, "lng": 120.6, "lat": 31.3,
    }, confirmed=True)["result"]

    preview = registry.execute("update_trip", {"duration_days": 2}, confirmed=True)["result"]
    assert preview["duration_change"]["preview"] is True
    assert preview["end_date"] == "2026-01-03"
    assert db.get(PlanItem, item["id"]).day_id == "day-3"

    applied = registry.execute(
        "update_trip", {"duration_days": 2, "confirm_shrink": True}, confirmed=True
    )["result"]
    assert applied["duration_days"] == 2
    assert db.get(PlanItem, item["id"]).day_id is None
    assert db.query(TripDay).filter(TripDay.trip_id == seed.trip.id).count() == 2


# ---------------------------------------------------------------- 瞬间

def test_moment_with_attachment_validates_and_public_switch_confirmation(db):
    seed = _seed(db)
    attachment = Attachment(
        id="att-1", trip_id=seed.trip.id, filename="x.jpg", storage_path="x",
        mime="image/jpeg", size=10, kind="moment",
    )
    foreign = Attachment(
        id="att-2", trip_id="trip-other", filename="y.jpg", storage_path="y",
        mime="image/jpeg", size=10, kind="moment",
    )
    db.add_all([attachment, foreign])
    db.commit()
    registry = _registry(db, seed.owner)

    moment = registry.execute("create_moment", {
        "content": "平江路的夜", "media": ["att-1"], "is_public": False,
    }, confirmed=True)["result"]
    assert moment["trip_id"] == seed.trip.id
    assert "att-1" in moment["media_json"]

    with pytest.raises(AppError) as exc:
        registry.execute("create_moment", {"content": "越权", "media": ["att-2"]}, confirmed=True)
    assert exc.value.code == ErrorCode.VALIDATION

    # 设为公开属于对外公开：必须回答「是」
    with pytest.raises(AppError) as exc:
        registry.execute("set_moment_public", {"moment_id": moment["id"], "is_public": True}, confirmed=True)
    assert exc.value.code == ErrorCode.VALIDATION
    public = registry.execute("set_moment_public", {
        "moment_id": moment["id"], "is_public": True, "confirm": "yes",
    }, confirmed=True)["result"]
    assert public["is_public"] is True

    # 改回私有是缩小公开范围：只要通用写确认，不需要 confirm=yes
    private = registry.execute("set_moment_public", {
        "moment_id": moment["id"], "is_public": False,
    }, confirmed=True)["result"]
    assert private["is_public"] is False

    listed = registry.execute("get_moments", {}, confirmed=False)["result"]
    assert [row["id"] for row in listed] == [moment["id"]]

    registry.execute("delete_moment", {"moment_id": moment["id"], "confirm": "yes"}, confirmed=True)
    assert registry.execute("get_moments", {}, confirmed=False)["result"] == []


def test_destructive_flag_covers_deletes_public_and_batch(db):
    """「是/否」覆盖不可逆删除 / 撤销 / 移除、对外公开与批量修改；改私有只要通用确认。"""
    for name in ("delete_trip", "delete_trip_day", "delete_plan_item", "delete_moment",
                 "remove_member", "revoke_invite", "revoke_share",
                 "create_share", "rearrange_plan_times", "update_member_permissions"):
        assert is_destructive(name) is True, name
    assert is_destructive("set_moment_public", {"is_public": True}) is True
    assert is_destructive("set_moment_public", {"is_public": False}) is False
    for name in ("archive_trip", "update_trip", "add_plan_item", "update_plan_item",
                 "create_moment", "update_moment"):
        assert is_destructive(name) is False, name

    seed = _seed(db)
    registry = _registry(db, seed.owner)
    pending = registry.execute("delete_trip", {}, confirmed=False)
    assert pending["needConfirm"] is True and pending["destructive"] is True
    pending_share = registry.execute("create_share", {"expires_days": 3}, confirmed=False)
    assert pending_share["needConfirm"] is True and pending_share["destructive"] is True
    pending_private = registry.execute(
        "set_moment_public", {"moment_id": "m-x", "is_public": False}, confirmed=False
    )
    assert pending_private["needConfirm"] is True and pending_private["destructive"] is False


# ---------------------------------------------------------------- 协作 / 分享 / 预算

def test_member_invite_permission_and_removal(db):
    seed = _seed(db)
    registry = _registry(db, seed.owner)

    members = registry.execute("list_members", {}, confirmed=False)["result"]
    assert {row["id"] for row in members} == {"tm-owner", "tm-member"}

    invite = registry.execute("create_invite", {
        "channel": "username", "target_value": "bob",
        "permission_keys": ["trip:read", "plan:write"],
    }, confirmed=True)["result"]
    assert invite["token"] and invite["inviteUrl"].endswith(invite["token"])
    assert len(registry.execute("list_invites", {}, confirmed=False)["result"]) == 1

    with pytest.raises(AppError) as exc:
        registry.execute("update_member_permissions", {
            "member_id": "tm-member", "permissions": {"not:exists": True},
        }, confirmed=True)
    assert exc.value.code == ErrorCode.VALIDATION

    # 重设权限矩阵属于批量修改：必须回答「是」
    with pytest.raises(AppError) as exc:
        registry.execute("update_member_permissions", {
            "member_id": "tm-member",
            "permissions": {"trip:read": True, "plan:write": True},
        }, confirmed=True)
    assert exc.value.code == ErrorCode.VALIDATION
    updated = registry.execute("update_member_permissions", {
        "member_id": "tm-member", "confirm": "yes",
        "permissions": {"trip:read": True, "plan:write": True},
    }, confirmed=True)["result"]
    assert updated["permissions"]["plan:write"] is True
    granted = db.query(Permission).filter(
        Permission.trip_member_id == "tm-member", Permission.permission_key == "plan:write"
    ).one()
    assert granted.granted is True

    with pytest.raises(AppError) as exc:
        registry.execute("remove_member", {"member_id": "tm-owner", "confirm": "yes"}, confirmed=True)
    assert exc.value.code == ErrorCode.FORBIDDEN
    with pytest.raises(AppError) as exc:
        registry.execute("remove_member", {"member_id": "tm-member"}, confirmed=True)
    assert exc.value.code == ErrorCode.VALIDATION
    registry.execute("remove_member", {"member_id": "tm-member", "confirm": "yes"}, confirmed=True)
    assert [row["id"] for row in registry.execute("list_members", {}, confirmed=False)["result"]] == ["tm-owner"]

    invite_id = invite["invitation"]["id"]
    with pytest.raises(AppError) as exc:
        registry.execute("revoke_invite", {"invite_id": invite_id}, confirmed=True)
    assert exc.value.code == ErrorCode.VALIDATION
    registry.execute("revoke_invite", {"invite_id": invite_id, "confirm": "yes"}, confirmed=True)
    assert registry.execute("list_invites", {}, confirmed=False)["result"][0]["revokedAt"]


def test_share_link_and_budget_updates(db):
    seed = _seed(db)
    registry = _registry(db, seed.owner)

    with pytest.raises(AppError) as exc:
        registry.execute("create_share", {}, confirmed=True)
    assert exc.value.code == ErrorCode.VALIDATION
    share = registry.execute("create_share", {
        "confirm": "yes", "title": "给家人看", "include_expenses": True, "expires_days": 3,
    }, confirmed=True)["result"]
    assert share["url"].endswith(share["token"])
    shares = registry.execute("get_shares", {}, confirmed=False)["result"]
    assert len(shares) == 1 and "token" not in shares[0]
    registry.execute("revoke_share", {"share_id": share["id"], "confirm": "yes"}, confirmed=True)
    assert registry.execute("get_shares", {}, confirmed=False)["result"][0]["revoked_at"]

    budget = registry.execute("update_budget", {
        "total_budget": 5000,
        "categories": [{"category": "food", "amount": 1200}],
    }, confirmed=True)["result"]
    assert budget["total_budget"] == 5000
    assert registry.execute("get_budget", {}, confirmed=False)["result"]["total_budget"] == 5000

    with pytest.raises(AppError) as exc:
        registry.execute("update_budget", {"categories": [{"category": "food", "amount": -1}]},
                         confirmed=True)
    assert exc.value.code == ErrorCode.VALIDATION

    booking = registry.execute("create_booking", {
        "type": "hotel", "vendor": "平江路客栈", "amount": 800,
        "start_at": "2026-01-01T15:00:00",
    }, confirmed=True)["result"]
    assert booking["vendor"] == "平江路客栈"
    expense = registry.execute("create_expense", {
        "amount": 120, "category": "food", "note": "晚饭",
    }, confirmed=True)["result"]
    assert float(expense["amount"]) == 120
    assert len(registry.execute("get_expenses", {}, confirmed=False)["result"]) == 1
    assert len(registry.execute("get_bookings", {}, confirmed=False)["result"]) == 1


def test_read_tools_return_attachments_and_trip_summary(db):
    seed = _seed(db)
    db.add(Attachment(
        id="att-3", trip_id=seed.trip.id, filename="sunset.png", storage_path="p",
        mime="image/png", size=42, kind="moment",
    ))
    db.commit()
    registry = _registry(db, seed.owner)

    trip = registry.execute("get_trip", {}, confirmed=False)["result"]
    assert trip["days_count"] == 3
    attachments = registry.execute("get_trip_attachments", {}, confirmed=False)["result"]
    assert attachments == [{
        "id": "att-3", "filename": "sunset.png", "mime": "image/png",
        "size": 42, "kind": "moment", "url": "/api/v1/uploads/att-3",
    }]
    assert WRITE_TOOLS and "create_trip" in WRITE_TOOLS


# ---------------------------------------------------------------- 地图路线

def test_plan_route_returns_summary_then_single_day(db):
    """默认只给按天摘要，避免一次返回整趟行程的 GeoJSON；按天读取才返回点与连线。"""
    seed = _seed(db)
    registry = _registry(db, seed.owner)
    for title, day_index, lng, lat in (
        ("拙政园", 1, 120.63, 31.32),
        ("虎丘", 1, 120.58, 31.35),
        ("留园", 2, 120.60, 31.30),
    ):
        registry.execute("add_plan_item", {
            "title": title, "day_index": day_index, "lng": lng, "lat": lat,
        }, confirmed=True)

    summary = registry.execute("get_plan_route", {}, confirmed=False)["result"]
    assert "features" not in summary
    assert summary["total_located_points"] == 3
    assert [row["day_index"] for row in summary["days"]] == [1, 2]
    assert summary["days"][0]["points"] == 2
    assert summary["days"][0]["distance_km"] > 0
    assert summary["hint"]

    day1 = registry.execute("get_plan_route", {"day_index": 1}, confirmed=False)["result"]
    assert day1["type"] == "FeatureCollection"
    points = [f for f in day1["features"] if f["geometry"]["type"] == "Point"]
    assert [f["properties"]["title"] for f in points] == ["拙政园", "虎丘"]
    assert any(f["geometry"]["type"] == "LineString" for f in day1["features"])

    with pytest.raises(AppError) as exc:
        registry.execute("get_plan_route", {"day_index": 9}, confirmed=False)
    assert exc.value.code == ErrorCode.NOT_FOUND


# ---------------------------------------------------------------- 审计脱敏

def test_audit_log_masks_share_and_invite_tokens(db):
    """分享/邀请 token 照常回传给用户，但落审计前必须脱敏。"""
    from app.models.ai import AiAuditLog
    from app.services.ai.audit import record

    seed = _seed(db)
    registry = _registry(db, seed.owner)
    share = registry.execute("create_share", {"confirm": "yes", "expires_days": 3},
                             confirmed=True)["result"]
    invite = registry.execute("create_invite", {
        "channel": "username", "target_value": "bob", "confirm": "yes",
    }, confirmed=True)["result"]
    token = share["token"]
    invite_token = invite["token"]

    rows = db.query(AiAuditLog).filter(AiAuditLog.action == "tool_result").all()
    payloads = "\n".join(row.payload_json or "" for row in rows)
    assert payloads, "工具结果必须落审计"
    assert token not in payloads and invite_token not in payloads
    assert "/share/***" in payloads and "/invite/***" in payloads

    record(db, action="tool_call", payload={
        "url": f"/share/{token}", "inviteUrl": f"/invite/{invite_token}",
        "token": token, "nested": [{"access_token": "abc"}],
    })
    latest = (
        db.query(AiAuditLog)
        .filter(AiAuditLog.action == "tool_call")
        .order_by(AiAuditLog.created_at.desc())
        .first()
    )
    assert token not in latest.payload_json and invite_token not in latest.payload_json
    assert "abc" not in latest.payload_json
