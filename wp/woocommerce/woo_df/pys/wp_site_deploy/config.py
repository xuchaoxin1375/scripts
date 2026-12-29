"""配置文件加载与服务器/VPS 解析。

服务器配置优先读取 ``servers.csv``，兼容旧版 ``server_config.json``；
Cloudflare/Spaceship 的 CSV/Excel 由各自工具库解析。
"""

from __future__ import annotations

import ipaddress
import json
import os
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from .errors import ConfigError
from .models import DomainRow, ReverseTarget, ServerGroup, ServerInfo, VpsInfo
from .paths import (
    default_cf_config_candidates,
    default_server_config_candidates,
    default_team_json_candidates,
    resolve_input_path,
)
from .server_config_csv import parse_server_config_csv
from .text_codec import TextDecodeError, decode_text_bytes


def load_json(path: str | Path, *, label: str = "配置文件") -> dict[str, Any]:
    source = Path(path).expanduser()
    if not source.exists():
        raise ConfigError(f"{label}不存在：{source}")
    try:
        data = json.loads(decode_text_bytes(source.read_bytes()).text)
    except (OSError, TextDecodeError, json.JSONDecodeError) as exc:
        raise ConfigError(f"读取{label}失败：{source}（{exc}）") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{label}顶层必须是对象：{source}")
    return data


def load_server_config(
    path: str | Path, *, label: str = "服务器配置文件"
) -> dict[str, Any]:
    """加载服务器配置：``.csv`` 按全量宽表解析，其他按旧版 JSON 解析。"""
    source = Path(path).expanduser()
    if not source.exists():
        raise ConfigError(f"{label}不存在：{source}")
    if source.suffix.lower() != ".csv":
        return load_json(source, label=label)
    try:
        decoded = decode_text_bytes(source.read_bytes())
    except (OSError, TextDecodeError) as exc:
        raise ConfigError(f"读取{label}失败：{source}（{exc}）") from exc
    return parse_server_config_csv(decoded.text, path=source, label=label)


def resolve_server_config_path(explicit: str | Path | None) -> Path:
    return resolve_input_path(
        explicit,
        default_server_config_candidates(),
        label="服务器配置文件",
    )


def resolve_cf_config_path(explicit: str | Path | None) -> Path:
    """解析 Cloudflare 账号配置路径（CSV/Excel 或含 accounts 的旧版 JSON）。"""
    return resolve_input_path(
        explicit,
        default_cf_config_candidates(),
        label="Cloudflare 账号配置文件",
    )


def resolve_cf_defaults_path(
    explicit: str | Path | None,
    *,
    accounts_path: str | Path | None = None,
) -> Path | None:
    """解析独立的 Cloudflare 默认参数 JSON 路径。

    优先级：
      1. 显式 ``explicit``（必须存在且为 .json）；
      2. 账号配置本身是 JSON 时读取它自身（兼容旧版内联账号 JSON）；
      3. 账号配置为 CSV/Excel 时读取同目录的 ``cf_config.json``（存在才使用）。

    未指定且未发现时返回 ``None``，由上层继续使用命令行参数与内置默认值。
    """
    if explicit not in (None, ""):
        path = Path(str(explicit)).expanduser()
        if not path.exists():
            raise ConfigError(f"Cloudflare 默认参数配置不存在：{path}")
        if path.suffix.lower() != ".json":
            raise ConfigError(f"Cloudflare 默认参数配置必须是 JSON 文件：{path}")
        return path
    if accounts_path in (None, ""):
        return None
    account_config = Path(str(accounts_path)).expanduser()
    if account_config.suffix.lower() == ".json":
        return account_config
    sibling = account_config.with_name("cf_config.json")
    return sibling if sibling.exists() else None


def resolve_team_json_path(explicit: str | Path | None) -> Path | None:
    if explicit not in (None, ""):
        path = Path(str(explicit)).expanduser()
        if not path.exists():
            raise ConfigError(f"人员映射文件不存在：{path}")
        return path
    for candidate in default_team_json_candidates():
        if candidate.exists():
            return candidate
    return None


