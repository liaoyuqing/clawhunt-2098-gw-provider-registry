"""把厂商配置幂等写入 gw_providers 与 gw_models。

幂等口径（对应平台验收标准 3）：
- 厂商唯一键 code；模型唯一键 (provider_code, model_name)；
- 重复执行不新增记录，只更新可变字段（显示名、备案编号、状态、模型清单）；
- created_at 不变，updated_at 会变化；
- 配置里删掉的厂商或模型置 status=disabled，不物理删除，保留历史引用；
- 任一厂商校验失败时整批回滚，两表记录数保持不变（事务性）。
"""
from __future__ import annotations

import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Sequence

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from gw.db import build_engine, create_all, create_schema, session_scope
from gw.hosts import AllowedHost, host_allowed, host_from_url
from gw.models import GwModel, GwProvider, STATUS_DISABLED, STATUS_ENABLED
from gw.providers import ProviderSpec, StartupValidationError, format_issues, validate_providers


@dataclass
class SyncReport:
    """一次同步的结果统计。"""

    providers_total: int = 0
    models_total: int = 0
    providers_inserted: int = 0
    providers_updated: int = 0
    providers_disabled: int = 0
    models_inserted: int = 0
    models_updated: int = 0
    models_disabled: int = 0
    dry_run: bool = False

    def summary(self) -> str:
        return (
            "providers total={0} inserted={1} updated={2} disabled={3}; "
            "models total={4} inserted={5} updated={6} disabled={7}"
        ).format(
            self.providers_total, self.providers_inserted, self.providers_updated,
            self.providers_disabled, self.models_total, self.models_inserted,
            self.models_updated, self.models_disabled,
        )


def count_rows(session: Session) -> tuple[int, int]:
    """返回 (gw_providers 记录数, gw_models 记录数)。"""
    providers = session.execute(select(func.count()).select_from(GwProvider)).scalar_one()
    models = session.execute(select(func.count()).select_from(GwModel)).scalar_one()
    return int(providers), int(models)


def _host_for(spec: ProviderSpec, env: dict) -> str | None:
    base_url = (env.get(spec.base_url_env) or "").strip()
    if not base_url:
        return None
    return host_from_url(base_url) or None


