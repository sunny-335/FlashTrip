"""部署即用：首次启动自动安装、主密钥持久化、凭据仅输出一次、bootstrap 契约。"""
from __future__ import annotations

import json

import pytest

from app.core.config import get_settings
from app.core.config_store import reset_config_store
from app.core.errors import AppError, ErrorCode
from app.core.security import verify_password
from app.db import session
from app.services import bootstrap_service

_PRESET_ENVS = (
    "FLASHTRIP_REDIS_URL",
    "FLASHTRIP_ADMIN_USERNAME", "FLASHTRIP_ADMIN_PASSWORD",
)


@pytest.fixture()
def isolated(tmp_path, monkeypatch):
    """隔离数据目录 / 数据库 / 密钥，验证真实首次启动流程。"""
    monkeypatch.setenv("FLASHTRIP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("FLASHTRIP_DATABASE_URL", f"sqlite:///{(tmp_path / 'boot.db').as_posix()}")
    monkeypatch.setenv("FLASHTRIP_SECRET_KEY", "")
    for name in _PRESET_ENVS:
        monkeypatch.delenv(name, raising=False)
    _reset()
    try:
        yield tmp_path
    finally:
        _reset()


def _reset() -> None:
    get_settings.cache_clear()
    reset_config_store()
    session.reset_engine()


def _read_cfg(tmp_path):
    return json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))


def test_first_start_creates_admin_and_prints_credentials_once(isolated, capsys):
    result = bootstrap_service.ensure_bootstrap()

    assert result["created"] is True
    assert result["password_generated"] is True
    out = capsys.readouterr().out
    assert "首次启动初始化完成" in out
    assert "初始密码" in out
    assert "敏感信息" in out

    cfg = _read_cfg(isolated)
    assert cfg["installed"] is True
    assert cfg["install_id"]
    assert cfg["secret_key"]
    assert cfg["admin_bootstrap"]["username"] == "admin"
    assert cfg["admin_bootstrap"]["credentials_logged"] is True
    assert cfg["onboarding"]["ai_completed"] is False

    # 管理员已落库且首次登录必须改密
    from app.models.user import User

    SessionLocal = session.get_session()
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.username == "admin").one()
        assert user.role == "owner"
        assert user.must_set_password is True
        assert user.password_hash.startswith("$argon2")
    finally:
        db.close()

    # 再次启动：不重复创建、不重复打印凭据
    again = bootstrap_service.ensure_bootstrap()
    assert again["created"] is False
    assert capsys.readouterr().out == ""


def test_secret_key_from_env_is_never_logged(isolated, capsys, monkeypatch):
    monkeypatch.setenv("FLASHTRIP_SECRET_KEY", "env-secret-do-not-log-123")
    _reset()  # 让新环境变量生效（fixture 内已隔离 DATA_DIR/DATABASE_URL）

    bootstrap_service.ensure_bootstrap()

    cfg = _read_cfg(isolated)
    assert cfg["secret_key"] == "env-secret-do-not-log-123"
    out = capsys.readouterr().out
    assert "env-secret-do-not-log-123" not in out


def test_env_admin_password_is_used_without_echo(isolated, capsys, monkeypatch):
    monkeypatch.setenv("FLASHTRIP_ADMIN_PASSWORD", "Kq9#mZ2!vTn")
    _reset()

    result = bootstrap_service.ensure_bootstrap()

    assert result["password_generated"] is False
    assert "Kq9#mZ2!vTn" not in capsys.readouterr().out
    from app.models.user import User

    SessionLocal = session.get_session()
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.username == "admin").one()
        assert verify_password(user.password_hash, "Kq9#mZ2!vTn")
        assert user.must_set_password is True
    finally:
        db.close()


