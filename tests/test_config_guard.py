"""配置结构守卫：配置文件只允许写环境变量名，绝不接受明文密钥或明文地址。

覆盖的判定口径（对应安全评审「配置文件允许硬编码密钥」问题）：
- 厂商条目出现 api_key（明文密钥字段）→ ConfigError，错误串含厂商 code 与字段名；
- 厂商条目出现 base_url（明文地址字段）→ ConfigError；
- 出现 token / secret / password / key 等任何取值型字段 → ConfigError；
- 顶层出现 providers 之外的字段 → ConfigError；
- 模型条目出现 name/display_name 之外的字段 → ConfigError；
- 合法配置（只有环境变量名）→ 正常加载，且字段值都是变量名而非取值。
"""
from __future__ import annotations

import io
import subprocess
import sys
from pathlib import Path

import pytest

from gw.providers import ConfigError, load_config

REPO_ROOT = Path(__file__).resolve().parents[1]

VALID = """\
providers:
  - code: demo-vendor-a
    display_name: 示例厂商甲
    base_url_env: DEMO_VENDOR_A_BASE_URL
    api_key_env: DEMO_VENDOR_A_API_KEY
    filing_no: DEMO-0001
    models:
      - name: demo-model-a1
        display_name: 示例模型甲一号
"""


def _write(tmp_path, content: str) -> Path:
    path = tmp_path / "gw_providers.yaml"
    path.write_text(content, encoding="utf-8")
    return path


def test_plaintext_api_key_is_rejected(tmp_path):
    """厂商条目把明文密钥写成 api_key 字段 → ConfigError，错误串点名字段。"""
    config = _write(
        tmp_path,
        VALID.replace(
            "    api_key_env: DEMO_VENDOR_A_API_KEY\n",
            "    api_key_env: DEMO_VENDOR_A_API_KEY\n    api_key: sk-should-never-be-here\n",
        ),
    )
    with pytest.raises(ConfigError) as excinfo:
        load_config(config)
    message = str(excinfo.value)
    assert "api_key" in message
    assert "demo-vendor-a" in message
    assert "不得写入密钥或地址明文" in message


def test_plaintext_base_url_is_rejected(tmp_path):
    """厂商条目把明文地址写成 base_url 字段 → ConfigError。"""
    config = _write(
        tmp_path,
        VALID.replace(
            "    base_url_env: DEMO_VENDOR_A_BASE_URL\n",
            "    base_url_env: DEMO_VENDOR_A_BASE_URL\n    base_url: https://gw-internal.example/v1\n",
        ),
    )
    with pytest.raises(ConfigError) as excinfo:
        load_config(config)
    message = str(excinfo.value)
    assert "base_url" in message
    assert "demo-vendor-a" in message


@pytest.mark.parametrize("field", ["token", "secret", "password", "key"])
def test_other_plaintext_value_fields_are_rejected(tmp_path, field):
    """token / secret / password / key 等取值型字段一律拒绝。"""
    config = _write(
        tmp_path,
        VALID.replace(
            "    api_key_env: DEMO_VENDOR_A_API_KEY\n",
            "    api_key_env: DEMO_VENDOR_A_API_KEY\n    {0}: leaked-value\n".format(field),
        ),
    )
    with pytest.raises(ConfigError) as excinfo:
        load_config(config)
    assert field in str(excinfo.value)


def test_unknown_top_level_key_is_rejected(tmp_path):
    """顶层出现 providers 之外的字段 → ConfigError。"""
    config = _write(tmp_path, "providers: []\ndefault_api_key: sk-leaked\n")
    with pytest.raises(ConfigError) as excinfo:
        load_config(config)
    assert "default_api_key" in str(excinfo.value)


def test_unknown_model_field_is_rejected(tmp_path):
    """模型条目出现 name/display_name 之外的字段 → ConfigError。"""
    config = _write(
        tmp_path,
        VALID.replace(
            "        display_name: 示例模型甲一号\n",
            "        display_name: 示例模型甲一号\n        api_key: sk-model-leak\n",
        ),
    )
    with pytest.raises(ConfigError) as excinfo:
        load_config(config)
    assert "api_key" in str(excinfo.value)


def test_valid_config_with_env_names_only_loads(tmp_path):
    """只有环境变量名的合法配置可以正常加载，读到的是变量名而不是取值。"""
    specs = load_config(_write(tmp_path, VALID))
    assert len(specs) == 1
    spec = specs[0]
    assert spec.code == "demo-vendor-a"
    assert spec.base_url_env == "DEMO_VENDOR_A_BASE_URL"
    assert spec.api_key_env == "DEMO_VENDOR_A_API_KEY"
    assert spec.filing_no == "DEMO-0001"
    # 存的是变量名，不是明文地址或明文密钥
    assert "://" not in spec.base_url_env
    assert not spec.api_key_env.startswith("sk-")


def test_cli_exits_with_config_error_on_plaintext_secret(tmp_path):
    """CLI 读到含明文密钥的配置时以配置错误码（非 0）退出，不进入同步。"""
    config = _write(
        tmp_path,
        VALID.replace(
            "    api_key_env: DEMO_VENDOR_A_API_KEY\n",
            "    api_key_env: DEMO_VENDOR_A_API_KEY\n    api_key: sk-in-config\n",
        ),
    )
    import os

    env = {key: os.environ[key] for key in ("PATH", "SystemRoot", "TEMP", "TMP") if key in os.environ}
    env["PYTHONPATH"] = str(REPO_ROOT / "app")
    env["PYTHONIOENCODING"] = "utf-8"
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
    assert "api_key" in combined
    assert "sk-in-config" not in combined

def test_invalid_yaml_error_message_never_leaks_values(tmp_path):
    """非法 YAML 的异常串不得回显原文取值（base_url / 查询串 / 密钥片段）。"""
    config = _write(
        tmp_path,
        "providers:\n"
        "  - code: demo-vendor-a\n"
        "    base_url: https://x.example/secret?sig=abc\n"
        "   bad-indent: [unclosed\n",
    )
    with pytest.raises(ConfigError) as excinfo:
        load_config(config)
    message = str(excinfo.value)
    for leak in ("secret", "sig", "abc", "https://"):
        assert leak not in message


def test_main_stderr_never_echoes_config_file_content(tmp_path, monkeypatch):
    """main() 在配置文件不可用时只打固定文案，stderr 不含文件原文任何片段。"""
    config = _write(
        tmp_path,
        "providers:\n"
        "  - code: demo-vendor-a\n"
        "    base_url: https://x.example/secret?sig=abc\n"
        "   bad-indent: [unclosed\n",
    )
    monkeypatch.setenv("GW_PROVIDERS_CONFIG", str(config))
    monkeypatch.setenv("GW_VALIDATE_ON_STARTUP", "1")
    monkeypatch.delenv("GW_DATABASE_URL", raising=False)
    from gw.app import main

    captured = io.StringIO()
    monkeypatch.setattr(sys, "stderr", captured)
    code = main()
    text = captured.getvalue()
    assert code != 0
    for leak in ("secret", "sig", "abc", "https://", "providers:", "demo-vendor-a"):
        assert leak not in text
    assert "厂商配置文件不可用" in text
