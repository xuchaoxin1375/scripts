"""API 域名商适配层。

- ``base``：适配器公共契约与数据结构；
- ``engine``：与具体域名商无关的批量 NS 更新与 DNSSEC 检查/关闭逻辑；
- ``registry``：适配器发现、配置解析与实例构建；
- ``providers``：各域名商实现（Spaceship、Hostinger、NameSilo、OpenProvider、Ultahost、Wix）。
"""

from __future__ import annotations

from .base import (
    RegistrarAuthError,
    RegistrarConfigError,
    RegistrarConnectionError,
    RegistrarDnssecResult,
    RegistrarDnssecSnapshot,
    RegistrarDomain,
    RegistrarError,
    RegistrarProvider,
    RegistrarRateLimitError,
    RegistrarUpdateResult,
    normalize_nameservers,
    validate_nameservers,
)
from .engine import DnssecSummary, NsUpdateSummary, process_dnssec, update_nameservers

__all__ = [
    "DnssecSummary",
    "NsUpdateSummary",
    "RegistrarAuthError",
    "RegistrarConfigError",
    "RegistrarConnectionError",
    "RegistrarDnssecResult",
    "RegistrarDnssecSnapshot",
    "RegistrarDomain",
    "RegistrarError",
    "RegistrarProvider",
    "RegistrarRateLimitError",
    "RegistrarUpdateResult",
    "normalize_nameservers",
    "process_dnssec",
    "update_nameservers",
    "validate_nameservers",
]
