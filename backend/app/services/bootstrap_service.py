"""部署即用：首次启动自动完成安装、创建管理员并持久化主密钥。

设计约定：
- 幂等：config.json 已标记 installed 时立即返回，不触碰数据库、不重复打印凭据。
- 主密钥：优先环境变量 FLASHTRIP_SECRET_KEY；否则生成并写入 config.json，
  后续启动复用。**任何日志与凭据横幅都不输出该密钥**。
- 初始管理员密码：仅在自动生成时于部署日志输出一次（标记为敏感信息），
  并立即写入 `admin_bootstrap.credentials_logged`，重启不再重复打印。
- 管理员首次登录强制改密（must_set_password=True）。
- 数据库固定为 SQLite 单文件；Redis 可选，只接受一个连接串。
"""
from __future__ import annotations

import secrets
import string
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import inspect

from app import __version__
from app.core.config import (
    get_settings,
    installed_marker_path,
    resolve_database_url,
    resolve_redis_url,
)
from app.core.config_store import get_config_store
from app.core.logging import get_logger
from app.core.security import hash_password
from app.db.session import get_session, reset_engine
from app.models.config import InstallState, UserPreferences
from app.models.user import User
from app.services.password_policy import password_strength, validate_password

log = get_logger(__name__)

_LOWER = string.ascii_lowercase
_UPPER = string.ascii_uppercase
_DIGITS = string.digits
_SPECIAL = "!@#$%^&*()-_=+[]{}:,.?"
_GENERATED_PASSWORD_LENGTH = 16


def _dialect(_url: str) -> str:
    """数据库方言：仅支持 SQLite，保留函数名以兼容既有调用与返回值契约。"""
    return "sqlite"


def generate_admin_password(length: int = _GENERATED_PASSWORD_LENGTH) -> str:
    """生成满足管理员策略（四类字符 / 8-32 位 / 无连续串）的随机密码。"""
    pools = (_LOWER, _UPPER, _DIGITS, _SPECIAL)
    while True:
        chars = [secrets.choice(pool) for pool in pools]
        alphabet = _LOWER + _UPPER + _DIGITS + _SPECIAL
        chars += [secrets.choice(alphabet) for _ in range(max(0, length - len(chars)))]
        secrets.SystemRandom().shuffle(chars)
        candidate = "".join(chars)
        if password_strength(candidate)["adminOk"]:
            return candidate


def _ensure_marker() -> None:
    marker = installed_marker_path()
    if not marker.exists():
        try:
            marker.write_text("installed\n", encoding="utf-8")
        except OSError:
            log.warning("bootstrap.marker_write_failed")


def _ensure_schema() -> None:
    """表已存在（entrypoint 已迁移）则跳过；否则执行 alembic upgrade head。"""
    from alembic import command
    from app.db.session import get_engine
    from app.services.install_service import _alembic_config

    engine = get_engine()
    if "alembic_version" in inspect(engine).get_table_names():
        return
    log.info("bootstrap.running_migrations")
    command.upgrade(_alembic_config(), "head")


def _print_admin_banner(username: str, password: str) -> None:
    """把初始凭据输出到部署日志（docker logs）。

    刻意使用 print 而非 structlog：日志脱敏规则会把 *password* 字段整体打码，
    而这里需要一次性展示，故以显式横幅标注敏感信息。
    """
    line = "=" * 66
    print(line, flush=True)
    print(" 瞬旅 FlashTrip · 首次启动初始化完成（管理员账号已自动创建）", flush=True)
    print(f"   用户名：{username}", flush=True)
    print(f"   初始密码：{password}", flush=True)
    print("   ⚠ 敏感信息：仅本次输出，请立即保存；首次登录后会强制修改密码。", flush=True)
    print(line, flush=True)


def _seed_admin(db, username: str, password: str) -> User:
    """创建或修复 owner 账号；must_set_password=True 以保证首次登录强制改密。"""
    user = db.query(User).filter(User.username == username).first()
    if user is None:
        user = User(
            id=secrets.token_hex(18),
            username=username,
            email=None,
            phone=None,
            password_hash=hash_password(password),
            display_name=username,
            avatar_url=None,
            role="owner",
            is_active=True,
            must_set_password=True,
            password_set_at=None,
        )
        db.add(user)
        db.flush()
    else:
        # 配置丢失后的恢复路径：复用既有账号并重置为本次凭据，确保部署后一定可登录
        user.password_hash = hash_password(password)
        user.role = "owner"
        user.is_active = True
        user.must_set_password = True
        user.password_set_at = None
    pref = db.get(UserPreferences, user.id)
    if pref is None:
        db.add(
            UserPreferences(
                user_id=user.id,
                current_trip_id=None,
                theme="light",
                default_map_provider_id="amap",
                ai_tools_enabled=True,
            )
        )
    return user


