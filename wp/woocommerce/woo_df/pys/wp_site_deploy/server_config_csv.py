"""servers.csv 全量宽表解析。

CSV 一行表示一个配置实体：``type`` 列区分 ``default``（可选默认值行）、
``server``（后端服务器）与 ``vps``（独立反代服务器）。解析结果转换为与旧版
``server_config.json`` 兼容的字典结构，供批量建站各阶段复用。
"""

from __future__ import annotations

import csv
import io
import re
from pathlib import Path
from typing import Any

from .errors import ConfigError

# 列顺序同时作为模板与导出文件的推荐顺序；解析按表头名称匹配，不依赖列顺序。
COLUMN_NAMES: tuple[str, ...] = (
    "type",
    "name",
    "comment",
    "ip",
    "ip_reverse",
    "ips",
    "ssh_user",
    "ssh_port",
    "ssh_password",
    "ssh_manage_mode",
    "bt_ssl",
    "bt_panel",
    "bt_key",
    "bt_account",
    "bt_password",
    "mysql_root_localhost",
    "mysql_root_password",
    "mysql_root_all",
    "mysql_root_all_password",
    "mysql_port",
    "openlist_enable",
    "openlist_port",
    "openlist_admin",
    "openlist_password",
    "openlist_config_file",
    "cf_ssl_mode",
    "cf_security_mode",
    "cf_default_forward_email",
    "cf_api_email",
    "cf_api_key",
    "cf_is_global_key",
    "nginx_prefix",
)

_TYPE_ALIASES = {
    "default": "default",
    "server": "server",
    "servers": "server",
    "vps": "vps",
    "vps_set": "vps",
}
_BASE_COLUMNS = frozenset({"type", "name", "comment"})
_DEFAULT_COLUMNS = _BASE_COLUMNS | frozenset(
    {
        "bt_ssl",
        "ssh_port",
        "mysql_root_localhost",
        "mysql_root_password",
        "mysql_root_all",
        "mysql_root_all_password",
        "mysql_port",
        "cf_ssl_mode",
        "cf_security_mode",
        "cf_default_forward_email",
    }
)
_SERVER_COLUMNS = _BASE_COLUMNS | frozenset(
    {
        "ip",
        "ip_reverse",
        "ssh_user",
        "ssh_port",
        "ssh_password",
        "ssh_manage_mode",
        "bt_ssl",
        "bt_panel",
        "bt_key",
        "bt_account",
        "bt_password",
        "mysql_root_localhost",
        "mysql_root_password",
        "mysql_root_all",
        "mysql_root_all_password",
        "mysql_port",
        "openlist_enable",
        "openlist_port",
        "openlist_admin",
        "openlist_password",
        "openlist_config_file",
        "cf_api_email",
        "cf_api_key",
        "cf_is_global_key",
    }
)
_VPS_COLUMNS = _BASE_COLUMNS | frozenset(
    {
        "ips",
        "ssh_user",
        "ssh_port",
        "ssh_password",
        "ssh_manage_mode",
        "bt_ssl",
        "bt_panel",
        "bt_key",
        "bt_account",
        "bt_password",
        "nginx_prefix",
    }
)
_ALLOWED_COLUMNS = {
    "default": _DEFAULT_COLUMNS,
    "server": _SERVER_COLUMNS,
    "vps": _VPS_COLUMNS,
}
_TRUE_VALUES = frozenset({"true", "1", "yes", "y", "on"})
_FALSE_VALUES = frozenset({"false", "0", "no", "n", "off"})
_PORT_COLUMNS = frozenset({"ssh_port", "mysql_port", "openlist_port"})
_IPS_SPLIT_PATTERN = re.compile(r"[;,\s]+")


def _row_error(
    source: Path,
    label: str,
    line_no: int,
    row_label: str,
    message: str,
) -> ConfigError:
    return ConfigError(
        f"{label}格式错误：{source} 第 {line_no} 行（{row_label}）：{message}"
    )


def _format_row_label(type_name: str, name: str) -> str:
    return f"type={type_name or '(空)'}, name={name or '(空)'}"


def _iter_csv_rows(
    reader: Any,
    source: Path,
    label: str,
) -> Any:
    try:
        for raw_row in reader:
            yield reader.line_num, raw_row
    except csv.Error as exc:
        raise ConfigError(
            f"{label}格式错误：{source}（第 {reader.line_num} 行：{exc}）"
        ) from exc


