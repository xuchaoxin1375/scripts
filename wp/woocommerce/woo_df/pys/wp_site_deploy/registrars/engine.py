"""与具体域名商无关的批量 nameservers 更新引擎。"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass

from ..logging_utils import ProgressReporter, StageLogger
from ..models import ZoneState
from .base import (
    RegistrarDnssecResult,
    RegistrarDnssecSnapshot,
    RegistrarDomain,
    RegistrarError,
    RegistrarProvider,
    RegistrarUpdateResult,
    normalize_nameservers,
)
from .labels import (
    MANUAL_REASON_ACCOUNT_NOT_COVERED,
    MANUAL_REASON_NO_API_PROVIDER,
    MANUAL_REASON_PROVIDER_NOT_CONFIGURED,
    MANUAL_REASON_READ_ONLY_PROVIDER,
    MANUAL_REASON_REGISTRAR_NOT_INTEGRATED,
    MANUAL_REASON_UNMATCHED_PROVIDER,
)
from .registry import available_providers


@dataclass(frozen=True)
class NsUpdateSummary:
    total: int = 0
    updated: int = 0
    unchanged: int = 0
    manual: int = 0
    failed: int = 0
    unverified: int = 0
    blocked: int = 0
    dry_run: bool = False


@dataclass(frozen=True)
class DnssecSummary:
    total: int = 0
    disabled: int = 0
    unchanged: int = 0
    would_disable: int = 0
    manual: int = 0
    failed: int = 0
    unverified: int = 0
    disable: bool = False


def _describe_providers(providers: Sequence[RegistrarProvider]) -> str:
    if not providers:
        return "(无；全部按手动处理)"
    parts: list[str] = []
    for provider in providers:
        describe = getattr(provider, "describe", None)
        if callable(describe):
            try:
                text = str(describe())
            except Exception:  # noqa: BLE001 - 摘要失败不影响执行
                text = ""
            if text:
                parts.append(text)
                continue
        parts.append(str(getattr(provider, "name", "") or provider.__class__.__name__))
    return "、".join(parts)


def _ordered_providers(
    providers: Sequence[RegistrarProvider],
    registrar_hint: str = "",
) -> list[RegistrarProvider]:
    """注册商提示存在时把对应适配器排在前面，其余保持原顺序。"""
    ordered = list(providers)
    hint = str(registrar_hint or "").strip().lower()
    if not hint:
        return ordered
    preferred = [
        provider
        for provider in ordered
        if str(getattr(provider, "name", "")).strip().lower() == hint
    ]
    if not preferred:
        return ordered
    preferred_ids = {id(provider) for provider in preferred}
    return preferred + [
        provider for provider in ordered if id(provider) not in preferred_ids
    ]


def find_domain_owner(
    providers: Sequence[RegistrarProvider],
    domain: str,
    registrar_hint: str = "",
    registrar_account: str = "",
) -> tuple[RegistrarProvider | None, RegistrarDomain | None, list[str]]:
    """只读查找域名归属与当前 NS（供 cf-status 等只读检查复用）。

    返回 ``(provider, domain_info, errors)``；规则与 NS 更新引擎一致：
    注册商提示对应适配器优先，未命中或出错时继续尝试其他适配器；
    全部未命中且存在查询错误时由调用方判定为 error，否则判定为未找到。
    """
    return _find_owner(providers, domain, registrar_hint, registrar_account)


def _find_owner(
    providers: Sequence[RegistrarProvider],
    domain: str,
    registrar_hint: str = "",
    registrar_account: str = "",
) -> tuple[RegistrarProvider | None, RegistrarDomain | None, list[str]]:
    """按配置顺序尝试所有 API 域名商；表内注册商提示仅用于优先尝试。

    返回 ``(provider, domain_info, errors)``：
    - 提示对应适配器先尝试，未命中或出错时继续按原顺序尝试其他适配器；
    - 命中某个域名商时立即返回，其他域名商的错误不影响结果；
    - 全部未命中且有错误时由调用方判定为 error，否则判定为 manual。
    """
    errors: list[str] = []
    account_hint = str(registrar_account or "").strip()
    for provider in _ordered_providers(providers, registrar_hint):
        try:
            hinted_finder = getattr(
                provider, "find_domain_with_account_hint", None
            )
            if account_hint and callable(hinted_finder):
                info = hinted_finder(domain, account_hint)
            else:
                info = provider.find_domain(domain)
        except Exception as exc:  # noqa: BLE001 - 单个域名商失败继续尝试其他域名商
            message = str(exc).strip() or exc.__class__.__name__
            errors.append(f"{provider.name}: {message}")
            continue
        if info is not None:
            return provider, info, errors
    return None, None, errors


def _manual_reason(
    *,
    registrar_hint: str,
    configured_names: set[str],
    registered_names: set[str],
) -> str:
    """区分 manual 的具体阻碍，便于汇总分组和生成待办。"""
    hint = str(registrar_hint or "").strip().lower()
    if hint and hint not in registered_names and hint not in configured_names:
        return MANUAL_REASON_REGISTRAR_NOT_INTEGRATED
    if hint and hint in registered_names and hint not in configured_names:
        return MANUAL_REASON_PROVIDER_NOT_CONFIGURED
    if not configured_names:
        return MANUAL_REASON_NO_API_PROVIDER
    if hint:
        return MANUAL_REASON_ACCOUNT_NOT_COVERED
    return MANUAL_REASON_UNMATCHED_PROVIDER


def _provider_has(provider: RegistrarProvider, capability: str, method: str) -> bool:
    capabilities = getattr(provider, "capabilities", frozenset())
    if capability not in capabilities:
        return False
    return callable(getattr(provider, method, None))


def _normalize_dnssec_status(value: object) -> str:
    text = str(value or "").strip().lower()
    if text in ("enabled", "disabled", "unknown"):
        return text
    return "unknown"


def _read_dnssec_snapshot(
    provider: RegistrarProvider,
    domain: str,
    account: str,
) -> RegistrarDnssecSnapshot:
    if not _provider_has(provider, "dnssec.read", "read_dnssec"):
        raise RegistrarError(f"{provider.name} 未提供 DNSSEC 状态读取能力")
    return provider.read_dnssec(domain, account=account)


def _check_ns_dnssec(
    provider: RegistrarProvider,
    domain: str,
    account: str,
    state: ZoneState,
    *,
    allow_risk: bool,
    logger: StageLogger,
) -> bool:
    """NS 更新前检查 DNSSEC；返回 False 表示已记录阻止或错误，不应继续写 NS。"""
    try:
        snapshot = _read_dnssec_snapshot(provider, domain, account)
    except Exception as exc:  # noqa: BLE001 - 读取失败时不冒险写 NS
        message = str(exc).strip() or exc.__class__.__name__
        state.ns_action = "error"
        state.add_error(f"ns: 读取 DNSSEC 状态失败：{message}")
        logger.warning("%s 读取 DNSSEC 状态失败：%s", domain, message)
        return False
    status = _normalize_dnssec_status(getattr(snapshot, "status", ""))
    state.dnssec_provider = state.ns_provider
    state.dnssec_status = status
    if status == "disabled":
        return True
    if allow_risk:
        logger.warning(
            "%s 已显式放行 DNSSEC 风险（状态=%s），继续更新 NS（%s）",
            domain,
            status,
            state.ns_provider,
        )
        return True
    state.ns_action = "blocked"
    message = (
        f"DNSSEC 状态为 {status}（{state.ns_provider}），已阻止更新 NS；"
        "请先运行 wp_site_stage.py dnssec --ns-table ... --disable 关闭 DNSSEC "
        "并等待 DS 缓存过期（常见 24–48 小时）后再重试，"
        "或显式使用 --allow-dnssec-risk 放行"
    )
    state.add_error(f"ns: {message}")
    logger.warning("%s %s", domain, message)
    return False


def _provider_limits(provider: RegistrarProvider) -> tuple[int, int]:
    limits = getattr(provider, "nameserver_limits", (2, 6))
    try:
        low, high = int(limits[0]), int(limits[1])
    except (TypeError, ValueError, IndexError):
        return (2, 6)
    if low < 1 or high < low:
        return (2, 6)
    return (low, high)


def _verify_update_result(
    provider: RegistrarProvider,
    result: RegistrarUpdateResult | None,
    target: tuple[str, ...],
    domain: str,
) -> tuple[bool, str]:
    if isinstance(result, RegistrarUpdateResult):
        if not result.verified:
            return (
                False,
                result.message
                or "域名商写入请求已成功，但无法确认名称服务器是否生效。",
            )
        if result.nameservers:
            current = normalize_nameservers(result.nameservers)
            if set(current) != set(target):
                return (
                    False,
                    result.message
                    or f"回读 NS 与目标不一致：{list(current)}",
                )
        return True, result.message or ""

    if "nameservers.read" in provider.capabilities:
        try:
            info = provider.find_domain(domain)
        except Exception as exc:  # noqa: BLE001 - 写入已成功，回读失败按未确认处理
            message = str(exc).strip() or exc.__class__.__name__
            return False, f"写入请求已成功，但回读失败：{message}"
        if info is None:
            return False, "写入请求已成功，但回读不到该域名，无法确认是否生效。"
        if not bool(getattr(info, "nameservers_known", True)):
            return False, "域名商不提供当前 NS 回读，无法确认更新是否生效。"
        current = normalize_nameservers(info.nameservers)
        if set(current) != set(target):
            return False, f"回读 NS 与目标不一致：{list(current)}"
        return True, ""
    return (
        False,
        "域名商未提供 NS 回读能力，无法确认更新是否生效，请到注册商控制台核对。",
    )


def update_nameservers(
    *,
    providers: Sequence[RegistrarProvider],
    states: Sequence[ZoneState],
    workers: int = 5,
    progress_interval: float = 2.0,
    dry_run: bool = False,
    allow_dnssec_risk: bool = False,
    logger: StageLogger,
    label: str = "NS 更新",
    on_done: Callable[[ZoneState, bool], None] | None = None,
) -> NsUpdateSummary:
    """并发更新 ``states`` 中已有目标 NS 的域名。

    状态语义：
    - ``unchanged``：当前 NS 集合与目标一致；
    - ``updated``：已通过 API 更新成功并确认（回读确认，或适配器确认 API 已受理且响应一致）；
    - ``unverified``：写入请求结果不明，或无法回读且适配器无法确认成功、回读/回显不一致，需要人工核对；
    - ``would-update``：``dry_run`` 下预计会更新；
    - ``blocked``：域名商声明支持 DNSSEC 读取且状态为 ``enabled`` / ``unknown``，
      未显式放行时阻止更新 NS，会写入 ``state.errors``；
    - ``manual``：没有任何已配置 API 域名商管理该域名，或域名商仅提供只读能力；
      ``state.ns_manual_reason`` 记录具体原因代码；
    - ``error``：域名商查询/更新或 DNSSEC 状态读取失败（凭据、网络等），
      会写入 ``state.errors``；
    - ``skipped``：目标 NS 不完整，未处理。
    """
    skipped_by_ledger = sum(
        1 for state in states if state.is_ledger_skipped("ns")
    )
    targets = [
        state
        for state in states
        if state.nameservers_ready and not state.is_ledger_skipped("ns")
    ]
    reporter = ProgressReporter(
        logger,
        len(targets),
        label=label,
        min_interval=progress_interval,
    )
    if not targets:
        reporter.finish()
        if skipped_by_ledger:
            logger.info("部署记录跳过 NS 更新：%d 个域名", skipped_by_ledger)
        for state in states:
            if state.is_ledger_skipped("ns"):
                state.ns_action = state.ns_action or "skipped"
        return NsUpdateSummary(dry_run=dry_run)

    logger.info(
        "API 域名商=%s，并发=%d，待检查域名=%d%s%s",
        _describe_providers(providers),
        max(1, workers),
        len(targets),
        "，dry-run" if dry_run else "",
        f"，部署记录跳过={skipped_by_ledger}" if skipped_by_ledger else "",
    )
    configured_names = {
        str(getattr(provider, "name", "")).strip().lower()
        for provider in providers
        if getattr(provider, "name", "")
    }
    registered_names = set(available_providers()) | configured_names

    def _run(state: ZoneState) -> bool:
        target = normalize_nameservers([state.nameservers[0], state.nameservers[1]])
        if len(target) < 2:
            state.ns_action = "skipped"
            return True
        hint = str(getattr(state, "registrar_hint", "") or "").strip()
        account_hint = str(
            getattr(state, "registrar_account", "") or ""
        ).strip()
        provider, info, lookup_errors = _find_owner(
            providers, state.domain, hint, account_hint
        )
        if provider is None or info is None:
            if lookup_errors:
                state.ns_action = "error"
                state.ns_provider = ""
                state.add_error(f"ns: {'; '.join(lookup_errors)}")
                logger.warning(
                    "%s 域名商查询失败：%s", state.domain, "; ".join(lookup_errors)
                )
                return False
            state.ns_action = "manual"
            state.ns_provider = "manual"
            state.ns_manual_reason = _manual_reason(
                registrar_hint=hint,
                configured_names=configured_names,
                registered_names=registered_names,
            )
            logger.debug(
                "%s 未被已配置的 API 域名商管理（%s），已标记为手动改 NS；"
                "请按 NS 表到注册商控制台修改",
                state.domain,
                state.ns_manual_reason,
            )
            return True

        account = info.account or ""
        state.ns_provider = (
            f"{provider.name}:{account}" if account else provider.name
        )
        if hint and provider.name.strip().lower() != hint.lower():
            logger.info(
                "%s 注册商提示=%s，实际归属=%s，按实际归属继续处理",
                state.domain,
                hint,
                provider.name,
            )
        low, high = _provider_limits(provider)
        if len(target) < low or len(target) > high:
            state.ns_action = "error"
            message = (
                f"目标 NS 数量 {len(target)} 不符合 {provider.name} "
                f"限制（{low}–{high} 个）"
            )
            state.add_error(f"ns: {message}")
            logger.warning("%s %s", state.domain, message)
            return False

        known = bool(getattr(info, "nameservers_known", True))
        current = normalize_nameservers(info.nameservers)
        if known and set(current) == set(target):
            state.ns_action = "unchanged"
            logger.debug("%s NS 已一致，跳过", state.domain)
            return True

        if "nameservers.update" not in provider.capabilities:
            state.ns_action = "manual"
            state.ns_manual_reason = MANUAL_REASON_READ_ONLY_PROVIDER
            logger.info(
                "%s 的域名商 %s 未提供 NS 更新能力，已标记为手动改 NS",
                state.domain,
                provider.name,
            )
            return True

        if "dnssec.read" in getattr(provider, "capabilities", frozenset()) and not _check_ns_dnssec(
            provider,
            state.domain,
            account,
            state,
            allow_risk=allow_dnssec_risk,
            logger=logger,
        ):
            return False

        if dry_run:
            state.ns_action = "would-update"
            logger.info(
                "%s [dry-run] NS 将更新：%s -> %s（%s）",
                state.domain,
                list(current) if known else "(当前 NS 未知)",
                list(target),
                state.ns_provider,
            )
            return True

        logger.info(
            "%s NS 更新：%s -> %s（%s）",
            state.domain,
            list(current) if known else "(当前 NS 未知)",
            list(target),
            state.ns_provider,
        )
        try:
            result = provider.update_nameservers(
                state.domain, target, account=account
            )
        except Exception as exc:  # noqa: BLE001 - 单个域名失败不阻断批次
            message = str(exc).strip() or exc.__class__.__name__
            state.ns_action = "error"
            state.add_error(f"ns: {message}")
            logger.warning("%s NS 更新失败：%s", state.domain, message)
            return False

        verified, message = _verify_update_result(
            provider, result, target, state.domain
        )
        if verified:
            state.ns_action = "updated"
            if message:
                logger.info(
                    "%s NS 更新成功：%s（%s；%s）",
                    state.domain,
                    list(target),
                    state.ns_provider,
                    message,
                )
            else:
                logger.info(
                    "%s NS 更新并回读确认：%s（%s）",
                    state.domain,
                    list(target),
                    state.ns_provider,
                )
            return True
        state.ns_action = "unverified"
        state.add_error(f"ns: {message}")
        logger.warning("%s NS 写入未确认：%s", state.domain, message)
        return False

    with ThreadPoolExecutor(
        max_workers=max(1, workers),
        thread_name_prefix="ns-update",
    ) as pool:
        futures = {pool.submit(_run, state): state for state in targets}
        for future in as_completed(futures):
            state = futures[future]
            try:
                ok = bool(future.result())
            except Exception as exc:  # noqa: BLE001 - 兜底，避免线程异常中断批次
                state.ns_action = "error"
                state.add_error(f"ns: {exc}")
                ok = False
            if on_done is not None:
                try:
                    on_done(state, ok)
                except Exception:  # noqa: BLE001 - 记录回调失败不阻断阶段
                    logger.exception("部署记录回调失败：%s", state.domain)
            reporter.advance(ok=ok)
    reporter.finish()

    updated = sum(1 for state in targets if state.ns_action == "updated")
    unchanged = sum(1 for state in targets if state.ns_action == "unchanged")
    manual = sum(1 for state in targets if state.ns_action == "manual")
    unverified = sum(1 for state in targets if state.ns_action == "unverified")
    blocked = sum(1 for state in targets if state.ns_action == "blocked")
    failed = sum(1 for state in targets if state.ns_action == "error")
    if dry_run:
        planned = sum(1 for state in targets if state.ns_action == "would-update")
        logger.info(
            "NS 汇总（dry-run）：预计更新=%d，未变=%d，需手动=%d，阻止=%d，失败=%d",
            planned,
            unchanged,
            manual,
            blocked,
            failed,
        )
    else:
        logger.info(
            "NS 汇总：更新=%d，未变=%d，需手动=%d，未确认=%d，阻止=%d，失败=%d",
            updated,
            unchanged,
            manual,
            unverified,
            blocked,
            failed,
        )
    return NsUpdateSummary(
        total=len(targets),
        updated=updated,
        unchanged=unchanged,
        manual=manual,
        failed=failed,
        unverified=unverified,
        blocked=blocked,
        dry_run=dry_run,
    )


def process_dnssec(
    *,
    providers: Sequence[RegistrarProvider],
    states: Sequence[ZoneState],
    workers: int = 5,
    progress_interval: float = 2.0,
    disable: bool = False,
    logger: StageLogger,
    label: str = "DNSSEC 处理",
) -> DnssecSummary:
    """批量检查或关闭 ``states`` 中已有目标 NS 的域名 DNSSEC。

    默认只读检查：``disabled`` 记 ``unchanged``，``enabled`` / ``unknown`` 记
    ``would-disable``。显式 ``disable=True`` 时由适配器先实时读取再决定：
    原本已关闭的域名幂等跳过并记 ``unchanged``，回读确认关闭记 ``disabled``，
    无法回读或回读不一致记 ``unverified``，写请求被拒绝或读取失败记 ``error``。
    未命中或适配器未声明 DNSSEC 能力的域名记 ``manual``。
    """
    targets = [state for state in states if state.nameservers_ready]
    reporter = ProgressReporter(
        logger,
        len(targets),
        label=label,
        min_interval=progress_interval,
    )
    if not targets:
        reporter.finish()
        return DnssecSummary(disable=disable)

    logger.info(
        "API 域名商=%s，并发=%d，待检查域名=%d，模式=%s",
        _describe_providers(providers),
        max(1, workers),
        len(targets),
        "关闭并回读" if disable else "仅检查",
    )

    def _run(state: ZoneState) -> bool:
        hint = str(getattr(state, "registrar_hint", "") or "").strip()
        account_hint = str(
            getattr(state, "registrar_account", "") or ""
        ).strip()
        provider, info, lookup_errors = _find_owner(
            providers, state.domain, hint, account_hint
        )
        if provider is None or info is None:
            if lookup_errors:
                state.dnssec_action = "error"
                state.dnssec_provider = ""
                state.add_error(f"dnssec: {'; '.join(lookup_errors)}")
                logger.warning(
                    "%s 域名商查询失败：%s", state.domain, "; ".join(lookup_errors)
                )
                return False
            state.dnssec_action = "manual"
            state.dnssec_provider = "manual"
            logger.debug(
                "%s 未被已配置的 API 域名商管理，已标记为手动处理 DNSSEC",
                state.domain,
            )
            return True

        account = info.account or ""
        state.dnssec_provider = (
            f"{provider.name}:{account}" if account else provider.name
        )
        can_read = _provider_has(provider, "dnssec.read", "read_dnssec")
        can_disable = _provider_has(provider, "dnssec.disable", "disable_dnssec")

        if not disable:
            if not can_read:
                state.dnssec_action = "manual"
                logger.info(
                    "%s 的域名商 %s 未提供 DNSSEC 状态读取能力，已标记为手动检查",
                    state.domain,
                    provider.name,
                )
                return True
            try:
                snapshot = _read_dnssec_snapshot(provider, state.domain, account)
            except Exception as exc:  # noqa: BLE001 - 单个域名失败不阻断批次
                message = str(exc).strip() or exc.__class__.__name__
                state.dnssec_action = "error"
                state.add_error(f"dnssec: {message}")
                logger.warning("%s DNSSEC 状态读取失败：%s", state.domain, message)
                return False
            status = _normalize_dnssec_status(getattr(snapshot, "status", ""))
            state.dnssec_status = status
            if status == "disabled":
                state.dnssec_action = "unchanged"
                logger.info(
                    "%s DNSSEC 已关闭（%s），无需处理", state.domain, state.dnssec_provider
                )
                return True
            state.dnssec_action = "would-disable"
            logger.info(
                "%s DNSSEC 状态=%s（%s）；仅检查模式未修改，"
                "使用 --disable 执行关闭",
                state.domain,
                status,
                state.dnssec_provider,
            )
            return True

        if can_disable:
            try:
                result = provider.disable_dnssec(state.domain, account=account)
            except Exception as exc:  # noqa: BLE001 - 单个域名失败不阻断批次
                message = str(exc).strip() or exc.__class__.__name__
                state.dnssec_action = "error"
                state.dnssec_status = "unknown"
                state.add_error(f"dnssec: {message}")
                logger.warning("%s DNSSEC 关闭失败：%s", state.domain, message)
                return False
            if not isinstance(result, RegistrarDnssecResult):
                state.dnssec_action = "unverified"
                state.dnssec_status = "unknown"
                message = "域名商返回了无法解析的 DNSSEC 关闭结果。"
                state.add_error(f"dnssec: {message}")
                logger.warning("%s %s", state.domain, message)
                return False
            before = _normalize_dnssec_status(result.before)
            readback = (
                _normalize_dnssec_status(result.readback)
                if str(result.readback or "").strip()
                else ""
            )
            if result.verified and not result.changed:
                state.dnssec_action = "unchanged"
                state.dnssec_status = readback or "disabled"
                logger.info(
                    "%s DNSSEC 已是关闭状态（幂等跳过写请求，%s）",
                    state.domain,
                    state.dnssec_provider,
                )
                return True
            if result.verified and result.changed:
                state.dnssec_action = "disabled"
                state.dnssec_status = readback or "disabled"
                logger.info(
                    "%s DNSSEC 已关闭并回读确认（此前 %s，%s）；"
                    "等待 DS 缓存过期（常见 24–48 小时）后再更新 NS",
                    state.domain,
                    before,
                    state.dnssec_provider,
                )
                return True
            state.dnssec_action = "unverified"
            state.dnssec_status = readback or before or "unknown"
            message = str(result.message or "").strip() or (
                "DNSSEC 关闭请求已提交，但无法通过回读确认。"
            )
            state.add_error(f"dnssec: {message}")
            logger.warning("%s DNSSEC 关闭未确认：%s", state.domain, message)
            return False

        if can_read:
            try:
                snapshot = _read_dnssec_snapshot(provider, state.domain, account)
            except Exception as exc:  # noqa: BLE001 - 单个域名失败不阻断批次
                message = str(exc).strip() or exc.__class__.__name__
                state.dnssec_action = "error"
                state.add_error(f"dnssec: {message}")
                logger.warning("%s DNSSEC 状态读取失败：%s", state.domain, message)
                return False
            status = _normalize_dnssec_status(getattr(snapshot, "status", ""))
            state.dnssec_status = status
            if status == "disabled":
                state.dnssec_action = "unchanged"
                return True
            state.dnssec_action = "manual"
            logger.info(
                "%s DNSSEC 状态=%s，但域名商 %s 未提供关闭能力，已标记为手动处理",
                state.domain,
                status,
                provider.name,
            )
            return True

        state.dnssec_action = "manual"
        logger.info(
            "%s 的域名商 %s 未提供 DNSSEC API 能力，已标记为手动检查",
            state.domain,
            provider.name,
        )
        return True

    with ThreadPoolExecutor(
        max_workers=max(1, workers),
        thread_name_prefix="dnssec",
    ) as pool:
        futures = {pool.submit(_run, state): state for state in targets}
        for future in as_completed(futures):
            state = futures[future]
            try:
                ok = bool(future.result())
            except Exception as exc:  # noqa: BLE001 - 兜底，避免线程异常中断批次
                state.dnssec_action = "error"
                state.add_error(f"dnssec: {exc}")
                ok = False
            reporter.advance(ok=ok)
    reporter.finish()

    disabled = sum(1 for state in targets if state.dnssec_action == "disabled")
    unchanged = sum(1 for state in targets if state.dnssec_action == "unchanged")
    would_disable = sum(
        1 for state in targets if state.dnssec_action == "would-disable"
    )
    manual = sum(1 for state in targets if state.dnssec_action == "manual")
    unverified = sum(1 for state in targets if state.dnssec_action == "unverified")
    failed = sum(1 for state in targets if state.dnssec_action == "error")
    if disable:
        logger.info(
            "DNSSEC 汇总：已关闭=%d，原本已关闭=%d，需手动=%d，未确认=%d，失败=%d",
            disabled,
            unchanged,
            manual,
            unverified,
            failed,
        )
    else:
        logger.info(
            "DNSSEC 检查汇总：待关闭=%d，已关闭=%d，需手动=%d，失败=%d",
            would_disable,
            unchanged,
            manual,
            failed,
        )
    return DnssecSummary(
        total=len(targets),
        disabled=disabled,
        unchanged=unchanged,
        would_disable=would_disable,
        manual=manual,
        failed=failed,
        unverified=unverified,
        disable=disable,
    )