def sync_once(
    session: Session,
    specs: Sequence[ProviderSpec],
    org_id: str = "demo-org",
    site_id: str = "demo-site",
    now: datetime | None = None,
    env: dict | None = None,
) -> SyncReport:
    """在给定会话里执行一次幂等同步。调用方负责事务边界。"""
    import os

    environ = os.environ if env is None else env
    stamp = now or datetime.now(timezone.utc)
    report = SyncReport()

    existing_providers = {p.code: p for p in session.execute(select(GwProvider)).scalars()}
    existing_models = {
        (m.provider_code, m.model_name): m
        for m in session.execute(select(GwModel)).scalars()
    }

    config_codes: set[str] = set()
    for spec in specs:
        config_codes.add(spec.code)
        row = existing_providers.get(spec.code)
        host = _host_for(spec, environ)
        if row is None:
            row = GwProvider(
                org_id=org_id,
                site_id=site_id,
                code=spec.code,
                display_name=spec.display_name,
                status=STATUS_ENABLED,
                filing_no=spec.filing_no,
                base_url_host=host,
                created_at=stamp,
                created_by="gw-sync",
                updated_at=stamp,
                deleted_at=None,
            )
            session.add(row)
            report.providers_inserted += 1
        else:
            changed = (
                row.display_name != spec.display_name
                or (row.filing_no or "") != (spec.filing_no or "")
                or (row.base_url_host or "") != (host or "")
                or row.status != STATUS_ENABLED
            )
            row.display_name = spec.display_name
            row.filing_no = spec.filing_no
            row.base_url_host = host
            row.status = STATUS_ENABLED
            row.deleted_at = None
            # 每次同步都刷新 updated_at（这是「本次同步运行过」的痕迹），
            # 内容有变化时才计入 updated 计数，created_at 始终不动。
            row.updated_at = stamp
            if changed:
                report.providers_updated += 1

        config_models = {m.name for m in spec.models}
        for model_spec in spec.models:
            key = (spec.code, model_spec.name)
            mrow = existing_models.get(key)
            if mrow is None:
                mrow = GwModel(
                    org_id=org_id,
                    site_id=site_id,
                    provider_code=spec.code,
                    model_name=model_spec.name,
                    display_name=model_spec.display_name or model_spec.name,
                    status=STATUS_ENABLED,
                    filing_no=spec.filing_no,
                    created_at=stamp,
                    created_by="gw-sync",
                    updated_at=stamp,
                    deleted_at=None,
                )
                session.add(mrow)
                report.models_inserted += 1
            else:
                changed = (
                    (mrow.display_name or "") != (model_spec.display_name or model_spec.name)
                    or (mrow.filing_no or "") != (spec.filing_no or "")
                    or mrow.status != STATUS_ENABLED
                )
                mrow.display_name = model_spec.display_name or model_spec.name
                mrow.filing_no = spec.filing_no
                mrow.status = STATUS_ENABLED
                mrow.deleted_at = None
                mrow.updated_at = stamp
                if changed:
                    report.models_updated += 1

        # 配置里删掉的模型：置 disabled 而不是物理删除
        for (provider_code, model_name), mrow in existing_models.items():
            if provider_code != spec.code or model_name in config_models:
                continue
            if mrow.status != STATUS_DISABLED:
                mrow.status = STATUS_DISABLED
                mrow.updated_at = stamp
                report.models_disabled += 1

    # 配置里删掉的厂商：置 disabled 而不是物理删除，其模型同步置 disabled
    for code, row in existing_providers.items():
        if code in config_codes or row.status == STATUS_DISABLED:
            continue
        row.status = STATUS_DISABLED
        row.updated_at = stamp
        report.providers_disabled += 1
        for (provider_code, model_name), mrow in existing_models.items():
            if provider_code == code and mrow.status != STATUS_DISABLED:
                mrow.status = STATUS_DISABLED
                mrow.updated_at = stamp
                report.models_disabled += 1

    session.flush()
    report.providers_total, report.models_total = count_rows(session)
    return report


def run_sync(
    specs: Sequence[ProviderSpec],
    allowed_hosts: Sequence[AllowedHost],
    config_path: str = "",
    database_url: str = "",
    org_id: str = "demo-org",
    site_id: str = "demo-site",
    dry_run: bool = False,
    schema: str = "",
    env: dict | None = None,
) -> int:
    """CLI 层的同步：先校验，再在同一事务里幂等写入。"""
    import os

    environ = os.environ if env is None else env
    issues = validate_providers(specs, allowed_hosts, env=environ)
    if issues:
        sys.stderr.write(format_issues(issues) + "\n")
        sys.stderr.write("厂商校验失败，本次同步整体回滚，数据库记录数保持不变。\n")
        return 2

    if dry_run:
        sys.stdout.write("dry-run：厂商校验通过，共 {0} 个厂商，{1} 个模型；未写数据库。\n".format(
            len(specs), sum(len(s.models) for s in specs)
        ))
        for spec in specs:
            sys.stdout.write("  - {0}（{1}）：{2} 个模型，备案编号 {3}\n".format(
                spec.code, spec.display_name, len(spec.models), spec.filing_no
            ))
        return 0

    if not database_url:
        sys.stderr.write("未设置环境变量 GW_DATABASE_URL，拒绝执行同步。\n")
        return 3

    engine = build_engine(database_url, schema=schema or None)
    try:
        if schema and database_url.startswith("postgresql"):
            # 指定了独立 schema 时先确保它存在，否则建表会报 no schema has been selected
            create_schema(engine, schema)
        create_all(engine)
        with session_scope(engine) as session:
            report = sync_once(
                session, specs, org_id=org_id, site_id=site_id, env=environ
            )
            providers_before, models_before = count_rows(session)
            sys.stdout.write(
                "sync 完成：{0}；gw_providers={1}，gw_models={2}\n".format(
                    report.summary(), providers_before, models_before
                )
            )
    except Exception as exc:  # 事务性：异常时 session_scope 回滚
        sys.stderr.write("同步失败并已回滚: {0}: {1}\n".format(type(exc).__name__, exc))
        return 3
    finally:
        engine.dispose()
    return 0