def test_weak_env_admin_password_rejected_before_install(isolated, monkeypatch):
    monkeypatch.setenv("FLASHTRIP_ADMIN_PASSWORD", "weakpass")
    _reset()

    with pytest.raises(AppError) as exc:
        bootstrap_service.ensure_bootstrap()

    assert exc.value.code == ErrorCode.VALIDATION
    assert not (isolated / "config.json").exists()


def test_generated_password_meets_admin_policy():
    from app.services.password_policy import validate_password

    for _ in range(20):
        password = bootstrap_service.generate_admin_password()
        validate_password(password, is_admin=True)


def _client(isolated, monkeypatch):
    """首次安装后启动真实应用；返回 (TestClient, 已知初始密码)。"""
    from fastapi.testclient import TestClient

    monkeypatch.setenv("FLASHTRIP_ADMIN_PASSWORD", "Kq9#mZ2!vTn")
    _reset()
    bootstrap_service.ensure_bootstrap()
    from app.main import create_app

    return TestClient(create_app()), "Kq9#mZ2!vTn"


def test_bootstrap_etag_and_forced_password_reset(isolated, monkeypatch):
    client, password = _client(isolated, monkeypatch)

    first = client.get("/api/v1/bootstrap")
    assert first.status_code == 200
    body = first.json()["data"]
    assert body["installed"] is True
    assert body["authenticated"] is False
    assert body["password_reset_required"] is False
    assert body["install_id"]

    login = client.post("/api/v1/auth/login", json={"username": "admin", "password": password})
    assert login.status_code == 200
    assert login.json()["data"]["must_set_password"] is True

    reset = client.get("/api/v1/bootstrap")
    assert reset.json()["data"]["password_reset_required"] is True
    assert reset.json()["data"]["authenticated"] is False
    assert reset.json()["data"]["user"]["username"] == "admin"

    etag = reset.headers["etag"]
    cached = client.get("/api/v1/bootstrap", headers={"If-None-Match": etag})
    assert cached.status_code == 304
    assert cached.content == b""

    changed = client.post("/api/v1/auth/set-password", json={"new_password": "NewPass9xQz!"})
    assert changed.status_code == 200, changed.text
    assert changed.json()["data"]["must_set_password"] is False

    done = client.get("/api/v1/bootstrap")
    assert done.json()["data"]["authenticated"] is True
    assert done.json()["data"]["password_reset_required"] is False
    assert done.json()["data"]["user"]["role"] == "owner"


def test_onboarding_ai_save_and_skip(isolated, monkeypatch):
    client, password = _client(isolated, monkeypatch)
    client.post("/api/v1/auth/login", json={"username": "admin", "password": password})
    client.post("/api/v1/auth/set-password", json={"new_password": "NewPass9xQz!"})

    saved = client.post(
        "/api/v1/onboarding/ai",
        json={
            "providers": [
                {
                    "id": "deepseek",
                    "base_url": "https://api.deepseek.com",
                    "api_key": "sk-unit-test",
                    "model": "deepseek-chat",
                    "enabled": True,
                }
            ],
            "ai_tools_enabled": True,
        },
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["data"]["ai_configured"] is True

    state = client.get("/api/v1/bootstrap").json()["data"]["onboarding"]
    assert state["ai_configured"] is True
    assert state["completed"] is True

    cfg = _read_cfg(isolated)
    provider = cfg["ai"]["providers"][0]
    assert provider["api_key_enc"].startswith("ENC:")
    assert "sk-unit-test" not in json.dumps(cfg, ensure_ascii=False)


def test_onboarding_skip_marks_completed(isolated, monkeypatch):
    client, password = _client(isolated, monkeypatch)
    client.post("/api/v1/auth/login", json={"username": "admin", "password": password})
    client.post("/api/v1/auth/set-password", json={"new_password": "NewPass9xQz!"})

    skipped = client.post("/api/v1/onboarding/skip", json={"reason": "稍后配置"})
    assert skipped.status_code == 200, skipped.text
    assert skipped.json()["data"]["ai_skipped"] is True
    assert skipped.json()["data"]["completed"] is True
