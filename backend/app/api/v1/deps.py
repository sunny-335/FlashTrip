"""依赖注入：数据库会话、当前用户、细粒度权限。

约定：所有行程相关路径参数名为 trip_id（亦兼容 id），由 request.path_params 读取。
默认只读：无对应 permission 记录或 granted=False 一律 403。
"""
from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.core.errors import AppError, ErrorCode
from app.core.security import decode_access_token
from app.db.session import get_db

PERMISSION_KEYS = (
    "trip:read", "plan:write", "booking:write", "transport:write", "expense:write",
    "packing:write", "moment:write", "member:manage", "trip:settings", "ai:use",
)
DEFAULT_PERMISSION_KEYS = ("trip:read",)
COOKIE_NAME = "flashtrip_token"


def _token_from_request(request: Request) -> str | None:
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.cookies.get(COOKIE_NAME)


def current_user_optional(request: Request, db: Session = Depends(get_db)) -> Any | None:
    token = _token_from_request(request)
    if not token:
        return None
    try:
        payload = decode_access_token(token)
    except Exception:  # noqa: BLE001
        return None
    if payload.get("type") != "access":
        return None
    try:
        from app.models.user import User  # 延迟导入，避免 M0 阶段模型未就绪

        user = db.get(User, payload.get("sub"))
        # 停用账号的既有 token 必须立即失效：否则管理员停用成员后，
        # 对方仍可凭未过期的 cookie 继续读写（token TTL 长达 7 天）。
        if user is None or not getattr(user, "is_active", True):
            return None
        return user
    except Exception:  # noqa: BLE001  表不存在时视为未登录
        return None


def require_user(request: Request, db: Session = Depends(get_db)) -> Any:
    user = current_user_optional(request, db)
    if user is None:
        raise AppError(ErrorCode.UNAUTHORIZED, "请先登录")
    if getattr(user, "must_set_password", False):
        raise AppError(ErrorCode.PASSWORD_REQUIRED, "请先设置登录密码")
    return user


ADMIN_ROLES = ("owner", "admin")


def is_admin(user: Any) -> bool:
    return getattr(user, "role", "") in ADMIN_ROLES


def require_admin(user: Any = Depends(require_user)) -> Any:
    """实例级设置（凭据 / 备份 / 全局开关）的写入门禁。

    这类端点路径里没有 trip_id，require_permission 会退化成「仅登录」，
    因此必须显式要求 owner / admin，否则默认只读成员也能改 SMTP、
    对象存储密钥甚至导入备份。
    """
    if not is_admin(user):
        raise AppError(ErrorCode.FORBIDDEN, "需要 owner / admin 权限")
    return user


def require_wizard_access(user: Any = Depends(current_user_optional)) -> Any | None:
    """安装向导端点：未安装时公开（此时还不存在账号），已安装后仅 owner/admin。

    已安装后仍匿名放行会让 /wizard/test-* 变成可被公网利用的 SSRF / 端口扫描入口，
    /wizard/config 也会泄露脱敏不完整的配置。
    """
    from app.core.config_store import get_config_store

    if not get_config_store().is_installed():
        return None
    if user is None:
        raise AppError(ErrorCode.UNAUTHORIZED, "请先登录")
    if not is_admin(user):
        raise AppError(ErrorCode.FORBIDDEN, "需要 owner / admin 权限")
    return user


def has_trip_access(db: Session, user: Any, trip_id: str) -> bool:
    """用户是否是某行程的可见成员（owner / admin / 行程成员）。"""
    if getattr(user, "id", None) is None:
        return False
    if is_admin(user):
        return True
    try:
        from app.models.collab import TripMember
        from app.models.trip import Trip

        trip = db.get(Trip, trip_id)
        if trip is None:
            return False
        if getattr(trip, "owner_id", None) == user.id:
            return True
        return (
            db.query(TripMember)
            .filter(TripMember.trip_id == trip_id, TripMember.user_id == user.id)
            .first()
            is not None
        )
    except Exception:  # noqa: BLE001  协作表未就绪时安全拒绝
        return False


def _trip_id(request: Request, kwargs: dict) -> str | None:
    return kwargs.get("trip_id") or request.path_params.get("trip_id") or request.path_params.get("id")


def assert_trip_permission(db: Session, user: Any, trip_id: str, key: str) -> Any:
    """行程级权限判定的唯一实现；供依赖与「trip_id 来自请求体」的端点共用。

    trip_id 不在路径里时（如 POST /uploads 用表单传 trip_id），
    require_permission 无法自动生效，调用方必须显式传入并复用本函数。
    """
    if key not in PERMISSION_KEYS:
        raise ValueError(f"未知权限点: {key}")
    try:
        from app.models.collab import Permission, TripMember
        from app.models.trip import Trip

        trip = db.get(Trip, trip_id)
        if trip is None:
            raise AppError(ErrorCode.NOT_FOUND, "行程不存在")
        if getattr(trip, "owner_id", None) == user.id or is_admin(user):
            return user
        member = (
            db.query(TripMember)
            .filter(TripMember.trip_id == trip_id, TripMember.user_id == user.id)
            .first()
        )
        if member is None:
            raise AppError(ErrorCode.FORBIDDEN, "非行程成员")
        granted = (
            db.query(Permission)
            .filter(
                Permission.trip_member_id == member.id,
                Permission.permission_key == key,
                Permission.granted.is_(True),
            )
            .first()
        )
        if granted is None:
            raise AppError(ErrorCode.FORBIDDEN, f"缺少权限：{key}（默认只读）")
        return user
    except AppError:
        raise
    except Exception as exc:  # noqa: BLE001  协作表未就绪时安全拒绝
        raise AppError(ErrorCode.FORBIDDEN, "权限校验不可用（默认只读）") from exc


def require_permission(key: str):
    """生成权限依赖；写端点统一使用 Depends(require_permission("plan:write"))。"""
    if key not in PERMISSION_KEYS:
        raise ValueError(f"未知权限点: {key}")

    def _dependency(request: Request, db: Session = Depends(get_db), user: Any = Depends(require_user)) -> Any:
        trip_id = _trip_id(request, {})
        if not trip_id:
            # 非行程级端点（如 /trips 创建）只需登录
            return user
        return assert_trip_permission(db, user, trip_id, key)

    return _dependency


def get_db_dep() -> Iterator[Session]:
    yield from get_db()