def _parse_bool(
    values: dict[str, str],
    column: str,
    *,
    source: Path,
    label: str,
    line_no: int,
    row_label: str,
) -> bool | None:
    text = values.get(column, "")
    if not text:
        return None
    lowered = text.lower()
    if lowered in _TRUE_VALUES:
        return True
    if lowered in _FALSE_VALUES:
        return False
    raise _row_error(
        source,
        label,
        line_no,
        row_label,
        f"{column} 不是合法布尔值：{text!r}（可用 true/false）",
    )


def _parse_port(
    values: dict[str, str],
    column: str,
    *,
    source: Path,
    label: str,
    line_no: int,
    row_label: str,
) -> str:
    text = values.get(column, "")
    if not text:
        return ""
    if not text.isdigit() or not 1 <= int(text) <= 65535:
        raise _row_error(
            source,
            label,
            line_no,
            row_label,
            f"{column} 不是有效端口：{text!r}（应为 1-65535 的整数）",
        )
    return str(int(text))


def _parse_int(
    values: dict[str, str],
    column: str,
    *,
    source: Path,
    label: str,
    line_no: int,
    row_label: str,
) -> int | None:
    text = values.get(column, "")
    if not text:
        return None
    try:
        return int(text)
    except ValueError as exc:
        raise _row_error(
            source,
            label,
            line_no,
            row_label,
            f"{column} 不是合法整数：{text!r}",
        ) from exc


def _optional(values: dict[str, str], column: str) -> str:
    return values.get(column, "")


def _build_default(
    values: dict[str, str],
    *,
    source: Path,
    label: str,
    line_no: int,
    row_label: str,
) -> dict[str, Any]:
    entry: dict[str, Any] = {}
    comment = _optional(values, "comment")
    if comment:
        entry["comment"] = comment
    bt_ssl = _parse_bool(
        values,
        "bt_ssl",
        source=source,
        label=label,
        line_no=line_no,
        row_label=row_label,
    )
    if bt_ssl is not None:
        entry["bt_ssl"] = bt_ssl

    ssh: dict[str, Any] = {}
    ssh_port = _parse_port(
        values,
        "ssh_port",
        source=source,
        label=label,
        line_no=line_no,
        row_label=row_label,
    )
    if ssh_port:
        ssh["port"] = ssh_port
    if ssh:
        entry["ssh"] = ssh

    mysql: dict[str, Any] = {}
    for column, key in (
        ("mysql_root_localhost", "root_localhost"),
        ("mysql_root_password", "root_password"),
        ("mysql_root_all", "root_all"),
        ("mysql_root_all_password", "root_all_password"),
    ):
        value = _optional(values, column)
        if value:
            mysql[key] = value
    mysql_port = _parse_port(
        values,
        "mysql_port",
        source=source,
        label=label,
        line_no=line_no,
        row_label=row_label,
    )
    if mysql_port:
        mysql["mysql_port"] = mysql_port
    if mysql:
        entry["mysql"] = mysql

    cf: dict[str, Any] = {}
    ssl_mode = _optional(values, "cf_ssl_mode")
    if ssl_mode:
        cf["ssl_mode"] = ssl_mode
    security_mode = _parse_int(
        values,
        "cf_security_mode",
        source=source,
        label=label,
        line_no=line_no,
        row_label=row_label,
    )
    if security_mode is not None:
        cf["security_mode"] = security_mode
    forward_email = _optional(values, "cf_default_forward_email")
    if forward_email:
        cf["default_forward_email"] = forward_email
    if cf:
        entry["cf"] = cf
    return entry


def _build_ssh(
    values: dict[str, str],
    *,
    source: Path,
    label: str,
    line_no: int,
    row_label: str,
) -> dict[str, Any]:
    ssh: dict[str, Any] = {}
    for column, key in (
        ("ssh_user", "user"),
        ("ssh_password", "password"),
        ("ssh_manage_mode", "ssh_manage_mode"),
    ):
        value = _optional(values, column)
        if value:
            ssh[key] = value
    ssh_port = _parse_port(
        values,
        "ssh_port",
        source=source,
        label=label,
        line_no=line_no,
        row_label=row_label,
    )
    if ssh_port:
        ssh["port"] = ssh_port
    return ssh


