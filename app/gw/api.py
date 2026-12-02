"""只读接口 GET /api/gw/providers 与响应字段裁剪。

裁剪方式（对应平台验收标准 4）：先按白名单挑出允许输出的字段，再组装响应对象，
不是拿到完整记录后删键。

接口返回语义：
- 默认返回**全部**厂商（含 status=disabled 的停用厂商），每条带 status 字段；
- 可选查询参数 status=enabled|disabled 做过滤；除这一个白名单参数外，任何查询参数或
  非空请求体一律 400；
- 访问令牌的请求头格式（大小写敏感的 Bearer 前缀、长度上限、常量时间比较）在入口处严格校验。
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

# 查询参数白名单：只允许 status，且取值只能是 enabled / disabled。
ALLOWED_QUERY_PARAMS = ("status",)
ALLOWED_STATUS_VALUES = ("enabled", "disabled")
BODY_REJECT_MESSAGE = "本接口不接受请求体"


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


async def _guard_request(request: Request) -> None:
    """入参白名单校验：只允许 status=enabled|disabled，其余查询参数与非空请求体一律 400。"""
    unknown = [k for k in request.query_params.keys() if k not in ALLOWED_QUERY_PARAMS]
    if unknown:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="不支持的查询参数：{0}；本接口只允许 status".format(", ".join(sorted(unknown))),
        )
    if "status" in request.query_params:
        value = (request.query_params.get("status") or "").strip()
        if value not in ALLOWED_STATUS_VALUES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="status 只能是 enabled 或 disabled",
            )
    body = await request.body()
    if body:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=BODY_REJECT_MESSAGE)


def build_provider_payload(session: Session, status_filter: str | None = None) -> list[dict]:
    """组装响应负载：厂商 + 其模型，全部字段经白名单裁剪。

    status_filter 为 None 时返回全部厂商（含 disabled）；否则只返回匹配该状态的厂商。
    """
    provider_query = select(GwProvider).order_by(GwProvider.code)
    if status_filter is not None:
        provider_query = provider_query.where(GwProvider.status == status_filter)
    providers = session.execute(provider_query).scalars().all()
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

    @app.get("/api/gw/providers", tags=["gw"], dependencies=[Depends(_guard_request)])
    def list_providers(
        request: Request,
        authorization: str | None = Header(default=None),
    ) -> dict:
        """返回厂商、模型、状态与备案编号；默认全部厂商，可 status 过滤，其余入参拒绝。"""
        _require_token(settings, authorization)
        status_filter = (request.query_params.get("status") or "").strip() or None
        own_engine = engine is None
        active_engine = engine or build_engine(settings.database_url)
        try:
            with session_scope(active_engine) as session:
                providers = build_provider_payload(session, status_filter=status_filter)
        finally:
            if own_engine:
                active_engine.dispose()
        return {"providers": providers, "total": len(providers)}


def get_current_settings() -> Settings:
    """FastAPI 依赖：从环境变量取运行参数。"""
    return get_settings()
