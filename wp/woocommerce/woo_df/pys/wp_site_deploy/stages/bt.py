"""宝塔阶段：在目标服务器上批量创建空站点并写入 WordPress 伪静态。"""

from __future__ import annotations

import re
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any

from .. import deps
from ..errors import ConfigError
from ..logging_utils import ProgressReporter, StageLogger
from ..models import ServerInfo, ZoneState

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
    team_mapping: Mapping[str, str] | None = None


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


def _is_exists_error(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(marker in text for marker in ("已存在", "already exist", "already exists"))


def _response_error(response: Any) -> str:
    if isinstance(response, dict) and response.get("status") is False:
        return str(response.get("msg") or response.get("message") or "宝塔 API 返回失败")
    return ""


def create_sites(
    *,
    client: Any,
    states: Sequence[ZoneState],
    config: BtConfig,
    logger: StageLogger,
) -> None:
    mapping = dict(config.team_mapping or {})
    sites_home = config.sites_home.rstrip("/") or "/www/wwwroot"
    created_at = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    missing_user: list[str] = []

    targets: list[ZoneState] = []
    for state in states:
        if not state.user:
            missing_user.append(state.domain)
            continue
        targets.append(state)
    unmapped_user = {state.user for state in targets if state.user not in mapping}

    reporter = ProgressReporter(logger, len(targets), label="宝塔建站")
    if not targets:
        reporter.finish()
        if missing_user:
            logger.warning(
                "%d 个域名缺少人员列，已跳过宝塔建站：%s",
                len(missing_user),
                "、".join(missing_user[:10]),
            )
        return

    logger.info(
        "宝塔目标=%s，站点总目录=%s，并发=%d，待建站=%d",
        config.server.name,
        sites_home,
        config.workers,
        len(targets),
    )

    def _run(state: ZoneState) -> bool:
        user = mapping.get(state.user, state.user)
        path = f"{sites_home}/{user}/{state.domain}/wordpress"
        try:
            response = client.add_site(
                webname={
                    "domain": state.domain,
                    "domainlist": [f"www.{state.domain}", f"*.{state.domain}"],
                    "count": 0,
                },
                path=path,
                type_id=0,
                site_type="PHP",
                php_version="74",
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
                    logger.info("%s 宝塔站点已存在，跳过创建", state.domain)
                else:
                    raise RuntimeError(api_error)
            else:
                state.bt_status = "created"
        except Exception as exc:  # noqa: BLE001 - 单个站点失败不阻断批次
            if _is_exists_error(exc):
                state.bt_status = "exists"
                logger.info("%s 宝塔站点已存在，跳过创建", state.domain)
            else:
                state.bt_status = "error"
                state.add_error(f"bt: {exc}")
                logger.warning("%s 宝塔建站失败：%s", state.domain, exc)
                return False

        try:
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

    with ThreadPoolExecutor(max_workers=max(1, config.workers)) as pool:
        futures = {pool.submit(_run, state): state for state in targets}
        for future in as_completed(futures):
            state = futures[future]
            try:
                ok = bool(future.result())
            except Exception as exc:  # noqa: BLE001
                state.bt_status = "error"
                state.add_error(f"bt: {exc}")
                ok = False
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
