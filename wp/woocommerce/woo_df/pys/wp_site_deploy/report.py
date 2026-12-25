"""结果 CSV 与控制台汇总。"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from . import tables
from .errors import StageError
from .logging_utils import StageLogger
from .models import ZoneState
from .registrars.labels import manual_reason_text, registrar_display_name


@dataclass(frozen=True)
class ReportOutput:
    result_csv: Path | None = None
    manual_ns_csv: Path | None = None
    manual_count: int = 0


def write_report(
    *,
    states: Sequence[ZoneState],
    result_csv: Path | None,
    logger: StageLogger,
) -> ReportOutput:
    if result_csv is None:
        logger.warning("未启用结果 CSV（--no-result-csv）")
        return ReportOutput()
    try:
        output = tables.write_result_csv(result_csv, states)
    except OSError as exc:
        raise StageError(f"写入结果 CSV 失败：{result_csv}（{exc}）") from exc
    manual_count = sum(1 for state in states if state.ns_action == "manual")
    manual_path: Path | None = None
    if manual_count:
        try:
            manual_path, _ = tables.write_manual_ns_todo(output, states)
        except OSError as exc:
            raise StageError(
                f"写入手动 NS 待办 CSV 失败：{result_csv}（{exc}）"
            ) from exc
    logger.info("结果 CSV：%s（%d 行）", output, len(states))
    if manual_path is not None:
        logger.warning(
            "手动 NS 待办 CSV：%s（%d 行）", manual_path, manual_count
        )
    return ReportOutput(output, manual_path, manual_count)


def _next_step_commands(
    *,
    cf_account: str,
    cf_config: str | Path | None,
    table_path: str | Path | None,
) -> tuple[str, str]:
    account = str(cf_account or "").strip() or "<CF账号>"
    config = str(cf_config or "").strip() or "<CF配置>"
    table = str(table_path or "").strip() or "<统一建站主表>"
    activation_cmd = (
        f"python wp_site_stage.py activation --cf-config {config} "
        f"--cf-account {account} --table {table} --trigger-check"
    )
    provision_cmd = (
        f"python wp_site_stage.py cf-provision --cf-config {config} "
        f"--cf-account {account} --table {table}"
    )
    return activation_cmd, provision_cmd


def print_summary(
    *,
    states: Sequence[ZoneState],
    stage_errors: Mapping[str, str],
    activation_timeout: bool,
    ns_table: Path | None,
    result_csv: Path | None,
    logger: StageLogger,
    elapsed: float,
    title: str = "部署汇总",
    manual_ns_csv: Path | None = None,
    cf_account: str = "",
    cf_config: str | Path | None = None,
    table_path: str | Path | None = None,
) -> None:
    zone_actions = Counter(state.zone_action for state in states)
    ns_actions = Counter(state.ns_action for state in states)
    bt_actions = Counter(state.bt_status for state in states)
    active = sum(1 for state in states if state.activation == "active")
    pending = sum(
        1 for state in states if state.zone_id and state.activation != "active"
    )
    manual_states = [state for state in states if state.ns_action == "manual"]
    manual_ns = [state.domain for state in manual_states]
    unverified_ns = [
        state.domain for state in states if state.ns_action == "unverified"
    ]
    blocked_ns = [state.domain for state in states if state.ns_action == "blocked"]
    dnssec_actions = Counter(
        state.dnssec_action
        for state in states
        if state.dnssec_action and state.dnssec_action != "skipped"
    )
    ns_providers = Counter(
        state.ns_provider for state in states if state.ns_provider
    )
    dnssec_providers = Counter(
        state.dnssec_provider for state in states if state.dnssec_provider
    )
    failed = [state for state in states if state.errors]

    cf_accounts = Counter(
        state.cf_account for state in states if state.cf_account
    )
    logger.info("========== %s ==========", title)
    logger.info(
        "域名=%d；zone=%s；NS=%s；宝塔=%s；激活 active=%d pending=%d",
        len(states),
        dict(zone_actions),
        dict(ns_actions),
        dict(bt_actions),
        active,
        pending,
    )
    if cf_accounts:
        logger.info("CF 账号=%s", dict(sorted(cf_accounts.items())))
    email_modes = Counter(
        str(state.provision.get("email_mode") or "")
        for state in states
        if state.provision.get("email_mode")
    )
    if email_modes:
        logger.info("邮箱转发模式=%s", dict(sorted(email_modes.items())))
    if dnssec_actions:
        logger.info("DNSSEC=%s", dict(dnssec_actions))
    if ns_providers:
        logger.info("NS 处理来源=%s", dict(ns_providers))
    if dnssec_providers:
        logger.info("DNSSEC 处理来源=%s", dict(dnssec_providers))
    if manual_states:
        logger.warning(
            "%d 个域名需要手动到注册商控制台修改 NS：%s%s",
            len(manual_ns),
            "、".join(manual_ns[:10]),
            " 等" if len(manual_ns) > 10 else "",
        )
        groups = Counter(
            (state.ns_manual_reason, state.registrar_hint)
            for state in manual_states
        )
        for (reason, registrar), count in sorted(
            groups.items(), key=lambda item: (-item[1], item[0])
        ):
            logger.warning(
                "  手动原因=%s；注册商=%s；数量=%d",
                manual_reason_text(reason),
                registrar_display_name(registrar),
                count,
            )
        if manual_ns_csv is not None:
            logger.warning(
                "  手动 NS 待办清单：%s（含 NS、注册商、原因与下一步）",
                manual_ns_csv,
            )
        elif result_csv is None:
            logger.warning("  未启用结果 CSV，未生成手动 NS 待办文件")
        activation_cmd, provision_cmd = _next_step_commands(
            cf_account=cf_account,
            cf_config=cf_config,
            table_path=table_path,
        )
        logger.warning(
            "  下一步 1（改完 NS 并确认解析传播后）：%s", activation_cmd
        )
        logger.warning(
            "  下一步 2（激活后补配邮箱转发，或幂等重跑完整部署）：%s",
            provision_cmd,
        )
    if unverified_ns:
        logger.warning(
            "%d 个域名 NS 写入结果未确认或回读/回显不一致，"
            "请到注册商控制台核对：%s%s",
            len(unverified_ns),
            "、".join(unverified_ns[:10]),
            " 等" if len(unverified_ns) > 10 else "",
        )
    if blocked_ns:
        logger.warning(
            "%d 个域名因 DNSSEC 风险被阻止更新 NS：%s%s；"
            "请先运行 dnssec 阶段关闭 DNSSEC 并等待 DS 缓存过期（常见 24–48 小时）后再重试，"
            "或显式使用 --allow-dnssec-risk 放行",
            len(blocked_ns),
            "、".join(blocked_ns[:10]),
            " 等" if len(blocked_ns) > 10 else "",
        )
    if ns_table is not None:
        logger.info("NS 表：%s", ns_table)
    if result_csv is not None:
        logger.info("结果 CSV：%s", result_csv)
    logger.info("总耗时：%.1f 秒", elapsed)
    if stage_errors:
        logger.error("阶段失败：%s", "；".join(f"{k}={v}" for k, v in stage_errors.items()))
    if failed:
        logger.error("存在错误或未确认的域名：%d 个", len(failed))
        for state in failed[:10]:
            logger.error("  %s：%s", state.domain, state.error_text())
        if len(failed) > 10:
            logger.error("  ... 其余 %d 个见结果 CSV", len(failed) - 10)
    if activation_timeout:
        logger.warning(
            "存在未激活域名，已达到等待上限；可稍后重跑并加 --trigger-check "
            "触发 CF 激活检查（只是进入优先检查队列，不代表立即 active），"
            "或仅用 --no-wait 查看当前状态。"
        )
    logger.info("================================")


def timestamp() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