def _build_bt(
    values: dict[str, str],
    *,
    source: Path,
    label: str,
    line_no: int,
    row_label: str,
) -> dict[str, Any]:
    bt: dict[str, Any] = {}
    bt_ssl = _parse_bool(
        values,
        "bt_ssl",
        source=source,
        label=label,
        line_no=line_no,
        row_label=row_label,
    )
    if bt_ssl is not None:
        bt["bt_ssl"] = bt_ssl
    for column, key in (
        ("bt_panel", "bt_panel"),
        ("bt_key", "bt_key"),
        ("bt_account", "bt_account"),
        ("bt_password", "bt_password"),
    ):
        value = _optional(values, column)
        if value:
            bt[key] = value
    return bt


def _build_server(
    values: dict[str, str],
    *,
    source: Path,
    label: str,
    line_no: int,
    row_label: str,
) -> dict[str, Any]:
    entry: dict[str, Any] = {}
    comment = _optional(values, "comment")
    if comment:
        entry["comment"] = comment
    ip = _optional(values, "ip")
    if ip:
        entry["ip"] = ip
    ip_reverse = _optional(values, "ip_reverse")
    if ip_reverse:
        entry["ip_reverse"] = ip_reverse

    ssh = _build_ssh(
        values,
        source=source,
        label=label,
        line_no=line_no,
        row_label=row_label,
    )
    if ssh:
        entry["ssh"] = ssh
    bt = _build_bt(
        values,
        source=source,
        label=label,
        line_no=line_no,
        row_label=row_label,
    )
    if bt:
        entry["bt"] = bt

    mysql: dict[str, Any] = {}
    for column, key in (
        ("mysql_root_localhost", "root_localhost"),
        ("mysql_root_password", "root_password"),
        ("mysql_root_all", "root_all"),
        ("mysql_root_all_password", "root_all_password"),
    ):
        value = _optional(values, column)
        if value:
            mysql[key] = value
    mysql_port = _parse_port(
        values,
        "mysql_port",
        source=source,
        label=label,
        line_no=line_no,
        row_label=row_label,
    )
    if mysql_port:
        mysql["port"] = mysql_port
    if mysql:
        entry["mysql"] = mysql

    openlist: dict[str, Any] = {}
    openlist_enable = _parse_bool(
        values,
        "openlist_enable",
        source=source,
        label=label,
        line_no=line_no,
        row_label=row_label,
    )
    if openlist_enable is not None:
        openlist["enable"] = openlist_enable
    openlist_port = _parse_port(
        values,
        "openlist_port",
        source=source,
        label=label,
        line_no=line_no,
        row_label=row_label,
    )
    if openlist_port:
        openlist["port"] = openlist_port
    for column, key in (
        ("openlist_admin", "admin"),
        ("openlist_password", "password"),
        ("openlist_config_file", "config_file"),
    ):
        value = _optional(values, column)
        if value:
            openlist[key] = value
    if openlist:
        entry["openlist"] = openlist

    cf_account: dict[str, Any] = {}
    for column, key in (
        ("cf_api_email", "cf_api_email"),
        ("cf_api_key", "cf_api_key"),
    ):
        value = _optional(values, column)
        if value:
            cf_account[key] = value
    is_global_key = _parse_bool(
        values,
        "cf_is_global_key",
        source=source,
        label=label,
        line_no=line_no,
        row_label=row_label,
    )
    if is_global_key is not None:
        cf_account["is_global_key"] = is_global_key
    if cf_account:
        entry["cf_account"] = cf_account
    return entry


def _build_vps(
    values: dict[str, str],
    *,
    source: Path,
    label: str,
    line_no: int,
    row_label: str,
) -> dict[str, Any]:
    entry: dict[str, Any] = {}
    comment = _optional(values, "comment")
    if comment:
        entry["comment"] = comment
    ips_text = _optional(values, "ips")
    entry["ips"] = (
        [item for item in _IPS_SPLIT_PATTERN.split(ips_text) if item]
        if ips_text
        else []
    )
    ssh = _build_ssh(
        values,
        source=source,
        label=label,
        line_no=line_no,
        row_label=row_label,
    )
    if ssh:
        entry["ssh"] = ssh
    nginx_prefix = _optional(values, "nginx_prefix")
    if nginx_prefix:
        entry["nginx"] = {"prefix": nginx_prefix}
    bt = _build_bt(
        values,
        source=source,
        label=label,
        line_no=line_no,
        row_label=row_label,
    )
    if bt:
        entry["bt"] = bt
    return entry


