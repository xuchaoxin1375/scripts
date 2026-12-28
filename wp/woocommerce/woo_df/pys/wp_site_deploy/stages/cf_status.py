"""Cloudflare 只读批量状态检查。

支持主表可选的 ``CF账号`` 列：非空时按账号名定位，空白行走默认账号；
表格没有该列时行为与未指定表列一致。逐个域名核对：
- Cloudflare zone 状态与 CF 分配的 nameservers；
- 公共 DNS 实际生效的 NS（DoH 查询，可选）；
- 注册商 API 中的当前 NS（复用已配置的域名商适配器，可选）；
- DNS 记录、zone 功能开关（SSL/基础安全/免费加速等）；
- 邮箱转发启用状态、模式（catch-all / prefix-only / custom / none）、
  catch-all 目标、托管前缀规则（``wp-site:prefix:``）、目标验证与所需 DNS 记录；
  转发目标使用当前域名下的地址时给出同域循环警告。

本阶段没有浅/深分档参数，固定执行上述检查；只读：不创建 zone、
不写 DNS/设置/邮箱，也不触发 activation_check。

检查边界：
- 只遍历 ``--table`` 指定的域名，不扫描 CF 账号中未列入主表的 zone；
  ``zone_status=active`` 仅表示 NS 已生效，不代表 DNS 记录或邮箱已配置；
- DNS 记录仅列出到 ``dns_records``，不校验 ``@``/``www`` 的 A/AAAA 内容
  是否等于期望入口 IP；
- 期望邮箱前缀按主表 ``邮箱前缀``/``email_prefixes`` 显式值解析，缺失时回退
  ``deploy_defaults.json`` 的 ``cloudflare.default_email_prefixes`` 与
  ``--cf-defaults``/同目录 ``cf_config.json`` 的 ``default_email_prefixes``；
  已启用托管前缀规则与期望不一致、或存在启用的非托管命名规则时给出警告；
- 公共 DNS 只查询 NS，不查询公共 MX/SPF/DKIM 内容。
"""

from __future__ import annotations

import csv
import json
import os
import re
import threading
import urllib.parse
import urllib.request
from collections import Counter
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .. import config as config_mod
from .. import deps, paths
from ..errors import ConfigError, StageError
from ..logging_utils import ProgressReporter, StageLogger
from ..models import DomainRow
from ..registrars import engine as registrar_engine
from ..registrars.base import RegistrarProvider, normalize_nameservers
from . import cloudflare

CF_STATUS_FIELDS: tuple[str, ...] = (
    "result",
    "domain",
    "user",
    "registrar",
    "cf_account",
    "account",
    "zone_id",
    "zone_status",
    "cf_ns",
    "public_ns",
    "public_ns_status",
    "registrar_ns",
    "registrar_ns_provider",
    "registrar_ns_status",
    "dns_record_count",
    "dns_proxy",
    "dns_records",
    "email_routing_enabled",
    "email_routing_status",
    "email_mode",
    "email_prefixes",
    "email_catch_all_enabled",
    "email_catch_all_targets",
    "email_target_verified",
    "email_required_dns",
    "ssl_mode",
    "always_use_https",
    "browser_check",
    "speed_brain",
    "0rtt",
    "early_hints",
    "security_level",
    "development_mode",
    "warnings",
    "errors",
    "checked_at",
)

# 公共 DNS-over-HTTPS JSON 端点；第一个失败时尝试第二个。
PUBLIC_NS_ENDPOINTS: tuple[str, ...] = (
    "https://cloudflare-dns.com/dns-query?name={domain}&type=NS",
    "https://dns.google/resolve?name={domain}&type=NS",
)
PUBLIC_NS_TIMEOUT = 10.0
_DOH_MAX_BYTES = 256 * 1024
_DNS_TYPE_NS = 2


@dataclass
class CfStatusConfig:
    workers: int = 5
    rate_interval: float = 0.5
    progress_interval: float = 2.0
    include_public_ns: bool = True
    include_registrar_ns: bool = True
    fallback_other_accounts: bool = False
    default_email_prefixes: str = ""


@dataclass
class CfAccountContext:
    """单个 CF 账号的查询上下文。"""

    name: str
    account: dict[str, Any]
    updater: Any


@dataclass
class CfStatusAccountPlan:
    """cf-status 的逐域名账号计划。

    ``accounts_by_domain`` 为每行主查询账号：表内 CF账号 非空按账号名解析，
    空值使用默认账号（--cf-account、环境变量或配置中的 account1）。
    ``config_accounts`` 保留配置中的全部账号，供 ``--fallback-other-accounts`` 回退。
    """

    accounts_by_domain: dict[str, dict[str, Any]]
    config_accounts: list[dict[str, Any]] = field(default_factory=list)
    default_account: dict[str, Any] | None = None
    config_path: str = ""
    source: str = ""
    fallback_other_accounts: bool = False


