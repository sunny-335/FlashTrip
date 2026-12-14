"""版本更新检测：对比当前版本与远端最新版本，并生成可复制的 Docker 更新命令。

远端来源按顺序尝试：
1. GitHub Releases —— api.github.com/repos/{repo}/releases/latest
2. GHCR 标签列表 —— 匿名 token + /v2/{image}/tags/list

两者都失败时返回 error 文案（前端提示「暂时无法检查」），不影响其他功能。
结果缓存 10 分钟，避免每次进设置页都打远端接口。

安全约定：主密钥只在容器以 FLASHTRIP_SECRET_KEY 环境变量方式运行时才会回填到
更新命令里（否则 /data 卷里的 config.json 已保存密钥，重新创建容器无需再传）。
明文密钥只在需要时返回，绝不写日志。
"""
from __future__ import annotations

import os
import re
import time
from datetime import UTC, datetime
from typing import Any

import httpx

from app import __version__
from app.core.config import get_settings

# 上游查询结果缓存：短 TTL + 进程内共享，避免设置页反复刷新打到 GitHub/GHCR
_CACHE_TTL_SECONDS = 600
_cache: dict[str, Any] = {"at": 0.0, "payload": None}

_SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")


def _parse_semver(value: str) -> tuple[int, int, int] | None:
    """解析 x.y.z（允许前缀 v）；非标准版本返回 None。"""
    m = _SEMVER_RE.match((value or "").strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def _best(tags: list[str]) -> str:
    """从标签列表里取最大的语义化版本，忽略 latest / 0.1 这类浮动标签。"""
    best: tuple[int, int, int] | None = None
    best_raw = ""
    for tag in tags:
        parsed = _parse_semver(tag)
        if parsed is None:
            continue
        if best is None or parsed > best:
            best, best_raw = parsed, tag.strip().lstrip("v")
    return best_raw


def _from_github(repo: str) -> str:
    """GitHub Releases 的最新 tag；无 release 时返回空串。"""
    resp = httpx.get(
        f"https://api.github.com/repos/{repo}/releases/latest",
        timeout=5,
        headers={"Accept": "application/vnd.github+json", "User-Agent": "FlashTrip-UpdateCheck"},
    )
    if resp.status_code != 200:
        return ""
    tag = str((resp.json() or {}).get("tag_name") or "")
    return tag.strip().lstrip("v")


def _from_ghcr(image: str) -> str:
    """GHCR 公共镜像的标签列表（匿名 token）里最大的语义化版本。"""
    name = image.split("/", 1)[1] if "/" in image else image
    token_resp = httpx.get(
        "https://ghcr.io/token",
        params={"scope": f"repository:{name}:pull", "service": "ghcr.io"},
        timeout=5,
    )
    if token_resp.status_code != 200:
        return ""
    token = str((token_resp.json() or {}).get("token") or "")
    if not token:
        return ""
    tags_resp = httpx.get(
        f"https://ghcr.io/v2/{name}/tags/list",
        headers={"Authorization": f"Bearer {token}"},
        timeout=5,
    )
    if tags_resp.status_code != 200:
        return ""
    tags = (tags_resp.json() or {}).get("tags") or []
    return _best([str(t) for t in tags])


def _fetch_latest() -> tuple[str, str, str]:
    """返回 (最新版本, 来源, 错误文案)。"""
    settings = get_settings()
    errors: list[str] = []
    try:
        latest = _from_github(settings.UPDATE_REPO)
        if latest:
            return latest, "github", ""
    except Exception as exc:  # noqa: BLE001  网络问题不应影响设置页其他功能
        errors.append(f"github: {type(exc).__name__}")
    try:
        latest = _from_ghcr(settings.IMAGE)
        if latest:
            return latest, "ghcr", ""
    except Exception as exc:  # noqa: BLE001
        errors.append(f"ghcr: {type(exc).__name__}")
    return "", "none", "；".join(errors) or "未找到可用的版本信息"


def build_commands(version: str) -> str:
    """生成可复制的更新命令。

    容器内端口取实际监听端口（settings.PORT）；宿主端口由 FLASHTRIP_HOST_PORT
    单独描述，未设置时回退 8000 —— 用户常把容器映射到宿主 80/8080，
    生成命令不能再假设两者相同，否则更新后端口就变了。
    主密钥仅在以 env 方式提供时回填。
    """
    settings = get_settings()
    port = settings.PORT or 8000
    # 未配置宿主端口时回退 8000：与镜像默认对外端口一致
    host_port = settings.HOST_PORT or 8000
    image_ref = f"{settings.IMAGE}:{version}" if version else settings.IMAGE
    # 沿用当前容器实际生效的时区：写死 Asia/Shanghai 会让以 -e TZ=... 部署的实例
    # 在更新后悄悄改回上海时区（定时提醒/日报时间全部偏移）。
    timezone = (
        os.environ.get("TZ") or getattr(settings, "TZ", "") or "Asia/Shanghai"
    ).strip() or "Asia/Shanghai"
    lines = [
        "docker stop flashtrip",
        "",
        "docker rm flashtrip",
        "",
        "docker run -d --name flashtrip \\",
        f"  -p {host_port}:{port} \\",
        "  -v flashtrip-data:/data \\",
        f"  -e TZ={timezone} \\",
    ]
    if settings.SECRET_KEY:
        lines.append(f'  -e FLASHTRIP_SECRET_KEY="{settings.SECRET_KEY}" \\')
    lines += [
        "  --restart unless-stopped \\",
        f"  {image_ref}",
    ]
    return "\n".join(lines)


def check_update(force: bool = False) -> dict[str, Any]:
    """返回当前版本、最新版本、是否有更新，以及预填好的更新命令。"""
    now = time.time()
    cached = _cache.get("payload")
    if not force and cached and now - float(_cache.get("at") or 0) < _CACHE_TTL_SECONDS:
        return cached

    latest, source, error = _fetch_latest()
    current_tuple = _parse_semver(__version__)
    latest_tuple = _parse_semver(latest)
    has_update = bool(latest_tuple and current_tuple and latest_tuple > current_tuple)

    settings = get_settings()
    payload: dict[str, Any] = {
        "current": __version__,
        "latest": latest,
        "has_update": has_update,
        "source": source,
        "error": error,
        "checked_at": datetime.now(UTC).isoformat(),
        "image": settings.IMAGE,
        "container_port": settings.PORT or 8000,
        "secret_key_source": "env" if settings.SECRET_KEY else "config",
        # 无更新时也给当前版本的命令，便于用户改端口 / 密钥后重建容器
        "commands": build_commands(latest if has_update else __version__),
    }
    _cache["at"] = now
    _cache["payload"] = payload
    return payload


def reset_cache() -> None:
    """测试用：清空缓存。"""
    _cache["at"] = 0.0
    _cache["payload"] = None
