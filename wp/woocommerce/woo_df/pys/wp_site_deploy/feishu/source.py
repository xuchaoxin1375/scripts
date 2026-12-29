"""飞书在线表格拉取、待部署筛选、本地快照与 manifest 生成。"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import tempfile
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from .. import config, paths, site_table
from ..errors import ConfigError
from ..models import DomainRow
from ..site_table import (
    CANONICAL_COLUMNS,
    CANONICAL_DISPLAY,
    SiteTableConfig,
    display_header,
    load_site_table_config,
    normalize_header,
)
from .client import FeishuClient

DEFAULT_STATUS_COLUMN = "部署状态"
DEFAULT_PENDING_VALUE = "待部署"
DEFAULT_RESULT_COLUMN = "部署结果"
DEFAULT_TIME_COLUMN = "部署时间"
MANIFEST_VERSION = 1

_LINE_REF_PATTERN = re.compile(r"第 (\d+) 行")


@dataclass(frozen=True)
class ParsedSheetLink:
    """从飞书链接解析出的资源类型与 token。"""

    kind: str  # "sheet" | "wiki"
    token: str
    sheet_id: str | None = None


@dataclass(frozen=True)
class SheetTarget:
    """目标电子表格与子表信息。"""

    spreadsheet_token: str
    sheet_id: str
    sheet_title: str
    revision: int | None
    row_count: int
    column_count: int
    properties: dict[str, Any]
    sheets: list[dict[str, Any]]
    wiki_title: str = ""


@dataclass
class PendingExtraction:
    """从源表区域中筛出的待部署行与列映射。"""

    header: list[str]
    header_row_index: int
    mapped: dict[str, int]
    canonical_fields: list[str]
    pending_rows: list[dict[str, Any]]
    ignored_columns: list[str]
    writeback_indices: dict[str, int]


@dataclass
class PullOutcome:
    """一次 pull 的结果摘要。"""

    sheet_title: str
    revision: int | None
    pending_count: int
    dry_run: bool
    snapshots: list[dict[str, Any]]
    manifest: dict[str, Any] | None
    manifest_path: Path | None
    round_dir: Path | None
    warnings: list[str]
    domains: list[str]
    server_groups: list[dict[str, Any]]


def parse_sheet_link(url: str) -> ParsedSheetLink:
    """解析 ``/wiki/<node_token>`` 或 ``/sheets/<spreadsheet_token>`` 链接。"""
    text = str(url or "").strip()
    if not text:
        raise ConfigError("飞书表格链接为空")
    parsed = urlsplit(text)
    if not parsed.scheme or not parsed.netloc:
        raise ConfigError(
            f"无法识别飞书表格链接：{text}；请提供完整的 https 链接"
        )
    parts = [part for part in parsed.path.split("/") if part]
    kind = ""
    token = ""
    for marker in ("wiki", "sheets", "spreadsheets"):
        if marker in parts:
            index = parts.index(marker)
            if index + 1 >= len(parts):
                raise ConfigError(f"飞书链接缺少资源 token：{text}")
            kind = "wiki" if marker == "wiki" else "sheet"
            token = unquote(parts[index + 1]).strip()
            break
    if not kind or not token:
        raise ConfigError(
            f"无法从链接识别飞书知识库或电子表格：{text}；"
            "支持 /wiki/<node_token> 与 /sheets/<spreadsheet_token> 路径"
        )
    sheet_values = parse_qs(parsed.query).get("sheet", [])
    sheet_id = sheet_values[0].strip() if sheet_values and sheet_values[0].strip() else None
    return ParsedSheetLink(kind=kind, token=token, sheet_id=sheet_id)


def _as_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _select_sheet(
    sheets: Sequence[Mapping[str, Any]],
    *,
    sheet_id: str,
    sheet_name: str,
) -> Mapping[str, Any]:
    available_text = "、".join(
        f"{item.get('title') or '(无标题)'}({item.get('sheetId')})" for item in sheets
    )
    if sheet_id and sheet_name:
        raise ConfigError("--sheet-id 与 --sheet-name 不能同时指定")
    if sheet_id:
        matches = [item for item in sheets if str(item.get("sheetId") or "") == sheet_id]
        if not matches:
            raise ConfigError(
                f"未找到子表 sheetId={sheet_id}；可用子表：{available_text or '(无)'}"
            )
        return matches[0]
    if sheet_name:
        wanted = normalize_header(sheet_name)
        matches = [
            item
            for item in sheets
            if normalize_header(item.get("title") or "") == wanted
        ]
        if not matches:
            raise ConfigError(
                f"未找到子表名称={sheet_name}；可用子表：{available_text or '(无)'}"
            )
        if len(matches) > 1:
            raise ConfigError(f"子表名称不唯一：{sheet_name}；请改用 --sheet-id 指定")
        return matches[0]
    if len(sheets) == 1:
        return sheets[0]
    raise ConfigError(
        f"目标工作簿包含多个子表，请通过 --sheet-id 或 --sheet-name 指定；"
        f"可用子表：{available_text or '(无)'}"
    )


def resolve_sheet_target(
    client: FeishuClient,
    *,
    url: str = "",
    spreadsheet_token: str = "",
    sheet_id: str = "",
    sheet_name: str = "",
) -> SheetTarget:
    """解析链接/参数并定位目标子表，返回电子表格 token、sheetId 与 revision。"""
    link: ParsedSheetLink | None = None
    if url and spreadsheet_token:
        raise ConfigError("--url 与 --spreadsheet-token 只能指定一个")
    if not url and not spreadsheet_token:
        raise ConfigError("请提供飞书表格链接 --url 或 --spreadsheet-token")
    token = spreadsheet_token.strip()
    resolved_sheet_id = sheet_id.strip()
    wiki_title = ""
    if url:
        link = parse_sheet_link(url)
        token = link.token
        if link.sheet_id and not resolved_sheet_id:
            resolved_sheet_id = link.sheet_id
        if link.kind == "wiki":
            node = client.resolve_wiki_node(token)
            obj_type = str(node.get("obj_type") or "").strip()
            if obj_type != "sheet":
                raise ConfigError(
                    f"知识库节点类型为 {obj_type or '未知'}，不是电子表格；"
                    "该节点不能作为电子表格待部署队列来源"
                )
            obj_token = str(node.get("obj_token") or "").strip()
            if not obj_token:
                raise ConfigError("知识库节点响应缺少 obj_token，无法定位电子表格")
            token = obj_token
            wiki_title = str(node.get("title") or "").strip()
    if not token:
        raise ConfigError("电子表格 token 为空")

    metainfo = client.get_metainfo(token)
    properties = metainfo.get("properties")
    if not isinstance(properties, Mapping):
        properties = {}
    raw_sheets = metainfo.get("sheets")
    sheets = [dict(item) for item in raw_sheets] if isinstance(raw_sheets, list) else []
    if not sheets:
        raise ConfigError("目标电子表格没有可读取的子表")
    selected = _select_sheet(
        sheets, sheet_id=resolved_sheet_id, sheet_name=sheet_name.strip()
    )
    selected_id = str(selected.get("sheetId") or "").strip()
    if not selected_id:
        raise ConfigError("目标子表缺少 sheetId")
    row_count = _as_int(selected.get("rowCount")) or 0
    column_count = _as_int(selected.get("columnCount")) or 0
    return SheetTarget(
        spreadsheet_token=token,
        sheet_id=selected_id,
        sheet_title=str(selected.get("title") or ""),
        revision=_as_int(properties.get("revision")),
        row_count=row_count,
        column_count=column_count,
        properties=dict(properties),
        sheets=sheets,
        wiki_title=wiki_title,
    )


def flatten_cell(value: Any) -> str:
    """把飞书单元格值展开为普通文本，兼容超链接对象数组与空值。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        return "".join(flatten_cell(item) for item in value)
    if isinstance(value, dict):
        for key in ("text", "link", "name", "value"):
            if key in value and value[key] is not None:
                return flatten_cell(value[key])
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def find_header_row(rows: Sequence[Sequence[Any]]) -> tuple[int, list[str]]:
    """返回首个非空行（表头）的 0 开始下标与文本列表。"""
    for index, row in enumerate(rows):
        cells = [flatten_cell(cell).strip() for cell in row]
        if any(cells):
            return index, cells
    raise ConfigError("飞书表格为空或缺少表头")