@dataclass
class CfStatusRow:
    """单个域名的只读检查结果（对应一行结果 CSV）。"""

    domain: str
    user: str = ""
    registrar: str = ""
    cf_account: str = ""
    account: str = ""
    zone_id: str = ""
    zone_status: str = ""
    cf_ns: str = ""
    public_ns: str = ""
    public_ns_status: str = ""
    registrar_ns: str = ""
    registrar_ns_provider: str = ""
    registrar_ns_status: str = ""
    dns_record_count: str = ""
    dns_proxy: str = ""
    dns_records: str = ""
    email_routing_enabled: str = ""
    email_routing_status: str = ""
    email_mode: str = ""
    email_prefixes: str = ""
    email_catch_all_enabled: str = ""
    email_catch_all_targets: str = ""
    email_target_verified: str = ""
    email_required_dns: str = ""
    ssl_mode: str = ""
    always_use_https: str = ""
    browser_check: str = ""
    speed_brain: str = ""
    zero_rtt: str = ""
    early_hints: str = ""
    security_level: str = ""
    development_mode: str = ""
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    result: str = ""
    checked_at: str = ""

    def add_warning(self, message: object) -> None:
        text = str(message).strip()
        if text and text not in self.warnings:
            self.warnings.append(text)

    def add_error(self, message: object) -> None:
        text = str(message).strip()
        if text and text not in self.errors:
            self.errors.append(text)

    def finalize(self) -> None:
        self.result = "error" if self.errors else ("warn" if self.warnings else "ok")
        self.checked_at = datetime.now().astimezone().isoformat(timespec="seconds")

    def as_csv(self) -> dict[str, str]:
        return {
            "result": self.result,
            "domain": self.domain,
            "user": self.user,
            "registrar": self.registrar,
            "cf_account": self.cf_account,
            "account": self.account,
            "zone_id": self.zone_id,
            "zone_status": self.zone_status,
            "cf_ns": self.cf_ns,
            "public_ns": self.public_ns,
            "public_ns_status": self.public_ns_status,
            "registrar_ns": self.registrar_ns,
            "registrar_ns_provider": self.registrar_ns_provider,
            "registrar_ns_status": self.registrar_ns_status,
            "dns_record_count": self.dns_record_count,
            "dns_proxy": self.dns_proxy,
            "dns_records": self.dns_records,
            "email_routing_enabled": self.email_routing_enabled,
            "email_routing_status": self.email_routing_status,
            "email_mode": self.email_mode,
            "email_prefixes": self.email_prefixes,
            "email_catch_all_enabled": self.email_catch_all_enabled,
            "email_catch_all_targets": self.email_catch_all_targets,
            "email_target_verified": self.email_target_verified,
            "email_required_dns": self.email_required_dns,
            "ssl_mode": self.ssl_mode,
            "always_use_https": self.always_use_https,
            "browser_check": self.browser_check,
            "speed_brain": self.speed_brain,
            "0rtt": self.zero_rtt,
            "early_hints": self.early_hints,
            "security_level": self.security_level,
            "development_mode": self.development_mode,
            "warnings": "；".join(self.warnings),
            "errors": "；".join(self.errors),
            "checked_at": self.checked_at,
        }


@dataclass
class CfStatusResult:
    rows: list[CfStatusRow]
    stage_errors: dict[str, str] = field(default_factory=dict)


def account_name(account: Mapping[str, Any]) -> str:
    return str(account.get("name") or account.get("email") or "unknown")


def _first_env(*names: str) -> str:
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


def read_env_cf_account() -> dict[str, Any] | None:
    """读取 Cloudflare 环境变量凭据；不完整时抛出 ConfigError。"""
    token = _first_env("CF_API_TOKEN", "CLOUDFLARE_API_TOKEN")
    email = _first_env("CF_API_EMAIL", "CLOUDFLARE_EMAIL")
    key = _first_env("CF_API_KEY", "CLOUDFLARE_API_KEY")
    if token:
        return {
            "name": "env",
            "auth_method": "token",
            "token": token,
            "email": None,
            "key": None,
        }
    if email and key:
        return {
            "name": "env",
            "auth_method": "key",
            "token": None,
            "email": email,
            "key": key,
        }
    if email or key:
        raise ConfigError(
            "环境变量中的 Cloudflare 凭据不完整：需要 CF_API_TOKEN，或同时设置 "
            "CF_API_EMAIL 与 CF_API_KEY（兼容 CLOUDFLARE_* 前缀）；"
            "也可以改用 --cf-config + --cf-account。"
        )
    return None


