"""Spaceship 阶段：把 CF 返回的 NS 写回域名注册商。

复用 ``spaceship_api.APIClient``：
- 先读当前 NS，已一致则跳过；
- 只在需要修改时调用更新接口；
- 域名归属账号做进程内缓存，避免每个域名都全账号扫描；
- 按 ``--ss-workers`` 并发，单个域名失败不阻断批次。
"""

from __future__ import annotations

import argparse
import threading
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .. import deps
from ..errors import ConfigError
from ..logging_utils import ProgressReporter, StageLogger
from ..models import ZoneState


@dataclass
class SpaceshipConfig:
    config_path: Path
    account: str = ""
    workers: int = 5
    progress_interval: float = 2.0


def _account_names(config: dict[str, Any]) -> list[str]:
    raw = config.get("accounts")
    names: list[str] = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict) and item.get("account"):
                names.append(str(item["account"]))
    elif isinstance(raw, dict):
        names.extend(str(name) for name in raw)
    return names


def load_client(config: SpaceshipConfig) -> Any:
    spaceship = deps.spaceship()
    try:
        raw_config = spaceship.load_config(str(config.config_path))
    except Exception as exc:
        raise ConfigError(f"读取 Spaceship 配置失败：{config.config_path}（{exc}）") from exc

    names = _account_names(raw_config)
    requested = str(config.account or "").strip()
    if requested and names and requested not in names:
        raise ConfigError(
            f"Spaceship 配置中不存在账号 {requested!r}；可用账号：{'、'.join(names)}"
        )
    default_account = str(raw_config.get("account") or "").strip()
    if not requested and not default_account:
        raise ConfigError(
            "未指定 Spaceship 账号，且配置中没有默认 account；请用 --ss-account 指定。"
        )

    namespace = argparse.Namespace(
        account=requested,
        list_accounts=False,
        api_key="",
        api_secret="",
    )
    auth = spaceship.get_auth(str(config.config_path), namespace)
    return spaceship.APIClient(auth=auth)


def _normalize_hosts(value: Any) -> list[str]:
    if isinstance(value, dict):
        value = value.get("hosts") or []
    if isinstance(value, str):
        value = value.replace(";", ",").split(",")
    if not isinstance(value, (list, tuple, set)):
        return []
    result: list[str] = []
    for item in value:
        text = str(item).strip().lower().rstrip(".")
        if text and text not in result:
            result.append(text)
    return result


def _fetch_current(
    client: Any,
    domain: str,
    owner_cache: dict[str, str],
    cache_lock: threading.Lock,
) -> tuple[list[str], str]:
    with cache_lock:
        cached_owner = owner_cache.get(domain, "")
    if cached_owner:
        current = client.for_account(cached_owner).get_nameservers(domain)
        return _normalize_hosts(current), cached_owner

    current = client.get_nameservers(domain)
    if current is not None:
        owner = str(getattr(client, "account", "") or "")
        return _normalize_hosts(current), owner

    owner_info = client.get_domain_from_all_accounts(domain)
    if not owner_info:
        raise ValueError("域名不在任何 Spaceship 账号中")
    owner = str(owner_info.get("account") or "")
    if owner:
        with cache_lock:
            owner_cache[domain] = owner
    info = owner_info.get("domain_info") or {}
    return _normalize_hosts(info.get("nameservers")), owner


_NOT_IN_SPACESHIP_MARKER = "不在任何 Spaceship 账号"


def update_nameservers(
    *,
    client: Any,
    states: Sequence[ZoneState],
    config: SpaceshipConfig,
    logger: StageLogger,
) -> None:
    targets = [state for state in states if state.nameservers_ready]
    reporter = ProgressReporter(
        logger,
        len(targets),
        label="Spaceship NS",
        min_interval=config.progress_interval,
    )
    if not targets:
        reporter.finish()
        return

    logger.info(
        "Spaceship 配置=%s，并发=%d，待检查域名=%d",
        config.config_path,
        config.workers,
        len(targets),
    )
    owner_cache: dict[str, str] = {}
    cache_lock = threading.Lock()

    def _run(state: ZoneState) -> bool:
        target = [state.nameservers[0], state.nameservers[1]]
        try:
            current, owner = _fetch_current(client, state.domain, owner_cache, cache_lock)
            if set(current) == set(target):
                state.ns_action = "unchanged"
                logger.debug("%s NS 已一致，跳过", state.domain)
                return True
            logger.info("%s NS 更新：%s -> %s", state.domain, current or "(unknown)", target)
            client.update_nameservers(state.domain, "custom", target, account=owner or None)
            state.ns_action = "updated"
            return True
        except Exception as exc:  # noqa: BLE001 - 单个域名失败不阻断批次
            if _NOT_IN_SPACESHIP_MARKER in str(exc):
                state.ns_action = "manual"
                logger.info(
                    "%s 不在任何 Spaceship 账号中，已标记为手动改 NS；"
                    "请按 NS 表到注册商控制台修改",
                    state.domain,
                )
                return True
            state.ns_action = "error"
            state.add_error(f"ns: {exc}")
            logger.warning("%s NS 更新失败：%s", state.domain, exc)
            return False

    with ThreadPoolExecutor(
        max_workers=max(1, config.workers),
        thread_name_prefix="ss-ns",
    ) as pool:
        futures = {pool.submit(_run, state): state for state in targets}
        for future in as_completed(futures):
            state = futures[future]
            try:
                ok = bool(future.result())
            except Exception as exc:  # noqa: BLE001
                state.ns_action = "error"
                state.add_error(f"ns: {exc}")
                ok = False
            reporter.advance(ok=ok)
    reporter.finish()

    updated = sum(1 for state in targets if state.ns_action == "updated")
    unchanged = sum(1 for state in targets if state.ns_action == "unchanged")
    manual = sum(1 for state in targets if state.ns_action == "manual")
    failed = sum(1 for state in targets if state.ns_action == "error")
    logger.info(
        "NS 汇总：更新=%d，未变=%d，需手动=%d，失败=%d",
        updated,
        unchanged,
        manual,
        failed,
    )