def find_column_by_name(header: Sequence[str], name: str, *, label: str) -> int:
    """按归一化表头名称定位唯一列，返回 0 开始列下标。"""
    wanted = normalize_header(name)
    if not wanted:
        raise ConfigError(f"{label}不能为空")
    matches = [
        index
        for index, cell in enumerate(header)
        if normalize_header(cell) == wanted
    ]
    if not matches:
        current = "、".join(display_header(cell) or "(空列名)" for cell in header)
        raise ConfigError(
            f"飞书表格缺少{label}：{name}；当前表头：{current or '(空)'}"
        )
    if len(matches) > 1:
        raise ConfigError(f"飞书表格中{label}存在重复列：{name}")
    return matches[0]


def map_source_columns(
    header: Sequence[str], table_config: SiteTableConfig
) -> tuple[dict[str, int], list[str]]:
    """复用统一建站表别名规则，把源表头映射到规范建站列。"""
    mapped: dict[str, int] = {}
    ignored: list[str] = []
    for index, raw in enumerate(header):
        canonical = table_config.resolve_column(raw)
        if canonical is None:
            ignored.append(display_header(raw) or "(空列名)")
            continue
        if canonical in mapped:
            raise ConfigError(
                "飞书表格表头存在重复语义列："
                f"{display_header(header[mapped[canonical]])} 与 {display_header(raw)} "
                f"都对应 {canonical}({CANONICAL_DISPLAY[canonical]})"
            )
        mapped[canonical] = index
    if "domain" not in mapped:
        allowed = "、".join(
            f"{field}({CANONICAL_DISPLAY[field]})" for field in CANONICAL_COLUMNS
        )
        current = "、".join(display_header(cell) or "(空列名)" for cell in header)
        raise ConfigError(
            f"飞书表格缺少必需列：domain(域名)；当前表头：{current or '(空)'}；"
            f"允许的列：{allowed}；也可在 site_table.json 的 columns 中配置别名"
        )
    return mapped, ignored