def resolve_spaceship_config_path(explicit: str | Path | None) -> Path:
    """解析 Spaceship 配置；优先显式、环境变量，再走工具库默认查找顺序。"""
    if explicit not in (None, ""):
        path = Path(str(explicit)).expanduser()
        if not path.exists():
            raise ConfigError(f"Spaceship 配置文件不存在：{path}")
        return path

    env_path = os.environ.get("SP_CONFIG_PATH", "").strip()
    if env_path:
        path = Path(env_path).expanduser()
        if not path.exists():
            raise ConfigError(f"SP_CONFIG_PATH 指向的 Spaceship 配置不存在：{path}")
        return path

    from . import deps

    spaceship = deps.spaceship()
    candidate = Path(str(spaceship.resolve_default_config_path())).expanduser()
    if candidate.exists():
        return candidate
    raise ConfigError(
        "未找到 Spaceship 配置文件；请用 --spaceship-config 指定，或设置 SP_CONFIG_PATH。"
    )


def _as_int(value: object, default: int) -> int:
    try:
        text = str(value).strip()
        return int(text) if text else default
    except (TypeError, ValueError):
        return default


def resolve_server(config: dict[str, Any], name: str) -> ServerInfo:
    servers = config.get("servers")
    if not isinstance(servers, dict) or not servers:
        raise ConfigError("服务器配置缺少 servers 配置块。")
    key = str(name or "").strip()
    if not key:
        raise ConfigError("必须通过 --server 指定服务器名称。")
    raw = servers.get(key)
    if not isinstance(raw, dict):
        available = "、".join(str(item) for item in servers)
        raise ConfigError(f"服务器配置中不存在 {key!r}；可用名称：{available}")

    ip = str(raw.get("ip") or "").strip()
    if not ip:
        raise ConfigError(f"服务器 {key} 缺少 ip 配置。")

    reverse = str(raw.get("ip_reverse") or "").strip() or ip
    ssh_raw = raw.get("ssh")
    ssh = ssh_raw if isinstance(ssh_raw, dict) else {}
    user = str(ssh.get("user") or "root").strip() or "root"
    port = _as_int(ssh.get("port"), 22)

    bt_raw = raw.get("bt")
    bt = bt_raw if isinstance(bt_raw, dict) else {}
    panel = str(raw.get("bt_panel") or bt.get("bt_panel") or "").strip()
    bt_key = str(raw.get("bt_key") or bt.get("bt_key") or "").strip()

    return ServerInfo(
        name=key,
        ip=ip,
        reverse_ip=reverse,
        ssh_user=user,
        ssh_port=port,
        bt_panel=panel,
        bt_key=bt_key,
    )


def _match_server_name(config: dict[str, Any], value: str) -> str:
    """把服务器名称或服务器 IP 映射为服务器配置中的唯一服务器名。"""
    servers = config.get("servers")
    if not isinstance(servers, dict) or not servers:
        raise ConfigError("服务器配置缺少 servers 配置块。")
    text = str(value or "").strip()
    if not text:
        raise ConfigError("服务器表为空。")
    if text in servers and isinstance(servers[text], dict):
        return text
    lowered = text.lower()
    for name in servers:
        if str(name).lower() == lowered:
            return str(name)
    try:
        ip = str(ipaddress.ip_address(text.strip("[]")))
    except ValueError as exc:
        available = "、".join(str(name) for name in servers)
        raise ConfigError(
            f"服务器 {value!r} 无法匹配服务器配置中的服务器；"
            f"可用服务器：{available}"
        ) from exc
    matches = [
        str(name)
        for name, raw in servers.items()
        if isinstance(raw, dict) and str(raw.get("ip") or "").strip() == ip
    ]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise ConfigError(
            f"服务器 IP {ip} 同时匹配多个服务器配置：{'、'.join(matches)}"
        )
    available = "、".join(str(name) for name in servers)
    raise ConfigError(
        f"服务器 IP {ip} 未出现在服务器配置中；可用服务器：{available}"
    )


