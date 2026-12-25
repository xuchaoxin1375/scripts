"""Cloudflare 阶段：建 zone、加 DNS、provision、刷新激活状态。

直接用 ``cloudflare_dns_tool`` 的库 API，而不是每个域名启动一次 Python 进程：
- 共享一个 ``CloudflareDNSUpdater``（线程内独立 session、进程级限速器）；
- zone 列表只读取一次，避免重复分页；
- 创建/写记录按 ``--cf-workers`` 并发；
- 激活轮询只查询未激活的 zone，不反复拉全账号列表。
"""

from __future__ import annotations

import ipaddress
import threading
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import deps
from ..email_prefixes import normalize_email_prefixes
from ..errors import ConfigError, StageError
from ..logging_utils import ProgressReporter, StageLogger
from ..models import DomainRow, ZoneState

_ZONE_EXISTS_MARKERS = (
    "already exists",
    "already exist",
    "zone already",
    "code: 1061",
    "code 1061",
    " 1061",
)
_ZONE_LIMIT_MARKERS = (
    "exceeded the limit for adding zones",
    "activate some zones",
    "'code': 1118",
    "'code':1118",
    '"code": 1118',
    '"code":1118',
    "code: 1118",
    "code 1118",
)


@dataclass
class CloudflareConfig:
    config_path: Path
    account_selector: str
    defaults_path: Path | None = None
    workers: int = 5
    rate_interval: float = 0.5
    record_type: str = "auto"
    proxied: bool = True
    ttl: int = 1
    include_wildcard: bool = False
    ssl_mode: str = ""
    forward_email: str = ""
    fallback_forward_email: str = ""
    default_email_prefixes: str = ""
    security: bool | None = None
    optimize: bool | None = None
    progress_interval: float = 2.0
    verbose: bool = False


def normalize_forward_email(value: Any) -> str:
    """规范化用于比对与接口调用的目标邮箱（去空白并小写）。"""
    return str(value or "").strip().lower()


@dataclass
class ProvisionSettings:
    ssl_mode: str = ""
    forward_email: str = ""
    fallback_forward_email: str = ""
    default_email_prefixes: str = ""
    security: bool = False
    optimize: bool = True

    def email_prefixes_for(self, override: str = "", *, explicit: bool = False) -> str:
        """解析域名行的邮箱前缀模式。

        行内显式配置优先（空白或 ``catch-all`` 可明确指定 catch-all）；
        行未配置时回退到默认邮箱前缀白名单，默认值也为空时为 catch-all。
        """
        normalized = normalize_email_prefixes(override)
        if explicit:
            return normalized
        return normalized or self.default_email_prefixes

    def forward_email_for(self, account: Mapping[str, Any] | None = None) -> str:
        """按优先级解析单个 CF 账号的转发目标。

        优先级：命令行显式覆盖 > 账号配置 ``forward_email`` 列 >
        账号注册邮箱 ``email`` > 旧全局默认兜底。
        """
        override = normalize_forward_email(self.forward_email)
        if override:
            return override
        if account:
            configured = normalize_forward_email(account.get("forward_email"))
            if configured:
                return configured
            registered = normalize_forward_email(account.get("email"))
            if registered:
                return registered
        return normalize_forward_email(self.fallback_forward_email)


@dataclass
class CloudflareContext:
    updater: Any
    account: dict[str, Any]
    states: list[ZoneState]
    updaters: dict[str, Any] = field(default_factory=dict)
    accounts: dict[str, dict[str, Any]] = field(default_factory=dict)

    def updater_for(self, state: ZoneState) -> Any:
        account = str(getattr(state, "cf_account", "") or "")
        return self.updaters.get(account, self.updater)


@dataclass
class RowAccountPlan:
    """按建站表 CF账号 列解析出的逐域名账号分配。"""

    default_account: dict[str, Any] | None
    accounts_by_domain: dict[str, dict[str, Any]]
    ordered_accounts: list[dict[str, Any]]
    used_default: bool = False


def load_accounts(config_path: Path) -> list[dict[str, Any]]:
    cloudflare = deps.cloudflare()
    try:
        accounts = cloudflare.get_cf_accounts(str(config_path))
    except SystemExit as exc:
        raise ConfigError(
            f"Cloudflare 账号配置读取失败（{config_path}）；"
            "请检查 CSV/Excel 格式与必需列，或旧版 JSON 是否包含 accounts；"
            "若文件仅包含 ssl_mode/security_mode/default_forward_email，"
            "它是默认参数配置，请使用 --cf-defaults 指定。"
        ) from exc
    if not accounts:
        raise ConfigError(f"Cloudflare 配置中没有可用账号：{config_path}")
    return accounts


def pick_account(accounts: Sequence[dict[str, Any]], selector: str) -> dict[str, Any]:
    target = str(selector or "").strip()
    if not target:
        raise ConfigError(
            "未指定 Cloudflare 默认账号：请通过 --cf-account 指定，"
            "或在 deploy_defaults.json 的 deploy.cf_account 配置，"
            "或在主表每行填写 cf_account（CF账号）列。"
        )
    exact = [
        account
        for account in accounts
        if target == str(account.get("name") or "")
        or target == str(account.get("email") or "")
    ]
    if len(exact) == 1:
        return exact[0]
    if target.isdigit():
        index = int(target)
        if 1 <= index <= len(accounts):
            return accounts[index - 1]
    names = "、".join(str(account.get("name") or "") for account in accounts)
    raise ConfigError(f"未找到 Cloudflare 账号 {target!r}；可用账号：{names}")


def account_display_name(account: Mapping[str, Any]) -> str:
    return str(account.get("name") or account.get("email") or "unknown")


def available_account_names(accounts: Sequence[Mapping[str, Any]]) -> str:
    names = [
        str(account.get("name") or "")
        for account in accounts
        if account.get("name")
    ]
    return "、".join(names) or "(无)"


