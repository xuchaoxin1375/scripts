"""统一部署默认参数配置（deploy_defaults.json）。

只收敛日常高频、非敏感的部署默认值；账号密钥仍保留在各自的配置文件中。
读取优先级（高到低）：

1. 命令行显式参数；
2. 环境变量（保持既有行为，例如 ``ULTAHOST_PROXY``、``SERVER_ADMIN_ID``）；
3. 部署默认参数 JSON（``--defaults`` 或 ``deploy_configs/deploy_defaults.json``）；
4. 现有 ``cf_config.json`` 与内置默认值。

默认参数文件可省略，也可写入 ``deploy_configs/deploy_defaults.json``。
可选字段允许留空（``""``、``null`` 或纯空白）：按未配置处理并收集警告，
不覆盖命令行、环境变量、自动发现或内置默认值；``deploy.cf_account``
显式留空表示不提供默认 CF 账号，供主表 ``cf_account`` 列逐行指定。

相对路径按部署默认参数文件所在目录解析。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .email_prefixes import normalize_email_prefixes
from .errors import ConfigError
from .paths import deploy_configs_dir, run_stamp
from .php_version import normalize_php_version
from .registrars.base import validate_proxy_url
from .registrars.options import (
    PROVIDER_PROXY_ENV,
    parse_registrar_account_args,
    parse_registrar_config_args,
    parse_registrar_proxy_args,
)
from .text_codec import TextDecodeError, decode_text_bytes

PROFILE_FILENAME = "deploy_defaults.json"
PROFILE_VERSION = 1

_TOP_LEVEL_KEYS = {
    "version",
    "table",
    "paths",
    "deploy",
    "local",
    "cloudflare",
    "registrars",
    "output",
}
_LOCAL_PATH_KEYS = (
    "templates_dir",
    "sites_dir",
    "sql_dir",
    "csv_dir",
    "output_dir",
    "nginx_home",
    "nginx_conf_dir",
    "nginx_vhosts_dir",
    "nginx_conf",
    "nginx_config_template",
    "nginx_vhost_template",
    "nginx_htaccess_template",
    "xp_cgi_path",
    "php_cgi_path",
    "hosts_file",
    "robots_template",
)
_LOCAL_STRING_KEYS = (
    "db_host",
    "db_user",
    "mysql_bin",
    "mysqldump_bin",
    "nginx_exe",
    "site_image_dir_relative",
)
_LOCAL_INT_KEYS = ("db_port", "cgi_port", "threads", "compression_level")
_PATH_KEYS = (
    "table_config",
    "ns_table",
    "routes_map",
    "server_config",
    "cf_config",
    "cf_defaults",
    "spaceship_config",
    "team_json",
    "ledger",
)
_DEPLOY_KEYS = {
    "cf_account",
    "workers",
    "cf_workers",
    "ss_workers",
    "bt_workers",
    "activation_workers",
    "bt_interval",
    "cf_rate_interval",
    "retry_gap",
    "max_retries",
    "wait_basic",
    "progress_interval",
    "wait_log_interval",
    "trigger_check",
    "php_version",
    "sites_home",
    "remote_site_table",
    "scheme",
    "reverse_mode",
    "admin_id",
    "reverse_nginx_conf_dir",
}
_CLOUDFLARE_KEYS = {
    "ssl_mode",
    "security_mode",
    "default_forward_email",
    "default_email_prefixes",
    "optimize",
    "proxied",
    "record_type",
    "ttl",
    "include_wildcard",
}
_REGISTRAR_KEYS = {"config", "account", "proxy"}
_OUTPUT_KEYS = {"results_dir", "log_dir"}
_PROVIDER_NAME = re.compile(r"^[a-z][a-z0-9_-]*$")
_SSL_MODES = {"flexible", "full", "strict", "off"}


@dataclass
class DeployDefaults:
    """加载后的部署默认参数；``source`` 为 ``explicit``、``auto`` 或 ``none``。"""

    path: Path | None = None
    source: str = "none"
    scalar: dict[str, Any] = field(default_factory=dict)
    registrar_configs: dict[str, str] = field(default_factory=dict)
    registrar_accounts: dict[str, str] = field(default_factory=dict)
    registrar_proxies: dict[str, str] = field(default_factory=dict)
    local: dict[str, Any] = field(default_factory=dict)
    results_dir: str = ""
    log_dir: str = ""
    warnings: list[str] = field(default_factory=list)

    @property
    def loaded(self) -> bool:
        return self.path is not None


def resolve_deploy_defaults_path(
    explicit: str | Path | None = None,
) -> Path | None:
    """解析部署默认参数文件：显式路径必须存在，否则自动发现 deploy_configs 下的文件。"""
    if explicit not in (None, ""):
        path = Path(str(explicit)).expanduser()
        if not path.exists():
            raise ConfigError(f"部署默认参数文件不存在：{path}")
        if path.suffix.lower() != ".json":
            raise ConfigError(f"部署默认参数必须是 JSON 文件：{path}")
        return path
    candidate = deploy_configs_dir() / PROFILE_FILENAME
    return candidate if candidate.exists() else None


def _is_blank(value: Any) -> bool:
    """JSON 中的 null、空字符串或纯空白字符串都视为“留空”。"""
    return value is None or (isinstance(value, str) and not value.strip())


def _warn_empty(
    warnings: list[str],
    path: Path,
    key: str,
    behavior: str = "已按未配置处理（使用命令行参数、环境变量或内置默认/自动发现）。",
) -> None:
    warnings.append(f"{path} 的 {key} 为空，{behavior}")


def _optional_mapping(
    raw: Any, path: Path, key: str, warnings: list[str]
) -> dict[str, Any] | None:
    """可省略的分组；null 视为留空并给出警告，非对象仍按格式错误处理。"""
    if raw is None:
        warnings.append(f"{path} 的 {key} 为空，已忽略该分组。")
        return None
    return _require_mapping(raw, path, key)


def _fail(path: Path, key: str, message: str) -> None:
    location = f"{path} 的 {key}" if key else str(path)
    raise ConfigError(f"部署默认参数无效（{location}）：{message}")


def _require_mapping(
    value: Any, path: Path, key: str
) -> dict[str, Any]:
    if not isinstance(value, dict):
        _fail(path, key, "必须是 JSON 对象。")
    return value


def _require_str(
    value: Any,
    path: Path,
    key: str,
    *,
    allow_empty: bool = False,
) -> str:
    if not isinstance(value, str):
        _fail(path, key, "必须是字符串。")
    text = value.strip()
    if not text and not allow_empty:
        _fail(path, key, "不能为空字符串。")
    return text


def _require_bool(value: Any, path: Path, key: str) -> bool:
    if not isinstance(value, bool):
        _fail(path, key, "必须是 true 或 false。")
    return value


def _require_int(
    value: Any,
    path: Path,
    key: str,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        _fail(path, key, "必须是整数。")
    if minimum is not None and value < minimum:
        _fail(path, key, f"必须大于等于 {minimum}。")
    if maximum is not None and value > maximum:
        _fail(path, key, f"必须小于等于 {maximum}。")
    return value


def _require_number(
    value: Any,
    path: Path,
    key: str,
    *,
    minimum: float | None = None,
    exclusive_minimum: bool = False,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _fail(path, key, "必须是数字。")
    number = float(value)
    if minimum is not None:
        if exclusive_minimum and number <= minimum:
            _fail(path, key, f"必须大于 {minimum:g}。")
        if not exclusive_minimum and number < minimum:
            _fail(path, key, f"必须大于等于 {minimum:g}。")
    return number


def _require_enum(
    value: Any,
    path: Path,
    key: str,
    allowed: set[str],
) -> str:
    text = _require_str(value, path, key).lower()
    if text not in allowed:
        _fail(path, key, f"必须是 {'、'.join(sorted(allowed))} 之一。")
    return text


def _resolve_path_value(value: Any, path: Path, key: str, base_dir: Path) -> str:
    text = _require_str(value, path, key)
    candidate = Path(text).expanduser()
    if not candidate.is_absolute():
        candidate = base_dir / candidate
    # 只做绝对化与 .. 归一化，不跟随 junction/符号链接，保持与目录发现一致的展示路径。
    return os.path.abspath(candidate)


def _parse_deploy_section(
    raw: Any,
    path: Path,
    scalar: dict[str, Any],
    warnings: list[str],
) -> None:
    section = _optional_mapping(raw, path, "deploy", warnings)
    if section is None:
        return
    unknown = sorted(set(section) - _DEPLOY_KEYS)
    if unknown:
        _fail(path, f"deploy.{unknown[0]}", "未知配置项。")
    for key, value in section.items():
        label = f"deploy.{key}"
        if key == "cf_account":
            if _is_blank(value):
                scalar["cf_account"] = ""
                warnings.append(
                    f"{path} 的 deploy.cf_account 为空：不设置默认 Cloudflare 账号"
                    "（完整部署/CF 写阶段不回退 account1）；若主表存在未填写 "
                    "cf_account（CF账号）列的行，请通过 --cf-account 指定默认账号。"
                )
            else:
                scalar["cf_account"] = _require_str(value, path, label)
            continue
        if key == "scheme":
            text = (
                ""
                if value is None
                else _require_str(value, path, label, allow_empty=True)
            ).lower()
            if text in {"", "none"}:
                scalar["scheme"] = ""
            elif text in {"auto", "http", "https"}:
                scalar["scheme"] = text
            else:
                _fail(path, label, "必须是 auto、http、https、none 或空字符串。")
            continue
        if key in {"admin_id", "reverse_nginx_conf_dir"}:
            scalar[key] = (
                ""
                if value is None
                else _require_str(value, path, label, allow_empty=True)
            )
            continue
        if _is_blank(value):
            _warn_empty(warnings, path, label)
            continue
        if key in {
            "workers",
            "cf_workers",
            "ss_workers",
            "bt_workers",
            "activation_workers",
        }:
            scalar[key] = _require_int(
                value, path, label, minimum=1, maximum=20
            )
        elif key in {
            "bt_interval",
            "cf_rate_interval",
            "wait_basic",
            "progress_interval",
            "wait_log_interval",
        }:
            scalar[key] = _require_number(
                value, path, label, minimum=0.0
            )
        elif key == "retry_gap":
            scalar[key] = _require_number(
                value, path, label, minimum=0.0, exclusive_minimum=True
            )
        elif key == "max_retries":
            scalar[key] = _require_int(value, path, label, minimum=0)
        elif key == "trigger_check":
            scalar[key] = _require_bool(value, path, label)
        elif key == "php_version":
            text = _require_str(value, path, label)
            try:
                scalar[key] = normalize_php_version(text)
            except ValueError as exc:
                _fail(path, label, str(exc))
        elif key in {"sites_home", "remote_site_table"}:
            scalar[key] = _require_str(value, path, label)
        elif key == "reverse_mode":
            scalar["reverse_mode"] = _require_enum(
                value, path, label, {"base", "tenants"}
            )


def _parse_local_section(
    raw: Any, path: Path, base_dir: Path, defaults: DeployDefaults
) -> None:
    section = _optional_mapping(raw, path, "local", defaults.warnings)
    if section is None:
        return
    unknown = sorted(
        set(section)
        - set(_LOCAL_PATH_KEYS)
        - set(_LOCAL_STRING_KEYS)
        - set(_LOCAL_INT_KEYS)
        - {"archive_mode"}
    )
    if unknown:
        _fail(path, f"local.{unknown[0]}", "未知配置项。")
    for key, value in section.items():
        label = f"local.{key}"
        if _is_blank(value):
            if key != "site_image_dir_relative":
                _warn_empty(defaults.warnings, path, label)
            continue
        if key in _LOCAL_PATH_KEYS:
            defaults.local[key] = _resolve_path_value(
                value, path, label, base_dir
            )
        elif key in _LOCAL_STRING_KEYS:
            defaults.local[key] = _require_str(value, path, label)
        elif key == "archive_mode":
            defaults.local[key] = _require_enum(
                value, path, label, {"zip", "7z", "tar", "lz4", "zstd"}
            )
        elif key == "db_port":
            defaults.local[key] = _require_int(
                value, path, label, minimum=1, maximum=65535
            )
        elif key == "cgi_port":
            defaults.local[key] = _require_int(
                value, path, label, minimum=0, maximum=65535
            )
        elif key == "threads":
            defaults.local[key] = _require_int(
                value, path, label, minimum=1, maximum=128
            )
        elif key == "compression_level":
            defaults.local[key] = _require_int(
                value, path, label, minimum=1, maximum=22
            )


def _parse_cloudflare_section(
    raw: Any,
    path: Path,
    scalar: dict[str, Any],
    warnings: list[str],
) -> None:
    section = _optional_mapping(raw, path, "cloudflare", warnings)
    if section is None:
        return
    unknown = sorted(set(section) - _CLOUDFLARE_KEYS)
    if unknown:
        _fail(path, f"cloudflare.{unknown[0]}", "未知配置项。")
    for key, value in section.items():
        label = f"cloudflare.{key}"
        if _is_blank(value):
            _warn_empty(warnings, path, label)
            continue
        if key == "ssl_mode":
            scalar["ssl_mode"] = _require_enum(
                value, path, label, _SSL_MODES
            )
        elif key == "security_mode":
            number = _require_int(value, path, label)
            if number not in (0, 1):
                _fail(path, label, "只能是 0 或 1。")
            scalar["security"] = bool(number)
        elif key == "default_forward_email":
            scalar["forward_email"] = _require_str(value, path, label)
        elif key == "default_email_prefixes":
            try:
                scalar["default_email_prefixes"] = normalize_email_prefixes(
                    _require_str(value, path, label)
                )
            except ValueError as exc:
                _fail(path, label, str(exc))
        elif key in {"optimize", "proxied", "include_wildcard"}:
            scalar[key] = _require_bool(value, path, label)
        elif key == "record_type":
            text = _require_str(value, path, label)
            upper = text.upper()
            if upper not in {"A", "AAAA"} and text.lower() != "auto":
                _fail(path, label, "只能是 auto、A 或 AAAA。")
            scalar["record_type"] = "auto" if text.lower() == "auto" else upper
        elif key == "ttl":
            scalar["ttl"] = _require_int(value, path, label, minimum=1)


def _parse_registrars_section(
    raw: Any, path: Path, base_dir: Path, defaults: DeployDefaults
) -> None:
    section = _optional_mapping(raw, path, "registrars", defaults.warnings)
    if section is None:
        return
    for raw_name, entry_raw in section.items():
        name = str(raw_name).strip().lower()
        if not _PROVIDER_NAME.fullmatch(name):
            _fail(path, f"registrars.{raw_name}", "域名商标识不合法。")
        entry_key = f"registrars.{name}"
        if _is_blank(entry_raw):
            defaults.warnings.append(
                f"{path} 的 {entry_key} 为空，已忽略该域名商配置。"
            )
            continue
        entry = _require_mapping(entry_raw, path, entry_key)
        unknown = sorted(set(entry) - _REGISTRAR_KEYS)
        if unknown:
            _fail(path, f"{entry_key}.{unknown[0]}", "未知配置项。")
        if "config" in entry:
            label = f"{entry_key}.config"
            if _is_blank(entry["config"]):
                _warn_empty(defaults.warnings, path, label)
            else:
                defaults.registrar_configs[name] = _resolve_path_value(
                    entry["config"], path, label, base_dir
                )
        if "account" in entry:
            label = f"{entry_key}.account"
            if _is_blank(entry["account"]):
                _warn_empty(defaults.warnings, path, label)
            else:
                defaults.registrar_accounts[name] = _require_str(
                    entry["account"], path, label
                )
        if "proxy" in entry:
            label = f"{entry_key}.proxy"
            if _is_blank(entry["proxy"]):
                _warn_empty(defaults.warnings, path, label)
                continue
            raw_proxy = _require_str(entry["proxy"], path, label)
            try:
                url = validate_proxy_url(
                    raw_proxy,
                    label=label,
                    error_type=ConfigError,
                )
            except ConfigError as exc:
                raise ConfigError(
                    f"部署默认参数无效（{path} 的 {label}）：{exc}"
                ) from exc
            defaults.registrar_proxies[name] = url


def load_deploy_defaults(
    explicit: str | Path | None = None,
    *,
    disabled: bool = False,
) -> DeployDefaults:
    """加载并校验统一部署默认参数文件。"""
    if disabled:
        if explicit not in (None, ""):
            raise ConfigError("--defaults 不能与 --no-defaults 同时使用。")
        return DeployDefaults()
    path = resolve_deploy_defaults_path(explicit)
    if path is None:
        return DeployDefaults()
    source = "explicit" if explicit not in (None, "") else "auto"
    try:
        raw = json.loads(decode_text_bytes(path.read_bytes()).text)
    except (OSError, TextDecodeError, json.JSONDecodeError) as exc:
        raise ConfigError(f"读取部署默认参数失败：{path}（{exc}）") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"部署默认参数顶层必须是 JSON 对象：{path}")
    unknown = sorted(set(raw) - _TOP_LEVEL_KEYS)
    if unknown:
        _fail(path, unknown[0], "未知配置项。")
    version = raw.get("version", PROFILE_VERSION)
    if isinstance(version, bool) or not isinstance(version, int):
        _fail(path, "version", "必须是整数。")
    if version != PROFILE_VERSION:
        _fail(
            path,
            "version",
            f"不支持的版本 {version}；当前仅支持 {PROFILE_VERSION}。",
        )

    base_dir = path.parent
    defaults = DeployDefaults(path=path, source=source)
    scalar = defaults.scalar
    warnings = defaults.warnings
    if "table" in raw:
        if _is_blank(raw["table"]):
            _warn_empty(warnings, path, "table")
        else:
            scalar["table"] = _resolve_path_value(
                raw["table"], path, "table", base_dir
            )
    if "paths" in raw:
        section = _optional_mapping(raw["paths"], path, "paths", warnings)
        if section is not None:
            unknown = sorted(set(section) - set(_PATH_KEYS))
            if unknown:
                _fail(path, f"paths.{unknown[0]}", "未知配置项。")
            for key, value in section.items():
                label = f"paths.{key}"
                if _is_blank(value):
                    _warn_empty(warnings, path, label)
                    continue
                scalar[key] = _resolve_path_value(
                    value, path, label, base_dir
                )
    if "deploy" in raw:
        _parse_deploy_section(raw["deploy"], path, scalar, warnings)
    if "local" in raw:
        _parse_local_section(raw["local"], path, base_dir, defaults)
    if "cloudflare" in raw:
        _parse_cloudflare_section(raw["cloudflare"], path, scalar, warnings)
    if "registrars" in raw:
        _parse_registrars_section(
            raw["registrars"], path, base_dir, defaults
        )
    if "output" in raw:
        section = _optional_mapping(raw["output"], path, "output", warnings)
        if section is not None:
            unknown = sorted(set(section) - _OUTPUT_KEYS)
            if unknown:
                _fail(path, f"output.{unknown[0]}", "未知配置项。")
            if "results_dir" in section:
                if _is_blank(section["results_dir"]):
                    _warn_empty(warnings, path, "output.results_dir")
                else:
                    defaults.results_dir = _resolve_path_value(
                        section["results_dir"],
                        path,
                        "output.results_dir",
                        base_dir,
                    )
            if "log_dir" in section:
                if _is_blank(section["log_dir"]):
                    _warn_empty(warnings, path, "output.log_dir")
                else:
                    defaults.log_dir = _resolve_path_value(
                        section["log_dir"],
                        path,
                        "output.log_dir",
                        base_dir,
                    )
    return defaults


def add_defaults_arguments(parser: argparse.ArgumentParser) -> None:
    """为 CLI 帮助添加统一部署默认参数开关（参数会被 main 预提取）。"""
    parser.add_argument(
        "--defaults",
        metavar="PATH",
        default="",
        help=(
            "统一部署默认参数 JSON；默认自动查找 deploy_configs/deploy_defaults.json；"
            "显式指定时必须存在，相对路径按该文件所在目录解析；可选字段可留空（按未配置回退并警告）。"
        ),
    )
    parser.add_argument(
        "--no-defaults",
        action="store_true",
        help="忽略自动发现的部署默认参数 JSON（命令行与环境变量仍生效）。",
    )


def _iter_parser_actions(parser: argparse.ArgumentParser):
    for action in parser._actions:  # type: ignore[attr-defined]
        yield action
        if isinstance(action, argparse._SubParsersAction):
            for subparser in action.choices.values():
                yield from _iter_parser_actions(subparser)


def apply_parser_defaults(
    parser: argparse.ArgumentParser, profile: DeployDefaults
) -> None:
    """把部署默认参数写入 argparse 动作默认值；命令行显式参数仍优先。"""
    if not profile.scalar:
        return
    env_admin_id = os.environ.get("SERVER_ADMIN_ID", "").strip()
    env_team_json = os.environ.get("WP_TEAM_JSON", "").strip()
    for action in _iter_parser_actions(parser):
        dest = getattr(action, "dest", None)
        if not dest or dest not in profile.scalar:
            continue
        if dest == "admin_id" and env_admin_id:
            continue
        if dest == "team_json" and env_team_json:
            continue
        action.default = profile.scalar[dest]
        if dest == "table" and getattr(action, "required", False):
            action.required = False


def attach_to_args(
    args: argparse.Namespace,
    profile: DeployDefaults,
    *,
    program: str = "wp_site_deploy",
) -> None:
    """把无法直接作为 argparse 默认值的部署配置挂到参数对象上。"""
    args._deploy_defaults = profile
    args._defaults_registrar_configs = dict(profile.registrar_configs)
    args._defaults_registrar_accounts = dict(profile.registrar_accounts)
    args._defaults_registrar_proxies = dict(profile.registrar_proxies)
    args._defaults_results_dir = profile.results_dir
    if profile.log_dir and not str(getattr(args, "log_file", "") or "").strip():
        log_dir = Path(profile.log_dir)
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ConfigError(f"无法创建部署日志目录：{log_dir}（{exc}）") from exc
        args.log_file = str(log_dir / f"{program}-{run_stamp()}.log")


def extract_defaults_arguments(
    argv: Sequence[str] | None,
) -> tuple[list[str], str | None, bool]:
    """从任意位置提取 ``--defaults``/``--no-defaults``，返回其余参数。"""
    items = list(sys.argv[1:] if argv is None else argv)
    remaining: list[str] = []
    explicit: str | None = None
    disabled = False
    index = 0
    while index < len(items):
        token = items[index]
        if token == "--defaults":
            if index + 1 >= len(items):
                raise ConfigError("--defaults 需要一个 JSON 文件路径。")
            value = items[index + 1]
            index += 2
            if explicit not in (None, "") and explicit != value:
                raise ConfigError("--defaults 重复指定了不同的文件。")
            explicit = value
            continue
        if token.startswith("--defaults="):
            value = token.split("=", 1)[1].strip()
            index += 1
            if not value:
                raise ConfigError("--defaults 需要一个 JSON 文件路径。")
            if explicit not in (None, "") and explicit != value:
                raise ConfigError("--defaults 重复指定了不同的文件。")
            explicit = value
            continue
        if token == "--no-defaults":
            disabled = True
            index += 1
            continue
        remaining.append(token)
        index += 1
    if disabled and explicit not in (None, ""):
        raise ConfigError("--defaults 不能与 --no-defaults 同时使用。")
    return remaining, explicit, disabled


def _argv_has_forward_email_option(argv: Sequence[str]) -> bool:
    return any(
        token == "--forward-email" or token.startswith("--forward-email=")
        for token in argv
    )


def parse_args_with_defaults(
    parser: argparse.ArgumentParser,
    argv: Sequence[str] | None = None,
    *,
    program: str = "wp_site_deploy",
) -> tuple[argparse.Namespace, DeployDefaults]:
    """统一解析入口：提取参数、加载默认值、应用默认值并解析命令行。"""
    remaining, explicit, disabled = extract_defaults_arguments(argv)
    profile = load_deploy_defaults(explicit, disabled=disabled)
    apply_parser_defaults(parser, profile)
    args = parser.parse_args(remaining)
    attach_to_args(args, profile, program=program)
    args._cli_forward_email_explicit = _argv_has_forward_email_option(
        remaining
    )
    return args, profile


def effective_forward_email(args: argparse.Namespace) -> tuple[str, str]:
    """返回 (命令行显式覆盖, 旧全局默认兜底)。

    命令行 ``--forward-email`` 是整批显式覆盖；部署默认参数
    ``cloudflare.default_forward_email`` 只作为账号无注册邮箱时的旧全局兜底。
    """
    value = str(getattr(args, "forward_email", "") or "").strip()
    if not value:
        return "", ""
    profile = getattr(args, "_deploy_defaults", None)
    profile_value = ""
    if profile is not None:
        profile_value = str(profile.scalar.get("forward_email", "") or "").strip()
    if getattr(args, "_cli_forward_email_explicit", False):
        return value, ""
    if profile_value and value == profile_value:
        return "", value
    return value, ""


def effective_default_email_prefixes(args: argparse.Namespace) -> str:
    """返回部署默认参数中的邮箱前缀白名单默认值（未配置则为空）。"""
    profile = getattr(args, "_deploy_defaults", None)
    if profile is None:
        return ""
    return str(profile.scalar.get("default_email_prefixes", "") or "")


def effective_registrar_options(
    args: argparse.Namespace,
) -> tuple[dict[str, Path], dict[str, str], dict[str, str]]:
    """合并命令行、环境变量与部署默认参数中的域名商配置/账号/代理。

    代理优先级：命令行 ``--registrar-proxy``/``--ultahost-proxy`` >
    provider 专用环境变量（如 ``ULTAHOST_PROXY``）> 部署默认参数。
    """
    cli_configs = parse_registrar_config_args(
        getattr(args, "registrar_config", []) or []
    )
    cli_accounts = parse_registrar_account_args(
        getattr(args, "registrar_account", []) or []
    )
    cli_proxies = parse_registrar_proxy_args(
        getattr(args, "registrar_proxy", []) or []
    )
    ultahost_proxy = str(getattr(args, "ultahost_proxy", "") or "").strip()
    if ultahost_proxy:
        cli_proxies["ultahost"] = validate_proxy_url(
            ultahost_proxy,
            label="--ultahost-proxy",
            error_type=ConfigError,
        )
    profile_configs = {
        str(name).strip().lower(): Path(str(path)).expanduser()
        for name, path in dict(
            getattr(args, "_defaults_registrar_configs", {}) or {}
        ).items()
    }
    env_spaceship = os.environ.get("SP_CONFIG_PATH", "").strip()
    if env_spaceship and "spaceship" not in cli_configs:
        profile_configs.pop("spaceship", None)
        env_path = Path(env_spaceship).expanduser()
        if not env_path.exists():
            raise ConfigError(
                f"SP_CONFIG_PATH 指向的 Spaceship 配置不存在：{env_path}"
            )
        profile_configs["spaceship"] = env_path
    profile_accounts = {
        str(name).strip().lower(): str(account or "").strip()
        for name, account in dict(
            getattr(args, "_defaults_registrar_accounts", {}) or {}
        ).items()
    }
    profile_proxies = {
        str(name).strip().lower(): str(url or "").strip()
        for name, url in dict(
            getattr(args, "_defaults_registrar_proxies", {}) or {}
        ).items()
        if str(url or "").strip()
    }
    configs: dict[str, Path] = {**profile_configs, **cli_configs}
    accounts: dict[str, str] = {**profile_accounts, **cli_accounts}
    proxies: dict[str, str] = {**profile_proxies, **cli_proxies}
    for name, env_name in PROVIDER_PROXY_ENV.items():
        if name in cli_proxies:
            continue
        if os.environ.get(env_name, "").strip():
            # 保留 provider 原有的环境变量读取与校验语义。
            proxies.pop(name, None)
    return configs, accounts, proxies


def defaults_log_target(profile: DeployDefaults) -> str:
    """返回便于日志输出的部署默认参数来源描述。"""
    if not profile.loaded:
        return "(未加载)"
    label = "显式指定" if profile.source == "explicit" else "自动发现"
    return f"{profile.path}（{label}）"


def log_profile_warnings(profile: DeployDefaults, logger: Any) -> None:
    """把加载部署默认参数时收集的空值/兼容性警告写入日志。"""
    for message in profile.warnings:
        logger.warning(message)


def mask_proxy_url(url: str) -> str:
    """隐藏代理 URL 中的用户名/密码，便于安全展示。"""
    text = str(url or "").strip()
    if not text:
        return ""
    from urllib.parse import urlsplit

    parsed = urlsplit(text)
    if parsed.username is None and parsed.password is None:
        return text
    host = parsed.hostname or ""
    if parsed.port:
        host = f"{host}:{parsed.port}"
    return f"{parsed.scheme}://***@{host}"


def _jsonable(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, set):
        return sorted(str(item) for item in value)
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def options_summary(options: Any) -> dict[str, Any]:
    """把 DeployOptions 转为可安全展示的 JSON 结构。"""
    from dataclasses import asdict, is_dataclass

    raw = asdict(options) if is_dataclass(options) else dict(vars(options))
    data = _jsonable(raw)
    proxies = data.get("registrar_proxies")
    if isinstance(proxies, dict):
        data["registrar_proxies"] = {
            str(name): mask_proxy_url(str(url))
            for name, url in proxies.items()
        }
    return data

