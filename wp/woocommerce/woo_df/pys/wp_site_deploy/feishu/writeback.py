"""部署结果分类与飞书表格状态回写。

回写前重新读取目标子表，按 domain 定位当前行并校验部署状态，避免使用
过期行号覆盖人工修改。默认由调用方选择 ``apply`` 控制是否真正写入。
"""

from __future__ import annotations

import csv
import json
import os
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..errors import ConfigError
from ..tables import normalize_domain_full
from .client import FeishuClient, FeishuError, column_letter
from .source import (
    DEFAULT_PENDING_VALUE,
    DEFAULT_STATUS_COLUMN,
    find_column_by_name,
    find_header_row,
    flatten_cell,
)

STATUS_DEPLOYED = "已部署"
STATUS_MANUAL = "待人工"
STATUS_FAILED = "部署失败"
SUMMARY_MAX_LENGTH = 300
MAX_RANGES_PER_REQUEST = 100


@dataclass
class WritebackOutcome:
    """回写计划/执行结果。"""

    preview: bool
    manifest_path: Path
    planned: list[dict[str, Any]] = field(default_factory=list)
    applied: list[dict[str, Any]] = field(default_factory=list)
    skipped: list[dict[str, Any]] = field(default_factory=list)
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    missing_result_domains: list[str] = field(default_factory=list)
    journal_path: Path | None = None

    @property
    def ok(self) -> bool:
        return not self.conflicts and not self.errors


@dataclass
class _CurrentSheet:
    header: list[str]
    header_row_index: int
    column_indices: dict[str, int]
    by_domain: dict[str, list[dict[str, Any]]]


def _cell(row: Mapping[str, Any], key: str) -> str:
    value = row.get(key)
    return str(value if value is not None else "").strip()


def _truncate(text: str, limit: int = SUMMARY_MAX_LENGTH) -> str:
    normalized = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(normalized) <= limit:
        return normalized
    return normalized[: max(0, limit - 3)] + "..."


def classify_result(
    row: Mapping[str, Any], *, round_id: str = ""
) -> tuple[str, str]:
    """把完整部署结果行分类为最终部署状态与简短摘要。"""
    errors = _cell(row, "errors")
    ns_action = _cell(row, "ns_action").lower()
    bt_status = _cell(row, "bt_status").lower()
    activation = _cell(row, "activation").lower()
    zone_status = _cell(row, "zone_status").lower()
    provision_email = _cell(row, "provision_email")

    if errors:
        return STATUS_FAILED, _truncate(f"部署失败: {errors}")

    if ns_action in {"manual", "blocked", "unverified"}:
        reason = {
            "manual": "需手动改 NS",
            "blocked": "DNSSEC 阻止 NS 更新",
            "unverified": "NS 写入未确认",
        }[ns_action]
        return STATUS_MANUAL, _truncate(f"待人工: {reason}")

    if bt_status == "error":
        return STATUS_FAILED, _truncate("部署失败: 宝塔建站失败")

    active = activation == "active" or zone_status == "active"
    bt_ok = bt_status in {"created", "exists"}
    email_note = ""
    if provision_email and provision_email.lower() not in {"", "ok", "skipped"}:
        email_note = f"；邮箱转发: {provision_email}"

    if bt_ok and active:
        base = f"已部署 (轮次 {round_id})" if round_id else "已部署"
        return STATUS_DEPLOYED, _truncate(base + email_note)

    reasons: list[str] = []
    if not bt_ok:
        reasons.append(f"宝塔建站未完成({bt_status or '空'})")
    if not active:
        reasons.append(f"CF 未激活({activation or zone_status or '未知'})")
    if not reasons:
        reasons.append("部署未完成")
    return STATUS_MANUAL, _truncate("待人工: " + "；".join(reasons) + email_note)