def extract_pending_rows(
    rows: Sequence[Sequence[Any]],
    *,
    table_config: SiteTableConfig,
    status_column: str = DEFAULT_STATUS_COLUMN,
    pending_value: str = DEFAULT_PENDING_VALUE,
    result_column: str = DEFAULT_RESULT_COLUMN,
    time_column: str = DEFAULT_TIME_COLUMN,
) -> PendingExtraction:
    """在源表中定位状态列并筛选所有部署状态等于待部署值的行。"""
    if not pending_value.strip():
        raise ConfigError("待部署状态值不能为空")
    header_index, header = find_header_row(rows)
    configured_names = [
        name.strip()
        for name in (status_column, result_column, time_column)
        if name.strip()
    ]
    normalized_config: dict[str, str] = {}
    for name in configured_names:
        key = normalize_header(name)
        if key in normalized_config:
            raise ConfigError(f"回写列配置存在重复列名：{normalized_config[key]} 与 {name}")
        normalized_config[key] = name

    status_idx = find_column_by_name(header, status_column, label="部署状态列")
    writeback_indices: dict[str, int] = {"status": status_idx}
    if result_column.strip():
        writeback_indices["result"] = find_column_by_name(
            header, result_column, label="部署结果列"
        )
    if time_column.strip():
        writeback_indices["time"] = find_column_by_name(
            header, time_column, label="部署时间列"
        )

    mapped, ignored = map_source_columns(header, table_config)
    metadata_keys = set(normalized_config)
    ignored_columns = [
        item for item in ignored if normalize_header(item) not in metadata_keys
    ]
    canonical_fields = [field for field in CANONICAL_COLUMNS if field in mapped]

    wanted_status = pending_value.strip()
    pending_rows: list[dict[str, Any]] = []
    for row_offset, raw_row in enumerate(rows[header_index + 1 :], start=header_index + 2):
        cells = list(raw_row)
        flattened = [flatten_cell(cell).strip() for cell in cells]
        if not any(flattened):
            continue
        status_value = flattened[status_idx] if status_idx < len(flattened) else ""
        if status_value != wanted_status:
            continue
        values: dict[str, str] = {}
        for field, index in mapped.items():
            values[field] = flattened[index] if index < len(flattened) else ""
        pending_rows.append(
            {
                "source_row": row_offset,
                "raw_status": status_value,
                "values": values,
            }
        )
    return PendingExtraction(
        header=header,
        header_row_index=header_index,
        mapped=mapped,
        canonical_fields=canonical_fields,
        pending_rows=pending_rows,
        ignored_columns=ignored_columns,
        writeback_indices=writeback_indices,
    )


