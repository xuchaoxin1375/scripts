"""激活等待：轮询未激活 zone，输出 active/pending 进度。"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ..logging_utils import StageLogger, sleep_with_progress
from ..models import ZoneState
from .cloudflare import refresh_states, trigger_activation_checks


@dataclass
class ActivationConfig:
    retry_gap: float = 30.0
    max_retries: int = 20
    wait_basic: float = 0.0
    wait_log_interval: float = 10.0
    trigger_check: bool = False
    workers: int = 5


def _preview_pending(states: Sequence[ZoneState], limit: int = 5) -> str:
    names = [state.domain for state in states if state.activation != "active"]
    preview = "、".join(names[:limit])
    if len(names) > limit:
        preview += f" 等 {len(names)} 个"
    return preview


def wait_for_activation(
    *,
    updater: object,
    states: Sequence[ZoneState],
    config: ActivationConfig,
    logger: StageLogger,
    stop_event: threading.Event,
    updaters: Mapping[str, Any] | None = None,
    on_done: Callable[[ZoneState, bool], None] | None = None,
) -> bool:
    targets = [
        state
        for state in states
        if state.zone_id and not state.is_ledger_skipped("activation")
    ]
    skipped_by_ledger = sum(
        1 for state in states if state.is_ledger_skipped("activation")
    )
    if not targets:
        if skipped_by_ledger:
            logger.info("部署记录跳过激活等待：%d 个域名", skipped_by_ledger)
            return True
        logger.warning("没有可检查的 zone，跳过激活等待")
        return False
    if skipped_by_ledger:
        logger.info("部署记录跳过激活等待：%d 个域名", skipped_by_ledger)
    reported_active: set[str] = set()

    def _report_active() -> None:
        if on_done is None:
            return
        for state in targets:
            if state.activation != "active" or state.domain in reported_active:
                continue
            reported_active.add(state.domain)
            try:
                on_done(state, True)
            except Exception:  # noqa: BLE001 - 记录回调失败不阻断阶段
                logger.exception("部署记录回调失败：%s", state.domain)

    if config.wait_basic > 0:
        sleep_with_progress(
            config.wait_basic,
            logger,
            reason="基础等待（--wait-basic）",
            step=config.wait_log_interval,
        )

    triggered: set[str] = set()
    for attempt in range(max(0, config.max_retries) + 1):
        if stop_event.is_set():
            logger.warning("收到中断信号，停止激活等待")
            return False
        active, pending, errors = refresh_states(
            updater=updater,
            states=targets,
            workers=config.workers,
            logger=logger,
            updaters=updaters,
        )
        logger.info(
            "第 %d/%d 轮：active=%d pending=%d errors=%d",
            attempt + 1,
            max(0, config.max_retries) + 1,
            active,
            pending,
            errors,
        )
        _report_active()
        if pending == 0:
            logger.info("全部 %d 个域名已激活", len(targets))
            return True
        if pending:
            logger.warning("仍有 %d 个域名未激活：%s", pending, _preview_pending(targets))
        if config.trigger_check:
            count = trigger_activation_checks(
                updater=updater,
                states=targets,
                already_triggered=triggered,
                logger=logger,
                updaters=updaters,
            )
            if count:
                logger.info("已触发 %d 个域名的激活检查", count)
        if attempt >= max(0, config.max_retries):
            break
        sleep_with_progress(
            config.retry_gap,
            logger,
            reason=f"等待激活，剩余重试 {config.max_retries - attempt} 轮",
            step=config.wait_log_interval,
        )

    logger.warning(
        "激活等待达到上限：%d 轮 × %.0f 秒；未激活域名：%s；"
        "可重跑并加 --trigger-check 触发 CF 激活检查",
        max(0, config.max_retries) + 1,
        config.retry_gap,
        _preview_pending(targets),
    )
    for state in targets:
        if state.activation.startswith("error:"):
            state.add_error(f"activation: {state.activation}")
    return False
