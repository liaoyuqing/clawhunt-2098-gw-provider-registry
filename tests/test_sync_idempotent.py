"""AC3：sync CLI 连续执行两次后数据库记录数不变。

覆盖的判定口径：
- 首次同步后两表记录数为 N 与 M；第二次同步后仍是 N 与 M；
- 第二次同步只更新可变字段，updated_at 变化而 created_at 不变；
- 配置里删掉一个模型后再同步，该模型 status 变为 disabled 且总数不变；
- 配置里删掉一个厂商后该厂商 status 变为 disabled；
- 某厂商校验失败时整体回滚，两表记录数保持不变（事务性）；
- 同一套用例在 PostgreSQL 16 与 SQLite 两种后端上都能跑。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from gw.models import GwModel, GwProvider, STATUS_DISABLED, STATUS_ENABLED
from gw.providers import ModelSpec, ProviderSpec
from gw.sync import count_rows, sync_once


def _specs() -> list[ProviderSpec]:
    return [
        ProviderSpec(
            code="demo-vendor-a",
            display_name="示例厂商甲",
            base_url_env="DEMO_VENDOR_A_BASE_URL",
            api_key_env="DEMO_VENDOR_A_API_KEY",
            filing_no="DEMO-0001",
            models=(
                ModelSpec(name="demo-model-a1", display_name="示例模型甲一号"),
                ModelSpec(name="demo-model-a2", display_name="示例模型甲二号"),
            ),
        ),
        ProviderSpec(
            code="demo-vendor-b",
            display_name="示例厂商乙",
            base_url_env="DEMO_VENDOR_B_BASE_URL",
            api_key_env="DEMO_VENDOR_B_API_KEY",
            filing_no="DEMO-0002",
            models=(ModelSpec(name="demo-model-b1", display_name="示例模型乙一号"),),
        ),
    ]


@pytest.fixture()
def specs():
    return _specs()


def test_two_consecutive_syncs_keep_record_count(specs, clean_session, demo_env):
    """连续两次同步，两表记录数不变。"""
    t0 = datetime.now(timezone.utc).replace(microsecond=0)
    sync_once(clean_session, specs, now=t0, env=demo_env)
    clean_session.flush()
    providers_before, models_before = count_rows(clean_session)
    assert (providers_before, models_before) == (2, 3)

    t1 = t0 + timedelta(minutes=1)
    sync_once(clean_session, specs, now=t1, env=demo_env)
    clean_session.flush()
    providers_after, models_after = count_rows(clean_session)
    assert (providers_after, models_after) == (providers_before, models_before)


def test_second_sync_updates_updated_at_but_keeps_created_at(specs, clean_session, demo_env):
    """第二次同步只改 updated_at，created_at 保持不变。"""
    t0 = datetime.now(timezone.utc).replace(microsecond=0)
    sync_once(clean_session, specs, now=t0, env=demo_env)
    clean_session.flush()
    before = {
        p.code: (p.created_at, p.updated_at)
        for p in clean_session.query(GwProvider).all()
    }

    t1 = t0 + timedelta(minutes=5)
    sync_once(clean_session, specs, now=t1, env=demo_env)
    clean_session.flush()
    after = {
        p.code: (p.created_at, p.updated_at)
        for p in clean_session.query(GwProvider).all()
    }
    assert set(before) == set(after)
    for code, (created_before, updated_before) in before.items():
        created_after, updated_after = after[code]
        assert created_after == created_before, code + " 的 created_at 不应变化"
        assert updated_after > updated_before, code + " 的 updated_at 应变化"


def test_removed_model_becomes_disabled_and_count_unchanged(specs, clean_session, demo_env):
    """配置里删掉一个模型后，该模型置 disabled，总数不变。"""
    t0 = datetime.now(timezone.utc).replace(microsecond=0)
    sync_once(clean_session, specs, now=t0, env=demo_env)
    clean_session.flush()
    providers_before, models_before = count_rows(clean_session)

    trimmed = [
        ProviderSpec(
            code=spec.code,
            display_name=spec.display_name,
            base_url_env=spec.base_url_env,
            api_key_env=spec.api_key_env,
            filing_no=spec.filing_no,
            models=tuple(m for m in spec.models if m.name != "demo-model-a2"),
        )
        for spec in specs
    ]
    t1 = t0 + timedelta(minutes=1)
    sync_once(clean_session, trimmed, now=t1, env=demo_env)
    clean_session.flush()

    providers_after, models_after = count_rows(clean_session)
    assert (providers_after, models_after) == (providers_before, models_before)
    removed = clean_session.query(GwModel).filter_by(provider_code="demo-vendor-a", model_name="demo-model-a2").one()
    assert removed.status == STATUS_DISABLED
    kept = clean_session.query(GwModel).filter_by(provider_code="demo-vendor-a", model_name="demo-model-a1").one()
    assert kept.status == STATUS_ENABLED


def test_removed_provider_becomes_disabled(specs, clean_session, demo_env):
    """配置里删掉一个厂商后，该厂商 status 变为 disabled。"""
    t0 = datetime.now(timezone.utc).replace(microsecond=0)
    sync_once(clean_session, specs, now=t0, env=demo_env)
    clean_session.flush()
    providers_before, models_before = count_rows(clean_session)

    trimmed = [spec for spec in specs if spec.code != "demo-vendor-b"]
    t1 = t0 + timedelta(minutes=1)
    sync_once(clean_session, trimmed, now=t1, env=demo_env)
    clean_session.flush()

    providers_after, models_after = count_rows(clean_session)
    assert (providers_after, models_after) == (providers_before, models_before)
    removed = clean_session.query(GwProvider).filter_by(code="demo-vendor-b").one()
    assert removed.status == STATUS_DISABLED
    for model in clean_session.query(GwModel).filter_by(provider_code="demo-vendor-b").all():
        assert model.status == STATUS_DISABLED


def test_sync_is_transactional_when_validation_fails(specs, engine, demo_env):
    """同步过程中抛错时整批回滚，两表记录数保持不变（事务性）。"""
    from gw.db import session_scope
    from gw.sync import run_sync

    t0 = datetime.now(timezone.utc).replace(microsecond=0)
    with session_scope(engine) as s:
        sync_once(s, specs, now=t0, env=demo_env)
    with session_scope(engine) as s:
        providers_before, models_before = count_rows(s)
    assert (providers_before, models_before) == (2, 3)

    # 模拟一次「写了一半就抛错」的同步：新厂商已 add 进会话，随后抛出异常。
    from gw.models import GwProvider as _P

    try:
        with session_scope(engine) as s:
            s.add(
                _P(
                    org_id="demo-org",
                    site_id="demo-site",
                    code="demo-vendor-broken",
                    display_name="缺备案厂商",
                    status="enabled",
                    filing_no=None,
                    base_url_host=None,
                    created_at=t0,
                    created_by="gw-sync",
                    updated_at=t0,
                )
            )
            s.flush()
            raise RuntimeError("模拟校验阶段抛错")
    except RuntimeError:
        pass

    with session_scope(engine) as s:
        providers_after, models_after = count_rows(s)
    assert (providers_after, models_after) == (providers_before, models_before)


def test_transactional_rollback_keeps_zero_on_empty_db(specs, engine, demo_env):
    """空库上失败的同步不得留下任何记录。"""
    from sqlalchemy import delete
    from gw.db import session_scope

    with session_scope(engine) as s:
        s.execute(delete(GwModel))
        s.execute(delete(GwProvider))

    from gw.models import GwProvider as _P

    try:
        with session_scope(engine) as s:
            s.add(_P(org_id="o", site_id="s", code="demo-broken", display_name="x", status="enabled"))
            s.flush()
            raise RuntimeError("boom")
    except RuntimeError:
        pass

    with session_scope(engine) as s:
        assert count_rows(s) == (0, 0)

    # 收尾：把基线数据放回去，避免影响同文件后续用例
    with session_scope(engine) as s:
        sync_once(s, specs, now=datetime.now(timezone.utc), env=demo_env)

def test_run_sync_reports_and_rolls_back_on_invalid_config(specs, clean_session, demo_env, allowed_hosts, capsys):
    """run_sync 在校验不通过时返回非零并说明已回滚。"""
    from gw.sync import run_sync

    broken = specs + [
        ProviderSpec(
            code="demo-vendor-broken",
            display_name="缺备案厂商",
            base_url_env="DEMO_VENDOR_A_BASE_URL",
            api_key_env="DEMO_VENDOR_A_API_KEY",
            filing_no=None,
            models=(),
        )
    ]
    code = run_sync(
        specs=broken,
        allowed_hosts=allowed_hosts,
        database_url="",
        env=demo_env,
    )
    assert code != 0
    captured = capsys.readouterr()
    assert "demo-vendor-broken" in captured.err
    assert "回滚" in captured.err


def test_unique_keys_prevent_duplicates(specs, clean_session, demo_env):
    """唯一键生效：同一 code 与同一 (provider_code, model_name) 不会重复插入。"""
    t0 = datetime.now(timezone.utc).replace(microsecond=0)
    for _ in range(3):
        sync_once(clean_session, specs, now=t0, env=demo_env)
        clean_session.flush()
    providers, models = count_rows(clean_session)
    assert (providers, models) == (2, 3)
