"""MySQL 支持：URL、安全建库、配置镜像与会话参数的离线单元测试。"""
from __future__ import annotations

from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from app.core import config_store
from app.core.errors import AppError, ErrorCode
from app.db import session
from app.services import install_service as svc


def _payload(**kwargs) -> svc.InstallIn:
    return svc.InstallIn(
        admin=svc.AdminIn(username="owner", password="Kq9#mZ2!vTn"),
        **kwargs,
    )


def test_mysql_url_uses_pymysql_default_port_and_encodes_password():
    url = svc.build_database_url(
        "mysql", host="db.example.com", username="traveler",
        password="p@ss word", database="flashtrip",
    )

    assert url == "mysql+pymysql://traveler:p%40ss%20word@db.example.com:3306/flashtrip"


def test_mysql_url_rejects_unsafe_database_identifier():
    with pytest.raises(AppError) as exc:
        svc.build_database_url(
            "mysql", host="db.example.com", username="traveler",
            password="secret", database="flashtrip`; DROP DATABASE mysql; --",
        )

    assert exc.value.code == ErrorCode.VALIDATION
    assert "数据库名不合法" in exc.value.message


def test_install_payload_supports_structured_mysql_and_direct_url():
    structured = _payload(
        database_dialect="mysql", db_host="db.example.com",
        db_username="traveler", db_password="secret", db_name="flashtrip",
    )
    url, dialect = svc._resolved_database_url(structured)
    assert dialect == "mysql"
    assert url == "mysql+pymysql://traveler:secret@db.example.com:3306/flashtrip"

    direct = _payload(
        database_dialect="mysql",
        database_url="mysql://traveler:p%40ss@db.example.com:3307/flashtrip",
    )
    url, dialect = svc._resolved_database_url(direct)
    assert dialect == "mysql"
    assert url == "mysql+pymysql://traveler:p%40ss@db.example.com:3307/flashtrip"


def test_install_validation_probes_and_creates_structured_mysql_database(monkeypatch):
    probes: list[svc.DbTestIn] = []
    monkeypatch.setattr(svc, "test_database", lambda payload: probes.append(payload))
    payload = _payload(
        database_dialect="mysql", db_host="db.example.com", db_port=3306,
        db_username="traveler", db_password="secret", db_name="flashtrip",
    )

    svc._validate_install(payload)

    assert len(probes) == 1
    assert probes[0].url == "mysql+pymysql://traveler:secret@db.example.com:3306/flashtrip"
    assert probes[0].dialect == "mysql"
    assert probes[0].database == "flashtrip"


def test_ensure_mysql_database_uses_safe_utf8mb4_create(monkeypatch):
    seen: dict = {"statements": []}

    class _Result:
        def __init__(self, value=1):
            self.value = value

        def scalar(self):
            return self.value

    class _FakeConn:
        def execute(self, statement, params=None):
            sql = str(statement)
            seen["statements"].append(sql)
            if "information_schema.schemata" in sql:
                assert params == {"n": "flashtrip"}
                return _Result(None)
            return _Result()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class _FakeEngine:
        disposed = False

        def connect(self):
            return _FakeConn()

        def dispose(self):
            self.disposed = True

    engine = _FakeEngine()

    def fake_create_engine(url, **kwargs):
        seen["url"] = url
        seen["kwargs"] = kwargs
        return engine

    monkeypatch.setattr(svc, "create_engine", fake_create_engine)
    svc._ensure_mysql_database(
        "mysql+pymysql://traveler:secret@db.example.com:3306/flashtrip", "flashtrip"
    )

    assert urlsplit(seen["url"]).path == ""
    assert seen["kwargs"]["connect_args"] == {"connect_timeout": 5}
    assert seen["kwargs"]["isolation_level"] == "AUTOCOMMIT"
    assert "CREATE DATABASE `flashtrip` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci" in seen["statements"]
    assert engine.disposed is True


def test_mysql_ensure_error_is_chinese_and_does_not_expose_password(monkeypatch):
    def fail_create_engine(*args, **kwargs):
        raise RuntimeError("authentication failed for super-secret-password")

    monkeypatch.setattr(svc, "create_engine", fail_create_engine)
    with pytest.raises(AppError) as exc:
        svc._ensure_mysql_database(
            "mysql+pymysql://traveler:super-secret-password@db.example.com/flashtrip",
            "flashtrip",
        )

    assert exc.value.code == ErrorCode.DB_CONNECT_FAILED
    assert "无法创建 MySQL 数据库" in exc.value.message
    assert "super-secret-password" not in exc.value.message