def _same_credentials(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    left_method = str(left.get("auth_method") or "")
    right_method = str(right.get("auth_method") or "")
    if left_method != right_method:
        return False
    if left_method == "token":
        return str(left.get("token") or "") == str(right.get("token") or "")
    if left_method == "key":
        return (
            str(left.get("email") or "").strip().lower()
            == str(right.get("email") or "").strip().lower()
            and str(left.get("key") or "") == str(right.get("key") or "")
        )
    return False


def _default_config_path_if_exists() -> Path | None:
    return paths.first_existing(paths.default_cf_config_candidates())


def resolve_status_account_plan(
    rows: Sequence[DomainRow],
    *,
    cf_config: str = "",
    cf_account: str = "",
    fallback_other_accounts: bool = False,
) -> CfStatusAccountPlan:
    """解析建站表逐行 CF 账号。

    规则：
    - 表内 ``CF账号`` 非空：必须是配置中的账号名，列值优先于 --cf-account；
    - 表内为空或没有该列：使用默认账号。默认账号优先级为显式
      ``--cf-account``（从配置选择）> 环境变量凭据 > 配置中的 ``account1``；
    - ``fallback_other_accounts=True`` 时保留配置中的全部账号用于回退查询。
    """
    selector = str(cf_account or "").strip()
    explicit_config = str(cf_config or "").strip()
    rows_with_hints = any(str(row.cf_account or "").strip() for row in rows)
    blank_rows = any(not str(row.cf_account or "").strip() for row in rows)
    env_account = read_env_cf_account() if not selector else None

    need_config = bool(
        explicit_config
        or selector
        or rows_with_hints
        or fallback_other_accounts
        or (env_account is None and (blank_rows or not rows))
    )
    config_accounts: list[dict[str, Any]] = []
    config_path_str = ""
    if explicit_config:
        config_path = config_mod.resolve_cf_config_path(explicit_config)
        config_path_str = str(config_path)
        config_accounts = cloudflare.load_accounts(config_path)
    elif need_config:
        config_path = config_mod.resolve_cf_config_path(None)
        config_path_str = str(config_path)
        config_accounts = cloudflare.load_accounts(config_path)
    else:
        found = _default_config_path_if_exists()
        if found is not None:
            config_path_str = str(found)

    if rows_with_hints:
        if not config_accounts:
            raise ConfigError(
                "主表包含 CF账号 列值，但未找到 Cloudflare 配置文件；"
                "请用 --cf-config 指定配置文件。"
            )
        cloudflare.validate_row_cf_accounts(rows, config_accounts)
    if fallback_other_accounts:
        if not config_accounts:
            if not config_path_str:
                raise ConfigError(
                    "已启用 --fallback-other-accounts，但未找到 Cloudflare 配置文件；"
                    "请用 --cf-config 指定配置文件。"
                )
            config_accounts = cloudflare.load_accounts(Path(config_path_str))
        if len(config_accounts) < 2:
            raise ConfigError(
                "已启用 --fallback-other-accounts，但配置文件中没有其他可用 Cloudflare 账号。"
            )

    default_account: dict[str, Any] | None = None
    source = ""
    if blank_rows or not rows:
        if selector:
            default_account = cloudflare.pick_account(config_accounts, selector)
            source = f"配置文件 {config_path_str}（--cf-account={selector}）"
        elif env_account is not None:
            default_account = env_account
            source = "环境变量凭据（CF_API_TOKEN 或 CF_API_EMAIL+CF_API_KEY）"
        else:
            default_account = cloudflare.pick_account(config_accounts, "account1")
            source = f"配置文件 {config_path_str}（默认账号 account1）"
    elif rows_with_hints:
        source = "主表 CF账号 列"

    accounts_by_domain: dict[str, dict[str, Any]] = {}
    for row in rows:
        hint = str(row.cf_account or "").strip()
        if hint:
            account = cloudflare.find_account_by_name(config_accounts, hint)
            if account is None:
                raise ConfigError(
                    f"域名 {row.domain} 的 CF账号 {hint!r} 未在配置中找到；"
                    f"可用账号：{cloudflare.available_account_names(config_accounts)}"
                )
        else:
            if default_account is None:
                raise ConfigError(
                    f"域名 {row.domain} 的 CF账号 为空，但未解析到默认 Cloudflare 账号。"
                )
            account = default_account
        accounts_by_domain[row.domain] = account
    return CfStatusAccountPlan(
        accounts_by_domain=accounts_by_domain,
        config_accounts=config_accounts,
        default_account=default_account,
        config_path=config_path_str,
        source=source,
        fallback_other_accounts=fallback_other_accounts,
    )


@dataclass(frozen=True)
class PublicNsResult:
    nameservers: tuple[str, ...] = ()
    error: str = ""


def _get_doh_json(url: str, timeout: float) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/dns-json",
            "User-Agent": "wp-site-deploy-cf-status/1.0",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read(_DOH_MAX_BYTES)
    payload = json.loads(raw.decode("utf-8"))
    if not isinstance(payload, dict):
        raise TypeError("DoH 响应不是 JSON 对象")
    return payload


def fetch_public_nameservers(
    domain: str,
    *,
    timeout: float = PUBLIC_NS_TIMEOUT,
    endpoints: Sequence[str] = PUBLIC_NS_ENDPOINTS,
) -> PublicNsResult:
    """通过 DoH JSON 查询域名当前实际生效的 NS 记录。"""
    encoded = urllib.parse.quote(domain, safe="")
    errors: list[str] = []
    for template in endpoints:
        url = template.format(domain=encoded)
        host = urllib.parse.urlsplit(url).netloc
        try:
            payload = _get_doh_json(url, timeout)
        except Exception as exc:  # noqa: BLE001 - 单端点失败继续尝试下一个
            errors.append(f"{host}: {exc}")
            continue
        try:
            dns_status = int(payload.get("Status", 0) or 0)
        except (TypeError, ValueError):
            errors.append(f"{host}: 响应缺少有效 Status")
            continue
        if dns_status == 3:
            # NXDOMAIN：域名不存在或尚未委派，视为无公共 NS 记录而不是接口错误。
            return PublicNsResult(())
        if dns_status != 0:
            errors.append(f"{host}: DNS Status={dns_status}")
            continue
        answers = payload.get("Answer") or []
        nameservers: list[str] = []
        for answer in answers if isinstance(answers, list) else []:
            if not isinstance(answer, dict):
                continue
            try:
                answer_type = int(answer.get("type", 0))
            except (TypeError, ValueError):
                continue
            if answer_type != _DNS_TYPE_NS:
                continue
            data = str(answer.get("data") or "").strip().lower().rstrip(".")
            if data and data not in nameservers:
                nameservers.append(data)
        return PublicNsResult(tuple(sorted(nameservers)))
    return PublicNsResult(error="；".join(errors) or "公共 DNS 查询失败")


class _EmailAddressCache:
    """按 CF 账号缓存目标邮箱地址验证状态，避免并发重复读取。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[dict[str, str], str]] = {}

    def get(self, updater: Any, account_id: str) -> tuple[dict[str, str], str]:
        key = account_id or f"updater:{id(updater)}"
        with self._lock:
            cached = self._entries.get(key)
            if cached is not None:
                return cached
            try:
                addresses = updater.list_email_routing_addresses(account_id or None)
                mapping: dict[str, str] = {}
                for item in addresses or []:
                    if isinstance(item, dict):
                        email = str(item.get("email") or "").strip().lower()
                        if email:
                            mapping[email] = "yes" if bool(item.get("verified")) else "no"
                    elif isinstance(item, str) and item.strip():
                        mapping[item.strip().lower()] = "unknown"
                result = (mapping, "")
            except Exception as exc:  # noqa: BLE001 - 单项失败由调用方记录
                result = ({}, str(exc))
            self._entries[key] = result
            return result


def _settings_map(entries: Any) -> dict[str, str]:
    result: dict[str, str] = {}
    if not isinstance(entries, list):
        return result
    for item in entries:
        if not isinstance(item, dict):
            continue
        setting_id = str(item.get("id") or "")
        if not setting_id:
            continue
        value = item.get("value", "")
        if isinstance(value, bool):
            result[setting_id] = "on" if value else "off"
        elif value is None:
            result[setting_id] = ""
        else:
            result[setting_id] = str(value)
    return result


def _format_dns_records(records: Sequence[Mapping[str, Any]]) -> str:
    ordered = sorted(
        records,
        key=lambda rec: (
            str(rec.get("name") or "").lower(),
            str(rec.get("type") or "").upper(),
            str(rec.get("content") or ""),
        ),
    )
    parts: list[str] = []
    for record in ordered:
        record_type = str(record.get("type") or "").strip().upper()
        name = str(record.get("name") or "").strip()
        content = str(record.get("content") or "").replace("\r", " ").replace("\n", " ")
        proxied = "yes" if bool(record.get("proxied")) else "no"
        detail = f"{record_type} {name} {content} proxied={proxied}"
        ttl = record.get("ttl")
        if ttl is not None and str(ttl) != "":
            detail += f" ttl={ttl}"
        if record.get("priority") is not None and str(record.get("priority")) != "":
            detail += f" priority={record.get('priority')}"
        parts.append(detail)
    return "; ".join(parts)


def _extract_required_records(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        for key in ("records", "result", "items", "data"):
            value = payload.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
    raise ValueError(f"邮箱路由所需记录格式异常: {type(payload).__name__}")


def _normalize_txt_content(content: str) -> str:
    """归一化 TXT 内容：拼接被拆分的带引号字符串片段并压缩空白。"""
    text = content.strip()
    chunks = re.findall(r'"((?:[^"\\]|\\.)*)"', text)
    if chunks and re.fullmatch(r'(?:\s*"(?:[^"\\]|\\.)*")+\s*', text):
        text = "".join(chunks)
    elif len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        text = text[1:-1]
    return " ".join(text.split()).lower()


def _normalize_record_key(record: Mapping[str, Any]) -> tuple[str, str, str]:
    record_type = str(record.get("type") or "").strip().upper()
    name = str(record.get("name") or "").strip().lower().rstrip(".")
    content = str(record.get("content") or "").strip()
    if record_type in {"MX", "CNAME", "NS"}:
        # Cloudflare 的所需记录接口给 MX 内容带末尾点，实际记录通常不带点。
        content = content.rstrip(".").lower()
    elif record_type == "TXT":
        content = _normalize_txt_content(content)
    else:
        content = " ".join(content.split()).lower()
    return (record_type, name, content)


MANAGED_EMAIL_PREFIX_RULE_PREFIX = "wp-site:prefix:"


def _split_expected_prefixes(value: object) -> list[str]:
    """把主表/默认配置中的邮箱前缀字符串拆成去重的小写列表。"""
    result: list[str] = []
    for token in re.split(r"[,，;；\s]+", str(value or "").strip()):
        token = token.strip().lower()
        if token and token not in result:
            result.append(token)
    return result


def _email_rule_enabled(rule: Mapping[str, Any]) -> bool:
    return rule.get("enabled") is True


def _email_rule_name(rule: Mapping[str, Any]) -> str:
    return str(rule.get("name") or "")


def _email_rule_is_managed_prefix(rule: Mapping[str, Any]) -> bool:
    return _email_rule_name(rule).startswith(MANAGED_EMAIL_PREFIX_RULE_PREFIX)


def _email_rule_literal_address(rule: Mapping[str, Any]) -> str:
    for matcher in rule.get("matchers") or []:
        if isinstance(matcher, Mapping) and matcher.get("type") == "literal":
            address = str(matcher.get("value") or "").strip().lower()
            if address:
                return address
    return ""


def _email_action_forward_targets(rule: Mapping[str, Any]) -> list[str]:
    targets: list[str] = []
    actions = rule.get("actions")
    for action in actions if isinstance(actions, list) else []:
        if not isinstance(action, Mapping):
            continue
        if str(action.get("type") or "") != "forward":
            continue
        value = action.get("value")
        if isinstance(value, str):
            values: list[Any] = [value]
        elif isinstance(value, (list, tuple)):
            values = list(value)
        else:
            values = []
        for item in values:
            email = str(item or "").strip().lower()
            if email and email not in targets:
                targets.append(email)
    return targets


def _catch_all_state(rule: Any) -> tuple[bool, tuple[str, ...]]:
    if not isinstance(rule, Mapping):
        return False, ()
    return bool(rule.get("enabled")), tuple(_email_action_forward_targets(rule))


def _email_target_matches_zone(zone_name: str, target: str) -> bool:
    zone = str(zone_name or "").strip().lower().rstrip(".")
    text = str(target or "").strip().lower()
    if not zone or "@" not in text:
        return False
    return text.rsplit("@", 1)[1].strip().rstrip(".") == zone


def _zone_map(zones: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    mapping: dict[str, dict[str, Any]] = {}
    for zone in zones:
        if not isinstance(zone, Mapping):
            continue
        name = str(zone.get("name") or "").strip().lower()
        if name and name not in mapping:
            mapping[name] = dict(zone)
    return mapping


def _fetch_dns_and_settings(
    status_row: CfStatusRow,
    updater: Any,
    zone_id: str,
    zone_name: str,
) -> list[dict[str, Any]] | None:
    records: list[dict[str, Any]] | None = None
    try:
        raw_records = updater.get_dns_records(zone_id, record_type=None)
        records = [dict(item) for item in raw_records if isinstance(item, Mapping)]
        status_row.dns_record_count = str(len(records))
        # 这里只列出记录；不比较 @/www A/AAAA 内容是否符合期望入口 IP。
        status_row.dns_records = _format_dns_records(records)
        cloudflare_module = deps.cloudflare()
        summary, _warnings = cloudflare_module.summarize_dns_proxy(records, zone_name)
        status_row.dns_proxy = summary
    except Exception as exc:  # noqa: BLE001 - 单域名读取失败记入 errors
        status_row.add_error(f"dns-records: {exc}")

    try:
        settings = _settings_map(updater.get_zone_settings(zone_id))
    except Exception as exc:  # noqa: BLE001
        status_row.add_error(f"zone-settings: {exc}")
        return records

    status_row.ssl_mode = settings.get("ssl", "")
    status_row.always_use_https = settings.get("always_use_https", "")
    status_row.browser_check = settings.get("browser_check", "")
    status_row.speed_brain = settings.get("speed_brain", "")
    status_row.zero_rtt = settings.get("0rtt", "")
    status_row.early_hints = settings.get("early_hints", "")
    status_row.security_level = settings.get("security_level", "")
    status_row.development_mode = settings.get("development_mode", "")

    disabled_features: list[str] = []
    for setting_id, label in (
        ("always_use_https", "always_use_https"),
        ("browser_check", "browser_check"),
        ("speed_brain", "speed_brain"),
        ("0rtt", "0rtt"),
        ("early_hints", "early_hints"),
    ):
        if setting_id not in settings:
            # 接口可能不返回某些历史设置项（如 speed_brain），不能据此判定未开启。
            continue
        value = settings.get(setting_id, "")
        if value != "on":
            disabled_features.append(f"{label}={value or 'unknown'}")
    if disabled_features:
        status_row.add_warning("功能开关未全部开启: " + ", ".join(disabled_features))
    if not status_row.ssl_mode:
        status_row.add_warning("未读取到 SSL 模式")
    elif status_row.ssl_mode == "off":
        status_row.add_warning("SSL 模式为 off")
    if status_row.security_level == "under_attack":
        status_row.add_warning(
            "Security Level 为 under_attack（仅应在遭受攻击时临时开启）"
        )
    if status_row.development_mode == "on":
        status_row.add_warning("开发模式（development_mode）已开启")
    return records


def _fetch_email_status(
    status_row: CfStatusRow,
    updater: Any,
    zone: Mapping[str, Any],
    zone_id: str,
    records: Sequence[Mapping[str, Any]] | None,
    email_cache: _EmailAddressCache,
    *,
    expected_prefixes: str = "",
) -> None:
    expected = _split_expected_prefixes(expected_prefixes)
    if status_row.zone_status != "active":
        status_row.email_routing_status = "skipped:zone-not-active"
        status_row.email_routing_enabled = "unknown"
        status_row.email_mode = "unknown"
        status_row.email_catch_all_enabled = "unknown"
        status_row.email_required_dns = "unknown"
        return

    enabled: bool | None = None
    try:
        routing = updater.get_email_routing_settings(zone_id, raise_errors=True)
        enabled = bool(routing.get("enabled")) if isinstance(routing, Mapping) else False
        status_row.email_routing_enabled = "yes" if enabled else "no"
        status_row.email_routing_status = "enabled" if enabled else "disabled"
    except Exception as exc:  # noqa: BLE001
        status_row.email_routing_enabled = "unknown"
        status_row.email_routing_status = f"error:{exc}"
        status_row.add_error(f"email-routing: {exc}")

    if enabled is False:
        status_row.email_mode = "disabled"
        status_row.add_warning("邮箱转发未启用")
        status_row.email_catch_all_enabled = "unknown"
        status_row.email_required_dns = "unknown"
        return
    if not enabled:
        status_row.email_mode = "unknown"
        return

    catch_enabled: bool | None = None
    targets: tuple[str, ...] = ()
    try:
        rule = updater.get_email_routing_catch_all(zone_id)
        catch_enabled, targets = _catch_all_state(rule)
        status_row.email_catch_all_enabled = "yes" if catch_enabled else "no"
        status_row.email_catch_all_targets = ";".join(targets)
    except Exception as exc:  # noqa: BLE001
        status_row.email_catch_all_enabled = "unknown"
        status_row.add_error(f"email-catch-all: {exc}")

    rules: list[dict[str, Any]] = []
    rules_error = ""
    try:
        raw_rules = updater.list_email_routing_rules(zone_id)
        rules = [
            dict(item)
            for item in (raw_rules or [])
            if isinstance(item, Mapping)
        ]
    except Exception as exc:  # noqa: BLE001
        rules_error = str(exc)
        status_row.add_error(f"email-rules: {exc}")
    enabled_rules = [rule for rule in rules if _email_rule_enabled(rule)]
    managed_rules = [
        rule for rule in enabled_rules if _email_rule_is_managed_prefix(rule)
    ]
    other_rules = [
        rule for rule in enabled_rules if not _email_rule_is_managed_prefix(rule)
    ]

    if catch_enabled is True:
        status_row.email_mode = "catch-all"
    elif catch_enabled is False:
        if rules_error:
            status_row.email_mode = "unknown"
        elif not enabled_rules:
            status_row.email_mode = "none"
        elif other_rules:
            status_row.email_mode = "custom"
        elif managed_rules:
            status_row.email_mode = "prefix-only"
        else:
            status_row.email_mode = "none"
    else:
        status_row.email_mode = "unknown"

    zone_name = str(zone.get("name") or "").strip().lower()
    actual_prefixes: list[str] = []
    managed_rule_issues: list[str] = []
    for rule in managed_rules:
        address = _email_rule_literal_address(rule)
        if not address:
            managed_rule_issues.append(
                f"{_email_rule_name(rule) or '(未命名规则)'}缺少 literal 地址"
            )
            continue
        prefix = address.split("@", 1)[0]
        if prefix not in actual_prefixes:
            actual_prefixes.append(prefix)
        if zone_name and not address.endswith(f"@{zone_name}"):
            managed_rule_issues.append(f"{address} 不属于域名 {zone_name}")
        if not _email_action_forward_targets(rule):
            managed_rule_issues.append(f"{address} 未配置 forward 目标")
    actual_prefixes.sort()
    status_row.email_prefixes = ",".join(actual_prefixes)
    if managed_rule_issues:
        status_row.add_warning(
            "托管前缀规则异常: " + "；".join(managed_rule_issues)
        )

    if not rules_error:
        if expected:
            if catch_enabled is True:
                status_row.add_warning(
                    "期望邮箱前缀白名单（"
                    + ",".join(expected)
                    + "），但 catch-all 仍处于启用状态"
                )
            elif catch_enabled is False:
                missing = [p for p in expected if p not in actual_prefixes]
                extra = [p for p in actual_prefixes if p not in expected]
                if missing:
                    status_row.add_warning(
                        "邮箱转发缺少已启用的托管前缀规则: " + ",".join(missing)
                    )
                if extra:
                    status_row.add_warning(
                        "存在不在期望前缀名单中的已启用托管规则: "
                        + ",".join(extra)
                    )
                if other_rules:
                    addresses = [
                        _email_rule_literal_address(rule)
                        or _email_rule_name(rule)
                        or "(未命名)"
                        for rule in other_rules
                    ]
                    status_row.add_warning(
                        "存在启用的非托管命名规则，无法保证仅接受指定前缀: "
                        + ",".join(addresses)
                    )
        elif catch_enabled is False:
            if enabled_rules:
                status_row.add_warning(
                    f"邮箱转发 catch-all 未启用（实际模式={status_row.email_mode}）"
                )
            else:
                status_row.add_warning(
                    "邮箱转发 catch-all 未启用且没有启用的命名规则"
                )
        elif catch_enabled is True and not targets:
            status_row.add_warning("邮箱转发 catch-all 未启用或未配置目标")

    if records is None:
        status_row.email_required_dns = "unknown"
    else:
        try:
            required = _extract_required_records(
                updater.get_email_routing_required_records(zone_id)
            )
            if not required:
                status_row.email_required_dns = "none-required"
            else:
                actual_keys = {_normalize_record_key(record) for record in records}
                missing = [
                    record
                    for record in required
                    if _normalize_record_key(record) not in actual_keys
                ]
                if missing:
                    status_row.email_required_dns = "missing"
                    detail = ", ".join(
                        f"{str(record.get('type') or '').upper()} "
                        f"{record.get('name') or ''}"
                        for record in missing[:5]
                    )
                    status_row.add_warning(f"邮箱转发所需 DNS 记录缺失: {detail}")
                else:
                    status_row.email_required_dns = "present"
        except Exception as exc:  # noqa: BLE001
            status_row.email_required_dns = "unknown"
            status_row.add_error(f"email-required-dns: {exc}")

    active_targets: list[str] = []
    if catch_enabled is True:
        for target in targets:
            if target not in active_targets:
                active_targets.append(target)
    for rule in enabled_rules:
        for target in _email_action_forward_targets(rule):
            if target not in active_targets:
                active_targets.append(target)
    same_zone_targets = [
        target
        for target in active_targets
        if _email_target_matches_zone(zone_name, target)
    ]
    if same_zone_targets:
        status_row.add_warning(
            "邮箱转发目标使用当前域名下的地址，会形成转发循环: "
            + ", ".join(same_zone_targets)
        )
    if not active_targets:
        return
    account_info = zone.get("account")
    account_id = (
        str(account_info.get("id") or "") if isinstance(account_info, Mapping) else ""
    )
    if not account_id and callable(getattr(updater, "get_account_id", None)):
        try:
            account_id = str(updater.get_account_id() or "")
        except Exception as exc:  # noqa: BLE001
            status_row.add_error(f"email-account-id: {exc}")
            account_id = ""
    address_map, address_error = email_cache.get(updater, account_id)
    if address_error:
        status_row.email_target_verified = "unknown"
        status_row.add_error(f"email-targets: {address_error}")
        return
    parts: list[str] = []
    unverified: list[str] = []
    for target in active_targets:
        state = address_map.get(target, "not-found")
        parts.append(f"{target}={state}")
        if state != "yes":
            unverified.append(f"{target}={state}")
    status_row.email_target_verified = ";".join(parts)
    if unverified:
        status_row.add_warning(
            "邮箱转发目标邮箱未验证或不存在: " + ", ".join(unverified)
        )


def _check_public_ns(
    status_row: CfStatusRow,
    domain: str,
    cf_nameservers: tuple[str, ...],
    include_public_ns: bool,
) -> None:
    if not include_public_ns:
        status_row.public_ns_status = "skipped:disabled"
        return
    result = fetch_public_nameservers(domain)
    if result.error:
        status_row.public_ns_status = "error"
        status_row.add_error(f"public-ns: {result.error}")
        return
    status_row.public_ns = ";".join(result.nameservers)
    if not result.nameservers:
        status_row.public_ns_status = "no-public-ns"
        status_row.add_warning("公共 DNS 未返回 NS 记录")
        return
    if not cf_nameservers:
        status_row.public_ns_status = "no-cf-ns"
        return
    if set(result.nameservers) == set(cf_nameservers):
        status_row.public_ns_status = "match"
    else:
        status_row.public_ns_status = "mismatch"
        status_row.add_warning("公共 DNS 实际 NS 与 CF 分配 NS 不一致")


def _check_registrar_ns(
    status_row: CfStatusRow,
    domain: str,
    registrar_hint: str,
    cf_nameservers: tuple[str, ...],
    providers: Sequence[RegistrarProvider],
    include_registrar_ns: bool,
) -> None:
    if not include_registrar_ns:
        status_row.registrar_ns_status = "skipped:disabled"
        return
    if not providers:
        status_row.registrar_ns_status = "skipped:no-provider"
        return
    provider, info, lookup_errors = registrar_engine.find_domain_owner(
        providers, domain, registrar_hint
    )
    if provider is None or info is None:
        if lookup_errors:
            status_row.registrar_ns_status = "error"
            status_row.add_error("registrar-ns: " + "; ".join(lookup_errors))
        else:
            status_row.registrar_ns_status = "not-found"
            status_row.add_warning(
                "注册商 API 未找到该域名（未接入适配器或当前账号未覆盖）"
            )
        return
    label = f"{provider.name}:{info.account}" if info.account else str(provider.name)
    status_row.registrar_ns_provider = label
    if not bool(getattr(info, "nameservers_known", True)):
        status_row.registrar_ns_status = "unknown"
        status_row.add_warning("域名商不提供当前 NS 回读")
        return
    registrar_nameservers = normalize_nameservers(info.nameservers)
    status_row.registrar_ns = ";".join(registrar_nameservers)
    if not registrar_nameservers:
        status_row.registrar_ns_status = "unknown"
        status_row.add_warning("注册商 API 未返回当前 NS")
    elif not cf_nameservers:
        status_row.registrar_ns_status = "no-cf-ns"
    elif set(registrar_nameservers) == set(cf_nameservers):
        status_row.registrar_ns_status = "match"
    else:
        status_row.registrar_ns_status = "mismatch"
        status_row.add_warning("注册商当前 NS 与 CF 分配 NS 不一致")


def _inspect_domain(
    *,
    row: DomainRow,
    context: CfAccountContext | None,
    zone: Mapping[str, Any] | None,
    providers: Sequence[RegistrarProvider],
    email_cache: _EmailAddressCache,
    status_config: CfStatusConfig,
    fallback_query_incomplete: bool,
) -> CfStatusRow:
    status_row = CfStatusRow(
        domain=row.domain,
        user=row.user,
        registrar=row.registrar,
        cf_account=row.cf_account,
    )
    cf_nameservers: tuple[str, ...] = ()
    zone_id = ""
    records: Sequence[Mapping[str, Any]] | None = None
    expected_prefixes = (
        row.email_prefixes
        if row.email_prefixes_explicit
        else (row.email_prefixes or status_config.default_email_prefixes)
    )

    if context is not None:
        status_row.account = context.name
    if context is None or zone is None:
        status_row.zone_status = "missing"
        if context is not None:
            status_row.add_warning(f"未在 CF 账号 {context.name} 中找到 zone")
        else:
            status_row.add_warning("未在查询的 Cloudflare 账号中找到 zone")
        if fallback_query_incomplete:
            status_row.add_error(
                "跨账号回退查询存在失败账号，未找到的 zone 可能位于未成功读取的账号"
            )
    else:
        hint = str(row.cf_account or "").strip()
        if hint and context.name.casefold() != hint.casefold():
            status_row.add_warning(
                f"表内 CF账号={hint}，实际 zone 位于账号 {context.name}"
            )
        zone_id = str(zone.get("id") or "")
        status_row.zone_id = zone_id
        status_row.zone_status = str(zone.get("status") or "").strip().lower()
        cf_nameservers = normalize_nameservers(
            zone.get("name_servers") or zone.get("nameservers") or []
        )
        status_row.cf_ns = ";".join(cf_nameservers)
        if status_row.zone_status != "active":
            status_row.add_warning(
                f"zone 状态不是 active（当前={status_row.zone_status or 'unknown'}）"
            )
        if not zone_id:
            status_row.add_error("zone 缺少 id，无法读取 DNS/设置/邮箱")
        else:
            records = _fetch_dns_and_settings(
                status_row, context.updater, zone_id, row.domain
            )
            _fetch_email_status(
                status_row,
                context.updater,
                zone,
                zone_id,
                records,
                email_cache,
                expected_prefixes=expected_prefixes,
            )

    _check_public_ns(
        status_row,
        row.domain,
        cf_nameservers,
        status_config.include_public_ns,
    )
    _check_registrar_ns(
        status_row,
        row.domain,
        row.registrar,
        cf_nameservers,
        providers,
        status_config.include_registrar_ns,
    )
    status_row.finalize()
    return status_row


def run_status_check(
    *,
    rows: Sequence[DomainRow],
    plan: CfStatusAccountPlan,
    cf_config: cloudflare.CloudflareConfig,
    providers: Sequence[RegistrarProvider],
    status_config: CfStatusConfig,
    logger: StageLogger,
    stop_event: threading.Event,
) -> CfStatusResult:
    """执行只读批量检查；返回保持主表顺序的结果行与阶段错误。"""
    account_contexts: dict[int, CfAccountContext] = {}
    zone_maps: dict[int, dict[str, dict[str, Any]]] = {}
    stage_errors: dict[str, str] = {}

    def _make_context(account: dict[str, Any]) -> CfAccountContext:
        name = account_name(account)
        try:
            updater = cloudflare.make_updater(account, cf_config, stop_event)
        except Exception as exc:
            raise StageError(f"初始化 CF 账号 {name} 失败：{exc}") from exc
        return CfAccountContext(name=name, account=dict(account), updater=updater)

    # 先为建站表每行确定的主账号建立上下文并读取 zone 列表。
    primary_contexts: list[CfAccountContext] = []
    for row in rows:
        account = plan.accounts_by_domain[row.domain]
        key = id(account)
        if key in account_contexts:
            continue
        context = _make_context(account)
        account_contexts[key] = context
        primary_contexts.append(context)
    for context in primary_contexts:
        try:
            zones = context.updater.get_all_zones()
        except Exception as exc:
            raise StageError(
                f"读取 CF 账号 {context.name} 的 zone 列表失败：{exc}"
            ) from exc
        zone_maps[id(context)] = _zone_map(zones)
        logger.info("账号 %s：zone=%d", context.name, len(zones))

    assignments: dict[str, tuple[CfAccountContext | None, dict[str, Any] | None]] = {}
    unmatched: list[str] = []
    for row in rows:
        account = plan.accounts_by_domain[row.domain]
        context = account_contexts[id(account)]
        zone = zone_maps[id(context)].get(row.domain)
        assignments[row.domain] = (context, zone)
        if zone is None:
            unmatched.append(row.domain)

    if unmatched and status_config.fallback_other_accounts:
        fallback_accounts = plan.config_accounts
        for index, account in enumerate(fallback_accounts, start=1):
            if not unmatched:
                break
            name = account_name(account)
            relevant = [
                domain
                for domain in unmatched
                if not _same_credentials(
                    account, plan.accounts_by_domain[domain]
                )
            ]
            if not relevant:
                continue
            context = account_contexts.get(id(account))
            if context is None:
                logger.info(
                    "主账号未命中 %d 个域名，回退查询账号 %s（%d/%d）",
                    len(unmatched),
                    name,
                    index,
                    len(fallback_accounts),
                )
                try:
                    context = _make_context(account)
                    zones = context.updater.get_all_zones()
                except Exception as exc:  # noqa: BLE001 - 单个回退账号失败不影响其他账号
                    logger.warning("回退账号 %s 读取 zone 失败：%s", name, exc)
                    stage_errors[f"FALLBACK:{name}:{index}"] = str(exc)
                    continue
                account_contexts[id(account)] = context
                zone_maps[id(context)] = _zone_map(zones)
                logger.info("回退账号 %s：zone=%d", name, len(zones))
            zone_map = zone_maps.get(id(context), {})
            remaining: list[str] = []
            hits = 0
            for domain in unmatched:
                row_account = plan.accounts_by_domain[domain]
                if account_contexts.get(id(row_account)) is context or _same_credentials(
                    account, row_account
                ):
                    remaining.append(domain)
                    continue
                zone = zone_map.get(domain)
                if zone is not None:
                    assignments[domain] = (context, zone)
                    hits += 1
                else:
                    remaining.append(domain)
            if hits:
                logger.info(
                    "回退账号 %s：命中=%d，剩余未命中=%d",
                    name,
                    hits,
                    len(remaining),
                )
            unmatched = remaining
    elif unmatched and status_config.fallback_other_accounts:
        logger.warning("主账号未命中的域名未能回退查询：没有配置其他 CF 账号")

    email_cache = _EmailAddressCache()
    results_by_domain: dict[str, CfStatusRow] = {}
    reporter = ProgressReporter(
        logger,
        len(rows),
        label="CF 状态检查",
        min_interval=status_config.progress_interval,
    )
    if not rows:
        reporter.finish()
        return CfStatusResult(rows=[], stage_errors=stage_errors)

    with ThreadPoolExecutor(
        max_workers=max(1, status_config.workers),
        thread_name_prefix="cf-status",
    ) as pool:
        futures = {}
        for row in rows:
            assigned = assignments.get(row.domain)
            context = assigned[0] if assigned else None
            zone = assigned[1] if assigned else None
            futures[
                pool.submit(
                    _inspect_domain,
                    row=row,
                    context=context,
                    zone=zone,
                    providers=providers,
                    email_cache=email_cache,
                    status_config=status_config,
                    fallback_query_incomplete=bool(stage_errors),
                )
            ] = row
        for future in as_completed(futures):
            row = futures[future]
            try:
                status_row = future.result()
            except Exception as exc:  # noqa: BLE001 - 单域名异常不阻断整批
                status_row = CfStatusRow(
                    domain=row.domain,
                    user=row.user,
                    registrar=row.registrar,
                    cf_account=row.cf_account,
                )
                status_row.add_error(f"status: {exc}")
                status_row.finalize()
            results_by_domain[row.domain] = status_row
            if status_row.errors:
                logger.warning(
                    "%s 检查存在错误：%s",
                    row.domain,
                    "；".join(status_row.errors),
                )
            reporter.advance(ok=not status_row.errors)
    reporter.finish()
    ordered = [
        results_by_domain[row.domain]
        for row in rows
        if row.domain in results_by_domain
    ]
    return CfStatusResult(rows=ordered, stage_errors=stage_errors)


def write_status_csv(path: str | Path, rows: Sequence[CfStatusRow]) -> Path:
    output = Path(path).expanduser()
    if output.parent and str(output.parent) not in ("", "."):
        output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(
            handle, fieldnames=list(CF_STATUS_FIELDS), lineterminator="\n"
        )
        writer.writeheader()
        for row in rows:
            writer.writerow(row.as_csv())
    return output


def _text(value: object) -> str:
    text = str(value or "").strip()
    return text if text else "-"


def format_domain_details(row: CfStatusRow) -> str:
    """把单个域名的检查结果格式化为终端可读的多行文本。"""
    lines = [
        (
            f"{row.domain} | result={_text(row.result)} | "
            f"cf_account={_text(row.cf_account)} | account={_text(row.account)} | "
            f"zone_status={_text(row.zone_status)} | zone_id={_text(row.zone_id)}"
        ),
        (
            f"  NS: cf={_text(row.cf_ns)} | "
            f"public={_text(row.public_ns)} ({_text(row.public_ns_status)}) | "
            f"registrar={_text(row.registrar_ns)} ({_text(row.registrar_ns_status)}; "
            f"provider={_text(row.registrar_ns_provider)})"
        ),
        (
            f"  DNS: count={_text(row.dns_record_count)} | "
            f"proxy={_text(row.dns_proxy)} | {_text(row.dns_records)}"
        ),
        (
            f"  EMAIL: enabled={_text(row.email_routing_enabled)} | "
            f"status={_text(row.email_routing_status)} | "
            f"catch_all={_text(row.email_catch_all_enabled)} | "
            f"targets={_text(row.email_catch_all_targets)} | "
            f"verified={_text(row.email_target_verified)} | "
            f"required_dns={_text(row.email_required_dns)} | "
            f"mode={_text(row.email_mode)} | "
            f"prefixes={_text(row.email_prefixes)}"
        ),
        (
            f"  FEATURES: ssl={_text(row.ssl_mode)} | "
            f"always_use_https={_text(row.always_use_https)} | "
            f"browser_check={_text(row.browser_check)} | "
            f"speed_brain={_text(row.speed_brain)} | "
            f"0rtt={_text(row.zero_rtt)} | early_hints={_text(row.early_hints)} | "
            f"security_level={_text(row.security_level)} | "
            f"development_mode={_text(row.development_mode)}"
        ),
    ]
    if row.warnings:
        lines.append("  WARNINGS: " + "；".join(row.warnings))
    if row.errors:
        lines.append("  ERRORS: " + "；".join(row.errors))
    return "\n".join(lines)


def print_domain_details(
    rows: Sequence[CfStatusRow],
    logger: StageLogger,
) -> None:
    """按域名逐条打印检查结果；默认在终端直接展示，配合 --quiet 可隐藏。"""
    logger.info("---------- 域名检查明细（%d 个） ----------", len(rows))
    for row in rows:
        logger.info("%s", format_domain_details(row))


def print_summary(
    *,
    rows: Sequence[CfStatusRow],
    stage_errors: Mapping[str, str],
    result_csv: Path | None,
    logger: StageLogger,
    elapsed: float,
    status_config: CfStatusConfig,
) -> None:
    results = Counter(row.result for row in rows)
    accounts = Counter(row.account or "(unknown)" for row in rows)
    zone_status = Counter(row.zone_status or "(unknown)" for row in rows)
    public_ns = Counter(row.public_ns_status or "(none)" for row in rows)
    registrar_ns = Counter(row.registrar_ns_status or "(none)" for row in rows)
    email_status = Counter(row.email_routing_enabled or "(none)" for row in rows)
    on_counts = {
        "always_use_https": sum(
            1 for row in rows if row.always_use_https == "on"
        ),
        "browser_check": sum(1 for row in rows if row.browser_check == "on"),
        "speed_brain": sum(1 for row in rows if row.speed_brain == "on"),
        "0rtt": sum(1 for row in rows if row.zero_rtt == "on"),
        "early_hints": sum(1 for row in rows if row.early_hints == "on"),
    }
    warned = [row for row in rows if row.warnings]
    failed = [row for row in rows if row.errors]

    def _sorted_counts(counter: Counter[str]) -> dict[str, int]:
        return dict(sorted(counter.items()))

    logger.info("========== cf-status 阶段汇总 ==========")
    logger.info(
        "域名=%d；结果=%s；并发=%d；请求间隔=%.2fs；总耗时=%.1f 秒",
        len(rows),
        _sorted_counts(results),
        status_config.workers,
        status_config.rate_interval,
        elapsed,
    )
    logger.info("实际 CF 账号=%s", _sorted_counts(accounts))
    logger.info("zone 状态=%s", _sorted_counts(zone_status))
    logger.info("公共 NS=%s", _sorted_counts(public_ns))
    logger.info("注册商 NS=%s", _sorted_counts(registrar_ns))
    logger.info("邮箱转发=%s", _sorted_counts(email_status))
    logger.info("功能开关开启数=%s", on_counts)
    if warned:
        preview = "、".join(row.domain for row in warned[:10])
        suffix = " 等" if len(warned) > 10 else ""
        logger.warning("%d 个域名存在警告：%s%s", len(warned), preview, suffix)
    if failed:
        logger.error("%d 个域名存在错误：", len(failed))
        for row in failed[:10]:
            logger.error("  %s：%s", row.domain, "；".join(row.errors))
        if len(failed) > 10:
            logger.error("  ... 其余 %d 个见结果 CSV", len(failed) - 10)
    if stage_errors:
        logger.error(
            "阶段错误：%s",
            "；".join(f"{key}={value}" for key, value in stage_errors.items()),
        )
    if result_csv is not None:
        logger.info("结果 CSV：%s", result_csv)
    else:
        logger.warning("未启用结果 CSV（--no-result-csv）")
    logger.info("========================================")
