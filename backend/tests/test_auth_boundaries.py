"""权限边界回归：实例级设置必须 owner/admin、停用账号立即失效、
向导探测端点安装后不再匿名可用、脱敏配置不泄露连接串密码。

这些用例对应本轮修复的越权问题：
  - 全局设置端点路径里没有 trip_id，require_permission("trip:settings")
    会退化成「仅登录」，默认只读成员因此能改 SMTP / 对象存储 / 备份；
  - /wizard/test-* 在安装完成后仍匿名开放，可被当作 SSRF / 端口扫描入口；
  - /wizard/config 的脱敏遗漏 database.url / redis.url 内嵌密码。
"""
from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.requests import Request

from app.api.v1 import deps
from app.core.config_store import ConfigStore
from app.core.errors import ErrorCode
from app.db.base import Base
from app.models.attachment import Attachment
from app.models.collab import Permission, TripMember
from app.models.config import AiProviderConfig, MapProviderConfig, UserPreferences
from app.models.moment import Moment
from app.models.trip import Trip
from app.models.user import User
from app.services import install_service as svc

MEMBER = SimpleNamespace(id="member-1", role="member", must_set_password=False, is_active=True)
ADMIN = SimpleNamespace(id="admin-1", role="admin", must_set_password=False, is_active=True)

_GLOBAL_WRITES = [
    ("put", "/api/v1/settings", {"ai_providers": [{"id": "x", "base_url": "http://127.0.0.1:9"}]}),
    ("put", "/api/v1/settings", {"redis_url": "redis://evil:6379/0"}),
    ("put", "/api/v1/settings", {"mail": {"enabled": True}}),
    ("put", "/api/v1/settings/storage", {"backend": "local"}),
    ("get", "/api/v1/settings/storage", None),
    ("put", "/api/v1/mail/config", {}),
    ("post", "/api/v1/mail/test", {}),
    ("put", "/api/v1/map/credentials", {"provider_id": "amap", "fields": {}}),
    ("get", "/api/v1/map/credentials", None),
    ("put", "/api/v1/weather/config", {}),
    ("put", "/api/v1/ai/tools/config", {}),
    ("delete", "/api/v1/backup/any-id", None),
    ("post", "/api/v1/backup/prune", None),
]


def _as(client, monkeypatch, user) -> None:
    monkeypatch.setitem(client.app.dependency_overrides, deps.require_user, lambda: user)


@pytest.mark.parametrize("method, path, payload", _GLOBAL_WRITES)
def test_member_cannot_touch_instance_settings(client, monkeypatch, method, path, payload):
    _as(client, monkeypatch, MEMBER)
    resp = getattr(client, method)(path, json=payload) if payload is not None else getattr(client, method)(path)
    assert resp.status_code == 403, f"{method} {path} -> {resp.status_code} {resp.text}"
    assert resp.json()["code"] == ErrorCode.FORBIDDEN


def test_member_cannot_import_backup(client, monkeypatch):
    _as(client, monkeypatch, MEMBER)
    resp = client.post(
        "/api/v1/backup/import",
        files={"file": ("b.zip", b"PK\x05\x06" + b"\x00" * 18, "application/zip")},
    )
    assert resp.status_code == 403
    assert resp.json()["code"] == ErrorCode.FORBIDDEN


def test_admin_passes_authorization_gate(client, monkeypatch):
    """管理员不应被新门禁误伤：存储设置读取走业务逻辑而不是 403。"""
    _as(client, monkeypatch, ADMIN)
    resp = client.get("/api/v1/settings/storage")
    assert resp.status_code == 200, resp.text


def test_member_can_still_edit_own_moment_visibility(client, monkeypatch):
    """个人偏好不属于全局配置，默认只读成员仍可保存。"""
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(
        engine,
        tables=[AiProviderConfig.__table__, MapProviderConfig.__table__, UserPreferences.__table__],
    )
    db = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()
    _as(client, monkeypatch, MEMBER)
    monkeypatch.setitem(client.app.dependency_overrides, deps.get_db, lambda: db)
    try:
        resp = client.put("/api/v1/settings", json={"moment_default_public": True})
        assert resp.status_code == 200, resp.text
        pref = db.get(UserPreferences, MEMBER.id)
        assert pref is not None and pref.moment_default_public is True
    finally:
        db.close()
        engine.dispose()


# ---------------------------------------------------------------- 向导端点

@pytest.mark.parametrize(
    "method, path",
    [
        ("get", "/api/v1/wizard/config"),
        ("post", "/api/v1/wizard/test-db"),
        ("post", "/api/v1/wizard/test-redis"),
        ("post", "/api/v1/wizard/test-ai"),
        ("post", "/api/v1/wizard/test-map"),
        ("post", "/api/v1/wizard/test-mail"),
    ],
)
def test_wizard_endpoints_reject_anonymous_after_install(client, method, path):
    """安装完成后向导端点必须登录：否则 test-* 可被公网当作 SSRF / 端口扫描。"""
    resp = getattr(client, method)(path, json={}) if method == "post" else getattr(client, method)(path)
    assert resp.status_code == 401, f"{method} {path} -> {resp.status_code} {resp.text}"
    assert resp.json()["code"] == ErrorCode.UNAUTHORIZED


