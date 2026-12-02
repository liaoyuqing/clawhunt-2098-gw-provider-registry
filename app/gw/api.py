"""只读接口 GET /api/gw/providers 与响应字段裁剪。

裁剪方式（对应平台验收标准 4）：先按白名单挑出允许输出的字段，再组装响应对象，
不是拿到完整记录后删键。

接口入参（对应安全评审）：本接口为纯只读、无入参——带任何查询参数或非空请求体直接 400；
访问令牌的请求头格式（大小写敏感的 Bearer 前缀、长度上限、常量时间比较）在入口处严格校验。
"""
from __future__ import annotations

import hmac
from typing import Any, Iterable, Mapping

from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from gw.db import build_engine, session_scope
from gw.models import GwModel, GwProvider
from gw.settings import Settings, get_settings

# 允许出现在响应里的厂商字段白名单；不在表里的字段一律不输出。
PROVIDER_FIELDS = ("code", "display_name", "status", "filing_no", "base_url_host")
# 模型字段白名单。
MODEL_FIELDS = ("model_name", "display_name", "status", "filing_no")

# 访问令牌请求头约定。
BEARER_PREFIX = "Bearer "
MAX_AUTH_HEADER_LENGTH = 512
INPUT_REJECT_MESSAGE = "本接口不接受查询参数与请求体"


def _pick(data: Mapping[str, Any], fields: Iterable[str]) -> dict:
    """按白名单裁剪字典：只挑出允许的键，不做删除操作。"""
    allowed = list(fields)
    return {key: data.get(key) for key in allowed}


def _unauthorized(detail: str = "缺少或错误的访问令牌") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _require_token(settings: Settings, authorization: str | None) -> None:
    """未配置令牌时放行（本地开发），配置了令牌时严格校验 Bearer。

    - 请求头去掉首尾空白后，必须以大小写敏感的 "Bearer " 前缀开头；
    - 整段请求头长度上限 512 字符，超长直接拒绝；
    - 令牌比较使用 hmac.compare_digest，常量时间，避免时间侧信道。
    """
    if not settings.api_token:
        return
    raw = (authorization or "").strip()
    if not raw:
        raise _unauthorized()
    if len(raw) > MAX_AUTH_HEADER_LENGTH:
        raise _unauthorized("访问令牌请求头过长")
    if not raw.startswith(BEARER_PREFIX):
        raise _unauthorized()
    supplied = raw[len(BEARER_PREFIX):]
    if not hmac.compare_digest(supplied, settings.api_token):
        raise _unauthorized()


async def _reject_inputs(request: Request) -> None:
    """拒绝一切查询参数与非空请求体：本接口为纯只读、无入参。"""
    if request.query_params:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=INPUT_REJECT_MESSAGE)
    body = await request.body()
    if body:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=INPUT_REJECT_MESSAGE)


def build_provider_payload(session: Session) -> list[dict]:
    """组装响应负载：厂商 + 其模型，全部字段经白名单裁剪。"""
    providers = session.execute(
        select(GwProvider).order_by(GwProvider.code)
    ).scalars().all()
    models = session.execute(
        select(GwModel).order_by(GwModel.provider_code, GwModel.model_name)
    ).scalars().all()

    grouped: dict[str, list[dict]] = {}
    for model in models:
        payload = _pick(
            {
                "model_name": model.model_name,
                "display_name": model.display_name,
                "status": model.status,
                "filing_no": model.filing_no,
            },
            MODEL_FIELDS,
        )
        grouped.setdefault(model.provider_code, []).append(payload)

    out: list[dict] = []
    for provider in providers:
        item = _pick(
            {
                "code": provider.code,
                "display_name": provider.display_name,
                "status": provider.status,
                "filing_no": provider.filing_no,
                "base_url_host": provider.base_url_host,
            },
            PROVIDER_FIELDS,
        )
        item["models"] = grouped.get(provider.code, [])
        out.append(item)
    return out


def create_app(settings: Settings | None = None, engine=None) -> FastAPI:
    """创建 FastAPI 应用。

启动时（GW_VALIDATE_ON_STARTUP=1）会先做厂商配置校验，不合格就拒绝启动。
"""
    from gw.app import create_app as _create_app

    return _create_app(settings=settings, engine=engine)


def register_routes(app: FastAPI, settings: Settings, engine=None) -> None:
    """把只读接口挂到应用上。"""

    @app.get("/api/gw/providers", tags=["gw"], dependencies=[Depends(_reject_inputs)])
    def list_providers(
        authorization: str | None = Header(default=None),
    ) -> dict:
        """返回已登记厂商、模型、状态与备案编号；不接受任何入参。"""
        _require_token(settings, authorization)
        own_engine = engine is None
        active_engine = engine or build_engine(settings.database_url)
        try:
            with session_scope(active_engine) as session:
                providers = build_provider_payload(session)
        finally:
            if own_engine:
                active_engine.dispose()
        return {"providers": providers, "total": len(providers)}


def get_current_settings() -> Settings:
    """FastAPI 依赖：从环境变量取运行参数。"""
    return get_settings()
