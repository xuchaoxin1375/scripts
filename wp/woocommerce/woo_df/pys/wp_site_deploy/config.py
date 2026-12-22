"""配置文件加载与服务器/VPS 解析。

只读取 JSON 配置文件；Cloudflare/Spaceship 的 CSV/Excel 由各自工具库解析。
"""

from __future__ import annotations

import ipaddress
import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .errors import ConfigError
from .models import DomainRow, ServerInfo, VpsInfo
from .paths import (
    default_cf_config_candidates,
    default_server_config_candidates,
    default_team_json_candidates,
    resolve_input_path,
)


def load_json(path: str | Path, *, label: str = "配置文件") -> dict[str, Any]:
    source = Path(path).expanduser()
    if not source.exists():
        raise ConfigError(f"{label}不存在：{source}")
    try:
        data = json.loads(source.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"读取{label}失败：{source}（{exc}）") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{label}顶层必须是对象：{source}")
    return data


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
        raise ConfigError("server_config.json 缺少 servers 配置块。")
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
    """把服务器名称或服务器 IP 映射为 server_config 中的唯一服务器名。"""
    servers = config.get("servers")
    if not isinstance(servers, dict) or not servers:
        raise ConfigError("server_config.json 缺少 servers 配置块。")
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
            f"服务器 {value!r} 无法匹配 server_config.json 中的服务器；"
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
        f"服务器 IP {ip} 未出现在 server_config.json 中；可用服务器：{available}"
    )


def resolve_site_server(
    rows: Sequence[DomainRow],
    server_config: dict[str, Any],
    explicit_server: str = "",
) -> ServerInfo:
    """按统一主表的服务器列解析批次目标服务器。

    - 统一主表要求服务器列存在且所有行指向同一个服务器；解析后把每行
      ``ip`` 设为该服务器的 ``ip``，用于 routes.map 后端目标；
    - 显式 ``--server`` 必须与主表推导结果一致。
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


def find_vps_for_ip(config: dict[str, Any], ip: str) -> VpsInfo | None:
    """按 ``vps.vps_set.*.ips`` 查找反代服务器配置。"""
    vps_root = config.get("vps")
    if not isinstance(vps_root, dict):
        return None
    vps_set = vps_root.get("vps_set")
    if not isinstance(vps_set, dict):
        return None
    target = str(ip or "").strip()
    if not target:
        return None
    for name, raw in vps_set.items():
        if not isinstance(raw, dict):
            continue
        ips = raw.get("ips")
        if not isinstance(ips, list) or target not in {
            str(item).strip() for item in ips
        }:
            continue
        ssh_raw = raw.get("ssh")
        ssh = ssh_raw if isinstance(ssh_raw, dict) else {}
        nginx_raw = raw.get("nginx")
        nginx = nginx_raw if isinstance(nginx_raw, dict) else {}
        return VpsInfo(
            name=str(name),
            ips=[str(item).strip() for item in ips],
            ssh_user=str(ssh.get("user") or "root").strip() or "root",
            ssh_port=_as_int(ssh.get("port"), 22),
            nginx_prefix=str(nginx.get("prefix") or "").strip(),
        )
    return None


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