def _read_result_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists() or not path.is_file():
        raise ConfigError(f"部署结果文件不存在：{path}")
    try:
        with path.open("r", newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)
            if not reader.fieldnames or "domain" not in reader.fieldnames:
                raise ConfigError(f"部署结果文件缺少 domain 列：{path}")
            rows: list[dict[str, str]] = []
            for row in reader:
                cleaned = {
                    str(key).strip(): ("" if value is None else str(value))
                    for key, value in row.items()
                    if key is not None
                }
                rows.append(cleaned)
            return rows
    except ConfigError:
        raise
    except (OSError, csv.Error) as exc:
        raise ConfigError(f"读取部署结果文件失败：{path}（{exc}）") from exc


def load_results(result_paths: Sequence[str | Path]) -> dict[str, dict[str, str]]:
    """读取一个或多个部署结果 CSV，按规范化域名索引。"""
    files = [Path(str(item)).expanduser() for item in result_paths]
    if not files:
        raise ConfigError(
            "未提供部署结果 CSV：请用 --result 指定，或先由 run 记录结果路径"
        )
    results: dict[str, dict[str, str]] = {}
    for path in files:
        for row in _read_result_csv(path):
            domain = normalize_domain_full(row.get("domain", ""))
            if not domain:
                continue
            if domain in results:
                raise ConfigError(f"部署结果文件中存在重复域名：{domain}（{path}）")
            results[domain] = row
    return results


def _load_manifest(manifest_path: Path) -> dict[str, Any]:
    if not manifest_path.exists() or not manifest_path.is_file():
        raise ConfigError(f"轮次 manifest 不存在：{manifest_path}")
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"读取轮次 manifest 失败：{manifest_path}（{exc}）") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"轮次 manifest 顶层必须是对象：{manifest_path}")
    source = data.get("source")
    if not isinstance(source, Mapping):
        raise ConfigError(f"轮次 manifest 缺少 source：{manifest_path}")
    for key in ("spreadsheet_token", "sheet_id"):
        if not str(source.get(key) or "").strip():
            raise ConfigError(f"轮次 manifest 的 source 缺少 {key}：{manifest_path}")
    if not isinstance(data.get("rows"), list):
        raise ConfigError(f"轮次 manifest 缺少 rows 列表：{manifest_path}")
    return data


def _read_sheet_from_manifest(
    client: FeishuClient, manifest: Mapping[str, Any]
) -> _CurrentSheet:
    source = manifest["source"]
    token = str(source["spreadsheet_token"])
    sheet_id = str(source["sheet_id"])
    metainfo = client.get_metainfo(token)
    raw_sheets = metainfo.get("sheets")
    sheets = raw_sheets if isinstance(raw_sheets, list) else []
    selected = next(
        (
            item
            for item in sheets
            if isinstance(item, Mapping) and str(item.get("sheetId") or "") == sheet_id
        ),
        None,
    )
    if selected is None:
        raise ConfigError(f"回写前读取失败：当前表格中找不到子表 {sheet_id}")
    row_count = int(selected.get("rowCount") or 0)
    column_count = int(selected.get("columnCount") or 0)
    rows = client.read_sheet_rows(token, sheet_id, row_count, column_count)
    header_index, header = find_header_row(rows)

    domain_header = str(source.get("domain_header") or "").strip()
    if not domain_header:
        raise ConfigError("轮次 manifest 缺少 source.domain_header，无法定位域名列")
    domain_idx = find_column_by_name(header, domain_header, label="域名列")

    columns = source.get("writeback_columns")
    if not isinstance(columns, Mapping):
        columns = {}
    status_name = str(columns.get("status") or DEFAULT_STATUS_COLUMN).strip()
    result_name = str(columns.get("result") or "").strip()
    time_name = str(columns.get("time") or "").strip()
    if not status_name:
        raise ConfigError("回写列配置缺少部署状态列")
    status_idx = find_column_by_name(header, status_name, label="部署状态列")
    column_indices: dict[str, int] = {"domain": domain_idx + 1, "status": status_idx + 1}
    seen_names = {status_name}
    seen_indices = {status_idx}
    for key, name, label in (
        ("result", result_name, "部署结果列"),
        ("time", time_name, "部署时间列"),
    ):
        if not name:
            continue
        idx = find_column_by_name(header, name, label=label)
        if idx in seen_indices or name in seen_names:
            raise ConfigError(f"回写列配置存在重复列：{name}")
        column_indices[key] = idx + 1
        seen_names.add(name)
        seen_indices.add(idx)

    by_domain: dict[str, list[dict[str, Any]]] = {}
    for index in range(header_index + 1, len(rows)):
        flattened = [flatten_cell(cell).strip() for cell in rows[index]]
        if not any(flattened):
            continue
        raw_domain = flattened[domain_idx] if domain_idx < len(flattened) else ""
        domain = normalize_domain_full(raw_domain)
        if not domain:
            continue
        values: dict[str, str] = {
            "status": flattened[status_idx] if status_idx < len(flattened) else "",
        }
        for key in ("result", "time"):
            if key in column_indices:
                col_idx = column_indices[key] - 1
                values[key] = flattened[col_idx] if col_idx < len(flattened) else ""
        by_domain.setdefault(domain, []).append(
            {"row_number": index + 1, "values": values}
        )
    return _CurrentSheet(
        header=header,
        header_row_index=header_index,
        column_indices=column_indices,
        by_domain=by_domain,
    )