def resolve_site_server(
    rows: Sequence[DomainRow],
    server_config: dict[str, Any],
    explicit_server: str = "",
) -> ServerInfo:
    """按统一主表的服务器列解析批次目标服务器（完整部署单服务器语义）。

    - 统一主表要求服务器列存在且所有行指向同一个服务器；解析后把每行
      ``ip`` 设为该服务器的 ``ip``，用于 routes.map 后端目标；
    - 显式 ``--server`` 必须与主表推导结果一致；
    - 完整部署暂不支持单表多服务器；独立阶段使用 ``resolve_server_groups``
      按服务器分组，显式 ``--server`` 作为服务器筛选器。
    """
    if not rows:
        raise ConfigError("域名表为空，无法解析服务器。")
    explicit = str(explicit_server or "").strip()

    if not rows[0].has_server_column:
        raise ConfigError("统一主表缺少服务器列；线上部署阶段需要服务器列。")
    resolved_names: list[str] = []
    for row in rows:
        if not str(row.server or "").strip():
            raise ConfigError(
                f"统一主表中域名 {row.domain} 的服务器列为空；"
                "线上部署要求每一行填写服务器地址。"
            )
        name = _match_server_name(server_config, row.server)
        if name not in resolved_names:
            resolved_names.append(name)
    if len(resolved_names) > 1:
        raise ConfigError(
            f"统一主表指向多个服务器：{'、'.join(resolved_names)}；"
            "同一批只能部署到一个服务器，请按服务器拆表执行。"
            "完整部署暂不支持单表多服务器，独立阶段可自动按服务器分组。"
        )
    server_name = resolved_names[0]
    if explicit and explicit != server_name:
        raise ConfigError(
            f"--server={explicit} 与主表服务器解析结果 {server_name} 不一致；"
            "请修正表格或命令参数。"
        )
    server = resolve_server(server_config, server_name)
    for row in rows:
        row.ip = server.ip
    return server


def resolve_server_groups(
    rows: Sequence[DomainRow],
    server_config: dict[str, Any],
    explicit_server: str = "",
) -> list[ServerGroup]:
    """按统一主表逐行解析所属服务器并分组。

    - 每行 ``server`` 必须非空且能匹配服务器配置；
    - 按服务器在主表中首次出现的顺序返回分组，组内行保持原表相对顺序；
    - 解析后把每行 ``resolved_server`` 设为规范服务器名、``ip`` 设为该服务器 IP；
    - 显式 ``--server`` 作为筛选器，仅返回该服务器组；主表不包含该服务器时
      在联网写入前报错。
    """
    if not rows:
        raise ConfigError("域名表为空，无法解析服务器。")
    if not rows[0].has_server_column:
        raise ConfigError("统一主表缺少服务器列；该阶段需要服务器列。")
    groups: dict[str, ServerGroup] = {}
    order: list[str] = []
    for row in rows:
        if not str(row.server or "").strip():
            raise ConfigError(
                f"统一主表中域名 {row.domain} 的服务器列为空；"
                "该阶段要求每一行填写服务器地址。"
            )
        name = _match_server_name(server_config, row.server)
        if name not in groups:
            server = resolve_server(server_config, name)
            groups[name] = ServerGroup(server=server, rows=[])
            order.append(name)
        server = groups[name].server
        row.resolved_server = server.name
        row.ip = server.ip
        groups[name].rows.append(row)
    result = [groups[name] for name in order]
    explicit = str(explicit_server or "").strip()
    if explicit:
        explicit_name = _match_server_name(server_config, explicit)
        for group in result:
            if group.server.name == explicit_name:
                return [group]
        if len(result) == 1:
            raise ConfigError(
                f"--server={explicit} 与主表服务器解析结果 {result[0].server.name} 不一致；"
                "请修正表格或命令参数。"
            )
        available = "、".join(group.server.name for group in result)
        raise ConfigError(
            f"--server={explicit} 与主表服务器解析结果不一致；"
            f"主表服务器：{available}；请修正表格或命令参数。"
        )
    return result


