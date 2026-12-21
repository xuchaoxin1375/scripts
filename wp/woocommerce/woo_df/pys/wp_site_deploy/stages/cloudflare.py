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
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .. import deps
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


@dataclass
class CloudflareConfig:
    config_path: Path
    account_selector: str
    workers: int = 5
    rate_interval: float = 0.5
    record_type: str = "auto"
    proxied: bool = True
    ttl: int = 1
    ssl_mode: str = ""
    forward_email: str = ""
    security: bool | None = None
    optimize: bool | None = None
    progress_interval: float = 2.0
    verbose: bool = False


@dataclass
class ProvisionSettings:
    ssl_mode: str = ""
    forward_email: str = ""
    security: bool = False
    optimize: bool = True


@dataclass
class CloudflareContext:
    updater: Any
    account: dict[str, Any]
    states: list[ZoneState]


def load_accounts(config_path: Path) -> list[dict[str, Any]]:
    cloudflare = deps.cloudflare()
    try:
        accounts = cloudflare.get_cf_accounts(str(config_path))
    except SystemExit as exc:
        raise ConfigError(
            f"Cloudflare 配置读取失败（{config_path}）；请检查格式与必需列。"
        ) from exc
    if not accounts:
        raise ConfigError(f"Cloudflare 配置中没有可用账号：{config_path}")
    return accounts


def pick_account(accounts: Sequence[dict[str, Any]], selector: str) -> dict[str, Any]:
    target = str(selector or "").strip()
    if not target:
        raise ConfigError("必须通过 --cf-account 指定 Cloudflare 账号。")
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


def make_updater(
    account: dict[str, Any],
    config: CloudflareConfig,
    stop_event: threading.Event,
) -> Any:
    cloudflare = deps.cloudflare()
    account_name = str(account.get("name") or account.get("email") or "unknown")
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
) -> CloudflareContext:
    """读取账号与现有 zone；不创建任何资源。"""
    accounts = load_accounts(config.config_path)
    account = pick_account(accounts, config.account_selector)
    account_name = str(account.get("name") or account.get("email") or "unknown")
    updater = make_updater(account, config, stop_event)

    logger.info(
        "账号=%s，配置=%s，zone 并发=%d，请求间隔=%.2fs",
        account_name,
        config.config_path,
        config.workers,
        config.rate_interval,
    )
    zones = updater.get_all_zones()
    by_name = {
        str(zone.get("name") or "").strip().lower(): zone
        for zone in zones
        if zone.get("name")
    }
    states: list[ZoneState] = []
    reused = 0
    missing = 0
    for row in rows:
        state = ZoneState(
            domain=row.domain,
            user=row.user,
            registrar_hint=row.registrar,
        )
        zone = by_name.get(row.domain)
        if zone is not None:
            _state_from_zone(state, zone, "reused")
            reused += 1
        else:
            state.zone_action = "would-create"
            missing += 1
        states.append(state)
    logger.info("现有 zone=%d，待创建=%d，目标域名=%d", reused, missing, len(rows))
    return CloudflareContext(updater=updater, account=account, states=states)


def _resolve_record_type(ip: str, requested: str) -> str:
    value = str(requested or "auto").strip().upper()
    if value in {"A", "AAAA"}:
        return value
    try:
        return "AAAA" if ipaddress.ip_address(ip).version == 6 else "A"
    except ValueError:
        return "A"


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
    record_type = _resolve_record_type(ip, config.record_type)
    statuses: list[str] = []
    cache: dict[str, Any] = {}
    for name in ("@", "www", "*"):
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
        if config.verbose or status == "error":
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
) -> bool:
    """创建缺失 zone、补齐 DNS；返回该域名是否无错误。"""
    if state.zone_action != "reused":
        try:
            response = updater.create_zone(state.domain)
            zone = (response or {}).get("result") or {}
            _state_from_zone(state, zone, "created")
        except Exception as exc:  # noqa: BLE001
            if is_zone_exists_error(exc):
                try:
                    zone = updater.get_zone_by_name(state.domain)
                except Exception:  # noqa: BLE001 - 已存在错误下再查一次，失败按无 zone 处理
                    zone = None
                if zone:
                    _state_from_zone(state, zone, "reused")
                else:
                    state.zone_action = "error"
                    state.add_error(f"zone: {exc}")
                    return False
            else:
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
    reverse_ip: str,
    config: CloudflareConfig,
    logger: StageLogger,
) -> None:
    """并发创建缺失 zone，并为所有目标域名补齐 DNS 记录。"""
    if not reverse_ip:
        raise StageError("Cloudflare DNS 记录需要反代服务器 IP，但当前为空。")

    states = context.states
    reporter = ProgressReporter(
        logger,
        len(states),
        label="zone/DNS 处理",
        min_interval=config.progress_interval,
    )
    if not states:
        reporter.finish()
        return

    with ThreadPoolExecutor(
        max_workers=max(1, config.workers),
        thread_name_prefix="cf-zone",
    ) as pool:
        futures = {
            pool.submit(
                _apply_one,
                updater=context.updater,
                state=state,
                ip=reverse_ip,
                config=config,
                logger=logger,
            ): state
            for state in states
        }
        for future in as_completed(futures):
            state = futures[future]
            try:
                ok = bool(future.result())
            except Exception as exc:  # noqa: BLE001 - 兜底，避免一个线程异常中断整批
                state.add_error(f"zone/dns: {exc}")
                ok = False
            if not ok:
                logger.warning("%s 处理失败：%s", state.domain, state.error_text())
            reporter.advance(ok=ok)
    reporter.finish()

    created = sum(1 for state in states if state.zone_action == "created")
    reused = sum(1 for state in states if state.zone_action == "reused")
    failed = sum(1 for state in states if state.zone_action == "error")
    logger.info("zone 汇总：创建=%d，复用=%d，失败=%d", created, reused, failed)


