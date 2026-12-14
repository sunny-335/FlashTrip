"""版本更新检测：语义化版本比较、命令生成与缓存行为（不依赖外网）。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services import update_service


def _fake_settings(**overrides):
    base = {
        "SECRET_KEY": "",
        "IMAGE": "ghcr.io/sunny-335/flashtrip",
        "UPDATE_REPO": "sunny-335/FlashTrip",
        "PORT": 8000,
        "HOST_PORT": 0,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


@pytest.fixture(autouse=True)
def _clear_cache():
    update_service.reset_cache()
    yield
    update_service.reset_cache()


def test_parse_semver_accepts_v_prefix_and_rejects_floating():
    assert update_service._parse_semver("v0.1.2") == (0, 1, 2)
    assert update_service._parse_semver("1.0.0") == (1, 0, 0)
    # latest / 次版本浮动标签不参与比较
    assert update_service._parse_semver("latest") is None
    assert update_service._parse_semver("0.1") is None


def test_best_tag_picks_highest_semver():
    assert update_service._best(["latest", "0.1", "0.0.9", "0.1.3", "0.1.2"]) == "0.1.3"
    assert update_service._best(["latest"]) == ""


def test_build_commands_fills_port_and_omits_key_when_from_config(monkeypatch):
    monkeypatch.setattr(update_service, "get_settings", lambda: _fake_settings(PORT=9000))

    commands = update_service.build_commands("0.2.0")

    # 容器侧用实际监听端口，宿主侧未配置时回退 8000
    assert "-p 8000:9000" in commands
    assert "ghcr.io/sunny-335/flashtrip:0.2.0" in commands
    assert "-v flashtrip-data:/data" in commands
    assert "--restart unless-stopped" in commands
    # config 方式：密钥在数据卷里，命令不重复传入
    assert "FLASHTRIP_SECRET_KEY" not in commands


def test_build_commands_uses_host_port_env(monkeypatch):
    """宿主端口由 FLASHTRIP_HOST_PORT 承接：映射到宿主 8080 的实例更新后不能变回 8000。"""
    monkeypatch.setattr(
        update_service, "get_settings", lambda: _fake_settings(PORT=8000, HOST_PORT=8080),
    )

    assert "-p 8080:8000" in update_service.build_commands("0.2.0")



def test_build_commands_includes_key_when_from_env(monkeypatch):
    monkeypatch.setattr(
        update_service, "get_settings", lambda: _fake_settings(SECRET_KEY="s3cr3t"),
    )

    commands = update_service.build_commands("0.2.0")

    assert '-e FLASHTRIP_SECRET_KEY="s3cr3t"' in commands


def test_build_commands_keeps_configured_timezone(monkeypatch):
    """更新命令不得写死时区：以 -e TZ=Europe/Berlin 部署的实例不能被改回上海。"""
    monkeypatch.setenv("TZ", "Europe/Berlin")
    monkeypatch.setattr(update_service, "get_settings", lambda: _fake_settings())

    commands = update_service.build_commands("0.2.0")

    assert "-e TZ=Europe/Berlin" in commands
    assert "Asia/Shanghai" not in commands


def test_build_commands_falls_back_to_default_timezone(monkeypatch):
    monkeypatch.delenv("TZ", raising=False)
    monkeypatch.setattr(update_service, "get_settings", lambda: _fake_settings(TZ=""))

    assert "-e TZ=Asia/Shanghai" in update_service.build_commands("0.2.0")


def test_check_update_reports_newer_version(monkeypatch):
    monkeypatch.setattr(update_service, "get_settings", lambda: _fake_settings())
    monkeypatch.setattr(update_service, "_from_github", lambda repo: "9.9.9")
    monkeypatch.setattr(update_service, "__version__", "0.1.0")

    payload = update_service.check_update()

    assert payload["current"] == "0.1.0"
    assert payload["latest"] == "9.9.9"
    assert payload["has_update"] is True
    assert payload["source"] == "github"
    assert "flashtrip:9.9.9" in payload["commands"]


def test_check_update_treats_same_version_as_latest(monkeypatch):
    monkeypatch.setattr(update_service, "get_settings", lambda: _fake_settings())
    monkeypatch.setattr(update_service, "_from_github", lambda repo: "0.1.0")
    monkeypatch.setattr(update_service, "__version__", "0.1.0")

    payload = update_service.check_update()

    assert payload["has_update"] is False
    assert "flashtrip:0.1.0" in payload["commands"]


def test_check_update_reports_error_when_remote_unreachable(monkeypatch):
    monkeypatch.setattr(update_service, "get_settings", lambda: _fake_settings())

    def boom(_repo):
        raise RuntimeError("network down")

    monkeypatch.setattr(update_service, "_from_github", boom)
    monkeypatch.setattr(update_service, "_from_ghcr", boom)

    payload = update_service.check_update(force=True)

    assert payload["latest"] == ""
    assert payload["has_update"] is False
    assert "github" in payload["error"]
    assert payload["current"]


def test_check_update_uses_cache_until_forced(monkeypatch):
    monkeypatch.setattr(update_service, "get_settings", lambda: _fake_settings())
    calls = {"n": 0}

    def counting(_repo):
        calls["n"] += 1
        return "0.0.9"

    monkeypatch.setattr(update_service, "_from_github", counting)

    update_service.check_update()
    update_service.check_update()
    assert calls["n"] == 1

    update_service.check_update(force=True)
    assert calls["n"] == 2