def _remap_validation_error(message: str, line_map: Mapping[int, int]) -> str:
    def replace(match: re.Match[str]) -> str:
        line_no = int(match.group(1))
        if line_no in line_map:
            return f"第 {line_map[line_no]} 行（源表行号）"
        return match.group(0)

    return _LINE_REF_PATTERN.sub(replace, message)


def _csv_text(columns: Sequence[str], records: Sequence[Mapping[str, Any]]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(columns)
    for record in records:
        values = record.get("values", record)
        writer.writerow([str(values.get(column, "")) for column in columns])
    return buffer.getvalue()


def validate_snapshot_records(
    columns: Sequence[str],
    records: Sequence[Mapping[str, Any]],
    *,
    table_config: SiteTableConfig,
) -> tuple[list[DomainRow], list[str]]:
    """用统一建站表适配层校验快照内容，并把行号映射回源表行号。"""
    content = _csv_text(columns, records)
    line_map: dict[int, int] = {}
    for index, record in enumerate(records, start=2):
        source_row = _as_int(record.get("source_row"))
        if source_row is not None:
            line_map[index] = source_row
    with tempfile.TemporaryDirectory(prefix="feishu-sheet-") as temp_dir:
        temp_path = Path(temp_dir) / "snapshot.csv"
        temp_path.write_text(content, encoding="utf-8-sig", newline="")
        try:
            rows, warnings = site_table.parse_site_table_file(
                temp_path, config=table_config
            )
        except ConfigError as exc:
            message = str(exc).replace(str(temp_path), "本轮待部署快照")
            raise ConfigError(_remap_validation_error(message, line_map)) from exc
    return rows, warnings


def _safe_part(value: str) -> str:
    text = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "").strip())
    return text.strip("._") or "sheet"


def stable_ledger_path(
    spreadsheet_token: str,
    sheet_id: str,
    *,
    ledger_path: str | Path | None = None,
) -> Path:
    """同一来源跨轮次复用的部署记录路径。"""
    if ledger_path not in (None, ""):
        return Path(str(ledger_path)).expanduser()
    base = paths.deploy_results_dir() / "feishu"
    return base / f"{_safe_part(spreadsheet_token)}-{_safe_part(sheet_id)}.deploy-ledger.json"


def _resolve_output_dir(
    output_dir: str | Path | None,
    spreadsheet_token: str,
    sheet_id: str,
) -> Path:
    if output_dir not in (None, ""):
        target = Path(str(output_dir)).expanduser()
        if target.exists():
            if not target.is_dir():
                raise ConfigError(f"输出路径已存在且不是目录：{target}")
            if any(target.iterdir()):
                raise ConfigError(
                    f"输出目录已存在且非空：{target}；请指定新的轮次目录，避免覆盖已有快照"
                )
        return target
    base = paths.deploy_results_dir() / "feishu" / (
        f"{_safe_part(spreadsheet_token)}-{_safe_part(sheet_id)}"
    )
    stamp = time.strftime("%Y%m%d-%H%M%S")
    candidate = base / stamp
    counter = 2
    while candidate.exists():
        candidate = base / f"{stamp}-{counter}"
        counter += 1
    return candidate


def _atomic_write_text(path: Path, content: str, *, encoding: str = "utf-8") -> None:
    if path.parent and str(path.parent) not in ("", "."):
        path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temp_path.write_text(content, encoding=encoding, newline="")
        os.replace(temp_path, path)
    finally:
        if temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass


def _write_snapshot_csv(path: Path, columns: Sequence[str], records: Sequence[Mapping[str, Any]]) -> None:
    # 统一主表读取兼容 UTF-8 BOM，使用 BOM 便于 Excel 查看。
    if path.parent and str(path.parent) not in ("", "."):
        path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_csv_text(columns, records), encoding="utf-8-sig", newline="")


def _group_file_names(servers: Sequence[str]) -> dict[str, str]:
    if len(servers) == 1:
        return {servers[0]: "table.csv"}
    names: dict[str, str] = {}
    used: set[str] = set()
    for server in servers:
        stem = _safe_part(server)
        candidate = f"table-{stem}.csv"
        counter = 2
        while candidate.lower() in used:
            candidate = f"table-{stem}-{counter}.csv"
            counter += 1
        used.add(candidate.lower())
        names[server] = candidate
    return names