def test_wizard_endpoints_reject_plain_member(client, monkeypatch):
    # 向导端点用的是 current_user_optional（未安装时要能匿名探测），故按该依赖注入
    monkeypatch.setitem(client.app.dependency_overrides, deps.current_user_optional, lambda: MEMBER)
    resp = client.post("/api/v1/wizard/test-db", json={"url": "sqlite://"})
    assert resp.status_code == 403


# ---------------------------------------------------------------- 脱敏

def test_sanitized_config_masks_connection_string_passwords(monkeypatch, tmp_path):
    store = ConfigStore(path=tmp_path / "config.json")
    store.save(
        {
            "installed": True,
            "secret_key": "unit-test-secret",
            "database": {
                "url": "sqlite:////data/flashtrip.db",
                "dialect": "sqlite",
            },
            "redis": {"url": "redis://default:RedisPw@cache.internal:6379/0", "enabled": True},
            "ai": {"providers": []},
            "map": {"providers": []},
        }
    )
    monkeypatch.setattr(svc, "get_config_store", lambda: store)

    out = svc.read_config_sanitized()

    assert "RedisPw" not in json.dumps(out, ensure_ascii=False)
    assert out["database"]["url"] == "sqlite:////data/flashtrip.db"
    assert out["redis"]["url"] == "redis://default:***@cache.internal:6379/0"


def test_sanitized_config_keeps_urls_without_credentials(monkeypatch, tmp_path):
    store = ConfigStore(path=tmp_path / "config.json")
    store.save({"installed": True, "database": {"url": "sqlite:////data/flashtrip.db"}, "redis": {"url": ""}})
    monkeypatch.setattr(svc, "get_config_store", lambda: store)

    out = svc.read_config_sanitized()

    assert out["database"]["url"] == "sqlite:////data/flashtrip.db"
    assert out["redis"]["url"] == ""


# ---------------------------------------------------------------- 附件越权

_MEDIA_TABLES = [
    User.__table__, Trip.__table__, TripMember.__table__, Permission.__table__,
    Attachment.__table__, Moment.__table__,
]


@pytest.fixture()
def media_env(client, monkeypatch, tmp_path):
    """两个行程 + 一个只属于 trip-2 的成员；附件分别属于 trip-1 / trip-1 的公开瞬间。"""
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine, tables=_MEDIA_TABLES)
    db = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()

    db.add_all([
        User(id="owner-1", username="owner1", password_hash="x", role="member",
             is_active=True, must_set_password=False),
        User(id="stranger-1", username="stranger", password_hash="x", role="member",
             is_active=True, must_set_password=False),
        Trip(id="trip-1", owner_id="owner-1", title="别人的行程"),
        Trip(id="trip-2", owner_id="owner-1", title="另一个行程"),
        TripMember(id="tm-2", trip_id="trip-2", user_id="stranger-1", role="member"),
        # 受邀成员默认只读：忽略权限表会让人误以为「成员即可上传」
        Permission(id="perm-1", trip_member_id="tm-2", permission_key="trip:read", granted=True),
    ])

    private_file = tmp_path / "private.png"
    private_file.write_bytes(b"\x89PNG\r\n\x1a\nprivate")
    public_file = tmp_path / "public.png"
    public_file.write_bytes(b"\x89PNG\r\n\x1a\npublic")

    db.add_all([
        Attachment(id="att-private", trip_id="trip-1", uploader_id="owner-1",
                   filename="private.png", storage_path=str(private_file),
                   mime="image/png", size=16, kind="file", backend="local"),
        Attachment(id="att-public", trip_id="trip-1", uploader_id="owner-1",
                   filename="public.png", storage_path=str(public_file),
                   mime="image/png", size=15, kind="moment", backend="local"),
        Moment(id="mom-1", trip_id="trip-1", content="公开瞬间",
               media_json='["att-public"]', is_public=True),
    ])
    db.commit()

    monkeypatch.setitem(client.app.dependency_overrides, deps.get_db, lambda: db)
    # 上传目录落在临时目录，避免写进共享的 .pytest-tmp/data
    monkeypatch.setattr("app.api.v1.uploads.data_dir", lambda: tmp_path)
    yield SimpleNamespace(client=client, db=db)
    db.close()
    engine.dispose()


def _login_as(client, monkeypatch, user_id: str, role: str = "member") -> None:
    fake = SimpleNamespace(id=user_id, role=role, must_set_password=False, is_active=True)
    monkeypatch.setitem(client.app.dependency_overrides, deps.require_user, lambda: fake)
    monkeypatch.setitem(client.app.dependency_overrides, deps.current_user_optional, lambda: fake)


