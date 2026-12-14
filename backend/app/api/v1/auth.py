"""认证 API：httpOnly cookie 会话、首次设密与改密。

POST /auth/set-password 同时支持两条路径：
  1) Authorization: Bearer <setupToken>（邀请 accept 未带密码时签发）：
     校验 setup scope -> 设密 -> 激活成员/权限/次数 -> 签发全量 token 并写 cookie。
  2) 普通已登录用户首次设密：保持原有 current_user_optional + set_initial_password 行为。
"""
from __future__ import annotations

import hashlib
import json

from fastapi import APIRouter, Body, Depends, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app import __version__
from app.api.v1.deps import COOKIE_NAME, current_user_optional, get_db, require_user
from app.core.config_store import get_config_store
from app.core.errors import AppError, ErrorCode
from app.core.response import envelope, ok
from app.core.security import decode_access_token
from app.schemas.common import dump
from app.schemas.user import ChangePasswordIn, LoginIn, SetPasswordIn, UserOut
from app.services import auth_service, invite_service
from app.services.onboarding_service import onboarding_state

router = APIRouter(tags=["auth"])

_COOKIE_MAX_AGE = 7 * 24 * 3600  # 与 create_access_token 默认 TTL 对齐


def _with_cookie(resp: JSONResponse, token: str) -> JSONResponse:
    resp.set_cookie(
        COOKIE_NAME,
        token,
        max_age=_COOKIE_MAX_AGE,
        httponly=True,
        samesite="lax",
        path="/",
        secure=False,  # 由部署层 HTTPS 反向代理终止；容器内部为 HTTP
    )
    return resp


def _bearer_claims(request: Request) -> dict | None:
    """解析 Authorization: Bearer 或 cookie 中的 token；失败返回 None。"""
    auth = request.headers.get("Authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else request.cookies.get(COOKIE_NAME)
    if not token:
        return None
    try:
        return decode_access_token(token)
    except Exception:  # noqa: BLE001  非法/过期 token 按未登录处理
        return None


@router.post("/auth/password-strength")
def password_strength_api(request: Request, payload: dict = Body(default={})):
    """公开：实时评估密码强度，供前端强度条 / 分级提示使用（不落库、不校验登录态）。

    body: {password: string, is_admin?: bool}；返回 password_strength() 的全部指标，
    另附 isAdmin 与 meetsPolicy（按是否管理员分别取 adminOk / valid）。
    """
    from app.services.password_policy import password_strength

    info = password_strength(str(payload.get("password") or ""))
    is_admin = bool(payload.get("is_admin"))
    info["isAdmin"] = is_admin
    info["meetsPolicy"] = bool(info.get("adminOk")) if is_admin else bool(info.get("valid"))
    return ok(info, request_id=getattr(request.state, "request_id", ""))


@router.post("/auth/login")
def login(payload: LoginIn, request: Request, db: Session = Depends(get_db)):
    user = auth_service.authenticate(db, payload.username, payload.password)
    token = auth_service.issue_token(user, scope=auth_service.token_scope_for(user))
    resp = ok(dump(UserOut, user), request_id=getattr(request.state, "request_id", ""))
    return _with_cookie(resp, token)


@router.post("/auth/logout")
def logout(request: Request):
    resp = ok({"logged_out": True}, request_id=getattr(request.state, "request_id", ""))
    resp.delete_cookie(COOKIE_NAME, path="/")
    return resp


@router.post("/auth/refresh")
def refresh(request: Request, user=Depends(current_user_optional)):
    if user is None:
        raise AppError(ErrorCode.UNAUTHORIZED, "登录已失效，请重新登录")
    token = auth_service.issue_token(user, scope=auth_service.token_scope_for(user))
    resp = ok(dump(UserOut, user), request_id=getattr(request.state, "request_id", ""))
    return _with_cookie(resp, token)


@router.get("/bootstrap")
def bootstrap(request: Request, user=Depends(current_user_optional)):
    """首屏引导：一次请求返回安装状态、登录态、首次引导与改密标记。

    - `installed` 由服务端持久化（config.json + `.installed` 标记 + install_id）。
    - 响应带强 ETag：前端冷加载用本地缓存立即决策，再用 If-None-Match 廉价校验，
      命中返回 304 空体，避免每次刷新都重新走一遍安装探测。
    - `must_set_password` 的会话不算已登录，但返回 `password_reset_required=True`，
      前端据此弹出不可关闭的改密弹窗（邀请激活流程同样受益）。
    """
    store = get_config_store()
    cfg = store.load()
    installed = store.is_installed()
    reset_required = bool(
        installed and user is not None and getattr(user, "must_set_password", False)
    )
    authenticated = bool(installed and user is not None and not reset_required)
    payload = {
        "installed": installed,
        "unlocked": store.is_unlocked() if installed else False,
        "authenticated": authenticated,
        "password_reset_required": reset_required,
        "version": __version__,
        "install_id": str(cfg.get("install_id") or ""),
        "onboarding": onboarding_state(cfg) if installed else {
            "ai_configured": False, "ai_skipped": False, "completed": False,
        },
        "user": (
            {
                "id": user.id,
                "username": user.username,
                "display_name": getattr(user, "display_name", "") or user.username,
                "role": getattr(user, "role", "member"),
                "must_set_password": bool(getattr(user, "must_set_password", False)),
            }
            if user is not None
            else None
        ),
    }
    etag = '"' + hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:32] + '"'
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return JSONResponse(
        envelope(ErrorCode.OK, payload, "ok", getattr(request.state, "request_id", "")),
        headers=headers,
    )


@router.get("/auth/me")
def me(request: Request, user=Depends(require_user)):
    return ok(dump(UserOut, user), request_id=getattr(request.state, "request_id", ""))


@router.post("/auth/set-password")
def set_password(
    payload: SetPasswordIn,
    request: Request,
    db: Session = Depends(get_db),
    user=Depends(current_user_optional),
):
    """邀请成员首次设密：setup scope 凭证走统一激活流程，普通用户保持原逻辑。"""
    claims = _bearer_claims(request)
    # 邀请凭证才走统一激活流程；自动创建管理员的 setup 令牌没有 invitation_id，
    # 必须落到下方普通用户首次设密分支，否则会被误判为无效邀请。
    if (
        claims is not None
        and claims.get("scope") in ("setup", "reset")
        and claims.get("invitation_id")
    ):
        result = invite_service.activate_from_setup(db, claims, payload.new_password)
        resp = ok(
            {"tripId": result["tripId"], "scope": "full"},
            request_id=getattr(request.state, "request_id", ""),
        )
        return _with_cookie(resp, result["accessToken"])
    # 普通已登录用户首次设密（原行为不变）
    if user is None:
        raise AppError(ErrorCode.UNAUTHORIZED, "请先使用邀请链接登录")
    updated = auth_service.set_initial_password(db, user, payload.new_password)
    resp = ok(dump(UserOut, updated), request_id=getattr(request.state, "request_id", ""))
    return _with_cookie(resp, auth_service.issue_token(updated))


@router.post("/auth/change-password")
def change_password(
    payload: ChangePasswordIn,
    request: Request,
    db: Session = Depends(get_db),
    user=Depends(require_user),
):
    updated = auth_service.change_password(db, user, payload.old_password, payload.new_password)
    return ok(dump(UserOut, updated), request_id=getattr(request.state, "request_id", ""))
