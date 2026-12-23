"""宝塔阶段：在目标服务器上批量创建空站点并写入 WordPress 伪静态。"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any

from .. import deps
from ..errors import ConfigError
from ..logging_utils import ProgressReporter, StageLogger
from ..models import ServerInfo, ZoneState
from ..php_version import (
    DEFAULT_PHP_VERSION,
    format_php_version,
    normalize_php_version,
)

REWRITE_CONTENT_WP = r"""
location /
{
	 try_files $uri $uri/ /index.php?$args;
}

rewrite /wp-admin$ $scheme://$host$uri/ permanent;

"""


@dataclass
class BtConfig:
    server: ServerInfo
    sites_home: str = "/www/wwwroot"
    workers: int = 5
    interval: float = 0.5
    progress_interval: float = 2.0
    team_mapping: Mapping[str, str] | None = None
    php_version: str = DEFAULT_PHP_VERSION


class _RequestPacer:
    """限制宝塔 API 调用的最小间隔，降低并发创建失败率。"""

    def __init__(self, interval: float):
        self._interval = max(0.0, float(interval))
        self._lock = threading.Lock()
        self._next = 0.0

    def wait(self) -> None:
        if self._interval <= 0:
            return
        with self._lock:
            now = time.monotonic()
            scheduled = max(now, self._next)
            self._next = scheduled + self._interval
            delay = scheduled - now
        if delay > 0:
            time.sleep(delay)


def make_client(config: BtConfig) -> Any:
    if not config.server.bt_panel:
        raise ConfigError(
            f"服务器 {config.server.name} 缺少宝塔面板地址（bt_panel 或 bt.bt_panel）。"
        )
    if not config.server.bt_key:
        raise ConfigError(
            f"服务器 {config.server.name} 缺少宝塔 API 密钥（bt_key 或 bt.bt_key）。"
        )
    panel = re.sub(r"(http.*:\d+).*", r"\1", config.server.bt_panel.strip())
    btapi = deps.btapi()
    return btapi.BTApi(panel, config.server.bt_key)


def _parse_php_versions(response: Any) -> list[str]:
    """从宝塔 get_phpversion 响应提取已安装的 PHP 版本号（跳过纯静态 00）。"""
    items: Any = response
    if isinstance(response, dict):
        for key in ("version", "versions", "data"):
            if isinstance(response.get(key), list):
                items = response[key]
                break
    if not isinstance(items, list):
        return []
    versions: list[str] = []
    for item in items:
        if isinstance(item, dict):
            if item.get("status") is False:
                continue
            value = str(item.get("version") or "").strip()
        else:
            value = str(item or "").strip()
        if value.isdigit() and value != "00" and value not in versions:
            versions.append(value)
    return versions


def resolve_php_version(
    client: Any,
    logger: StageLogger,
    preferred: str = DEFAULT_PHP_VERSION,
) -> str:
    """选择建站 PHP 版本：优先 preferred，未安装时回退到服务器已安装的最高版本。"""
    try:
        preferred_code = normalize_php_version(preferred)
    except ValueError as exc:
        logger.warning("PHP 版本配置无效（%s），回退使用默认 PHP %s", exc, format_php_version(DEFAULT_PHP_VERSION))
        preferred_code = DEFAULT_PHP_VERSION
    getter = getattr(client, "get_phpversion", None)
    if not callable(getter):
        return preferred_code
    try:
        response = getter()
    except Exception as exc:  # noqa: BLE001 - 读取失败回退配置版本
        logger.warning(
            "读取宝塔已安装 PHP 版本失败，回退使用 PHP %s：%s",
            format_php_version(preferred_code),
            exc,
        )
        return preferred_code
    versions = _parse_php_versions(response)
    if not versions:
        logger.warning(
            "宝塔未返回可用 PHP 版本，回退使用 PHP %s",
            format_php_version(preferred_code),
        )
        return preferred_code
    available_text = "、".join(
        format_php_version(item) for item in sorted(versions, key=lambda value: int(value))
    )
    if preferred_code in versions:
        logger.info(
            "宝塔使用 PHP %s（服务器可用：%s）",
            format_php_version(preferred_code),
            available_text,
        )
        return preferred_code
    chosen = max(versions, key=lambda value: int(value))
    logger.info(
        "宝塔未安装 PHP %s，回退使用已安装的最高版本 PHP %s（可用：%s）",
        format_php_version(preferred_code),
        format_php_version(chosen),
        available_text,
    )
    return chosen


def _is_exists_error(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(marker in text for marker in ("已存在", "already exist", "already exists"))


def _response_error(response: Any) -> str:
    if isinstance(response, dict) and response.get("status") is False:
        return str(response.get("msg") or response.get("message") or "宝塔 API 返回失败")
    return ""


def _normalize_site_name(item: Any) -> str:
    if isinstance(item, dict):
        for key in ("name", "domain", "webname"):
            value = str(item.get(key) or "").strip().lower()
            if value:
                return value
        return ""
    return str(item or "").strip().lower()


def _load_existing_domains(client: Any, logger: StageLogger) -> set[str] | None:
    """读取宝塔现有站点集合；接口不可用或失败时返回 None 以退回响应判断。"""
    get_sites = getattr(client, "get_sites", None)
    if not callable(get_sites):
        return None
    try:
        sites: Any = get_sites(limit=0)
    except Exception as exc:  # noqa: BLE001 - 预查失败不应阻断建站
        logger.warning("读取宝塔现有站点失败，改用 add_site 响应判断是否已存在：%s", exc)
        return None
    domains: set[str] = set()
    for item in sites or []:
        name = _normalize_site_name(item)
        if name:
            domains.add(name)
    return domains


def create_sites(
    *,
    client: Any,
    states: Sequence[ZoneState],
    config: BtConfig,
    logger: StageLogger,
    on_done: Callable[[ZoneState, bool], None] | None = None,
) -> None:
    mapping = dict(config.team_mapping or {})
    sites_home = config.sites_home.rstrip("/") or "/www/wwwroot"
    created_at = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    missing_user: list[str] = []
    pacer = _RequestPacer(config.interval)

    targets: list[ZoneState] = []
    skipped_by_ledger = 0
    for state in states:
        if state.is_ledger_skipped("bt"):
            skipped_by_ledger += 1
            continue
        if not state.user:
            missing_user.append(state.domain)
            continue
        targets.append(state)
    unmapped_user = {state.user for state in targets if state.user not in mapping}

    reporter = ProgressReporter(
        logger,
        len(targets),
        label="宝塔建站",
        min_interval=config.progress_interval,
    )
    if not targets:
        reporter.finish()
        if skipped_by_ledger:
            logger.info("部署记录跳过宝塔建站：%d 个域名", skipped_by_ledger)
        if missing_user:
            logger.warning(
                "%d 个域名缺少人员列，已跳过宝塔建站：%s",
                len(missing_user),
                "、".join(missing_user[:10]),
            )
        return

    existing_domains = _load_existing_domains(client, logger)
    if existing_domains is None:
        existing_hint = "预查不可用"
    else:
        existing_hint = f"现有站点={len(existing_domains)}"
    logger.info(
        "宝塔目标=%s，站点总目录=%s，并发=%d，调用间隔=%.2fs，待建站=%d，%s%s",
        config.server.name,
        sites_home,
        config.workers,
        max(0.0, config.interval),
        len(targets),
        existing_hint,
        f"，部署记录跳过={skipped_by_ledger}" if skipped_by_ledger else "",
    )
    php_version = resolve_php_version(client, logger, config.php_version)

    def _run(state: ZoneState) -> bool:
        domain_key = state.domain.strip().lower()
        user = mapping.get(state.user, state.user)
        path = f"{sites_home}/{user}/{state.domain}/wordpress"
        if existing_domains is not None and domain_key in existing_domains:
            state.bt_status = "exists"
            logger.info("%s 宝塔站点已存在，跳过创建与伪静态写入", state.domain)
            return True
        try:
            pacer.wait()
            response = client.add_site(
                webname={
                    "domain": state.domain,
                    "domainlist": [f"www.{state.domain}", f"*.{state.domain}"],
                    "count": 0,
                },
                path=path,
                type_id=0,
                site_type="PHP",
                php_version=php_version,
                port=80,
                ps=f"by python deploy@{created_at}",
                ftp=False,
                ftp_username="",
                ftp_password="",
                sql=False,
                codeing="utf8mb4",
                datauser="",
                datapassword="",
            )
            api_error = _response_error(response)
            if api_error:
                if _is_exists_error(RuntimeError(api_error)):
                    state.bt_status = "exists"
                    logger.info(
                        "%s 宝塔站点已存在，跳过创建与伪静态写入", state.domain
                    )
                    return True
                raise RuntimeError(api_error)
            else:
                state.bt_status = "created"
        except Exception as exc:  # noqa: BLE001 - 单个站点失败不阻断批次
            if _is_exists_error(exc):
                state.bt_status = "exists"
                logger.info("%s 宝塔站点已存在，跳过创建与伪静态写入", state.domain)
                return True
            state.bt_status = "error"
            state.add_error(f"bt: {exc}")
            logger.warning("%s 宝塔建站失败：%s", state.domain, exc)
            return False

        try:
            pacer.wait()
            response = client.set_filebody(
                f"/www/server/panel/vhost/rewrite/{state.domain}.conf",
                REWRITE_CONTENT_WP,
            )
            api_error = _response_error(response)
            if api_error:
                raise RuntimeError(api_error)
        except Exception as exc:  # noqa: BLE001 - 站点已建，伪静态失败单独记录
            state.add_error(f"bt rewrite: {exc}")
            logger.warning("%s 伪静态写入失败：%s", state.domain, exc)
            return False
        logger.debug("%s 建站成功：%s", state.domain, path)
        return True

    with ThreadPoolExecutor(
        max_workers=max(1, config.workers),
        thread_name_prefix="bt-site",
    ) as pool:
        futures = {pool.submit(_run, state): state for state in targets}
        for future in as_completed(futures):
            state = futures[future]
            try:
                ok = bool(future.result())
            except Exception as exc:  # noqa: BLE001
                state.bt_status = "error"
                state.add_error(f"bt: {exc}")
                ok = False
            if on_done is not None:
                try:
                    on_done(state, ok)
                except Exception:  # noqa: BLE001 - 记录回调失败不阻断阶段
                    logger.exception("部署记录回调失败：%s", state.domain)
            reporter.advance(ok=ok)
    reporter.finish()

    if unmapped_user:
        logger.warning(
            "以下人员在团队映射中不存在，已直接使用原值作为目录名：%s",
            "、".join(sorted(unmapped_user)),
        )
    if missing_user:
        logger.warning(
            "%d 个域名缺少人员列，已跳过宝塔建站：%s",
            len(missing_user),
            "、".join(missing_user[:10]),
        )

    created = sum(1 for state in targets if state.bt_status == "created")
    exists = sum(1 for state in targets if state.bt_status == "exists")
    failed = sum(1 for state in targets if state.bt_status == "error")
    logger.info("宝塔汇总：创建=%d，已存在=%d，失败=%d", created, exists, failed)
