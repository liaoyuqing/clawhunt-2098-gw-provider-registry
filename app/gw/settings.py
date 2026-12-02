"""环境变量驱动的运行参数。

约定：数据库连接串、白名单、访问令牌、组织与站点标识全部只从环境变量读取，
仓库里不写死任何地址、口令或密钥。
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from gw.hosts import AllowedHost, parse_allowed_hosts

DEFAULT_CONFIG_PATH = "config/gw_providers.yaml"


@dataclass(frozen=True)
class Settings:
    database_url: str = ""
    allowed_hosts: tuple[AllowedHost, ...] = ()
    org_id: str = "demo-org"
    site_id: str = "demo-site"
    api_token: str = ""
    config_path: str = DEFAULT_CONFIG_PATH
    db_schema: str = ""
    validate_on_startup: bool = True
    extra: dict = field(default_factory=dict)


def get_settings(environ: dict | None = None) -> Settings:
    """从环境变量装配运行参数。"""
    env = os.environ if environ is None else environ
    allowed = parse_allowed_hosts(env.get("GW_ALLOWED_HOSTS", ""))
    validate = (env.get("GW_VALIDATE_ON_STARTUP", "1") or "1").strip().lower()
    return Settings(
        database_url=(env.get("GW_DATABASE_URL") or "").strip(),
        allowed_hosts=tuple(allowed),
        org_id=(env.get("GW_ORG_ID") or "demo-org").strip(),
        site_id=(env.get("GW_SITE_ID") or "demo-site").strip(),
        api_token=(env.get("GW_API_TOKEN") or "").strip(),
        config_path=(env.get("GW_PROVIDERS_CONFIG") or DEFAULT_CONFIG_PATH).strip(),
        db_schema=(env.get("GW_DB_SCHEMA") or "").strip(),
        validate_on_startup=validate not in {"0", "false", "no"},
    )
