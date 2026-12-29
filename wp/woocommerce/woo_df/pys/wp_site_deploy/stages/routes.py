"""routes.map：本地生成、上传到反代服务器并合并到 nginx map。

按行的 Cloudflare 入口目标分组：基础方案（反代=后端自身）不生成路由；
每个独立反代目标生成一份只包含该组域名的 map，并分别上传到对应反代。
"""

from __future__ import annotations

import shlex
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from ..errors import ConfigError, StageError
from ..logging_utils import StageLogger
from ..models import DomainRow, ReverseTarget, VpsInfo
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


@dataclass
class LocalRouteMap:
    """单个独立反代目标对应的本地 routes.map。"""

    target: ReverseTarget
    path: Path
    lines: list[str]


def target_label(target: ReverseTarget) -> str:
    if target.vps is not None:
        return f"{target.vps.name}({target.ip})"
    return target.ip


def route_map_path(base_path: Path, target: ReverseTarget, *, multiple: bool) -> Path:
    """单目标沿用基础路径；多目标按反代 IP 派生 ``<基名>.<IP><后缀>``。"""
    if not multiple:
        return base_path
    safe_ip = (
        str(target.ip).replace(":", "-").replace("[", "").replace("]", "")
    )
    return base_path.with_name(f"{base_path.stem}.{safe_ip}{base_path.suffix}")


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
            "未找到反代服务器的 nginx.prefix；请检查服务器配置的 vps_set"
            "（servers.csv 的 type=vps 行 nginx_prefix 列），"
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


def nginx_prefix_for_target(target: ReverseTarget, config: RoutesConfig) -> str:
    return str(config.reverse_nginx_conf_dir or "").strip() or (
        target.vps.nginx_prefix if target.vps else ""
    )


def resolve_remote_map_path(
    *,
    target: ReverseTarget,
    config: RoutesConfig,
) -> str:
    return remote_routes_path(
        reverse_mode=config.reverse_mode,
        nginx_prefix=nginx_prefix_for_target(target, config),
        admin_id=config.admin_id,
    )


def validate_route_targets(
    *,
    targets: Sequence[ReverseTarget],
    config: RoutesConfig,
) -> None:
    """校验所有独立反代目标的远端路径配置；基础方案组跳过。"""
    for target in targets:
        if target.is_direct:
            continue
        try:
            resolve_remote_map_path(target=target, config=config)
        except ConfigError as exc:
            raise ConfigError(
                f"反代服务器 {target_label(target)}：{exc}"
            ) from exc


def write_local_map(
    *,
    rows: Sequence[DomainRow],
    reverse_ip: str,
    config: RoutesConfig,
    logger: StageLogger,
) -> Path:
    """兼容旧调用：为单一目标生成一份本地 routes.map。"""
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


def write_local_maps(
    *,
    targets: Sequence[ReverseTarget],
    config: RoutesConfig,
    logger: StageLogger,
) -> list[LocalRouteMap]:
    """按独立反代目标生成本地 routes.map；全为基础方案时返回空列表。"""
    independent = [target for target in targets if not target.is_direct]
    if not independent:
        logger.info("全部域名为基础方案（反代服务器与后端相同），无需生成 routes.map")
        return []

    multiple = len(independent) > 1
    results: list[LocalRouteMap] = []
    seen_paths: dict[Path, str] = {}
    for target in independent:
        lines, fallback_count, missing_count = build_routes_map_lines(
            target.rows,
            reverse_ip=target.ip,
            scheme=config.scheme,
            reverse_mode=config.reverse_mode,
        )
        if not lines:
            raise StageError(
                f"反代目标 {target_label(target)} 的 routes.map 没有生成任何行；"
                "请检查域名表与后端 IP。"
            )
        output = route_map_path(config.map_path, target, multiple=multiple)
        previous = seen_paths.get(output)
        if previous is not None:
            raise StageError(
                f"多个反代目标的本地 routes.map 路径冲突：{output}"
                f"（{previous} 与 {target.ip}）"
            )
        seen_paths[output] = target.ip
        output = write_text_lf(output, lines)
        logger.info(
            "已生成本地 routes.map：%s（反代 %s，%d 行）",
            output,
            target_label(target),
            len(lines),
        )
        if fallback_count:
            logger.warning(
                "%d 行未解析到后端 IP，已回退到反代 IP %s（反代 %s）",
                fallback_count,
                target.ip,
                target_label(target),
            )
        if missing_count:
            logger.warning(
                "%d 行没有任何可用 IP，已跳过（反代 %s）",
                missing_count,
                target_label(target),
            )
        results.append(LocalRouteMap(target=target, path=output, lines=lines))
    return results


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


def push_maps(
    *,
    local_maps: Sequence[LocalRouteMap],
    config: RoutesConfig,
    logger: StageLogger,
    on_done: Callable[[LocalRouteMap], None] | None = None,
) -> None:
    """依次把每个反代目标的本地 map 上传到对应反代。"""
    for local_map in local_maps:
        push_map(
            map_path=local_map.path,
            reverse_ip=local_map.target.ip,
            vps=local_map.target.vps,
            config=config,
            logger=logger,
        )
        if on_done is not None:
            on_done(local_map)
