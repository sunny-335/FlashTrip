"""首次引导 API：AI 连接配置（可跳过）。

- 仅登录后的 owner / admin 可写入；普通成员只读状态。
- 不要求解锁：AI 属于业务配置，与 /wizard/config 的危险项门禁解耦。
- 密钥由 install_service 统一 encrypt() 落盘，绝不出后端。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.v1.deps import get_db, require_user
from app.core.errors import AppError, ErrorCode
from app.core.response import ok
from app.services import onboarding_service
from app.services.install_service import AiProviderIn

router = APIRouter(tags=["onboarding"])


class OnboardingAiIn(BaseModel):
    providers: list[AiProviderIn] = Field(min_length=1)
    ai_tools_enabled: bool | None = None


class SkipIn(BaseModel):
    # 预留：跳过原因仅用于前端提示，不落盘
    reason: str = ""


def _assert_admin(user) -> None:
    if getattr(user, "role", "") not in ("owner", "admin"):
        raise AppError(ErrorCode.FORBIDDEN, "需要 owner / admin 权限")


@router.get("/onboarding/status")
def onboarding_status(request: Request, user=Depends(require_user)):
    return ok(onboarding_service.onboarding_state(), request_id=getattr(request.state, "request_id", ""))


@router.post("/onboarding/ai")
def save_ai(
    payload: OnboardingAiIn,
    request: Request,
    db: Session = Depends(get_db),
    user=Depends(require_user),
):
    _assert_admin(user)
    enabled = [p for p in payload.providers if p.enabled and p.base_url.strip()]
    if not enabled:
        raise AppError(ErrorCode.VALIDATION, "至少配置一个可用的 AI 供应商（接口地址不能为空）")
    state = onboarding_service.save_ai_onboarding(
        db, payload.providers, ai_tools_enabled=payload.ai_tools_enabled
    )
    return ok(state, request_id=getattr(request.state, "request_id", ""))


@router.post("/onboarding/skip")
def skip_ai(payload: SkipIn, request: Request, user=Depends(require_user)):
    _assert_admin(user)
    return ok(onboarding_service.skip_ai_onboarding(), request_id=getattr(request.state, "request_id", ""))
