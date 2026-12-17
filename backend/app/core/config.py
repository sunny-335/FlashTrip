"""全局配置：环境变量只承载引导级参数，业务配置一律来自 /data/config.json。

数据库固定为数据目录下的 SQLite 单文件（零配置可用），不再支持 MySQL / PostgreSQL；
Redis 为可选依赖，只接受一个完整连接串（FLASHTRIP_REDIS_URL
或 config.json 的 redis.url）。
"""
from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="FLASHTRIP_",
        env_file=None,
        extra="ignore",
        case_sensitive=False,
    )

    DATA_DIR: Path = Path("/data")
    STATIC_DIR: Path = Path("/app/app/static")
    SECRET_KEY: str = ""
    # 仅用于覆盖 SQLite 文件位置；非 sqlite 连接串会被拒绝
    DATABASE_URL: str = ""
    # Redis 唯一入口：redis://[username][:password@]host[:port][/db]
    REDIS_URL: str = ""
    LOG_LEVEL: str = "INFO"
    TZ: str = "Asia/Shanghai"
    VERSION: str = "0.5.0"
    # 版本更新检测：镜像名与仓库可被环境变量覆盖，便于自建 / 镜像站场景
    IMAGE: str = "ghcr.io/sunny-335/flashtrip"
    UPDATE_REPO: str = "sunny-335/FlashTrip"
    # 容器内监听端口：更新命令里的 -p 映射以它为容器侧端口
    PORT: int = 8000
    # 宿主端口：只影响更新命令里的 -p 左侧；留空回退 8000（不强行与容器端口相同）
    HOST_PORT: int = 0

    # ---- 首次启动自动创建的管理员 ----
    # 用户名默认 admin；密码留空时随机生成并仅在首次部署日志中输出一次。
    ADMIN_USERNAME: str = "admin"
    ADMIN_PASSWORD: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()


def data_dir() -> Path:
    """返回数据目录并确保存在。本机开发（无 /data 权限）时回退到项目内 ./data。"""
    settings = get_settings()
    candidate = Path(settings.DATA_DIR)
    try:
        candidate.mkdir(parents=True, exist_ok=True)
        return candidate
    except OSError:
        fallback = Path(__file__).resolve().parents[2] / "data"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def config_path() -> Path:
    return data_dir() / "config.json"


def installed_marker_path() -> Path:
    return data_dir() / ".installed"


def static_dir() -> Path:
    settings = get_settings()
    env = os.getenv("FLASHTRIP_STATIC_DIR")
    candidate = Path(env) if env else Path(settings.STATIC_DIR)
    if (candidate / "index.html").is_file():
        return candidate
    # 本机开发回退：frontend/dist（容器里始终使用注入的 /app/app/static）
    local = Path(__file__).resolve().parents[3] / "frontend" / "dist"
    if (local / "index.html").is_file():
        return local
    return candidate


def default_sqlite_url() -> str:
    """默认 SQLite 连接串：数据目录下的单文件，无需任何连接信息。"""
    db_path = data_dir() / "flashtrip.db"
    return f"sqlite:///{db_path.as_posix()}"


def ensure_sqlite(url: str) -> str:
    """校验连接串必须是 SQLite。

    MySQL / PostgreSQL 支持已移除：旧部署若仍配置了外部数据库，这里直接报错，
    绝不静默回退到空 SQLite 库，避免出现「已安装但所有表都不存在」的假象。
    """
    if url.startswith("sqlite"):
        return url
    raise RuntimeError(
        "FlashTrip 已移除 MySQL / PostgreSQL 支持，仅支持 SQLite："
        "请移除 FLASHTRIP_DATABASE_URL，或在 config.json 中把 database.url 改为 "
        f"sqlite:///...（默认 {default_sqlite_url()}）"
    )


_config_cache: dict | None = None
_config_cache_key: tuple[int, int] | None = None


def load_config() -> dict:
    """只读地读取 config.json；不存在返回 {'installed': False}（绝不回退出厂默认）。

    结果按 (mtime_ns, size) 缓存：本函数位于请求热路径（安装守卫、数据库连接解析），
    每次落盘读取会让每个 API 请求都多一次同步 IO。所有调用方均只读，可直接复用同一对象。
    """
    global _config_cache, _config_cache_key
    path = config_path()
    try:
        stat = path.stat()
    except OSError:
        _config_cache = None
        _config_cache_key = None
        return {"installed": False}
    key = (stat.st_mtime_ns, stat.st_size)
    if _config_cache is not None and _config_cache_key == key:
        return _config_cache
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        _config_cache = None
        _config_cache_key = None
        return {"installed": False, "corrupted": True}
    _config_cache = data if isinstance(data, dict) else {}
    _config_cache_key = key
    return _config_cache


def resolve_database_url() -> str:
    """优先级：FLASHTRIP_DATABASE_URL > config.json.database.url > 默认 SQLite。

    连接串必须先于数据库存在，因此 config.json 是持久化权威源（不能只存 DB）。
    """
    settings = get_settings()
    if settings.DATABASE_URL:
        return ensure_sqlite(settings.DATABASE_URL)
    cfg = load_config()
    url = (cfg.get("database") or {}).get("url")
    if url:
        return ensure_sqlite(str(url))
    if cfg.get("installed"):
        # 已安装但连接串缺失：不静默回退，交给上层报错
        return ""
    return default_sqlite_url()


def resolve_redis_url() -> str:
    settings = get_settings()
    if settings.REDIS_URL:
        return settings.REDIS_URL
    return str((load_config().get("redis") or {}).get("url") or "")