def test_upload_rejects_trip_outsider(media_env, monkeypatch):
    _login_as(media_env.client, monkeypatch, "stranger-1")
    resp = media_env.client.post(
        "/api/v1/uploads",
        files={"file": ("note.png", b"\x89PNG\r\n\x1a\nhello", "image/png")},
        data={"trip_id": "trip-1", "kind": "file"},
    )
    assert resp.status_code == 403, resp.text
    assert resp.json()["code"] == ErrorCode.FORBIDDEN


def test_upload_requires_write_permission(media_env, monkeypatch):
    """只读成员不得上传：上传是写入行为，trip:read 不足以放行。"""
    _login_as(media_env.client, monkeypatch, "stranger-1")
    resp = media_env.client.post(
        "/api/v1/uploads",
        files={"file": ("note.png", b"\x89PNG\r\n\x1a\nhello", "image/png")},
        data={"trip_id": "trip-2", "kind": "file"},
    )
    assert resp.status_code == 403, resp.text
    assert resp.json()["code"] == ErrorCode.FORBIDDEN


def test_upload_allowed_with_moment_write(media_env, monkeypatch):
    _login_as(media_env.client, monkeypatch, "stranger-1")
    media_env.db.add(Permission(
        id="perm-2", trip_member_id="tm-2", permission_key="moment:write", granted=True,
    ))
    media_env.db.commit()
    resp = media_env.client.post(
        "/api/v1/uploads",
        files={"file": ("note.png", b"\x89PNG\r\n\x1a\nhello", "image/png")},
        data={"trip_id": "trip-2", "kind": "file"},
    )
    assert resp.status_code == 200, resp.text



def test_download_rejects_logged_in_outsider(media_env, monkeypatch):
    """登录不等于有权限：非成员不得凭附件 ID 读取他人行程的文件。"""
    _login_as(media_env.client, monkeypatch, "stranger-1")
    resp = media_env.client.get("/api/v1/uploads/att-private")
    assert resp.status_code == 403
    assert resp.json()["code"] == ErrorCode.FORBIDDEN


def test_download_allows_public_moment_media_for_outsider(media_env, monkeypatch):
    """公开分享页引用的图片仍需放行（含已登录的非成员）。"""
    _login_as(media_env.client, monkeypatch, "stranger-1")
    resp = media_env.client.get("/api/v1/uploads/att-public")
    assert resp.status_code == 200
    assert resp.content.startswith(b"\x89PNG")


def test_download_anonymous_private_attachment_requires_login(media_env):
    client = media_env.client
    client.app.dependency_overrides.pop(deps.current_user_optional, None)
    resp = client.get("/api/v1/uploads/att-private")
    assert resp.status_code == 401


def test_download_owner_keeps_access(media_env, monkeypatch):
    _login_as(media_env.client, monkeypatch, "owner-1")
    resp = media_env.client.get("/api/v1/uploads/att-private")
    assert resp.status_code == 200


# ---------------------------------------------------------------- 停用账号

def _bearer_request() -> Request:
    return Request({"type": "http", "headers": [(b"authorization", b"Bearer unit-token")]})


class _UserDB:
    def __init__(self, user) -> None:
        self.user = user

    def get(self, _model, _key):  # noqa: ANN001
        return self.user


@pytest.fixture()
def _token(monkeypatch):
    monkeypatch.setattr(deps, "decode_access_token", lambda _t: {"sub": "u-1", "type": "access"})


def test_inactive_user_is_treated_as_logged_out(_token):
    inactive = SimpleNamespace(id="u-1", is_active=False, must_set_password=False, role="member")
    assert deps.current_user_optional(_bearer_request(), _UserDB(inactive)) is None


def test_active_user_still_resolves(_token):
    active = SimpleNamespace(id="u-1", is_active=True, must_set_password=False, role="member")
    assert deps.current_user_optional(_bearer_request(), _UserDB(active)) is active


# ---------------------------------------------------------------- 配置并发写

def test_concurrent_config_saves_never_corrupt_file(monkeypatch, tmp_path):
    """并发保存（AI 与邮件同时保存）不得留下半个 JSON 或残留 .tmp 文件。"""
    monkeypatch.setattr("app.core.config_store._mirror_to_db", lambda _cfg: None)
    path = tmp_path / "config.json"
    store = ConfigStore(path=path)
    failures: list[BaseException] = []

    def worker(index: int) -> None:
        try:
            store.save({"installed": True, "writer": index, "padding": "x" * 4000})
        except BaseException as exc:  # noqa: BLE001  收集线程内异常
            failures.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert failures == []
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["installed"] is True and isinstance(data["writer"], int)
    assert list(tmp_path.glob("*.tmp")) == []