def test_mysql_connectivity_probe_uses_timeout_and_version(monkeypatch):
    seen: dict = {}
    ensured: list[tuple[str, str]] = []

    class _Result:
        def __init__(self, value):
            self.value = value

        def scalar(self):
            return self.value

    class _FakeConn:
        dialect = SimpleNamespace(name="mysql")

        def execute(self, statement, params=None):
            if "version()" in str(statement):
                return _Result("8.0.36")
            return _Result(1)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class _FakeEngine:
        def connect(self):
            return _FakeConn()

        def dispose(self):
            pass

    def fake_create_engine(url, **kwargs):
        seen["url"] = url
        seen["kwargs"] = kwargs
        return _FakeEngine()

    monkeypatch.setattr(svc, "create_engine", fake_create_engine)
    monkeypatch.setattr(svc, "_ensure_mysql_database", lambda url, name: ensured.append((url, name)))

    result = svc.test_database(svc.DbTestIn(
        dialect="mysql", host="db.example.com", username="traveler",
        password="p@ss", database="flashtrip",
    ))

    assert result == {"ok": True, "dialect": "mysql", "version": "8.0.36"}
    assert seen["url"] == "mysql+pymysql://traveler:p%40ss@db.example.com:3306/flashtrip"
    assert seen["kwargs"]["connect_args"] == {"connect_timeout": 3}
    assert ensured == [(seen["url"], "flashtrip")]


def test_mysql_config_mirror_uses_on_duplicate_key_update(monkeypatch):
    statements: list[str] = []

    class _FakeConn:
        def execute(self, statement, params=None):
            statements.append(str(statement))

    class _FakeBegin:
        def __enter__(self):
            return _FakeConn()

        def __exit__(self, *args):
            return False

    class _FakeEngine:
        dialect = SimpleNamespace(name="mysql")

        def begin(self):
            return _FakeBegin()

        def dispose(self):
            raise AssertionError("共享引擎不应由 ConfigStore 销毁")

    engine = _FakeEngine()
    monkeypatch.setattr(config_store, "_db_engine", lambda: engine)

    config_store._mirror_to_db({"installed": False})

    assert "ON DUPLICATE KEY UPDATE" in statements[-1]
    assert "ON CONFLICT" not in statements[-1]


def test_config_store_delegates_to_shared_engine(monkeypatch):
    engine = SimpleNamespace()
    monkeypatch.setattr(config_store, "resolve_database_url", lambda: "mysql+pymysql://db/flashtrip")
    monkeypatch.setattr(config_store, "get_engine", lambda: engine)

    assert config_store._db_engine() is engine


def test_mysql_session_engine_sets_recycle_and_timeouts(monkeypatch):
    seen: dict = {}

    def fake_create_engine(url, **kwargs):
        seen["url"] = url
        seen["kwargs"] = kwargs
        return SimpleNamespace()

    monkeypatch.setattr(session, "create_engine", fake_create_engine)
    session._build_engine("mysql+pymysql://traveler:secret@db.example.com/flashtrip")

    assert seen["kwargs"]["pool_recycle"] == 3600
    assert seen["kwargs"]["pool_timeout"] == 30
    assert seen["kwargs"]["connect_args"] == {"connect_timeout": 5}


def test_shared_engine_is_reused_and_rebuilt_when_url_changes(monkeypatch):
    current_url = ["mysql+pymysql://db.example.com/first"]
    built: list[str] = []

    class _FakeEngine:
        dialect = SimpleNamespace(name="mysql")

        def __init__(self, url):
            self.url = url
            self.disposed = False

        def dispose(self):
            self.disposed = True

    def fake_build_engine(url):
        built.append(url)
        return _FakeEngine(url)

    monkeypatch.setattr(session, "resolve_database_url", lambda: current_url[0])
    monkeypatch.setattr(session, "_build_engine", fake_build_engine)
    session.reset_engine()
    try:
        first = session.get_engine()
        assert session.get_engine() is first
        assert built == [current_url[0]]

        current_url[0] = "mysql+pymysql://db.example.com/second"
        second = session.get_engine()
        assert second is not first
        assert first.disposed is True
        assert built == [
            "mysql+pymysql://db.example.com/first",
            "mysql+pymysql://db.example.com/second",
        ]
    finally:
        session.reset_engine()

    assert second.disposed is True