def _normalize_ip_text(value: str) -> str:
    """规范化 IP 文本（IPv6 压缩形式）；非 IP 原样返回并去除首尾空白。"""
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        return str(ipaddress.ip_address(text.strip("[]")))
    except ValueError:
        return text


def _vps_set(config: dict[str, Any]) -> dict[str, Any]:
    vps_root = config.get("vps")
    if not isinstance(vps_root, dict):
        return {}
    vps_set = vps_root.get("vps_set")
    return vps_set if isinstance(vps_set, dict) else {}


def _vps_info_from_raw(name: str, raw: dict[str, Any]) -> VpsInfo:
    ssh_raw = raw.get("ssh")
    ssh = ssh_raw if isinstance(ssh_raw, dict) else {}
    nginx_raw = raw.get("nginx")
    nginx = nginx_raw if isinstance(nginx_raw, dict) else {}
    ips_raw = raw.get("ips")
    ips = (
        [str(item).strip() for item in ips_raw if str(item).strip()]
        if isinstance(ips_raw, list)
        else []
    )
    return VpsInfo(
        name=str(name),
        ips=ips,
        ssh_user=str(ssh.get("user") or "root").strip() or "root",
        ssh_port=_as_int(ssh.get("port"), 22),
        nginx_prefix=str(nginx.get("prefix") or "").strip(),
    )


def find_vps_for_ip(config: dict[str, Any], ip: str) -> VpsInfo | None:
    """按 ``vps.vps_set.*.ips`` 查找反代服务器配置。"""
    vps_set = _vps_set(config)
    target = str(ip or "").strip()
    if not target:
        return None
    target_norm = _normalize_ip_text(target)
    for name, raw in vps_set.items():
        if not isinstance(raw, dict):
            continue
        ips_raw = raw.get("ips")
        if not isinstance(ips_raw, list):
            continue
        normalized_ips = {_normalize_ip_text(str(item)) for item in ips_raw}
        if target not in {str(item).strip() for item in ips_raw} and (
            target_norm not in normalized_ips
        ):
            continue
        return _vps_info_from_raw(str(name), raw)
    return None


def find_vps_by_name(config: dict[str, Any], name: str) -> VpsInfo | None:
    """按 ``vps.vps_set`` 条目名查找反代服务器配置（大小写不敏感）。"""
    vps_set = _vps_set(config)
    key = str(name or "").strip()
    if not key:
        return None
    if key in vps_set and isinstance(vps_set[key], dict):
        return _vps_info_from_raw(key, vps_set[key])
    lowered = key.lower()
    for entry_name, raw in vps_set.items():
        if str(entry_name).lower() == lowered and isinstance(raw, dict):
            return _vps_info_from_raw(str(entry_name), raw)
    return None


def _available_names(mapping: Any) -> str:
    if isinstance(mapping, dict) and mapping:
        return "、".join(str(key) for key in mapping)
    return "(无)"


