"""域名商 CLI 选项解析辅助。"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path

from ..errors import ConfigError
from .base import validate_proxy_url
from .registry import RegistrarSpec

_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_-]*$")
PROVIDER_PROXY_ENV: dict[str, str] = {"ultahost": "ULTAHOST_PROXY"}


def _parse_pair(value: str, *, label: str, allow_empty_value: bool = False) -> tuple[str, str]:
    text = str(value or "").strip()
    if "=" not in text:
        raise ConfigError(f"{label} 需要 NAME=VALUE 形式：{value!r}")
    name, raw = text.split("=", 1)
    key = name.strip().lower()
    if not _NAME_PATTERN.fullmatch(key):
        raise ConfigError(f"{label} 的域名商标识不合法：{name!r}")
    val = raw.strip()
    if not val and not allow_empty_value:
        raise ConfigError(f"{label} 的取值不能为空：{value!r}")
    return key, val


def parse_registrar_config_args(
    values: Sequence[str],
) -> dict[str, Path]:
    """解析可重复的 ``--registrar-config NAME=PATH``。"""
    result: dict[str, Path] = {}
    for value in values or ():
        key, raw_path = _parse_pair(value, label="--registrar-config")
        path = Path(raw_path).expanduser()
        if not path.exists():
            raise ConfigError(f"--registrar-config {key} 指定的文件不存在：{path}")
        if key in result and result[key] != path:
            raise ConfigError(f"--registrar-config 重复指定域名商 {key}")
        result[key] = path
    return result


def parse_registrar_account_args(
    values: Sequence[str],
) -> dict[str, str]:
    """解析可重复的 ``--registrar-account NAME=ACCOUNT``。"""
    result: dict[str, str] = {}
    for value in values or ():
        key, account = _parse_pair(
            value, label="--registrar-account", allow_empty_value=True
        )
        if key in result and result[key] != account:
            raise ConfigError(f"--registrar-account 重复指定域名商 {key}")
        result[key] = account
    return result


def parse_registrar_proxy_args(
    values: Sequence[str],
) -> dict[str, str]:
    """解析可重复的 ``--registrar-proxy NAME=URL``。"""
    result: dict[str, str] = {}
    for value in values or ():
        key, raw_url = _parse_pair(value, label="--registrar-proxy")
        url = validate_proxy_url(
            raw_url, label=f"--registrar-proxy {key}", error_type=ConfigError
        )
        if key in result and result[key] != url:
            raise ConfigError(f"--registrar-proxy 重复指定域名商 {key}")
        result[key] = url
    return result


def specs_from_options(
    *,
    registrar_configs: Mapping[str, str | Path] | None = None,
    registrar_accounts: Mapping[str, str] | None = None,
    spaceship_config: str | Path | None = None,
    spaceship_account: str = "",
) -> list[RegistrarSpec]:
    """把 CLI/选项字段合并为域名商配置列表。"""
    configs: dict[str, Path] = {}
    for name, path in (registrar_configs or {}).items():
        key = str(name).strip().lower()
        if not _NAME_PATTERN.fullmatch(key):
            raise ConfigError(f"域名商标识不合法：{name!r}")
        configs[key] = Path(str(path)).expanduser()
    accounts: dict[str, str] = {}
    for name, account in (registrar_accounts or {}).items():
        key = str(name).strip().lower()
        if not _NAME_PATTERN.fullmatch(key):
            raise ConfigError(f"域名商标识不合法：{name!r}")
        accounts[key] = str(account or "").strip()

    if spaceship_config not in (None, ""):
        configs.setdefault("spaceship", Path(str(spaceship_config)).expanduser())
    if spaceship_account and not accounts.get("spaceship"):
        accounts["spaceship"] = str(spaceship_account).strip()

    specs: list[RegistrarSpec] = []
    for name, path in configs.items():
        specs.append(RegistrarSpec(name, path, accounts.get(name, "")))
    for name, account in accounts.items():
        if name not in configs:
            specs.append(RegistrarSpec(name, None, account))
    return specs