def parse_server_config_csv(
    text: str,
    *,
    path: str | Path,
    label: str = "服务器配置文件",
) -> dict[str, Any]:
    """把 ``servers.csv`` 文本解析为与旧版 JSON 兼容的配置字典。

    支持 UTF-8（可带 BOM）、UTF-16/UTF-32（带 BOM）与 GB18030 解码后的文本；
    必需表头为 ``type`` 与 ``name``，其余列按名称匹配。未知列、重复实体、
    非法布尔值/端口、行字段数多于表头时抛出 ``ConfigError``。
    """
    source = Path(path)
    reader = csv.reader(io.StringIO(text), strict=True)
    header: list[str] | None = None
    servers: dict[str, Any] = {}
    vps_set: dict[str, Any] = {}
    default_entry: dict[str, Any] | None = None

    for line_no, raw_row in _iter_csv_rows(reader, source, label):
        cells = [str(cell).replace("\ufeff", "").strip() for cell in raw_row]
        if not any(cells):
            continue
        if header is None:
            header = [cell.lower() for cell in cells]
            if any(not cell for cell in header):
                raise ConfigError(
                    f"{label}格式错误：{source} 第 {line_no} 行表头存在空列名。"
                )
            duplicates = sorted(
                {name for name in header if header.count(name) > 1}
            )
            if duplicates:
                raise ConfigError(
                    f"{label}格式错误：{source} 第 {line_no} 行表头存在重复列："
                    f"{'、'.join(duplicates)}"
                )
            unknown = [name for name in header if name not in COLUMN_NAMES]
            if unknown:
                raise ConfigError(
                    f"{label}格式错误：{source} 第 {line_no} 行表头包含未知列："
                    f"{'、'.join(unknown)}；支持列：{'、'.join(COLUMN_NAMES)}"
                )
            missing = [name for name in ("type", "name") if name not in header]
            if missing:
                raise ConfigError(
                    f"{label}格式错误：{source} 第 {line_no} 行缺少必需列："
                    f"{'、'.join(missing)}"
                )
            continue

        if len(raw_row) > len(header):
            raise ConfigError(
                f"{label}格式错误：{source} 第 {line_no} 行字段数（{len(raw_row)}）"
                f"多于表头（{len(header)}）。"
            )
        values = {
            header[index]: (cells[index] if index < len(cells) else "")
            for index in range(len(header))
        }
        raw_type = values["type"].strip().lower()
        name = values["name"].strip()
        type_name = _TYPE_ALIASES.get(raw_type, "")
        row_label = _format_row_label(raw_type or type_name, name)
        if not raw_type:
            raise _row_error(
                source, label, line_no, row_label, "缺少 type（可用 default/server/vps）。"
            )
        if not type_name:
            raise _row_error(
                source,
                label,
                line_no,
                row_label,
                f"未知 type：{raw_type!r}（可用 default/server/vps）",
            )
        if type_name == "default":
            if name and name.lower() != "default":
                raise _row_error(
                    source,
                    label,
                    line_no,
                    row_label,
                    "type=default 的 name 必须留空或填写 default。",
                )
            if default_entry is not None:
                raise _row_error(
                    source, label, line_no, row_label, "存在多行 type=default 配置。"
                )
        elif not name:
            raise _row_error(
                source, label, line_no, row_label, f"type={type_name} 缺少 name。"
            )

        allowed = _ALLOWED_COLUMNS[type_name]
        disallowed = [
            column
            for column in header
            if column not in allowed and values.get(column, "")
        ]
        if disallowed:
            raise _row_error(
                source,
                label,
                line_no,
                row_label,
                f"type={type_name} 不支持列：{'、'.join(disallowed)}",
            )

        if type_name == "server":
            if name in servers:
                raise _row_error(
                    source, label, line_no, row_label, "服务器名称重复。"
                )
            servers[name] = _build_server(
                values,
                source=source,
                label=label,
                line_no=line_no,
                row_label=row_label,
            )
        elif type_name == "vps":
            if name in vps_set:
                raise _row_error(
                    source, label, line_no, row_label, "反代服务器名称重复。"
                )
            vps_set[name] = _build_vps(
                values,
                source=source,
                label=label,
                line_no=line_no,
                row_label=row_label,
            )
        else:
            default_entry = _build_default(
                values,
                source=source,
                label=label,
                line_no=line_no,
                row_label=row_label,
            )

    if header is None:
        raise ConfigError(f"{label}格式错误：{source} 缺少表头行。")

    config: dict[str, Any] = {}
    if default_entry is not None:
        config["default"] = default_entry
    config["servers"] = servers
    if vps_set:
        config["vps"] = {"vps_set": vps_set}
    return config