def _resolve_explicit_reverse_target(
    *,
    server: ServerInfo,
    server_config: dict[str, Any],
    domain: str,
    value: str,
) -> tuple[str, VpsInfo | None, bool]:
    """解析单行显式填写的反代服务器，返回 (反代 IP, vps, 是否基础方案)。"""
    server_ip = _normalize_ip_text(server.ip)
    candidate = str(value or "").strip()
    try:
        ipaddress.ip_address(candidate.strip("[]"))
        is_ip = True
    except ValueError:
        is_ip = False

    if is_ip:
        ip = _normalize_ip_text(candidate)
        if ip == server_ip:
            return ip, None, True
        vps = find_vps_for_ip(server_config, ip)
        if vps is None:
            raise ConfigError(
                f"域名 {domain} 的反代服务器 {candidate}（IP {ip}）未出现在 "
                "服务器配置的 vps.vps_set 中；请先在 vps_set（servers.csv 的 "
                "type=vps 行）配置该反代服务器的 SSH 与 nginx 信息。"
            )
        return ip, vps, False

    servers = server_config.get("servers")
    server_key = ""
    if isinstance(servers, dict):
        if candidate in servers and isinstance(servers[candidate], dict):
            server_key = candidate
        else:
            lowered = candidate.lower()
            for key in servers:
                if str(key).lower() == lowered and isinstance(servers[key], dict):
                    server_key = str(key)
                    break
    if server_key:
        entry = servers[server_key]  # type: ignore[index]
        entry_ip_raw = str(entry.get("ip") or "").strip()
        entry_ip = _normalize_ip_text(entry_ip_raw)
        try:
            ipaddress.ip_address(entry_ip)
        except ValueError as exc:
            raise ConfigError(
                f"域名 {domain} 的反代服务器 {candidate} 对应的服务器配置 "
                f"{server_key} 缺少合法 ip：{entry_ip_raw or '(空)'}"
            ) from exc
        if entry_ip == server_ip:
            return entry_ip, None, True
        vps = find_vps_for_ip(server_config, entry_ip)
        if vps is None:
            raise ConfigError(
                f"域名 {domain} 的反代服务器 {candidate}（服务器 {server_key}，"
                f"IP {entry_ip}）未出现在服务器配置的 vps.vps_set 中；"
                "请先在 vps_set（servers.csv 的 type=vps 行）配置该反代服务器的 "
                "SSH 与 nginx 信息。"
            )
        return entry_ip, vps, False

    vps = find_vps_by_name(server_config, candidate)
    if vps is not None:
        unique_ips: list[str] = []
        for item in vps.ips:
            normalized = _normalize_ip_text(str(item))
            try:
                ipaddress.ip_address(normalized)
            except ValueError as exc:
                raise ConfigError(
                    f"反代服务器条目 {vps.name} 的 ips 含非法 IP：{item}"
                ) from exc
            if normalized not in unique_ips:
                unique_ips.append(normalized)
        if not unique_ips:
            raise ConfigError(
                f"域名 {domain} 的反代服务器条目 {vps.name} 未配置 ips。"
            )
        if len(unique_ips) > 1:
            raise ConfigError(
                f"域名 {domain} 的反代服务器条目 {vps.name} 包含多个 IP"
                f"（{'、'.join(unique_ips)}）；请在 reverse_server（反代服务器）列填写具体 IP。"
            )
        ip = unique_ips[0]
        if ip == server_ip:
            return ip, None, True
        return ip, vps, False

    raise ConfigError(
        f"域名 {domain} 的反代服务器 {candidate!r} 无法匹配服务器配置的 "
        f"servers 或 vps_set；可用 servers：{_available_names(servers)}；"
        f"可用 vps 条目：{_available_names(_vps_set(server_config))}"
    )


def _resolve_reverse_targets_rows(
    rows: Sequence[DomainRow],
    server_for_row: Callable[[DomainRow], ServerInfo],
    server_config: dict[str, Any],
) -> list[ReverseTarget]:
    if not rows:
        return []
    targets: dict[str, ReverseTarget] = {}
    for row in rows:
        server = server_for_row(row)
        server_ip = _normalize_ip_text(server.ip)
        manual = str(row.reverse_server or "").strip()
        if not manual:
            ip = _normalize_ip_text(server.reverse_ip)
            if ip == server_ip:
                vps: VpsInfo | None = None
                is_direct = True
            else:
                vps = find_vps_for_ip(server_config, ip)
                is_direct = False
        else:
            ip, vps, is_direct = _resolve_explicit_reverse_target(
                server=server,
                server_config=server_config,
                domain=row.domain,
                value=manual,
            )
        row.reverse_ip = ip
        target = targets.get(ip)
        if target is None:
            target = ReverseTarget(
                ip=ip,
                vps=None if is_direct else vps,
                is_direct=is_direct,
            )
            targets[ip] = target
        elif target.vps is None and not target.is_direct and vps is not None:
            target.vps = vps
        target.rows.append(row)
    return list(targets.values())


