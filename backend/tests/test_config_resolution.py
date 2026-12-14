"""连接串解析：数据库固定 SQLite、Redis 只认一个连接串，且默认零配置可用。"""
from __future__ import annotations

import pytest

from app.core import config
from app.core.config import (
    default_sqlite_url,
    get_settings,
    resolve_database_url,
    resolve_redis_url,
)
from app.core.errors import AppError, ErrorCode
from app.db import session
from app.services import install_service as svc

_ENV_KEYS = (
    "FLASHTRIP_DATABASE_URL",
    "FLASHTRIP_REDIS_URL",
    "FLASHTRIP_DB_TYPE",
    "FLASHTRIP_DB_HOST",
    "FLASHTRIP_REDIS_HOST",
    "FLASHTRIP_REDIS_PORT",
    "FLASHTRIP_REDIS_PASSWORD",
    "FLASHTRIP_REDIS_DB",
)


@pytest.fixture(autouse=True)
def _fresh_settings(monkeypatch):
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    get_settings.cache_clear()
    try:
        yield
    finally:
        get_settings.cache_clear()


def test_default_database_url_is_sqlite_in_data_dir(monkeypatch):
    """零配置：不设任何环境变量也直接可用，指向数据目录下的单文件。"""
    monkeypatch.setattr(config, "load_config", lambda: {"installed": False})

    assert resolve_database_url() == default_sqlite_url()
    assert resolve_database_url().startswith("sqlite:///")
    assert resolve_database_url().endswith("flashtrip.db")


def test_installed_config_without_url_is_not_silently_defaulted(monkeypatch):
    """已安装但连接串缺失时返回空串，交给上层报错而不是悄悄用新库。"""
    monkeypatch.setattr(config, "load_config", lambda: {"installed": True})

    assert resolve_database_url() == ""


def test_explicit_sqlite_url_can_relocate_the_file(monkeypatch, tmp_path):
    custom = f"sqlite:///{(tmp_path / 'custom.db').as_posix()}"
    monkeypatch.setenv("FLASHTRIP_DATABASE_URL", custom)
    get_settings.cache_clear()

    assert resolve_database_url() == custom


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://user:pw@db:5432/flashtrip",
        "postgres://user:pw@db/flashtrip",
        "mysql+pymysql://user:pw@db:3306/flashtrip",
    ],
)
def test_non_sqlite_database_url_is_rejected(monkeypatch, url):
    """MySQL / PostgreSQL 支持已移除：显式配置必须报错而不是静默回退。"""
    monkeypatch.setenv("FLASHTRIP_DATABASE_URL", url)
    get_settings.cache_clear()

    with pytest.raises(RuntimeError, match="仅支持 SQLite"):
        resolve_database_url()


def test_legacy_structured_env_vars_are_ignored(monkeypatch, data_dir):
    """旧的 FLASHTRIP_DB_* / FLASHTRIP_REDIS_HOST 不再生效。"""
    monkeypatch.setenv("FLASHTRIP_DB_TYPE", "mysql")
    monkeypatch.setenv("FLASHTRIP_DB_HOST", "db.example.com")
    monkeypatch.setenv("FLASHTRIP_REDIS_HOST", "redis.example.com")
    monkeypatch.setenv("FLASHTRIP_REDIS_PORT", "6380")
    get_settings.cache_clear()

    assert resolve_database_url().startswith("sqlite:///")
    assert resolve_redis_url() == ""


def test_redis_url_env_round_trips_verbatim(monkeypatch):
    """Redis 只保留连接串：用户名 / 密码 / 库序号都写在串里。"""
    monkeypatch.setenv("FLASHTRIP_REDIS_URL", "redis://default:p%40ss@cache.example.com:6380/2")
    get_settings.cache_clear()

    assert resolve_redis_url() == "redis://default:p%40ss@cache.example.com:6380/2"


def test_install_payload_only_carries_redis_url():
    payload = svc.InstallIn(
        admin=svc.AdminIn(username="owner", password="Kq9#mZ2!vTn"),
        redis_url=" redis://10.0.0.5:6379/1 ",
        redis_enabled=True,
    )
    cfg = svc._base_config(payload, "secret")

    assert cfg["database"] == {"url": default_sqlite_url(), "dialect": "sqlite"}
    assert cfg["redis"] == {"url": "redis://10.0.0.5:6379/1", "enabled": True}


def test_install_without_redis_keeps_cache_disabled():
    payload = svc.InstallIn(admin=svc.AdminIn(username="owner", password="Kq9#mZ2!vTn"))
    cfg = svc._base_config(payload, "secret")

    assert cfg["redis"] == {"url": "", "enabled": False}


def test_sqlite_probe_reports_dialect_and_version(tmp_path):
    result = svc.test_database(svc.DbTestIn(url=f"sqlite:///{(tmp_path / 'probe.db').as_posix()}"))

    assert result["ok"] is True
    assert result["dialect"] == "sqlite"
    assert result["version"]


def test_sqlite_probe_rejects_external_dialect():
    with pytest.raises(AppError) as exc:
        svc.test_database(svc.DbTestIn(url="postgresql://db/flashtrip"))

    assert exc.value.code == ErrorCode.VALIDATION
    assert "仅支持 SQLite" in exc.value.message


def test_redis_probe_without_url_reports_disabled():
    assert svc.test_redis(svc.RedisTestIn()) == {
        "ok": True,
        "enabled": False,
        "message": "未配置 Redis（可跳过）",
    }


def test_redis_probe_rejects_malformed_url():
    with pytest.raises(AppError) as exc:
        svc.test_redis(svc.RedisTestIn(url="cache.example.com:6379"))

    assert exc.value.code == ErrorCode.VALIDATION
    assert "redis://" in exc.value.message


def test_sqlite_engine_uses_wal_friendly_connect_args(monkeypatch):
    """SQLite 连接参数必须放开 check_same_thread 并设置忙等超时，且不再有 MySQL 调优项。"""
    from sqlalchemy import create_engine as real_create_engine

    created: dict = {}

    def fake_create_engine(url, **kwargs):
        created["url"] = url
        created["kwargs"] = kwargs
        return real_create_engine("sqlite://", connect_args={"check_same_thread": False})

    monkeypatch.setattr(session, "create_engine", fake_create_engine)
    engine = session._build_engine("sqlite:////data/flashtrip.db")
    try:
        assert created["kwargs"]["connect_args"] == {"check_same_thread": False, "timeout": 5}
        assert "pool_recycle" not in created["kwargs"]
    finally:
        engine.dispose()
