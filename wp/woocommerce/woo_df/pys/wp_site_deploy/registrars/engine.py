"""与具体域名商无关的批量 nameservers 更新引擎。"""

from __future__ import annotations

from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass

from ..logging_utils import ProgressReporter, StageLogger
from ..models import ZoneState
from .base import RegistrarDomain, RegistrarProvider, normalize_nameservers


@dataclass(frozen=True)
class NsUpdateSummary:
    total: int = 0
    updated: int = 0
    unchanged: int = 0
    manual: int = 0
    failed: int = 0
    dry_run: bool = False


def _find_owner(
    providers: Sequence[RegistrarProvider],
    domain: str,
) -> tuple[RegistrarProvider | None, RegistrarDomain | None, list[str]]:
    """按配置顺序尝试所有 API 域名商。

    返回 ``(provider, domain_info, errors)``：
    - 命中某个域名商时立即返回，其他域名商的错误不影响结果；
    - 全部未命中且有错误时由调用方判定为 error，否则判定为 manual。
    """
    errors: list[str] = []
    for provider in providers:
        try:
            info = provider.find_domain(domain)
        except Exception as exc:  # noqa: BLE001 - 单个域名商失败继续尝试其他域名商
            message = str(exc).strip() or exc.__class__.__name__
            errors.append(f"{provider.name}: {message}")
            continue
        if info is not None:
            return provider, info, errors
    return None, None, errors


def update_nameservers(
    *,
    providers: Sequence[RegistrarProvider],
    states: Sequence[ZoneState],
    workers: int = 5,
    progress_interval: float = 2.0,
    dry_run: bool = False,
    logger: StageLogger,
    label: str = "NS 更新",
) -> NsUpdateSummary:
    """并发更新 ``states`` 中已有目标 NS 的域名。

    状态语义：
    - ``unchanged``：当前 NS 集合与目标一致；
    - ``updated``：已通过 API 更新；
    - ``would-update``：``dry_run`` 下预计会更新；
    - ``manual``：没有任何已配置 API 域名商管理该域名，或域名商仅提供只读能力；
    - ``error``：域名商查询/更新失败（凭据、网络等），会写入 ``state.errors``；
    - ``skipped``：目标 NS 不完整，未处理。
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
        return NsUpdateSummary(dry_run=dry_run)

    logger.info(
        "API 域名商=%s，并发=%d，待检查域名=%d%s",
        "、".join(provider.name for provider in providers) or "(无；全部按手动处理)",
        max(1, workers),
        len(targets),
        "，dry-run" if dry_run else "",
    )

    def _run(state: ZoneState) -> bool:
        target = normalize_nameservers([state.nameservers[0], state.nameservers[1]])
        if len(target) < 2:
            state.ns_action = "skipped"
            return True
        provider, info, lookup_errors = _find_owner(providers, state.domain)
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
            logger.info(
                "%s 未被已配置的 API 域名商管理，已标记为手动改 NS；"
                "请按 NS 表到注册商控制台修改",
                state.domain,
            )
            return True

        account = info.account or ""
        state.ns_provider = (
            f"{provider.name}:{account}" if account else provider.name
        )
        current = normalize_nameservers(info.nameservers)
        if set(current) == set(target):
            state.ns_action = "unchanged"
            logger.debug("%s NS 已一致，跳过", state.domain)
            return True

        if dry_run:
            state.ns_action = "would-update"
            logger.info(
                "%s [dry-run] NS 将更新：%s -> %s（%s）",
                state.domain,
                list(current) or "(unknown)",
                list(target),
                state.ns_provider,
            )
            return True

        if "nameservers.update" not in provider.capabilities:
            state.ns_action = "manual"
            logger.info(
                "%s 的域名商 %s 未提供 NS 更新能力，已标记为手动改 NS",
                state.domain,
                provider.name,
            )
            return True

        logger.info(
            "%s NS 更新：%s -> %s（%s）",
            state.domain,
            list(current) or "(unknown)",
            list(target),
            state.ns_provider,
        )
        try:
            provider.update_nameservers(state.domain, target, account=account)
        except Exception as exc:  # noqa: BLE001 - 单个域名失败不阻断批次
            message = str(exc).strip() or exc.__class__.__name__
            state.ns_action = "error"
            state.add_error(f"ns: {message}")
            logger.warning("%s NS 更新失败：%s", state.domain, message)
            return False
        state.ns_action = "updated"
        return True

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
            reporter.advance(ok=ok)
    reporter.finish()

    updated = sum(1 for state in targets if state.ns_action == "updated")
    unchanged = sum(1 for state in targets if state.ns_action == "unchanged")
    manual = sum(1 for state in targets if state.ns_action == "manual")
    failed = sum(1 for state in targets if state.ns_action == "error")
    if dry_run:
        planned = sum(1 for state in targets if state.ns_action == "would-update")
        logger.info(
            "NS 汇总（dry-run）：预计更新=%d，未变=%d，需手动=%d，失败=%d",
            planned,
            unchanged,
            manual,
            failed,
        )
    else:
        logger.info(
            "NS 汇总：更新=%d，未变=%d，需手动=%d，失败=%d",
            updated,
            unchanged,
            manual,
            failed,
        )
    return NsUpdateSummary(
        total=len(targets),
        updated=updated,
        unchanged=unchanged,
        manual=manual,
        failed=failed,
        dry_run=dry_run,
    )
