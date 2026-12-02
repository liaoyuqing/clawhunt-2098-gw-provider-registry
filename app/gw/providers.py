"""厂商配置读取与启动期逐项校验。

本模块同时是 CLI 入口：python -m gw.providers sync [--dry-run] [--config <路径>]。

校验策略（对应平台验收标准 1 与 2）：
- 缺 filing_no：报错并以非零退出码结束，错误信息含厂商 code 与缺项名；
- base_url 主机不在 GW_ALLOWED_HOSTS 内：拒绝启用，错误信息含主机名与白名单；
- 密钥环境变量未设置：拒绝启用，错误信息只含变量名，绝不打印变量取值；
- 一次性收集全部不合格厂商再统一报错，避免运维改一处重启一次。
"""
from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Mapping, Sequence

import yaml

from gw.hosts import AllowedHost, format_allowed_hosts, host_allowed, host_from_url

EXIT_OK = 0
EXIT_VALIDATION_FAILED = 2
EXIT_CONFIG_ERROR = 3

# 配置文件的结构白名单：厂商条目只允许这些字段，且全部是「环境变量名」或静态元数据，
# 绝不允许出现任何取值型字段（明文地址、明文密钥）。模型条目只允许 name / display_name。
PROVIDER_ALLOWED_FIELDS = ("code", "display_name", "base_url_env", "api_key_env", "filing_no", "models")
MODEL_ALLOWED_FIELDS = ("name", "display_name")
TOP_LEVEL_ALLOWED_FIELDS = ("providers",)
# 这些字样属于「取值型/危险字段」，即使不在白名单里也要用更明确的错误串提示。
DANGEROUS_FIELDS = (
    "api_key", "apikey", "token", "secret", "password", "passwd", "pwd",
    "base_url", "baseurl", "key", "keys", "url", "endpoint", "host",
    "access_key", "secret_key", "app_key", "app_secret", "credential", "credentials",
)


class ConfigError(Exception):
    """配置文件本身不可用（结构问题）。"""


class StartupValidationError(Exception):
    """启动期厂商校验未通过。issues 是全部不合格项。"""

    def __init__(self, issues: Sequence["ValidationIssue"]):
        self.issues = list(issues)
        super().__init__(format_issues(self.issues))


@dataclass(frozen=True)
class ModelSpec:
    """配置里的一个模型条目。"""

    name: str
    display_name: str = ""


@dataclass(frozen=True)
class ProviderSpec:
    """配置里的一个厂商条目。"""

    code: str
    display_name: str = ""
    base_url_env: str = ""
    api_key_env: str = ""
    filing_no: str | None = None
    models: tuple[ModelSpec, ...] = ()


@dataclass(frozen=True)
class ValidationIssue:
    """一条不合格记录。"""

    code: str
    field: str
    message: str

    def __str__(self) -> str:
        return "[{code}] {field}: {message}".format(code=self.code, field=self.field, message=self.message)


def format_issues(issues: Iterable[ValidationIssue]) -> str:
    """把全部不合格项拼成一条可读错误。"""
    items = list(issues)
    if not items:
        return "厂商注册校验通过"
    codes = sorted({issue.code for issue in items})
    lines = [
        "厂商注册校验未通过，共 {n} 项问题，涉及 {m} 个厂商：".format(n=len(items), m=len(codes)),
    ]
    lines.extend("  - " + str(issue) for issue in items)
    lines.append("请修正上述厂商配置后重启；本次未启用任何不合格厂商。")
    return "\n".join(lines)


def _require_str(value: object, default: str = "") -> str:
    if value is None:
        return default
    if isinstance(value, str):
        return value
    return str(value)


def _unknown_field_message(fields: list[str], code: str) -> str:
    """构造未知/危险字段的拒绝信息。

    危险字段（api_key / base_url / token / secret ...）用「不得写入密钥或地址明文」，
    其余未知字段统一按「不允许的字段」提示；两种都直接抛 ConfigError。
    """
    dangerous = [f for f in fields if f.lower() in DANGEROUS_FIELDS]
    if dangerous:
        return "配置文件只允许写环境变量名，不得写入密钥或地址明文：{0}（厂商 {1}）".format(
            ", ".join(dangerous), code
        )
    return "配置文件出现不允许的字段：{0}（厂商 {1}）；只允许 {2}".format(
        ", ".join(fields), code, "/".join(PROVIDER_ALLOWED_FIELDS)
    )