def find_account_by_name(
    accounts: Sequence[dict[str, Any]], name: str
) -> dict[str, Any] | None:
    """按配置账号名解析 CF账号；仅接受账号名，精确优先再忽略大小写。"""
    target = str(name or "").strip()
    if not target:
        return None
    exact = [
        account
        for account in accounts
        if str(account.get("name") or "") == target
    ]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        raise ConfigError(f"Cloudflare 配置中存在重复账号名：{target}")
    folded = target.casefold()
    insensitive = [
        account
        for account in accounts
        if str(account.get("name") or "").casefold() == folded
    ]
    if len(insensitive) == 1:
        return insensitive[0]
    if len(insensitive) > 1:
        raise ConfigError(f"Cloudflare 配置中存在重复账号名：{target}")
    return None


def row_cf_account_errors(
    rows: Sequence[Any],
    accounts: Sequence[dict[str, Any]],
) -> list[str]:
    """校验主表 CF账号 列中的非空账号名都能在配置中找到。"""
    errors: list[str] = []
    for row in rows:
        hint = str(getattr(row, "cf_account", "") or "").strip()
        if not hint:
            continue
        try:
            account = find_account_by_name(accounts, hint)
        except ConfigError as exc:
            errors.append(f"域名 {row.domain} 的 CF账号 {hint!r}：{exc}")
            continue
        if account is None:
            errors.append(
                f"域名 {row.domain} 的 CF账号 {hint!r} 未在配置中找到"
            )
    return errors


def validate_row_cf_accounts(
    rows: Sequence[Any],
    accounts: Sequence[dict[str, Any]],
) -> None:
    errors = row_cf_account_errors(rows, accounts)
    if not errors:
        return
    detail = "\n".join(f"- {item}" for item in errors[:20])
    more = f"\n- 其余 {len(errors) - 20} 项略" if len(errors) > 20 else ""
    raise ConfigError(
        f"建站表 CF账号 校验失败：\n{detail}{more}\n"
        f"可用账号：{available_account_names(accounts)}；"
        "CF账号 只能填写配置文件中的账号名，空白表示使用默认账号。"
    )


def plan_row_accounts(
    rows: Sequence[Any],
    accounts: Sequence[dict[str, Any]],
    default_selector: str,
) -> RowAccountPlan:
    """把每行域名映射到目标 CF 账号。

    规则：表内 CF账号 非空时按账号名解析并优先；空白或没有该列的行使用
    ``--cf-account``(默认账号)。所有账号名在返回前完成校验，错误在联网写入前抛出。
    """
    hints = {
        str(getattr(row, "domain", "")): str(
            getattr(row, "cf_account", "") or ""
        ).strip()
        for row in rows
    }
    missing_domains = [
        str(getattr(row, "domain", ""))
        for row in rows
        if not hints.get(str(getattr(row, "domain", "")), "")
    ]
    default_account: dict[str, Any] | None = None
    if not rows:
        if not str(default_selector or "").strip():
            raise ConfigError(
                "主表为空，且未指定默认 Cloudflare 账号；请通过 --cf-account "
                "或 deploy_defaults.json 的 deploy.cf_account 指定。"
            )
        default_account = pick_account(accounts, default_selector)
    elif missing_domains:
        if not str(default_selector or "").strip():
            shown = "、".join(missing_domains[:10])
            more = (
                f" 等 {len(missing_domains)} 个行"
                if len(missing_domains) > 10
                else ""
            )
            raise ConfigError(
                f"主表以下域名行未填写 cf_account（CF账号）列：{shown}{more}；"
                "请补齐该列，或通过 --cf-account / deploy_defaults.json 的 "
                "deploy.cf_account 指定默认账号。"
            )
        default_account = pick_account(accounts, default_selector)
    validate_row_cf_accounts(rows, accounts)

    accounts_by_domain: dict[str, dict[str, Any]] = {}
    ordered_accounts: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    for row in rows:
        hint = hints.get(row.domain, "")
        if hint:
            account = find_account_by_name(accounts, hint)
            if account is None:  # validate_row_cf_accounts 已拦截，保留兜底
                raise ConfigError(
                    f"域名 {row.domain} 的 CF账号 {hint!r} 未在配置中找到"
                )
        else:
            if default_account is None:
                raise ConfigError(
                    f"域名 {row.domain} 的 CF账号 为空，但未解析到默认 Cloudflare 账号。"
                )
            account = default_account
        accounts_by_domain[row.domain] = account
        if id(account) not in seen_ids:
            seen_ids.add(id(account))
            ordered_accounts.append(account)
    if not ordered_accounts and default_account is not None:
        ordered_accounts.append(default_account)

    names = [account_display_name(account) for account in ordered_accounts]
    if len(set(names)) != len(names):
        raise ConfigError("Cloudflare 配置中使用的账号名存在重复，无法按 CF账号 列区分。")
    return RowAccountPlan(
        default_account=default_account,
        accounts_by_domain=accounts_by_domain,
        ordered_accounts=ordered_accounts,
        used_default=bool(missing_domains) or not rows,
    )


def _state_updater(
    state: ZoneState,
    updater: Any,
    updaters: Mapping[str, Any] | None,
) -> Any:
    if updaters:
        candidate = updaters.get(str(getattr(state, "cf_account", "") or ""))
        if candidate is not None:
            return candidate
    return updater


def make_updater(
    account: dict[str, Any],
    config: CloudflareConfig,
    stop_event: threading.Event,
) -> Any:
    cloudflare = deps.cloudflare()
    account_name = account_display_name(account)
    limiter = (
        cloudflare.ApiRateLimiter(min_interval=max(0.0, config.rate_interval))
        if config.rate_interval >= 0
        else None
    )
    return cloudflare.CloudflareDNSUpdater(
        auth_method=account["auth_method"],
        api_token=account.get("token"),
        api_email=account.get("email"),
        api_key=account.get("key"),
        max_workers=config.workers,
        account_name=account_name,
        rate_limiter=limiter,
        stop_event=stop_event,
    )


