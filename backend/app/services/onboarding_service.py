"""首次引导（onboarding）：AI 连接配置的一次性引导与可跳过标记。

不依赖解锁门禁：AI 供应商属于业务配置，登录后的 owner/admin 即可保存；
数据库 / 主密钥 / Redis 等危险项仍走 /wizard/config 的解锁门禁。
"""
from __future__ import annotations

from typing import Any

from app.core.config_store import get_config_store


def _providers(cfg: dict[str, Any]) -> list[dict]:
    raw = (cfg.get("ai") or {}).get("providers")
    if isinstance(raw, dict):
        return [dict(v) for v in raw.values() if isinstance(v, dict)]
    if isinstance(raw, list):
        return [dict(p) for p in raw if isinstance(p, dict)]
    return []


def ai_is_configured(cfg: dict[str, Any] | None = None) -> bool:
    """至少一个启用的供应商同时具备接口地址与密钥，才视为 AI 已可用。"""
    data = cfg if cfg is not None else get_config_store().load()
    for provider in _providers(data):
        if not provider.get("enabled", True):
            continue
        if not str(provider.get("base_url") or "").strip():
            continue
        if not any(provider.get(field) for field in ("api_key_enc", "api_key", "key")):
            continue
        return True
    return False


def onboarding_state(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    data = cfg if cfg is not None else get_config_store().load()
    raw = data.get("onboarding")
    section = raw if isinstance(raw, dict) else {}
    configured = ai_is_configured(data)
    skipped = bool(section.get("ai_skipped"))
    return {
        "ai_configured": configured,
        "ai_skipped": skipped,
        "completed": bool(configured or skipped or section.get("completed")),
    }


def save_ai_onboarding(db, providers, ai_tools_enabled: bool | None = None) -> dict[str, Any]:
    """保存首次引导填写的 AI 供应商（密钥加密落盘）并标记引导完成。"""
    from app.services import install_service as svc

    payload = svc.ConfigUpdateIn(ai_providers=providers, ai_tools_enabled=ai_tools_enabled)
    svc.update_config(db, payload)
    return _mark(onboarding={"ai_completed": True, "ai_skipped": False, "completed": True})


def skip_ai_onboarding() -> dict[str, Any]:
    """用户显式跳过 AI 引导；后续可在设置页随时补配。"""
    return _mark(onboarding={"ai_completed": False, "ai_skipped": True, "completed": True})


def _mark(onboarding: dict[str, Any]) -> dict[str, Any]:
    store = get_config_store()
    cfg = store.load()
    section = cfg.get("onboarding")
    merged = dict(section) if isinstance(section, dict) else {}
    merged.update(onboarding)
    cfg["onboarding"] = merged
    store.save(cfg)
    return onboarding_state(cfg)