def _build_value_ranges(
    sheet_id: str,
    planned: Sequence[Mapping[str, Any]],
    column_indices: Mapping[str, int],
) -> list[dict[str, Any]]:
    ranges: list[dict[str, Any]] = []
    for entry in planned:
        row_number = entry["row_number"]
        changes = entry.get("changes") or {}
        for key, value in changes.items():
            column_index = column_indices.get(key)
            if not column_index:
                continue
            column = column_letter(int(column_index))
            ranges.append(
                {
                    "range": f"{sheet_id}!{column}{row_number}:{column}{row_number}",
                    "values": [[value]],
                }
            )
    return ranges


def _write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        os.replace(temp_path, path)
    finally:
        if temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass


def run_writeback(
    client: FeishuClient,
    *,
    manifest_path: str | Path,
    result_paths: Sequence[str | Path] | None = None,
    apply: bool = False,
    now: str | None = None,
) -> WritebackOutcome:
    """根据 manifest 与部署结果生成回写计划，``apply`` 为真时写入并复核。"""
    manifest_file = Path(str(manifest_path)).expanduser()
    manifest = _load_manifest(manifest_file)
    source = manifest["source"]
    paths_to_read = (
        list(result_paths)
        if result_paths
        else [str(item) for item in (manifest.get("results") or []) if str(item).strip()]
    )
    if not paths_to_read:
        raise ConfigError(
            "未提供部署结果 CSV：请在 writeback 加 --result，或由 run 记录结果路径到 manifest"
        )
    results = load_results(paths_to_read)
    current = _read_sheet_from_manifest(client, manifest)

    columns = source.get("writeback_columns")
    if not isinstance(columns, Mapping):
        columns = {}
    result_name = str(columns.get("result") or "").strip()
    time_name = str(columns.get("time") or "").strip()
    pending_value = str(source.get("pending_value") or DEFAULT_PENDING_VALUE).strip()
    round_id = str(manifest.get("round_id") or "").strip()
    time_value = now if now is not None else time.strftime("%Y-%m-%d %H:%M:%S")

    outcome = WritebackOutcome(preview=not apply, manifest_path=manifest_file)
    planned: list[dict[str, Any]] = []

    for manifest_row in manifest["rows"]:
        if not isinstance(manifest_row, Mapping):
            continue
        domain = str(manifest_row.get("domain") or "").strip()
        if not domain:
            continue
        result_row = results.get(domain)
        if result_row is None:
            outcome.missing_result_domains.append(domain)
            outcome.skipped.append({"domain": domain, "reason": "no_result"})
            continue
        target_status, summary = classify_result(result_row, round_id=round_id)
        desired: dict[str, str] = {"status": target_status}
        if result_name:
            desired["result"] = summary
        if time_name:
            desired["time"] = time_value

        matches = current.by_domain.get(domain, [])
        if not matches:
            outcome.conflicts.append(
                {
                    "domain": domain,
                    "reason": "not_found",
                    "detail": "回写前重读当前表格未找到该域名",
                }
            )
            continue
        if len(matches) > 1:
            outcome.conflicts.append(
                {
                    "domain": domain,
                    "reason": "duplicate_domain",
                    "detail": f"当前表格中存在 {len(matches)} 行相同域名",
                }
            )
            continue
        current_row = matches[0]
        current_values = current_row["values"]
        current_status = str(current_values.get("status") or "").strip()

        changes: dict[str, str] = {}
        if current_status == target_status:
            # 已是终态：幂等跳过；仅补齐尚未填写的摘要/时间，不覆盖已有值。
            for key in ("result", "time"):
                if key in desired and not str(current_values.get(key) or "").strip():
                    changes[key] = desired[key]
            if not changes:
                outcome.skipped.append({"domain": domain, "reason": "already_applied"})
                continue
        elif current_status != pending_value:
            outcome.conflicts.append(
                {
                    "domain": domain,
                    "reason": "status_changed",
                    "detail": (
                        f"当前部署状态为 {current_status or '(空)'}，"
                        f"既不是 {pending_value} 也不是本次终态 {target_status}"
                    ),
                }
            )
            continue
        else:
            for key, value in desired.items():
                if str(current_values.get(key) or "").strip() != str(value).strip():
                    changes[key] = value
            if not changes:
                outcome.skipped.append({"domain": domain, "reason": "already_applied"})
                continue

        planned.append(
            {
                "domain": domain,
                "source_row": manifest_row.get("source_row"),
                "row_number": current_row["row_number"],
                "target_status": target_status,
                "summary": summary,
                "changes": changes,
                "before": {
                    key: current_values.get(key, "") for key in changes
                },
            }
        )
    outcome.planned = planned
    if not apply:
        return outcome

    sheet_id = str(source["sheet_id"])
    ranges = _build_value_ranges(sheet_id, planned, current.column_indices)
    write_errors: list[str] = []
    for start in range(0, len(ranges), MAX_RANGES_PER_REQUEST):
        chunk = ranges[start : start + MAX_RANGES_PER_REQUEST]
        try:
            client.batch_update_values(str(source["spreadsheet_token"]), chunk)
        except (FeishuError, ConfigError) as exc:
            write_errors.append(f"回写请求失败：{exc}")
            break
    if write_errors:
        outcome.errors.extend(write_errors)
    elif planned:
        try:
            verified = _read_sheet_from_manifest(client, manifest)
        except (FeishuError, ConfigError) as exc:
            outcome.errors.append(f"回写后重读表格失败：{exc}")
        else:
            for entry in planned:
                domain = entry["domain"]
                matches = verified.by_domain.get(domain, [])
                if len(matches) != 1:
                    outcome.errors.append(
                        f"回写后核对失败：{domain} 在表格中匹配到 {len(matches)} 行"
                    )
                    continue
                values = matches[0]["values"]
                expected = dict(entry["changes"])
                expected.setdefault("status", entry["target_status"])
                mismatched = [
                    key
                    for key, value in expected.items()
                    if str(values.get(key) or "").strip() != str(value).strip()
                ]
                if mismatched:
                    outcome.errors.append(
                        f"回写后核对不一致：{domain} 列 {', '.join(mismatched)}"
                    )
                    continue
                outcome.applied.append(entry)

    journal_path = manifest_file.parent / "writeback.json"
    try:
        _write_json_atomic(
            journal_path,
            {
                "manifest": str(manifest_file),
                "results": [str(Path(str(item)).expanduser()) for item in paths_to_read],
                "timestamp": time_value,
                "planned": outcome.planned,
                "applied": outcome.applied,
                "skipped": outcome.skipped,
                "conflicts": outcome.conflicts,
                "errors": outcome.errors,
                "missing_result_domains": outcome.missing_result_domains,
            },
        )
        outcome.journal_path = journal_path
    except OSError as exc:
        outcome.errors.append(f"写入回写记录失败：{journal_path}（{exc}）")
    return outcome