def zone_nameservers(zone: dict[str, Any]) -> tuple[str, str]:
    hosts = zone.get("name_servers") or zone.get("nameservers") or []
    if isinstance(hosts, str):
        hosts = [item.strip() for item in hosts.replace(";", ",").split(",")]
    if not isinstance(hosts, (list, tuple)):
        return ("", "")
    normalized: list[str] = []
    for host in hosts:
        text = str(host).strip().lower().rstrip(".")
        if text and text not in normalized:
            normalized.append(text)
    if len(normalized) < 2:
        return ("", "")
    return (normalized[0], normalized[1])


def is_zone_exists_error(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(marker in text for marker in _ZONE_EXISTS_MARKERS)


def is_zone_limit_error(exc: BaseException) -> bool:
    """判断是否为 Cloudflare 添加 zone 数量上限（HTTP 429 / code 1118）。"""
    text = str(exc).lower()
    return any(marker in text for marker in _ZONE_LIMIT_MARKERS)


class _ZoneLimitGuard:
    """按 CF 账号记录已触发添加 zone 上限（1118）的状态。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._blocked: set[str] = set()

    def block(self, account: str) -> None:
        key = str(account or "").strip()
        if not key:
            return
        with self._lock:
            self._blocked.add(key)

    def is_blocked(self, account: str) -> bool:
        key = str(account or "").strip()
        if not key:
            return False
        with self._lock:
            return key in self._blocked


def _state_from_zone(state: ZoneState, zone: dict[str, Any], action: str) -> None:
    state.zone_id = str(zone.get("id") or "")
    state.zone_status = str(zone.get("status") or "")
    state.nameservers = zone_nameservers(zone)
    state.zone_action = action


def prepare(
    rows: Sequence[DomainRow],
    config: CloudflareConfig,
    stop_event: threading.Event,
    logger: StageLogger,
    *,
    prefilled: Mapping[str, ZoneState] | None = None,
) -> CloudflareContext:
    """读取账号与现有 zone；不创建任何资源。

    支持按主表 ``CF账号`` 列逐行分配账号；空白行使用 ``--cf-account`` 指定的
    默认账号。所有账号名在读取 zone 前完成校验。``prefilled`` 提供已由部署
    记录确认的域名状态；这些域名不再查询所属账号的 zone 列表。
    """
    accounts = load_accounts(config.config_path)
    plan = plan_row_accounts(rows, accounts, config.account_selector)

    ordered_accounts = list(plan.ordered_accounts)
    primary_account = plan.default_account or (
        ordered_accounts[0] if ordered_accounts else None
    )
    if primary_account is None:
        primary_account = pick_account(accounts, config.account_selector)
    if not ordered_accounts:
        ordered_accounts = [primary_account]
    primary_name = account_display_name(primary_account)
    logger.info(
        "默认账号=%s，配置=%s，zone 并发=%d，请求间隔=%.2fs，账号数=%d",
        primary_name,
        config.config_path,
        config.workers,
        config.rate_interval,
        len(ordered_accounts),
    )
    if any(str(getattr(row, "cf_account", "") or "").strip() for row in rows):
        assignment_counts: dict[str, int] = {}
        for row in rows:
            assigned = plan.accounts_by_domain[row.domain]
            name = account_display_name(assigned)
            assignment_counts[name] = assignment_counts.get(name, 0) + 1
        logger.info(
            "按主表 CF账号 列分配：%s",
            "、".join(f"{name}={count}" for name, count in assignment_counts.items()),
        )

    prefilled_map = dict(prefilled or {})
    pending_accounts = {
        account_display_name(plan.accounts_by_domain[row.domain])
        for row in rows
        if row.domain not in prefilled_map
    }
    updaters: dict[str, Any] = {}
    account_map: dict[str, dict[str, Any]] = {}
    zones_by_account: dict[str, dict[str, dict[str, Any]]] = {}
    for account in ordered_accounts:
        name = account_display_name(account)
        updater = make_updater(account, config, stop_event)
        updaters[name] = updater
        account_map[name] = account
        if name not in pending_accounts:
            zones_by_account[name] = {}
            logger.info("账号 %s：全部域名由部署记录覆盖，跳过读取 zone 列表", name)
            continue
        logger.info("账号 %s：读取现有 zone ...", name)
        try:
            zones = updater.get_all_zones()
        except Exception as exc:
            raise StageError(f"读取 Cloudflare 账号 {name} 的 zone 列表失败：{exc}") from exc
        zones_by_account[name] = {
            str(zone.get("name") or "").strip().lower(): zone
            for zone in zones
            if zone.get("name")
        }
        logger.info("账号 %s：现有 zone=%d", name, len(zones_by_account[name]))

    primary_updater = updaters.get(primary_name)
    if primary_updater is None:
        primary_updater = make_updater(primary_account, config, stop_event)
        updaters[primary_name] = primary_updater
        account_map[primary_name] = primary_account
        logger.info("账号 %s：读取现有 zone ...", primary_name)
        try:
            zones = primary_updater.get_all_zones()
        except Exception as exc:
            raise StageError(f"读取 Cloudflare 账号 {primary_name} 的 zone 列表失败：{exc}") from exc
        zones_by_account[primary_name] = {
            str(zone.get("name") or "").strip().lower(): zone
            for zone in zones
            if zone.get("name")
        }
        logger.info("账号 %s：现有 zone=%d", primary_name, len(zones_by_account[primary_name]))

    states: list[ZoneState] = []
    reused = 0
    missing = 0
    skipped_by_ledger = 0
    for row in rows:
        assigned = plan.accounts_by_domain[row.domain]
        assigned_name = account_display_name(assigned)
        prefilled_state = prefilled_map.get(row.domain)
        if prefilled_state is not None:
            prefilled_state.cf_account = assigned_name
            if not prefilled_state.user:
                prefilled_state.user = row.user
            if not prefilled_state.registrar_hint:
                prefilled_state.registrar_hint = row.registrar
            if not prefilled_state.registrar_account:
                prefilled_state.registrar_account = row.registrar_account
            if not prefilled_state.email_prefixes:
                prefilled_state.email_prefixes = row.email_prefixes
                prefilled_state.email_prefixes_explicit = (
                    row.email_prefixes_explicit
                )
            if not prefilled_state.is_ledger_skipped("cf"):
                prefilled_state.mark_ledger_skipped("cf")
            states.append(prefilled_state)
            skipped_by_ledger += 1
            continue
        state = ZoneState(
            domain=row.domain,
            user=row.user,
            registrar_hint=row.registrar,
            registrar_account=row.registrar_account,
            email_prefixes=row.email_prefixes,
            email_prefixes_explicit=row.email_prefixes_explicit,
            cf_account=assigned_name,
        )
        zone = zones_by_account.get(assigned_name, {}).get(row.domain)
        if zone is not None:
            _state_from_zone(state, zone, "reused")
            reused += 1
        else:
            state.zone_action = "would-create"
            missing += 1
        states.append(state)
    logger.info(
        "现有 zone=%d，待创建=%d，目标域名=%d（部署记录跳过=%d）",
        reused,
        missing,
        len(rows),
        skipped_by_ledger,
    )
    return CloudflareContext(
        updater=primary_updater,
        account=primary_account,
        states=states,
        updaters=updaters,
        accounts=account_map,
    )


def resolve_record_type(ip: str, requested: str) -> str:
    value = str(requested or "auto").strip().upper()
    if value in {"A", "AAAA"}:
        return value
    try:
        return "AAAA" if ipaddress.ip_address(ip).version == 6 else "A"
    except ValueError:
        return "A"


def dns_record_names(config: CloudflareConfig) -> tuple[str, ...]:
    """返回需要写入的 DNS 记录名；默认只写 @ 与 www，不写泛解析。"""
    if config.include_wildcard:
        return ("@", "www", "*")
    return ("@", "www")


def _ensure_dns(
    *,
    updater: Any,
    state: ZoneState,
    ip: str,
    config: CloudflareConfig,
    logger: StageLogger,
) -> None:
    if not state.zone_id:
        return
    record_type = resolve_record_type(ip, config.record_type)
    statuses: list[str] = []
    cache: dict[str, Any] = {}
    for name in dns_record_names(config):
        try:
            status, message = updater.ensure_dns_record(
                state.zone_id,
                state.domain,
                name,
                record_type,
                ip,
                proxied=config.proxied,
                ttl=config.ttl,
                _records_cache=cache,
            )
        except Exception as exc:  # noqa: BLE001 - 单个记录失败不阻断域名其他记录
            status = "error"
            message = str(exc)
            state.add_error(f"dns {name}: {exc}")
        statuses.append(f"{name}:{status}")
        logger.info(
            "%s DNS %s %s -> %s [%s]%s",
            state.domain,
            record_type,
            name,
            ip,
            status,
            f"（{message}）" if message else "",
        )
    state.dns_status = ";".join(statuses)


def _apply_one(
    *,
    updater: Any,
    state: ZoneState,
    ip: str,
    config: CloudflareConfig,
    logger: StageLogger,
    account_name: str = "",
    zone_limit_guard: _ZoneLimitGuard | None = None,
) -> bool:
    """创建缺失 zone、补齐 DNS；返回该域名是否无错误。"""
    if zone_limit_guard is not None and zone_limit_guard.is_blocked(account_name):
        state.zone_action = "skipped-zone-limit"
        state.add_error(
            f"zone: 账号 {account_name} 已达到添加 zone 数量上限（1118），"
            "未继续创建；请先激活已有 pending zone 后重跑，部署记录会跳过已成功部分"
        )
        return False
    if state.zone_action != "reused":
        try:
            response = updater.create_zone(state.domain)
            zone = (response or {}).get("result") or {}
            _state_from_zone(state, zone, "created")
        except Exception as exc:  # noqa: BLE001
            # 创建结果不明（超时/5xx/已存在）时先回查一次，存在则按复用继续。
            try:
                zone = updater.get_zone_by_name(state.domain)
            except Exception:  # noqa: BLE001 - 回查失败按原始错误处理
                zone = None
            if zone:
                _state_from_zone(state, zone, "reused")
                logger.warning(
                    "%s 创建 zone 返回错误，但回查已存在，按复用继续：%s",
                    state.domain,
                    exc,
                )
            else:
                if zone_limit_guard is not None and is_zone_limit_error(exc):
                    zone_limit_guard.block(account_name)
                state.zone_action = "error"
                state.add_error(f"zone: {exc}")
                return False

    if not state.zone_id:
        state.add_error("zone: 未返回 zone_id")
        return False
    if not state.nameservers_ready:
        try:
            zone = updater.get_zone(state.zone_id)
            detail = (zone or {}).get("result") or {}
            state.nameservers = zone_nameservers(detail)
            if detail.get("status"):
                state.zone_status = str(detail.get("status"))
        except Exception as exc:  # noqa: BLE001
            logger.warning("%s 读取 zone 详情失败：%s", state.domain, exc)

    _ensure_dns(
        updater=updater,
        state=state,
        ip=ip,
        config=config,
        logger=logger,
    )
    return not state.errors


def apply(
    context: CloudflareContext,
    *,
    reverse_ip: str = "",
    reverse_ips: Mapping[str, str] | None = None,
    config: CloudflareConfig,
    logger: StageLogger,
    on_done: Callable[[ZoneState, bool], None] | None = None,
) -> None:
    """并发创建缺失 zone，并为目标域名补齐 DNS 记录。

    ``reverse_ips`` 按域名提供各自的入口 IP（反代服务器或后端自身）；
    未提供时回退到全表统一的 ``reverse_ip``。
    """
    if reverse_ips is not None:
        missing = [
            state.domain
            for state in context.states
            if not str(reverse_ips.get(state.domain) or "").strip()
        ]
        if missing:
            more = "…" if len(missing) > 10 else ""
            raise StageError(
                "以下域名缺少反代目标 IP："
                + "、".join(missing[:10])
                + more
            )
    elif not reverse_ip:
        raise StageError("Cloudflare DNS 记录需要反代服务器 IP，但当前为空。")

    states = context.states
    targets = [state for state in states if not state.is_ledger_skipped("cf")]
    skipped = len(states) - len(targets)
    if skipped:
        logger.info("部署记录跳过 CF zone/DNS：%d 个域名", skipped)
    reporter = ProgressReporter(
        logger,
        len(targets),
        label="zone/DNS 处理",
        min_interval=config.progress_interval,
    )
    if not targets:
        reporter.finish()
        logger.info("zone/DNS 全部由部署记录跳过")
        return

    default_account_name = (
        account_display_name(context.account) if context.account else ""
    )
    zone_limit_guard = _ZoneLimitGuard()

    def _account_name(state: ZoneState) -> str:
        return state.cf_account or default_account_name

    with ThreadPoolExecutor(
        max_workers=max(1, config.workers),
        thread_name_prefix="cf-zone",
    ) as pool:
        futures = {
            pool.submit(
                _apply_one,
                updater=context.updater_for(state),
                state=state,
                ip=(
                    str(reverse_ips.get(state.domain) or "").strip()
                    if reverse_ips is not None
                    else reverse_ip
                ),
                config=config,
                logger=logger,
                account_name=_account_name(state),
                zone_limit_guard=zone_limit_guard,
            ): state
            for state in targets
        }
        skipped_limit: list[ZoneState] = []
        for future in as_completed(futures):
            state = futures[future]
            try:
                ok = bool(future.result())
            except Exception as exc:  # noqa: BLE001 - 兜底，避免一个线程异常中断整批
                state.add_error(f"zone/dns: {exc}")
                ok = False
            if state.zone_action == "skipped-zone-limit":
                skipped_limit.append(state)
                reporter.advance(ok=False)
                continue
            if not ok:
                logger.warning("%s 处理失败：%s", state.domain, state.error_text())
            if on_done is not None:
                try:
                    on_done(state, ok)
                except Exception:  # noqa: BLE001 - 记录回调失败不阻断阶段
                    logger.exception("部署记录回调失败：%s", state.domain)
            reporter.advance(ok=ok)
    reporter.finish()

    if skipped_limit:
        by_account = Counter(
            _account_name(state) or "(默认)" for state in skipped_limit
        )
        for account_name, count in sorted(by_account.items()):
            logger.warning(
                "账号 %s 已达到添加 zone 数量上限（1118），已停止继续创建；"
                "本次因上限跳过 %d 个域名。请先激活已有 pending zone 后重跑，"
                "部署记录会跳过已成功部分。",
                account_name,
                count,
            )

    created = sum(1 for state in targets if state.zone_action == "created")
    reused = sum(1 for state in targets if state.zone_action == "reused")
    failed = sum(1 for state in targets if state.zone_action == "error")
    skipped_limit_count = sum(
        1 for state in targets if state.zone_action == "skipped-zone-limit"
    )
    logger.info(
        "zone 汇总：创建=%d，复用=%d，失败=%d，因上限跳过=%d，部署记录跳过=%d",
        created,
        reused,
        failed,
        skipped_limit_count,
        skipped,
    )


def _zone_status_text(zone: dict[str, Any]) -> str:
    return str(zone.get("status") or "").strip().lower()


def _is_not_found_error(exc: BaseException) -> bool:
    text = str(exc).lower()
    return "http 404" in text or "not found" in text


def remove_moved_zones(
    *,
    updater: Any,
    config: CloudflareConfig,
    dry_run: bool = True,
    offset: int = 0,
    limit: int = 0,
    logger: StageLogger,
) -> list[ZoneState]:
    """预览或删除当前账号中状态为 ``moved`` 的 zone。

    - 默认 ``dry_run=True`` 只读预览，不发送删除请求；
    - 实际删除前逐个回读 zone 详情，确认状态仍为 ``moved`` 才调用删除；
    - 删除结果写入返回的 ``ZoneState`` 列表，供结果 CSV 与汇总使用；
    - 操作只针对 ``moved`` 状态，不触碰 ``active`` / ``pending`` 等其他状态。
    """
    zones = updater.get_all_zones()
    moved = sorted(
        [zone for zone in zones if _zone_status_text(zone) == "moved"],
        key=lambda zone: str(zone.get("name") or "").strip().lower(),
    )
    total_moved = len(moved)
    selected = moved[max(0, int(offset)) :]
    if limit and int(limit) > 0:
        selected = selected[: int(limit)]
    if total_moved and not selected:
        raise ConfigError(
            f"--offset={offset}、--limit={limit} 未选中任何 moved zone"
            f"（账号中共 {total_moved} 个 moved zone）。"
        )

    logger.info(
        "账号 zone 总数=%d，moved=%d，本次候选=%d，模式=%s",
        len(zones),
        total_moved,
        len(selected),
        "预览（不删除）" if dry_run else "执行删除",
    )
    if not selected:
        if total_moved == 0:
            logger.info("没有状态为 moved 的 zone，无需清理")
        return []

    states = [
        ZoneState(
            domain=str(zone.get("name") or ""),
            zone_id=str(zone.get("id") or ""),
            zone_status="moved",
            zone_action="would-remove" if dry_run else "pending",
        )
        for zone in selected
    ]
    if dry_run:
        logger.info(
            "moved zone 预览完成：将删除 %d 个 moved zone；未发送删除请求，"
            "完整清单见结果 CSV",
            len(states),
        )
        return states

    reporter = ProgressReporter(
        logger,
        len(states),
        label="移除 moved zone",
        min_interval=config.progress_interval,
    )

    def _remove_one(state: ZoneState) -> bool:
        if not state.zone_id:
            state.zone_action = "error"
            state.add_error("remove-moved: 缺少 zone_id")
            return False
        try:
            response = updater.get_zone(state.zone_id) or {}
        except Exception as exc:  # noqa: BLE001 - 单 zone 回读失败不阻断其它项
            state.zone_action = "error"
            state.add_error(f"remove-moved 回读失败: {exc}")
            return False
        detail = response.get("result") if isinstance(response, dict) else None
        if not isinstance(detail, dict):
            detail = {}
        current_status = _zone_status_text(detail)
        if not current_status:
            state.zone_action = "error"
            state.add_error("remove-moved: 回读未返回 zone 状态，未删除")
            return False
        state.zone_status = current_status
        if current_status != "moved":
            state.zone_action = "skipped-not-moved"
            logger.warning(
                "%s 当前状态=%s，不再是 moved，已跳过删除",
                state.domain,
                current_status,
            )
            return True
        try:
            updater.delete_zone(state.zone_id)
        except Exception as exc:  # noqa: BLE001 - 单 zone 删除失败继续其它项
            if _is_not_found_error(exc):
                state.zone_action = "removed"
                logger.warning(
                    "%s 删除时返回不存在，按已移除处理：%s",
                    state.domain,
                    exc,
                )
                return True
            state.zone_action = "error"
            state.add_error(f"remove-moved: {exc}")
            return False
        state.zone_action = "removed"
        logger.info("%s 已删除 moved zone（id=%s）", state.domain, state.zone_id)
        return True

    with ThreadPoolExecutor(
        max_workers=max(1, config.workers),
        thread_name_prefix="cf-moved",
    ) as pool:
        futures = {pool.submit(_remove_one, state): state for state in states}
        for future in as_completed(futures):
            state = futures[future]
            try:
                ok = bool(future.result())
            except Exception as exc:  # noqa: BLE001 - 兜底，避免单线程异常中断整批
                state.zone_action = "error"
                state.add_error(f"remove-moved: {exc}")
                ok = False
            if not ok:
                logger.warning(
                    "%s 移除 moved zone 失败：%s",
                    state.domain,
                    state.error_text(),
                )
            reporter.advance(ok=ok)
    reporter.finish()

    removed = sum(1 for state in states if state.zone_action == "removed")
    skipped = sum(1 for state in states if state.zone_action == "skipped-not-moved")
    failed = sum(1 for state in states if state.zone_action == "error")
    logger.info(
        "moved zone 清理汇总：候选=%d，已删除=%d，跳过=%d，失败=%d",
        len(states),
        removed,
        skipped,
        failed,
    )
    try:
        remaining = updater.get_all_zones()
        remaining_moved = sum(
            1 for zone in remaining if _zone_status_text(zone) == "moved"
        )
        logger.info(
            "删除后回查：账号 zone 总数=%d，剩余 moved=%d",
            len(remaining),
            remaining_moved,
        )
    except Exception as exc:  # noqa: BLE001 - 回查失败不改变已执行结果
        logger.warning("删除后回查 zone 列表失败：%s", exc)
    return states


def load_globals(
    config_path: Path | None,
    defaults_path: Path | None = None,
) -> dict[str, Any]:
    """读取默认参数 JSON；未指定独立默认参数文件时读取账号配置自身。"""
    path = defaults_path if defaults_path is not None else config_path
    if path is None:
        return {}
    cloudflare = deps.cloudflare()
    try:
        return cloudflare.load_cf_globals(str(path))
    except ValueError as exc:
        raise ConfigError(f"Cloudflare 默认参数配置无效：{exc}") from exc


def resolve_provision_settings(config: CloudflareConfig) -> ProvisionSettings:
    """合并命令行显式值与默认参数 JSON 顶层字段。

    优先级：命令行选项 > 默认参数 JSON 顶层字段 > 内置默认值。
    默认参数可来自独立的 cf_config.json（与账号 CSV/Excel 同目录自动配对或
    通过 --cf-defaults 指定），也可来自旧版内联账号 JSON 自身。
    """
    globals_ = load_globals(config.config_path, config.defaults_path)
    ssl_mode = str(config.ssl_mode or globals_.get("ssl_mode") or "").strip()
    forward_email = normalize_forward_email(config.forward_email)
    fallback_forward_email = normalize_forward_email(
        getattr(config, "fallback_forward_email", "")
        or globals_.get("default_forward_email")
    )
    raw_prefixes = (
        getattr(config, "default_email_prefixes", "")
        or globals_.get("default_email_prefixes")
        or ""
    )
    try:
        default_email_prefixes = normalize_email_prefixes(raw_prefixes)
    except ValueError as exc:
        raise ConfigError(f"Cloudflare 默认邮箱前缀配置无效：{exc}") from exc
    security = (
        bool(config.security)
        if config.security is not None
        else bool(globals_.get("security_mode", 0))
    )
    optimize = True if config.optimize is None else bool(config.optimize)
    return ProvisionSettings(
        ssl_mode=ssl_mode,
        forward_email=forward_email,
        fallback_forward_email=fallback_forward_email,
        default_email_prefixes=default_email_prefixes,
        security=security,
        optimize=optimize,
    )


def missing_provision_settings(config: CloudflareConfig) -> list[str]:
    """列出未配置的 provision 默认项，供启动阶段提示用户。"""
    settings = resolve_provision_settings(config)
    missing: list[str] = []
    if not settings.ssl_mode:
        missing.append("ssl_mode（可用 --ssl-mode 指定）")
    if not settings.forward_email and not settings.fallback_forward_email:
        has_account_email = False
        if config.config_path.exists():
            try:
                accounts = load_accounts(config.config_path)
            except Exception:  # noqa: BLE001 - 配置错误由后续预检拦截
                accounts = []
            has_account_email = any(
                settings.forward_email_for(account) for account in accounts
            )
        if not has_account_email:
            missing.append(
                "账号注册邮箱/forward_email 或 default_forward_email"
                "（可用 --forward-email 指定）"
            )
    if config.security is None and not settings.security:
        missing.append("security_mode（可用 --security 开启）")
    return missing


def provision_config_from_options(options: Any) -> CloudflareConfig:
    """由 DeployOptions 构造 provision 阶段使用的 CloudflareConfig。"""
    return CloudflareConfig(
        config_path=options.cf_config,
        account_selector=options.cf_account,
        defaults_path=getattr(options, "cf_defaults", None),
        workers=options.cf_workers,
        rate_interval=options.cf_rate_interval,
        record_type=options.record_type,
        proxied=options.proxied,
        ttl=options.ttl,
        include_wildcard=bool(getattr(options, "include_wildcard", False)),
        ssl_mode=options.ssl_mode,
        forward_email=options.forward_email,
        fallback_forward_email=getattr(options, "forward_email_fallback", ""),
        default_email_prefixes=getattr(options, "default_email_prefixes", ""),
        security=options.security,
        optimize=options.optimize,
        progress_interval=options.progress_interval,
        verbose=options.verbose,
    )


def _provision_one(
    *,
    cloudflare: Any,
    updater: Any,
    state: ZoneState,
    options: Any,
) -> dict[str, str]:
    result = cloudflare.provision_zone(
        updater, state.zone_id, state.domain, state.domain, options
    )
    state.provision = result
    if result.get("error"):
        state.add_error(f"provision: {result['error']}")
    for key in ("activation", "record_status", "email_status", "ssl_status", "security_status"):
        value = str(result.get(key) or "")
        if value.startswith("error:"):
            state.add_error(f"provision {key}: {value}")
    return result


def provision_with_updater(
    *,
    updater: Any,
    states: Sequence[ZoneState],
    config: CloudflareConfig,
    reverse_ip: str = "",
    reverse_ips: Mapping[str, str] | None = None,
    logger: StageLogger,
    updaters: Mapping[str, Any] | None = None,
    accounts: Mapping[str, Mapping[str, Any]] | None = None,
    on_done: Callable[[ZoneState, bool], None] | None = None,
) -> None:
    """``provision`` 的实际实现；单独暴露 updater 便于 pipeline 复用连接。

    ``reverse_ips`` 按域名提供各自的入口 IP；未提供时回退到全表统一的
    ``reverse_ip``。每条 DNS 记录的类型按所属域名的目标 IP 单独判定。
    ``accounts`` 按 CF 账号显示名提供账号配置，用于按账号解析默认转发邮箱。
    """
    cloudflare = deps.cloudflare()
    settings = resolve_provision_settings(config)
    ssl_mode = settings.ssl_mode
    security = settings.security
    account_map = dict(accounts or {})
    if reverse_ips is not None:
        missing = [
            state.domain
            for state in states
            if not str(reverse_ips.get(state.domain) or "").strip()
        ]
        if missing:
            more = "…" if len(missing) > 10 else ""
            raise StageError(
                "以下域名缺少反代目标 IP："
                + "、".join(missing[:10])
                + more
            )
    elif not reverse_ip:
        raise StageError("Cloudflare provision 需要反代服务器 IP，但当前为空。")
    targets = [
        state
        for state in states
        if state.zone_id and not state.is_ledger_skipped("provision")
    ]
    skipped = sum(
        1
        for state in states
        if state.zone_id and state.is_ledger_skipped("provision")
    )
    if skipped:
        logger.info("部署记录跳过 CF provision：%d 个域名", skipped)
    reporter = ProgressReporter(
        logger,
        len(targets),
        label="CF provision",
        min_interval=config.progress_interval,
    )
    if not targets:
        reporter.finish()
        return

    def _run(state: ZoneState) -> bool:
        try:
            ip = (
                str(reverse_ips.get(state.domain) or "").strip()
                if reverse_ips is not None
                else reverse_ip
            )
            record_type = resolve_record_type(ip, config.record_type)
            records = [
                {
                    "name": name,
                    "type": record_type,
                    "content": ip,
                    "proxied": config.proxied,
                    "ttl": config.ttl,
                    "priority": None,
                }
                for name in dns_record_names(config)
            ]
            account = (
                account_map.get(state.cf_account)
                if state.cf_account
                else None
            )
            email_prefixes = settings.email_prefixes_for(
                state.email_prefixes,
                explicit=state.email_prefixes_explicit,
            )
            options = cloudflare.ZoneProvisionOptions(
                records=records,
                forward_email=settings.forward_email_for(account),
                email_prefixes=email_prefixes,
                ssl_mode=ssl_mode,
                do_dns=True,
                do_activation=False,
                do_email=True,
                do_ssl=bool(ssl_mode),
                do_security=security,
                do_optimize=settings.optimize,
                allow_multi_value=False,
                verbose=config.verbose,
            )
            _provision_one(
                cloudflare=cloudflare,
                updater=_state_updater(state, updater, updaters),
                state=state,
                options=options,
            )
        except Exception as exc:  # noqa: BLE001 - 单域名失败不阻断批次
            state.add_error(f"provision: {exc}")
            return False
        return not state.errors

    with ThreadPoolExecutor(
        max_workers=max(1, config.workers),
        thread_name_prefix="cf-provision",
    ) as pool:
        futures = {pool.submit(_run, state): state for state in targets}
        for future in as_completed(futures):
            state = futures[future]
            try:
                ok = bool(future.result())
            except Exception as exc:  # noqa: BLE001
                state.add_error(f"provision: {exc}")
                ok = False
            if not ok:
                logger.warning("%s provision 失败：%s", state.domain, state.error_text())
            if on_done is not None:
                try:
                    on_done(state, ok)
                except Exception:  # noqa: BLE001 - 记录回调失败不阻断阶段
                    logger.exception("部署记录回调失败：%s", state.domain)
            reporter.advance(ok=ok)
    reporter.finish()


def backfill_deferred_email(
    *,
    updater: Any,
    states: Sequence[ZoneState],
    config: CloudflareConfig,
    logger: StageLogger,
    updaters: Mapping[str, Any] | None = None,
    accounts: Mapping[str, Mapping[str, Any]] | None = None,
    on_done: Callable[[ZoneState, bool], None] | None = None,
) -> int:
    """在 zone 激活后补配此前因 pending 被延期的邮箱转发。

    只处理 ``email_status == deferred:requires-active-zone`` 且当前 zone 已激活的条目；
    目标邮箱未验证时会被 Cloudflare 记为 ``pending_verification``，需要人工验证后重跑。
    ``accounts`` 按 CF 账号显示名提供账号配置，用于按账号解析默认转发邮箱。
    """
    settings = resolve_provision_settings(config)
    account_map = dict(accounts or {})

    def _forward_email_for(state: ZoneState) -> str:
        account = (
            account_map.get(state.cf_account) if state.cf_account else None
        )
        return settings.forward_email_for(account)

    targets = [
        state
        for state in states
        if state.zone_id
        and state.activation == "active"
        and state.provision.get("email_status") == "deferred:requires-active-zone"
        and _forward_email_for(state)
    ]
    if not targets:
        return 0

    logger.info("zone 已激活，补配邮箱转发：%d 个域名", len(targets))

    def _run(state: ZoneState) -> None:
        state_updater = _state_updater(state, updater, updaters)
        forward_email = _forward_email_for(state)
        try:
            email_prefixes = settings.email_prefixes_for(
                state.email_prefixes,
                explicit=state.email_prefixes_explicit,
            )
            state.provision["email_mode"] = (
                "prefix-only" if email_prefixes else "catch-all"
            )
            state.provision["email_prefixes"] = email_prefixes
            if email_prefixes:
                status, message, records = state_updater.configure_email_routing(
                    state.zone_id,
                    state.domain,
                    forward_email,
                    email_prefixes=email_prefixes,
                )
            else:
                status, message, records = state_updater.configure_email_routing(
                    state.zone_id, state.domain, forward_email
                )
            value = status if status == "ok" else f"{status}:{message}"
            state.provision["email_status"] = value
            if status == "ok":
                logger.info("%s 邮箱转发已补配到 %s", state.domain, forward_email)
                if config.verbose:
                    for item in records:
                        logger.info("%s 邮箱记录：%s", state.domain, item)
            elif status == "pending_verification":
                logger.warning(
                    "%s 邮箱转发等待目标邮箱验证：%s；请先在 CF 账号 %s 完成该目标邮箱验证后重跑部署",
                    state.domain,
                    value,
                    state.cf_account or "(未指定)",
                )
            else:
                state.add_error(f"provision email: {value}")
                logger.warning("%s 邮箱转发补配失败：%s", state.domain, value)
        except Exception as exc:  # noqa: BLE001 - 单个域名失败不阻断其它域名
            state.provision.setdefault(
                "email_mode",
                "prefix-only"
                if getattr(state, "email_prefixes", "")
                else "catch-all",
            )
            state.provision.setdefault(
                "email_prefixes", getattr(state, "email_prefixes", "")
            )
            state.provision["email_status"] = f"error:{exc}"
            state.add_error(f"provision email: {exc}")
            logger.warning("%s 邮箱转发补配失败：%s", state.domain, exc)

    with ThreadPoolExecutor(
        max_workers=max(1, config.workers),
        thread_name_prefix="cf-email",
    ) as pool:
        futures = {pool.submit(_run, state): state for state in targets}
        for future in as_completed(futures):
            state = futures[future]
            future.result()
            if on_done is not None:
                try:
                    on_done(
                        state,
                        state.provision.get("email_status") == "ok",
                    )
                except Exception:  # noqa: BLE001 - 记录回调失败不阻断阶段
                    logger.exception("部署记录回调失败：%s", state.domain)
    return len(targets)


def refresh_states(
    *,
    updater: Any,
    states: Sequence[ZoneState],
    workers: int,
    logger: StageLogger,
    updaters: Mapping[str, Any] | None = None,
) -> tuple[int, int, int]:
    """只刷新未激活的 zone；返回 (active, pending, errors)。"""
    pending = [
        state
        for state in states
        if state.zone_id and state.activation != "active"
    ]
    if not pending:
        return (
            sum(1 for state in states if state.activation == "active"),
            0,
            0,
        )

    def _refresh(state: ZoneState) -> None:
        state_updater = _state_updater(state, updater, updaters)
        try:
            response = state_updater.get_zone(state.zone_id)
            zone = (response or {}).get("result") or {}
            status = str(zone.get("status") or "")
            state.zone_status = status or state.zone_status
            state.nameservers = zone_nameservers(zone) or state.nameservers
            state.activation = "active" if status == "active" else f"pending:{status}"
        except Exception as exc:  # noqa: BLE001 - 轮询错误保留到下一轮
            state.activation = f"error:{exc}"

    with ThreadPoolExecutor(
        max_workers=max(1, workers),
        thread_name_prefix="cf-activation",
    ) as pool:
        futures = [pool.submit(_refresh, state) for state in pending]
        for future in as_completed(futures):
            future.result()

    active = sum(1 for state in states if state.activation == "active")
    errors = sum(1 for state in pending if state.activation.startswith("error:"))
    return active, len(states) - active, errors


def trigger_activation_checks(
    *,
    updater: Any,
    states: Sequence[ZoneState],
    already_triggered: set[str],
    logger: StageLogger,
    updaters: Mapping[str, Any] | None = None,
) -> int:
    count = 0
    for state in states:
        if state.activation == "active" or state.domain in already_triggered:
            continue
        if not state.zone_id:
            continue
        already_triggered.add(state.domain)
        try:
            _state_updater(state, updater, updaters).trigger_activation_check(
                state.zone_id
            )
            count += 1
        except Exception as exc:  # noqa: BLE001 - 触发失败不判域名失败
            logger.warning("%s 触发激活检查失败：%s", state.domain, exc)
    return count


# 兼容旧函数名；pipeline 使用 provision_with_updater。
def provision_states(
    *,
    updater: Any,
    states: Sequence[ZoneState],
    config: CloudflareConfig,
    reverse_ip: str,
    logger: StageLogger,
    updaters: Mapping[str, Any] | None = None,
    accounts: Mapping[str, Mapping[str, Any]] | None = None,
) -> None:
    provision_with_updater(
        updater=updater,
        states=states,
        config=config,
        reverse_ip=reverse_ip,
        logger=logger,
        updaters=updaters,
        accounts=accounts,
    )