def load_globals(config_path: Path) -> dict[str, Any]:
    cloudflare = deps.cloudflare()
    return cloudflare.load_cf_globals(str(config_path))


def resolve_provision_settings(config: CloudflareConfig) -> ProvisionSettings:
    """合并命令行显式值与 cf_config JSON 顶层默认值。

    优先级：命令行选项 > JSON 顶层字段 > 内置默认值。
    CSV/Excel 配置没有顶层字段，未传命令行选项时对应步骤保持关闭。
    """
    globals_ = load_globals(config.config_path)
    ssl_mode = str(config.ssl_mode or globals_.get("ssl_mode") or "").strip()
    forward_email = str(
        config.forward_email or globals_.get("default_forward_email") or ""
    ).strip()
    security = (
        bool(config.security)
        if config.security is not None
        else bool(globals_.get("security_mode", 0))
    )
    optimize = True if config.optimize is None else bool(config.optimize)
    return ProvisionSettings(
        ssl_mode=ssl_mode,
        forward_email=forward_email,
        security=security,
        optimize=optimize,
    )


def missing_provision_settings(config: CloudflareConfig) -> list[str]:
    """列出未配置的 provision 默认项，供启动阶段提示用户。"""
    settings = resolve_provision_settings(config)
    missing: list[str] = []
    if not settings.ssl_mode:
        missing.append("ssl_mode（可用 --ssl-mode 指定）")
    if not settings.forward_email:
        missing.append("default_forward_email（可用 --forward-email 指定）")
    if config.security is None and not settings.security:
        missing.append("security_mode（可用 --security 开启）")
    return missing


def provision_config_from_options(options: Any) -> CloudflareConfig:
    """由 DeployOptions 构造 provision 阶段使用的 CloudflareConfig。"""
    return CloudflareConfig(
        config_path=options.cf_config,
        account_selector=options.cf_account,
        workers=options.cf_workers,
        rate_interval=options.cf_rate_interval,
        record_type=options.record_type,
        proxied=options.proxied,
        ttl=options.ttl,
        ssl_mode=options.ssl_mode,
        forward_email=options.forward_email,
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
    reverse_ip: str,
    logger: StageLogger,
) -> None:
    """``provision`` 的实际实现；单独暴露 updater 便于 pipeline 复用连接。"""
    cloudflare = deps.cloudflare()
    settings = resolve_provision_settings(config)
    forward_email = settings.forward_email
    ssl_mode = settings.ssl_mode
    security = settings.security
    record_type = _resolve_record_type(reverse_ip, config.record_type)
    records = [
        {
            "name": "@",
            "type": record_type,
            "content": reverse_ip,
            "proxied": config.proxied,
            "ttl": config.ttl,
            "priority": None,
        },
        {
            "name": "www",
            "type": record_type,
            "content": reverse_ip,
            "proxied": config.proxied,
            "ttl": config.ttl,
            "priority": None,
        },
    ]
    options = cloudflare.ZoneProvisionOptions(
        records=records,
        forward_email=forward_email,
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
    targets = [state for state in states if state.zone_id]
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
            _provision_one(
                cloudflare=cloudflare,
                updater=updater,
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
            reporter.advance(ok=ok)
    reporter.finish()


def backfill_deferred_email(
    *,
    updater: Any,
    states: Sequence[ZoneState],
    config: CloudflareConfig,
    logger: StageLogger,
) -> int:
    """在 zone 激活后补配此前因 pending 被延期的邮箱转发。

    只处理 ``email_status == deferred:requires-active-zone`` 且当前 zone 已激活的条目；
    目标邮箱未验证时会被 Cloudflare 记为 ``pending_verification``，需要人工验证后重跑。
    """
    settings = resolve_provision_settings(config)
    forward_email = settings.forward_email
    if not forward_email:
        return 0
    targets = [
        state
        for state in states
        if state.zone_id
        and state.activation == "active"
        and state.provision.get("email_status") == "deferred:requires-active-zone"
    ]
    if not targets:
        return 0

    logger.info("zone 已激活，补配邮箱转发：%d 个域名", len(targets))

    def _run(state: ZoneState) -> None:
        try:
            status, message, records = updater.configure_email_routing(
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
                    "%s 邮箱转发等待目标邮箱验证：%s；完成验证后重跑部署",
                    state.domain,
                    value,
                )
            else:
                state.add_error(f"provision email: {value}")
                logger.warning("%s 邮箱转发补配失败：%s", state.domain, value)
        except Exception as exc:  # noqa: BLE001 - 单个域名失败不阻断其它域名
            state.provision["email_status"] = f"error:{exc}"
            state.add_error(f"provision email: {exc}")
            logger.warning("%s 邮箱转发补配失败：%s", state.domain, exc)

    with ThreadPoolExecutor(
        max_workers=max(1, config.workers),
        thread_name_prefix="cf-email",
    ) as pool:
        futures = [pool.submit(_run, state) for state in targets]
        for future in as_completed(futures):
            future.result()
    return len(targets)


def refresh_states(
    *,
    updater: Any,
    states: Sequence[ZoneState],
    workers: int,
    logger: StageLogger,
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
        try:
            response = updater.get_zone(state.zone_id)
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
) -> int:
    count = 0
    for state in states:
        if state.activation == "active" or state.domain in already_triggered:
            continue
        if not state.zone_id:
            continue
        already_triggered.add(state.domain)
        try:
            updater.trigger_activation_check(state.zone_id)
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
) -> None:
    provision_with_updater(
        updater=updater,
        states=states,
        config=config,
        reverse_ip=reverse_ip,
        logger=logger,
    )
