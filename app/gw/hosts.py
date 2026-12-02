"""GW_ALLOWED_HOSTS 白名单的解析与主机名匹配。

白名单有两种写法，语义不同：
- 精确域名 example.com：只放行主机名恰好等于 example.com 的厂商；
- 点号前缀形式 .example.com：放行 example.com 本身及其全部子域。

关键约束（对应提案「本单专有的坑」）：
绝不做后缀模糊匹配。只写 allowed.example.com 时，evil-allowed.example.com
绝不会被放行——它既不等于 allowed.example.com，也不是它的子域（分隔符是短横线而非点）。
要让子域可用，必须显式写成点号前缀形式。

主机名比较前统一转小写并去掉末尾的点；端口、协议、路径与查询串不参与比较。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Sequence
from urllib.parse import urlsplit

SEPARATORS = re.compile(r"[,;\s]+")


@dataclass(frozen=True)
class AllowedHost:
    """白名单里的一项。"""

    value: str
    """归一化后的域名（不含前导点）。"""

    subdomain_form: bool
    """是否用点号前缀写法声明；为真时表示「本域及其全部子域」。"""

    @property
    def raw(self) -> str:
        return ("." + self.value) if self.subdomain_form else self.value


def normalize_host(host: str | None) -> str:
    """归一化主机名：去空白、转小写、去末尾点。"""
    value = (host or "").strip().lower()
    if value.endswith("."):
        value = value.rstrip(".")
    return value


def host_from_url(url: str | None) -> str:
    """从 base_url 里取主机名，忽略协议、端口、路径与查询串。"""
    raw = (url or "").strip()
    if not raw:
        return ""
    candidate = raw if "://" in raw else "//" + raw
    try:
        host = urlsplit(candidate).hostname or ""
    except ValueError:
        return ""
    return normalize_host(host)


def parse_allowed_hosts(raw: str | Sequence[str] | None) -> list[AllowedHost]:
    """解析 GW_ALLOWED_HOSTS 环境变量（逗号/分号/空白分隔）。"""
    if raw is None:
        items: list[str] = []
    elif isinstance(raw, str):
        items = SEPARATORS.split(raw.strip())
    else:
        items = [str(item) for item in raw]
    out: list[AllowedHost] = []
    for item in items:
        text = (item or "").strip()
        if not text:
            continue
        subdomain_form = text.startswith(".")
        value = normalize_host(text.lstrip("."))
        if not value:
            continue
        out.append(AllowedHost(value=value, subdomain_form=subdomain_form))
    return out


def host_allowed(host: str | None, allowed: Iterable[AllowedHost]) -> bool:
    """判断主机名是否在白名单内。

规则：
- 精确域名项：主机名必须完全相等；
- 点号前缀项：主机名等于该项，或是以「.」为分隔符的子域；
- 任何情况下都不做裸后缀匹配，所以 allowed.example.com 不会放行
  evil-allowed.example.com。
    """
    target = normalize_host(host)
    if not target:
        return False
    for entry in allowed:
        if target == entry.value:
            return True
        if entry.subdomain_form and target.endswith("." + entry.value):
            return True
    return False


def format_allowed_hosts(allowed: Sequence[AllowedHost]) -> str:
    """用于错误信息的白名单可读形式。"""
    if not allowed:
        return "(空)"
    return ", ".join(entry.raw for entry in allowed)
