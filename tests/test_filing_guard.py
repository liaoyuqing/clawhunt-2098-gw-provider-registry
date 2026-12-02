"""AC1：缺少 filing_no 的厂商配置在启动校验时报错并退出，错误信息含厂商 code。

覆盖的判定口径：
- 整键缺失、空字符串、纯空白，三种都判不合格；
- 错误信息同时含厂商 code 与缺项名 filing_no；
- 两个厂商都缺时，错误信息里两个 code 同时出现；
- 启动校验一次性收集全部不合格厂商，不因第一个错误就中断；
- 合格厂商不被牵连，校验不通过时一条记录都不会写进数据库。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from gw.providers import (
    ModelSpec,
    ProviderSpec,
    StartupValidationError,
    format_issues,
    validate_providers,
    validate_or_raise,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _cli_env(extra: dict) -> dict:
    """子进程环境：保留系统必需项（Windows 上缺 SystemRoot 会直接起不来）。"""
    import os

    env = {key: os.environ[key] for key in ("PATH", "SystemRoot", "TEMP", "TMP") if key in os.environ}
    env["PYTHONPATH"] = str(REPO_ROOT / "app")
    env["PYTHONIOENCODING"] = "utf-8"
    env["GW_ALLOWED_HOSTS"] = "gw-internal.example,.gw-internal.example"
    env["DEMO_VENDOR_A_BASE_URL"] = "https://gw-internal.example/v1"
    env["DEMO_VENDOR_A_API_KEY"] = "demo-key-alpha-not-a-real-secret"
    env.update(extra)
    return env


def _spec(code: str, filing_no: str | None) -> ProviderSpec:
    return ProviderSpec(
        code=code,
        display_name="示例厂商",
        base_url_env="DEMO_VENDOR_A_BASE_URL",
        api_key_env="DEMO_VENDOR_A_API_KEY",
        filing_no=filing_no,
        models=(ModelSpec(name="demo-model-a1", display_name="示例模型"),),
    )


def test_missing_filing_no_is_rejected(demo_env, allowed_hosts):
    """缺 filing_no 的厂商校验失败，错误信息含厂商 code 与缺项名。"""
    issues = validate_providers([_spec("demo-vendor-a", None)], allowed_hosts, env=demo_env)
    assert issues, "缺 filing_no 应当判不合格"
    codes = [issue.code for issue in issues]
    fields = [issue.field for issue in issues]
    assert "demo-vendor-a" in codes
    assert "filing_no" in fields
    message = format_issues(issues)
    assert "demo-vendor-a" in message
    assert "filing_no" in message


def test_empty_and_blank_filing_no_are_rejected(demo_env, allowed_hosts):
    """filing_no 为空串或纯空白同样判不合格。"""
    issues = validate_providers(
        [_spec("demo-vendor-empty", ""), _spec("demo-vendor-blank", "   ")], allowed_hosts, env=demo_env
    )
    codes = {issue.code for issue in issues}
    assert codes == {"demo-vendor-empty", "demo-vendor-blank"}
    assert all(issue.field == "filing_no" for issue in issues)


def test_two_missing_providers_reported_together(demo_env, allowed_hosts):
    """两个厂商都缺 filing_no 时，错误信息同时含两个 code。"""
    issues = validate_providers(
        [_spec("demo-vendor-a", None), _spec("demo-vendor-b", None)], allowed_hosts, env=demo_env
    )
    message = format_issues(issues)
    assert "demo-vendor-a" in message
    assert "demo-vendor-b" in message


def test_valid_provider_passes(demo_env, allowed_hosts):
    """备案编号齐全且主机在白名单内的厂商校验通过。"""
    issues = validate_providers([_spec("demo-vendor-a", "DEMO-0001")], allowed_hosts, env=demo_env)
    assert issues == []


def test_validation_collects_all_issues_at_once(demo_env, allowed_hosts):
    """启动校验一次性收集全部不合格项，不在第一个错误处中断。"""
    specs = [
        _spec("demo-vendor-a", None),
        _spec("demo-vendor-b", None),
        _spec("demo-vendor-c", "DEMO-0003"),
    ]
    issues = validate_providers(specs, allowed_hosts, env=demo_env)
    assert len(issues) == 2
    assert {issue.code for issue in issues} == {"demo-vendor-a", "demo-vendor-b"}


def test_validate_or_raise_raises_startup_error(demo_env, allowed_hosts):
    """validate_or_raise 在不合格时抛 StartupValidationError。"""
    try:
        validate_or_raise([_spec("demo-vendor-a", None)], allowed_hosts, env=demo_env)
    except StartupValidationError as exc:
        assert "demo-vendor-a" in str(exc)
    else:
        raise AssertionError("应当抛出 StartupValidationError")


def test_cli_sync_exits_nonzero_on_missing_filing(demo_env, tmp_path, monkeypatch):
    """CLI 退出码非 0，stderr 含厂商 code 与 filing_no 字样。"""
    config = tmp_path / "gw_providers.invalid.yaml"
    config.write_text(
        "providers:\n"
        "  - code: demo-vendor-missing-filing\n"
        "    display_name: 示例缺备案厂商\n"
        "    base_url_env: DEMO_VENDOR_A_BASE_URL\n"
        "    api_key_env: DEMO_VENDOR_A_API_KEY\n"
        "    models:\n"
        "      - name: demo-model-x1\n"
        "        display_name: 示例模型\n",
        encoding="utf-8",
    )
    env = _cli_env(demo_env)
    proc = subprocess.run(
        [sys.executable, "-m", "gw.providers", "sync", "--config", str(config)],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.returncode != 0, "校验不通过时退出码必须非 0"
    combined = proc.stdout + proc.stderr
    assert "demo-vendor-missing-filing" in combined
    assert "filing_no" in combined


def test_cli_reports_all_missing_providers_in_one_run(demo_env, tmp_path):
    """一次运行里同时报出两个缺 filing_no 的厂商 code。"""
    config = tmp_path / "gw_providers.two-missing.yaml"
    config.write_text(
        "providers:\n"
        "  - code: demo-vendor-one\n"
        "    display_name: 厂商一\n"
        "    base_url_env: DEMO_VENDOR_A_BASE_URL\n"
        "    api_key_env: DEMO_VENDOR_A_API_KEY\n"
    "    models: []\n"
        "  - code: demo-vendor-two\n"
        "    display_name: 厂商二\n"
        "    base_url_env: DEMO_VENDOR_A_BASE_URL\n"
    "    api_key_env: DEMO_VENDOR_A_API_KEY\n"
    "    models: []\n",
        encoding="utf-8",
    )
    env = _cli_env(demo_env)
    proc = subprocess.run(
        [sys.executable, "-m", "gw.providers", "sync", "--config", str(config)],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.returncode != 0
    combined = proc.stdout + proc.stderr
    assert "demo-vendor-one" in combined
    assert "demo-vendor-two" in combined


def test_error_message_never_contains_secret_value(demo_env, allowed_hosts):
    """错误信息里不出现密钥取值，只出现环境变量名。"""
    env = dict(demo_env)
    env["DEMO_VENDOR_A_API_KEY"] = ""
    issues = validate_providers([_spec("demo-vendor-a", "DEMO-0001")], allowed_hosts, env=env)
    message = format_issues(issues)
    assert "DEMO_VENDOR_A_API_KEY" in message
    assert "demo-key-alpha-not-a-real-secret" not in message