def resolve_reverse_targets(
    rows: Sequence[DomainRow],
    server: ServerInfo,
    server_config: dict[str, Any],
) -> list[ReverseTarget]:
    """按行解析 Cloudflare 入口目标并按反代 IP 分组（单服务器兼容入口）。

    - 行内 ``reverse_server`` 留空：沿用 ``server.reverse_ip``
      （服务器配置的 ``ip_reverse``，缺省已回退为 ``ip``）；
    - 显式填写：匹配 ``servers`` 名称/IP 或 ``vps.vps_set`` 条目名/IP；
      解析结果等于后端服务器 IP 时为基础方案；显式指定独立反代时要求能在
      ``vps.vps_set`` 找到反代配置；
    - 同步把解析结果写入每行 ``reverse_ip``；
    - 返回顺序按目标在表中首次出现的顺序排列。
    """
    return _resolve_reverse_targets_rows(
        rows, lambda _row: server, server_config
    )


def resolve_reverse_targets_for_groups(
    rows: Sequence[DomainRow],
    groups: Sequence[ServerGroup],
    server_config: dict[str, Any],
) -> list[ReverseTarget]:
    """按行所属服务器解析 Cloudflare 入口目标并按反代 IP 分组。

    ``rows`` 保持主表原始顺序；每个分组需已由 ``resolve_server_groups``
    解析并把行的 ``resolved_server``/``ip`` 写回。``reverse_server`` 留空
    时按该行所属服务器的 ``ip_reverse`` 解析，显式填写与所属服务器 IP
    相同值时仍判为基础方案。
    """
    if not rows:
        return []
    by_name = {group.server.name: group.server for group in groups}

    def server_for_row(row: DomainRow) -> ServerInfo:
        name = str(row.resolved_server or "").strip()
        server = by_name.get(name)
        if server is None:
            raise ConfigError(
                f"域名 {row.domain} 的服务器 {row.server!r} 尚未解析；"
                "请先运行服务器分组解析。"
            )
        return server

    return _resolve_reverse_targets_rows(rows, server_for_row, server_config)


def validate_reverse_record_types(
    targets: Sequence[ReverseTarget],
    record_type: str = "auto",
) -> None:
    """校验所有入口目标 IP 与 DNS 记录类型设置是否兼容。"""
    requested = str(record_type or "auto").strip().upper()
    for target in targets:
        candidate = str(target.ip or "").strip()
        try:
            address = ipaddress.ip_address(candidate)
        except ValueError as exc:
            raise ConfigError(
                f"反代 IP 不是合法 IP：{candidate}；请检查服务器配置的 "
                "ip_reverse 或主表 reverse_server（反代服务器）列。"
            ) from exc
        if requested == "A" and address.version == 6:
            raise ConfigError("--record-type A 不能用于 IPv6 反代 IP。")
        if requested == "AAAA" and address.version == 4:
            raise ConfigError("--record-type AAAA 不能用于 IPv4 反代 IP。")


def format_reverse_targets(targets: Sequence[ReverseTarget]) -> str:
    """输出拓扑摘要：基础方案/独立反代及各自行数。"""
    parts: list[str] = []
    for target in targets:
        if target.is_direct:
            label = f"基础方案(反代=后端 {target.ip})"
        elif target.vps is not None:
            label = f"反代 {target.vps.name}({target.ip})"
        else:
            label = f"反代 {target.ip}(未匹配 vps_set)"
        parts.append(f"{label}={len(target.rows)}行")
    return "；".join(parts) if parts else "(无)"


def load_team_mapping(path: str | Path | None) -> dict[str, str]:
    """读取人员 -> 目录名映射；失败时返回空映射并由调用方提示。"""
    if not path:
        return {}
    data = load_json(path, label="人员映射文件")
    mapping: dict[str, str] = {}
    for key, value in data.items():
        if key == "DFTableStructure":
            continue
        key_text = str(key).strip()
        value_text = str(value).strip()
        if key_text and value_text:
            mapping[key_text] = value_text
    return mapping


def available_server_names(config: dict[str, Any]) -> list[str]:
    servers = config.get("servers")
    if not isinstance(servers, dict):
        return []
    return [str(name) for name in servers]


def first_server_names(config: dict[str, Any], limit: int = 10) -> Sequence[str]:
    return available_server_names(config)[:limit]
