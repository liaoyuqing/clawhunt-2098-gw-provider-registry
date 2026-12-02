"""AC2：base_url 主机不在 GW_ALLOWED_HOSTS 内的厂商被拒绝启用。

覆盖的判定口径：
- 精确域名命中；点号前缀形式的子域命中；
- evil-allowed.example.com 在只配置 allowed.example.com 时必须被拒（不做后缀模糊匹配）；
- 主机名大小写与末尾点归一化；端口与路径不参与比较；
- 把越界主机加进白名单后同一配置校验通过（对照用例）；
- GW_ALLOWED_HOSTS 为空时全部厂商失败并给出明确提示；
- 错误信息含主机名与白名单内容。
"""
from __future__ import annotations

import pytest

from gw.hosts import host_allowed, host_from_url, parse_allowed_hosts
from gw.providers import ModelSpec, ProviderSpec, format_issues, validate_providers


def _spec(code: str = "demo-vendor-a", base_url_env: str = "DEMO_VENDOR_A_BASE_URL") -> ProviderSpec:
    return ProviderSpec(
        code=code,
        display_name="示例厂商",
        base_url_env=base_url_env,
        api_key_env="DEMO_VENDOR_A_API_KEY",
        filing_no="DEMO-0001",
        models=(ModelSpec(name="demo-model-a1", display_name="示例模型"),),
    )


def test_exact_host_allowed(demo_env, allowed_hosts):
    """白名单内的主机校验通过。"""
    issues = validate_providers([_spec()], allowed_hosts, env=demo_env)
    assert issues == []


def test_offshore_host_rejected(demo_env):
    """白名单外的主机被拒绝启用，错误信息含主机名与白名单。"""
    allowed = parse_allowed_hosts("gw-internal.example,.gw-internal.example")
    issues = validate_providers([_spec(base_url_env="DEMO_OFFSHORE_BASE_URL")], allowed, env=demo_env)
    assert issues
    issue = issues[0]
    assert issue.code == "demo-vendor-a"
    assert issue.field == "base_url_host"
    message = format_issues(issues)
    assert "offshore-node.example.net" in message
    assert "gw-internal.example" in message


def test_evil_lookalike_host_rejected(demo_env):
    """evil-allowed.example.com 在只配置 allowed.example.com 时必须被拒。"""
    allowed = parse_allowed_hosts("allowed.example.com")
    env = dict(demo_env)
    env["DEMO_EVIL_BASE_URL"] = "https://evil-allowed.example.com/v1"
    assert host_allowed("evil-allowed.example.com", allowed) is False
    issues = validate_providers([_spec(base_url_env="DEMO_EVIL_BASE_URL")], allowed, env=env)
    assert issues
    assert issues[0].field == "base_url_host"
    assert "evil-allowed.example.com" in format_issues(issues)


def test_subdomain_allowed_only_with_dot_prefix(demo_env):
    """子域只在点号前缀写法下放行；精确写法不放行子域。"""
    exact = parse_allowed_hosts("allowed.example.com")
    prefixed = parse_allowed_hosts(".allowed.example.com")
    assert host_allowed("sub.allowed.example.com", exact) is False
    assert host_allowed("sub.allowed.example.com", prefixed) is True
    assert host_allowed("allowed.example.com", prefixed) is True


def test_adding_host_to_allowlist_makes_same_config_pass(demo_env):
    """把越界主机加入白名单后，同一份配置校验通过（对照用例）。"""
    env = dict(demo_env)
    env["DEMO_EVIL_BASE_URL"] = "https://evil-allowed.example.com/v1"
    spec = _spec(base_url_env="DEMO_EVIL_BASE_URL")
    before = validate_providers([spec], parse_allowed_hosts("allowed.example.com"), env=env)
    assert before, "加入白名单前应当失败"
    after = validate_providers([spec], parse_allowed_hosts("allowed.example.com,evil-allowed.example.com"), env=env)
    assert after == [], "加入白名单后应当通过"


def test_empty_allowlist_rejects_every_provider(demo_env):
    """GW_ALLOWED_HOSTS 为空时全部厂商失败，并给出明确提示。"""
    issues = validate_providers([_spec()], parse_allowed_hosts(""), env=demo_env)
    assert issues
    assert issues[0].field == "base_url_host"
    assert "GW_ALLOWED_HOSTS" in format_issues(issues)


def test_host_case_and_trailing_dot_normalized(demo_env):
    """主机名大小写与末尾点归一化后仍命中。"""
    allowed = parse_allowed_hosts("gw-internal.example")
    env = dict(demo_env)
    env["DEMO_VENDOR_A_BASE_URL"] = "https://GW-Internal.Example./v1"
    assert host_from_url("https://GW-Internal.Example./v1") == "gw-internal.example"
    assert validate_providers([_spec()], allowed, env=env) == []


def test_port_and_path_ignored(demo_env):
    """端口与路径不参与比较。"""
    allowed = parse_allowed_hosts("gw-internal.example")
    env = dict(demo_env)
    env["DEMO_VENDOR_A_BASE_URL"] = "https://gw-internal.example:8443/deep/path?x=1"
    assert validate_providers([_spec()], allowed, env=env) == []


def test_multiple_allowed_hosts_separators():
    """白名单支持逗号、分号与空白分隔。"""
    allowed = parse_allowed_hosts("a.example,b.example;c.example")
    assert host_allowed("a.example", allowed)
    assert host_allowed("b.example", allowed)
    assert host_allowed("c.example", allowed)
    assert not host_allowed("d.example", allowed)


def test_missing_base_url_env_is_rejected(demo_env, allowed_hosts):
    """base_url 环境变量未设置时拒绝启用。"""
    env = dict(demo_env)
    env.pop("DEMO_VENDOR_A_BASE_URL")
    issues = validate_providers([_spec()], allowed_hosts, env=env)
    assert issues
    assert issues[0].field == "base_url_env"


def test_missing_api_key_env_is_rejected(demo_env, allowed_hosts):
    """密钥环境变量未设置时拒绝启用，且不打印取值。"""
    env = dict(demo_env)
    env.pop("DEMO_VENDOR_A_API_KEY")
    issues = validate_providers([_spec()], allowed_hosts, env=env)
    assert issues
    assert issues[0].field == "api_key_env"
    assert "DEMO_VENDOR_A_API_KEY" in format_issues(issues)