def pull_sheet(
    client: FeishuClient,
    *,
    url: str = "",
    spreadsheet_token: str = "",
    sheet_id: str = "",
    sheet_name: str = "",
    status_column: str = DEFAULT_STATUS_COLUMN,
    pending_value: str = DEFAULT_PENDING_VALUE,
    result_column: str = DEFAULT_RESULT_COLUMN,
    time_column: str = DEFAULT_TIME_COLUMN,
    table_config: str | Path | SiteTableConfig | None = None,
    server_config: str | Path | None = None,
    output_dir: str | Path | None = None,
    ledger_path: str | Path | None = None,
    dry_run: bool = False,
    chunk_rows: int | None = None,
) -> PullOutcome:
    """拉取指定子表最新状态，筛选待部署行并生成快照与 manifest。"""
    table_cfg_path: Path | None = None
    if isinstance(table_config, SiteTableConfig):
        table_cfg = table_config
    else:
        table_cfg_path = site_table.resolve_table_config_path(table_config)
        table_cfg = load_site_table_config(table_cfg_path)

    target = resolve_sheet_target(
        client,
        url=url,
        spreadsheet_token=spreadsheet_token,
        sheet_id=sheet_id,
        sheet_name=sheet_name,
    )
    rows = client.read_sheet_rows(
        target.spreadsheet_token,
        target.sheet_id,
        target.row_count,
        target.column_count,
        chunk_rows=chunk_rows,
    )
    metainfo_after = client.get_metainfo(target.spreadsheet_token)
    properties_after = metainfo_after.get("properties")
    revision_after = (
        _as_int(properties_after.get("revision"))
        if isinstance(properties_after, Mapping)
        else None
    )
    if (
        target.revision is not None
        and revision_after is not None
        and target.revision != revision_after
    ):
        raise ConfigError(
            f"拉取期间表格版本发生变化（revision {target.revision} -> {revision_after}），"
            "请重新执行 pull 获取一致快照"
        )
    revision = revision_after if revision_after is not None else target.revision

    extraction = extract_pending_rows(
        rows,
        table_config=table_cfg,
        status_column=status_column,
        pending_value=pending_value,
        result_column=result_column,
        time_column=time_column,
    )
    warnings: list[str] = []
    if extraction.ignored_columns:
        shown = "、".join(extraction.ignored_columns[:10])
        more = (
            f" 等 {len(extraction.ignored_columns)} 列"
            if len(extraction.ignored_columns) > 10
            else ""
        )
        warnings.append(
            f"飞书表格中以下列不是建站主表字段，不写入快照：{shown}{more}"
        )
    if not extraction.pending_rows:
        return PullOutcome(
            sheet_title=target.sheet_title,
            revision=revision,
            pending_count=0,
            dry_run=dry_run,
            snapshots=[],
            manifest=None,
            manifest_path=None,
            round_dir=None,
            warnings=warnings,
            domains=[],
            server_groups=[],
        )

    columns = extraction.canonical_fields
    full_records = [
        {"source_row": item["source_row"], "values": item["values"]}
        for item in extraction.pending_rows
    ]
    try:
        parsed_rows, parse_warnings = validate_snapshot_records(
            columns, full_records, table_config=table_cfg
        )
    except ConfigError as exc:
        raise ConfigError(
            f"待部署行校验失败（共 {len(full_records)} 行，来源子表 {target.sheet_title}）：\n{exc}"
        ) from exc
    warnings.extend(parse_warnings)
    if len(parsed_rows) != len(extraction.pending_rows):
        raise ConfigError("内部映射错误：解析行数与待部署行数不一致")

    server_cfg_path = config.resolve_server_config_path(server_config)
    server_cfg = config.load_server_config(server_cfg_path, label="服务器配置")
    groups = config.resolve_server_groups(parsed_rows, server_cfg)
    reverse_targets = config.resolve_reverse_targets_for_groups(
        parsed_rows, groups, server_cfg
    )
    config.validate_reverse_record_types(reverse_targets, "auto")
    group_order = [group.server.name for group in groups]
    records: list[dict[str, Any]] = []
    for pending, parsed in zip(extraction.pending_rows, parsed_rows):
        records.append(
            {
                "source_row": pending["source_row"],
                "domain": parsed.domain,
                "server": parsed.resolved_server or "",
                "raw_status": pending["raw_status"],
                "values": pending["values"],
            }
        )
    group_records: dict[str, list[dict[str, Any]]] = {
        server: [] for server in group_order
    }
    for record in records:
        server = str(record["server"])
        if server not in group_records:
            raise ConfigError(f"内部映射错误：域名 {record['domain']} 未归入服务器分组")
        group_records[server].append(record)

    file_names = _group_file_names(group_order)
    snapshots: list[dict[str, Any]] = []
    row_manifest_by_source: dict[int, dict[str, Any]] = {}
    for server in group_order:
        grecords = group_records[server]
        file_name = file_names[server]
        snapshots.append(
            {
                "server": server,
                "file": file_name,
                "rows": len(grecords),
                "columns": list(columns),
            }
        )
        for snapshot_row, record in enumerate(grecords, start=1):
            row_manifest_by_source[int(record["source_row"])] = {
                "source_row": record["source_row"],
                "domain": record["domain"],
                "server": record["server"],
                "raw_status": record["raw_status"],
                "snapshot_file": file_name,
                "snapshot_row": snapshot_row,
            }
    manifest_rows = [
        row_manifest_by_source[item["source_row"]]
        for item in extraction.pending_rows
    ]

    final_round_dir = _resolve_output_dir(
        output_dir, target.spreadsheet_token, target.sheet_id
    )
    ledger = stable_ledger_path(
        target.spreadsheet_token,
        target.sheet_id,
        ledger_path=ledger_path,
    )
    now_text = time.strftime("%Y-%m-%d %H:%M:%S")
    manifest: dict[str, Any] = {
        "version": MANIFEST_VERSION,
        "round_id": final_round_dir.name,
        "created_at": now_text,
        "source": {
            "spreadsheet_token": target.spreadsheet_token,
            "sheet_id": target.sheet_id,
            "sheet_title": target.sheet_title,
            "revision": revision,
            "fetched_at": now_text,
            "status_column": status_column.strip(),
            "pending_value": pending_value.strip(),
            "writeback_columns": {
                "status": status_column.strip(),
                "result": result_column.strip(),
                "time": time_column.strip(),
            },
            "domain_header": extraction.header[extraction.mapped["domain"]],
            "headers": {
                "source": list(extraction.header),
                "mapped": {
                    field: extraction.header[index]
                    for field, index in extraction.mapped.items()
                },
                "ignored": list(extraction.ignored_columns),
            },
            "table_config": str(table_cfg_path) if table_cfg_path else "",
            "wiki_title": target.wiki_title,
        },
        "snapshots": snapshots,
        "rows": manifest_rows,
        "ledger_path": str(ledger),
        "results": [],
    }
    domains = [row["domain"] for row in manifest_rows]
    server_groups = [
        {"server": snapshot["server"], "rows": snapshot["rows"]}
        for snapshot in snapshots
    ]
    if dry_run:
        return PullOutcome(
            sheet_title=target.sheet_title,
            revision=revision,
            pending_count=len(manifest_rows),
            dry_run=True,
            snapshots=snapshots,
            manifest=manifest,
            manifest_path=None,
            round_dir=final_round_dir,
            warnings=warnings,
            domains=domains,
            server_groups=server_groups,
        )

    if final_round_dir.exists() and any(final_round_dir.iterdir()):
        raise ConfigError(f"轮次目录非空，拒绝覆盖：{final_round_dir}")
    final_round_dir.mkdir(parents=True, exist_ok=True)
    for server in group_order:
        file_name = file_names[server]
        _write_snapshot_csv(
            final_round_dir / file_name, columns, group_records[server]
        )
    manifest_path = final_round_dir / "manifest.json"
    _atomic_write_text(
        manifest_path,
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
    )
    return PullOutcome(
        sheet_title=target.sheet_title,
        revision=revision,
        pending_count=len(manifest_rows),
        dry_run=False,
        snapshots=snapshots,
        manifest=manifest,
        manifest_path=manifest_path,
        round_dir=final_round_dir,
        warnings=warnings,
        domains=domains,
        server_groups=server_groups,
    )