def load_config(path: str | os.PathLike[str]) -> list[ProviderSpec]:
    """读取厂商配置文件并做结构层校验。"""
    file_path = Path(path)
    if not file_path.exists():
        raise ConfigError("厂商配置文件不存在: {0}".format(file_path))
    try:
        raw = yaml.safe_load(file_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        # 只报行号，绝不拼接异常原文：YAML 的 exc 会带回原文片段，
        # 其中可能包含 base_url 或密钥取值。
        mark = getattr(exc, "problem_mark", None)
        line_no = (mark.line + 1) if mark is not None else 0
        if line_no:
            raise ConfigError("厂商配置文件第 {0} 行附近语法不合法".format(line_no)) from None
        raise ConfigError("厂商配置文件语法不合法") from None
    if raw is None:
        raise ConfigError("厂商配置文件为空: {0}".format(file_path))
    if not isinstance(raw, Mapping):
        raise ConfigError("厂商配置文件顶层必须是映射")
    top_unknown = [k for k in raw.keys() if k not in TOP_LEVEL_ALLOWED_FIELDS]
    if top_unknown:
        raise ConfigError(
            "厂商配置文件顶层出现不允许的字段：{0}（顶层只允许 {1}）".format(
                ", ".join(sorted(str(x) for x in top_unknown)),
                "/".join(TOP_LEVEL_ALLOWED_FIELDS),
            )
        )
    entries = raw.get("providers")
    if entries is None:
        raise ConfigError("厂商配置文件缺少 providers 列表")
    if not isinstance(entries, list):
        raise ConfigError("providers 必须是列表")

    specs: list[ProviderSpec] = []
    seen: set[str] = set()
    for index, entry in enumerate(entries):
        if not isinstance(entry, Mapping):
            raise ConfigError("providers[{0}] 必须是映射".format(index))
        unknown = [k for k in entry.keys() if k not in PROVIDER_ALLOWED_FIELDS]
        if unknown:
            raise ConfigError(
                _unknown_field_message(sorted(str(x) for x in unknown), _require_str(entry.get("code", "")).strip() or "providers[{0}]".format(index))
            )
        code = _require_str(entry.get("code", "")).strip()
        if not code:
            raise ConfigError("providers[{0}] 缺少 code".format(index))
        if code in seen:
            raise ConfigError("providers[{0}] 的 code 重复: {1}".format(index, code))
        seen.add(code)
        raw_models = entry.get("models") or []
        if not isinstance(raw_models, list):
            raise ConfigError("厂商 {0} 的 models 必须是列表".format(code))
        models: list[ModelSpec] = []
        model_names: set[str] = set()
        for m_index, model in enumerate(raw_models):
            if isinstance(model, str):
                model = {"name": model}
            if not isinstance(model, Mapping):
                raise ConfigError("厂商 {0} 的 models[{1}] 必须是映射".format(code, m_index))
            model_unknown = [k for k in model.keys() if k not in MODEL_ALLOWED_FIELDS]
            if model_unknown:
                raise ConfigError(
                    "厂商 {0} 的 models[{1}] 出现不允许的字段：{2}（模型只允许 {3}）".format(
                        code, m_index, ", ".join(sorted(str(x) for x in model_unknown)),
                        "/".join(MODEL_ALLOWED_FIELDS),
                    )
                )
            name = _require_str(model.get("name", "")).strip()
            if not name:
                raise ConfigError("厂商 {0} 的 models[{1}] 缺少 name".format(code, m_index))
            if name in model_names:
                raise ConfigError("厂商 {0} 的模型名重复: {1}".format(code, name))
            model_names.add(name)
            models.append(
                ModelSpec(
                    name=name,
                    display_name=_require_str(model.get("display_name", "")).strip() or name,
                )
            )
        filing_no = entry.get("filing_no")
        specs.append(
            ProviderSpec(
                code=code,
                display_name=_require_str(entry.get("display_name", "")).strip() or code,
                base_url_env=_require_str(entry.get("base_url_env", "")).strip(),
                api_key_env=_require_str(entry.get("api_key_env", "")).strip(),
                filing_no=None if filing_no is None else _require_str(filing_no).strip(),
                models=tuple(models),
            )
        )
    return specs


def validate_providers(
    specs: Sequence[ProviderSpec],
    allowed_hosts: Sequence[AllowedHost],
    env: Mapping[str, str] | None = None,
) -> list[ValidationIssue]:
    """逐个厂商做启动校验，返回全部不合格项（空列表表示全部合格）。"""
    environ = os.environ if env is None else env
    issues: list[ValidationIssue] = []
    allowed_text = format_allowed_hosts(allowed_hosts)

    for spec in specs:
        # 备案编号：缺失、空串、纯空白都判不合格
        if not (spec.filing_no or "").strip():
            issues.append(
                ValidationIssue(
                    code=spec.code,
                    field="filing_no",
                    message="缺少生成式 AI 服务备案编号（filing_no 必填，不得为空）",
                )
            )

        if not spec.base_url_env:
            issues.append(
                ValidationIssue(
                    code=spec.code,
                    field="base_url_env",
                    message="配置缺少 base_url 环境变量名",
                )
            )
        else:
            base_url = (environ.get(spec.base_url_env) or "").strip()
            if not base_url:
                issues.append(
                    ValidationIssue(
                        code=spec.code,
                        field="base_url_env",
                        message="环境变量 {0} 未设置或为空，厂商无法启用".format(spec.base_url_env),
                    )
                )
            else:
                host = host_from_url(base_url)
                if not host:
                    issues.append(
                        ValidationIssue(
                            code=spec.code,
                            field="base_url_env",
                            message="环境变量 {0} 的取值不是合法地址，无法解析主机名".format(spec.base_url_env),
                        )
                    )
                elif not allowed_hosts:
                    issues.append(
                        ValidationIssue(
                            code=spec.code,
                            field="base_url_host",
                            message="GW_ALLOWED_HOSTS 为空，无法校验主机 {0}".format(host),
                        )
                    )
                elif not host_allowed(host, allowed_hosts):
                    issues.append(
                        ValidationIssue(
                            code=spec.code,
                            field="base_url_host",
                            message="主机 {0} 不在 GW_ALLOWED_HOSTS（当前白名单：{1}）内，厂商拒绝启用".format(host, allowed_text),
                        )
                    )

        if not spec.api_key_env:
            issues.append(
                ValidationIssue(
                    code=spec.code,
                    field="api_key_env",
                    message="配置缺少密钥环境变量名",
                )
            )
        else:
            api_key = (environ.get(spec.api_key_env) or "").strip()
            if not api_key:
                issues.append(
                    ValidationIssue(
                        code=spec.code,
                        field="api_key_env",
                        message="密钥环境变量 {0} 未设置或为空，厂商无法启用（不打印取值）".format(spec.api_key_env),
                    )
                )

    return issues


def validate_or_raise(
    specs: Sequence[ProviderSpec],
    allowed_hosts: Sequence[AllowedHost],
    env: Mapping[str, str] | None = None,
) -> None:
    """校验不通过就抛 StartupValidationError（供服务启动调用）。"""
    issues = validate_providers(specs, allowed_hosts, env=env)
    if issues:
        raise StartupValidationError(issues)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m gw.providers",
        description="厂商注册校验与幂等同步 CLI",
    )
    sub = parser.add_subparsers(dest="command")
    sync_parser = sub.add_parser("sync", help="把厂商配置幂等写入 gw_providers / gw_models")
    sync_parser.add_argument("--config", default=None, help="厂商配置文件路径，默认读环境变量 GW_PROVIDERS_CONFIG")
    sync_parser.add_argument("--dry-run", action="store_true", help="只做校验与打印计划，不写数据库")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI 入口。校验失败返回非零退出码。"""
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.command != "sync":
        parser.print_help(sys.stderr)
        return EXIT_CONFIG_ERROR

    from gw.settings import get_settings  # 延迟导入，避免 CLI 与库互相牵扯

    settings = get_settings()
    config_path = args.config or settings.config_path
    try:
        specs = load_config(config_path)
    except ConfigError as exc:
        sys.stderr.write("厂商配置读取失败: {0}\n".format(exc))
        return EXIT_CONFIG_ERROR

    from gw.sync import run_sync

    return run_sync(
        specs=specs,
        allowed_hosts=settings.allowed_hosts,
        config_path=config_path,
        database_url=settings.database_url,
        org_id=settings.org_id,
        site_id=settings.site_id,
        dry_run=bool(args.dry_run),
        schema=settings.db_schema,
    )


if __name__ == "__main__":
    sys.exit(main())
