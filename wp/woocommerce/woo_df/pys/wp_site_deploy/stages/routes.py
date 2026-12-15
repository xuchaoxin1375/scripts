"""routes.map：本地生成、上传到反代服务器并合并到 nginx map。"""

from __future__ import annotations

import shlex
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from ..errors import ConfigError, StageError
from ..logging_utils import StageLogger
from ..models import DomainRow, VpsInfo
from ..remote import SshTarget, run_ssh_script, upload_file
from ..tables import build_routes_map_lines, write_text_lf

DEFAULT_MERGE_SCRIPT = "~/sh/nginx_conf/merge_routes_map.sh"


@dataclass
class RoutesConfig:
    map_path: Path
    scheme: str
    reverse_mode: str
    admin_id: str = ""
    reverse_nginx_conf_dir: str = ""
    skip_upload: bool = False
    merge_script: str = DEFAULT_MERGE_SCRIPT


def remote_routes_path(
    *,
    reverse_mode: str,
    nginx_prefix: str,
    admin_id: str,
) -> str:
    """按 PowerShell 流程的路径规则计算远端 map 路径。"""
    prefix = str(nginx_prefix or "").strip().rstrip("/")
    if not prefix:
        raise ConfigError(
            "未找到反代服务器的 nginx.prefix；请检查 server_config.json 的 vps.vps_set，"
            "或用 --reverse-nginx-conf-dir 显式指定。"
        )
    if reverse_mode == "base":
        return f"{prefix}/gateway/maps/routes.map.conf"
    if reverse_mode == "tenants":
        if not str(admin_id or "").strip():
            raise ConfigError(
                "reverse_mode=tenants 需要管理员 ID；请设置 SERVER_ADMIN_ID，"
                "或用 --admin-id 指定。"
            )
        return f"{prefix}/tenants/{str(admin_id).strip()}/routes.map"
    raise ConfigError(f"不支持的 reverse_mode：{reverse_mode}")


def write_local_map(
    *,
    rows: Sequence[DomainRow],
    reverse_ip: str,
    config: RoutesConfig,
    logger: StageLogger,
) -> Path:
    lines, fallback_count, missing_count = build_routes_map_lines(
        rows,
        reverse_ip=reverse_ip,
        scheme=config.scheme,
        reverse_mode=config.reverse_mode,
    )
    if not lines:
        raise StageError("routes.map 没有生成任何行；请检查域名表与反代 IP。")
    output = write_text_lf(config.map_path, lines)
    logger.info("已生成本地 routes.map：%s（%d 行）", output, len(lines))
    if fallback_count:
        logger.warning(
            "%d 行未在表格最后一列解析到 IP，已回退到反代 IP %s",
            fallback_count,
            reverse_ip,
        )
    if missing_count:
        logger.warning("%d 行没有任何可用 IP，已跳过", missing_count)
    return output


def push_map(
    *,
    map_path: Path,
    reverse_ip: str,
    vps: VpsInfo | None,
    config: RoutesConfig,
    logger: StageLogger,
) -> None:
    if config.skip_upload:
        logger.warning("已按 --skip-routes 跳过 routes.map 远端上传与 nginx reload")
        return

    nginx_prefix = (
        str(config.reverse_nginx_conf_dir or "").strip()
        or (vps.nginx_prefix if vps else "")
    )
    remote_map = remote_routes_path(
        reverse_mode=config.reverse_mode,
        nginx_prefix=nginx_prefix,
        admin_id=config.admin_id,
    )
    user = vps.ssh_user if vps else "root"
    port = vps.ssh_port if vps else 22
    target = SshTarget(host=reverse_ip, user=user, port=port)
    logger.info("反代服务器：%s，remote routes.map=%s", target.label, remote_map)

    upload_file(target, map_path, "~/routes.map.conf", logger)
    quoted_remote = shlex.quote(remote_map)
    script = "\n".join(
        [
            f"bash {config.merge_script} -a {quoted_remote} -b ~/routes.map.conf --add",
            f"tail -n 20 {quoted_remote} | nl",
            "nginx -t && nginx -s reload",
        ]
    )
    run_ssh_script(target, script, logger)
    logger.info("routes.map 已合并并 reload nginx：%s", remote_map)
