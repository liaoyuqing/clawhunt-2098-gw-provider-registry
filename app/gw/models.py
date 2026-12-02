"""gw_providers 与 gw_models 的 ORM 定义。

字段遵循平台统一约定：id 为 UUID，业务表带 org_id / site_id，
含 created_at / created_by / updated_at / deleted_at（软删除）。
本单只用 status 表达启停，删除的厂商与模型置 disabled，不物理删除。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, Index, String, UniqueConstraint, Uuid
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

STATUS_ENABLED = "enabled"
STATUS_DISABLED = "disabled"


def utcnow() -> datetime:
    """统一的时间戳来源（带时区）。"""
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    """全部表的声明式基类。"""


class GwProvider(Base):
    """已备案的模型厂商。code 是唯一键。"""

    __tablename__ = "gw_providers"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    org_id: Mapped[str] = mapped_column(String(64), nullable=False, default="demo-org")
    site_id: Mapped[str] = mapped_column(String(64), nullable=False, default="demo-site")
    code: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default=STATUS_ENABLED)
    filing_no: Mapped[str | None] = mapped_column(String(128), nullable=True)
    base_url_host: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="gw-sync")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (Index("ix_gw_providers_code", "code", unique=True),)


class GwModel(Base):
    """厂商下的生成式模型；(provider_code, model_name) 是唯一键。"""

    __tablename__ = "gw_models"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    org_id: Mapped[str] = mapped_column(String(64), nullable=False, default="demo-org")
    site_id: Mapped[str] = mapped_column(String(64), nullable=False, default="demo-site")
    provider_code: Mapped[str] = mapped_column(String(64), nullable=False)
    model_name: Mapped[str] = mapped_column(String(128), nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default=STATUS_ENABLED)
    filing_no: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="gw-sync")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("provider_code", "model_name", name="uq_gw_models_provider_model"),
        Index("ix_gw_models_provider_code", "provider_code"),
    )
