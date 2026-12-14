"""健康检查契约：liveness 与 readiness 的职责必须分开。"""
from __future__ import annotations

import pytest

from app.api.v1 import health as health_module
from app.core.errors import ErrorCode

_DB_DOWN = {"ok": False, "dialect": "sqlite", "latency_ms": 0, "error": "disk I/O error"}


def test_health_returns_envelope(client):
    resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == 0
    assert body["data"]["version"]
    assert body["data"]["static_dir_exists"] is True
    assert "db" in body["data"]
    assert "X-Request-ID" in resp.headers


def test_ready_endpoint(client):
    resp = client.get("/api/v1/health/ready")
    assert resp.status_code == 200
    assert resp.json()["data"]["ready"] is True


def test_liveness_ignores_database(client, monkeypatch):
    """存活探针不查库：数据库短暂不可用时容器不能被判死并反复重启。"""
    def _boom():
        raise AssertionError("liveness 不应访问数据库")

    monkeypatch.setattr(health_module, "_probe_db", _boom)
    resp = client.get("/api/v1/health/live")
    assert resp.status_code == 200
    assert resp.json()["data"]["status"] == "alive"


def test_readiness_fails_when_database_down(client, monkeypatch):
    monkeypatch.setattr(health_module, "_probe_db", lambda: dict(_DB_DOWN))
    resp = client.get("/api/v1/health/ready")
    assert resp.status_code == 503
    assert resp.json()["code"] == ErrorCode.DB_CONNECT_FAILED


def test_detailed_health_stays_200_when_database_down(client, monkeypatch):
    """详细状态端点永远 200 + degraded：即使被误配成 HEALTHCHECK 也不会触发重启风暴。"""
    monkeypatch.setattr(health_module, "_probe_db", lambda: dict(_DB_DOWN))
    resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    assert resp.json()["data"]["status"] == "degraded"


@pytest.mark.parametrize("path", ["/api/v1/health/live", "/api/v1/health/ready"])
def test_health_probes_require_no_login(client, path):
    """探针在未登录 / 未安装时也必须可访问，否则编排系统无法判断容器状态。"""
    resp = client.get(path)
    assert resp.status_code not in (401, 403)

