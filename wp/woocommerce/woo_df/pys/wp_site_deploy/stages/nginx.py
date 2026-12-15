"""目标服务器 nginx vhost 维护：上传站点表、执行远端脚本、reload nginx。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..logging_utils import StageLogger
from ..models import ServerInfo
from ..remote import SshTarget, run_ssh_script, upload_file

REMOTE_BASE_COMMANDS = [
    "bash /update_nginx_vhosts_conf.sh -d /www/server/panel/vhost/nginx --days 1 -M 1",
    "bash /www/sh/nginx_conf/update_nginx_vhosts_log_format.sh -d /www/server/panel/vhost/nginx",
    "bash /www/sh/update_user_ini.sh",
    "python3 /www/sh/nginx_conf/maintain_nginx_vhosts.py maintain -d -k first",
]


@dataclass
class NginxConfig:
    server: ServerInfo
    remote_site_table: str = "/www/site_table.conf"
    force: bool = False


def _target(server: ServerInfo) -> SshTarget:
    return SshTarget(host=server.ip, user=server.ssh_user, port=server.ssh_port)


def upload_site_table(
    *,
    local_table: Path,
    config: NginxConfig,
    logger: StageLogger,
) -> None:
    target = _target(config.server)
    logger.info(
        "上传站点表到 %s:%s", target.label, config.remote_site_table
    )
    upload_file(target, local_table, config.remote_site_table, logger)


def maintain_vhosts(*, config: NginxConfig, logger: StageLogger) -> None:
    target = _target(config.server)
    commands = list(REMOTE_BASE_COMMANDS)
    if config.force:
        commands.extend(["pkill -9 nginx", "nginx"])
    commands.append("nginx -t && nginx -s reload")
    script = "\n".join(commands)
    logger.info("执行远端 vhost 维护脚本：%s", target.label)
    run_ssh_script(target, script, logger)
    logger.info("远端 nginx 配置已检查并 reload")


def update_nginx_vhosts(
    *,
    local_table: Path,
    config: NginxConfig,
    logger: StageLogger,
) -> None:
    upload_site_table(local_table=local_table, config=config, logger=logger)
    maintain_vhosts(config=config, logger=logger)