def _record_install_state(db, now: datetime) -> None:
    try:
        from sqlalchemy import text

        schema_version = str(
            db.execute(text("SELECT version_num FROM alembic_version")).scalar() or ""
        )
    except Exception:  # noqa: BLE001  极端情况下表尚未就绪，交给 health 兜底
        schema_version = ""
    state = db.get(InstallState, 1)
    if state is None:
        db.add(
            InstallState(
                id=1,
                installed=True,
                schema_version=schema_version,
                install_completed_at=now,
                unlocked_at=None,
                unlock_actor_id=None,
            )
        )
    else:
        state.installed = True
        state.schema_version = schema_version
        state.install_completed_at = now


def ensure_bootstrap() -> dict[str, Any]:
    """首次启动自动安装；已安装时快速返回（不查库、不打印凭据）。"""
    store = get_config_store()
    cfg = store.load()
    if cfg.get("installed"):
        # 旧版本升级上来的配置没有 install_id：补一个，供前端快照做缓存指纹
        if not cfg.get("install_id"):
            cfg["install_id"] = secrets.token_hex(16)
            store.save(cfg)
        _ensure_marker()
        return {"created": False, "installed": True, "install_id": cfg.get("install_id", "")}

    settings = get_settings()
    db_url = resolve_database_url()
    if not db_url:
        raise RuntimeError("无法解析数据库连接串：请检查数据目录权限与 config.json 的 database.url")

    secret_key = settings.SECRET_KEY or str(cfg.get("secret_key") or "") or secrets.token_urlsafe(48)
    redis_url = resolve_redis_url()
    admin_username = (settings.ADMIN_USERNAME or "admin").strip() or "admin"
    generated = not settings.ADMIN_PASSWORD
    password = settings.ADMIN_PASSWORD or generate_admin_password()
    # 环境变量显式提供的密码同样必须满足管理员策略；失败直接报错而不是静默降级。
    validate_password(password, is_admin=True)

    now = datetime.now(UTC)
    skeleton: dict[str, Any] = {
        "installed": False,
        "installed_at": "",
        "version": __version__,
        "secret_key": secret_key,
        "database": {"url": db_url, "dialect": _dialect(db_url)},
        "redis": {"url": redis_url, "enabled": bool(redis_url)},
        "ai": {"providers": []},
        "map": {"providers": [], "default_provider_id": "amap", "audit_number": ""},
        "security": {"ai_tools_enabled": True},
        "mail": {},
        "weather": {},
        "backup": {},
        "install_id": secrets.token_hex(16),
        "onboarding": {"ai_completed": False, "ai_skipped": False, "completed": False},
        "admin_bootstrap": {
            "username": admin_username,
            "must_reset": True,
            "credentials_logged": False,
        },
    }
    # ① 先落盘主密钥，保证后续 encrypt()/decrypt() 可用（即使建号失败也不丢密钥）
    store.save(skeleton)
    reset_engine()
    # ② 表结构（entrypoint 已迁移时这里直接跳过）
    _ensure_schema()
    # ③ 管理员 + 偏好 + 安装状态
    SessionLocal = get_session()
    db = SessionLocal()
    try:
        _seed_admin(db, admin_username, password)
        _record_install_state(db, now)
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

    skeleton["installed"] = True
    skeleton["installed_at"] = now.isoformat()

    # ④ 先输出再落安装标记：极端崩溃时宁可下次重新初始化并再输出一次，
    #    也不要出现「已安装但密码从未打印」导致锁死。
    if generated:
        _print_admin_banner(admin_username, password)
        skeleton["admin_bootstrap"]["credentials_logged"] = True
        skeleton["admin_bootstrap"]["credentials_logged_at"] = now.isoformat()
    store.mark_installed(skeleton)

    log.info(
        "bootstrap.admin_created",
        username=admin_username,
        password_generated=generated,
        credentials_logged=generated,
    )

    return {
        "created": True,
        "installed": True,
        "install_id": skeleton["install_id"],
        "dialect": _dialect(db_url),
        "admin_username": admin_username,
        "password_generated": generated,
    }
