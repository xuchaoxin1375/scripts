"""飞书相关离线测试使用的假客户端与表格构造工具。"""

from __future__ import annotations

import copy
import re
from typing import Any

from wp_site_deploy.feishu.client import FeishuError

_CELL_RANGE = re.compile(r"^([^!]+)!([A-Z]+)(\d+)(?::([A-Z]+)(\d+))?$")


def _column_index(letters: str) -> int:
    value = 0
    for char in letters:
        value = value * 26 + (ord(char) - 64)
    return value


class FakeFeishuClient:
    """内存假客户端：模拟元数据、区域读取、知识库节点与单元格回写。"""

    def __init__(self) -> None:
        self.wiki_nodes: dict[str, dict[str, Any]] = {}
        self.metainfo_by_token: dict[str, dict[str, Any]] = {}
        self.rows_by_token: dict[str, dict[str, list[list[Any]]]] = {}
        self.revision_stack: dict[str, list[int | None]] = {}
        self.metainfo_calls: dict[str, int] = {}
        self.read_calls: list[dict[str, Any]] = []
        self.batch_update_calls: list[list[dict[str, Any]]] = []
        self.fail_batch_update: Exception | None = None
        self.closed = False

    def close(self) -> None:
        self.closed = True

    def set_wiki_node(
        self,
        node_token: str,
        *,
        obj_token: str,
        obj_type: str = "sheet",
        title: str = "示例表格",
    ) -> None:
        self.wiki_nodes[node_token] = {
            "node_token": node_token,
            "obj_token": obj_token,
            "obj_type": obj_type,
            "title": title,
        }

    def add_sheet(
        self,
        spreadsheet_token: str,
        sheet_id: str,
        *,
        title: str,
        rows: list[list[Any]],
        revision: int = 7,
        extra_sheets: list[dict[str, Any]] | None = None,
    ) -> None:
        rows_copy = copy.deepcopy(rows)
        row_count = len(rows_copy)
        column_count = max((len(row) for row in rows_copy), default=0)
        meta = self.metainfo_by_token.setdefault(
            spreadsheet_token,
            {
                "properties": {"revision": revision, "title": "测试工作簿"},
                "sheets": [],
            },
        )
        meta["properties"]["revision"] = revision
        existing = [s for s in meta["sheets"] if s.get("sheetId") != sheet_id]
        entry = {
            "sheetId": sheet_id,
            "title": title,
            "rowCount": row_count,
            "columnCount": column_count,
            "index": len(existing),
        }
        meta["sheets"] = existing + [entry]
        if extra_sheets:
            meta["sheets"].extend(copy.deepcopy(extra_sheets))
        self.rows_by_token.setdefault(spreadsheet_token, {})[sheet_id] = rows_copy

    def resolve_wiki_node(self, node_token: str) -> dict[str, Any]:
        node = self.wiki_nodes.get(node_token)
        if node is None:
            raise FeishuError(f"知识库节点不存在：{node_token}")
        return copy.deepcopy(node)

    def get_metainfo(self, spreadsheet_token: str) -> dict[str, Any]:
        calls = self.metainfo_calls.get(spreadsheet_token, 0)
        self.metainfo_calls[spreadsheet_token] = calls + 1
        meta = self.metainfo_by_token.get(spreadsheet_token)
        if meta is None:
            raise FeishuError(f"电子表格不存在：{spreadsheet_token}")
        result = copy.deepcopy(meta)
        stack = self.revision_stack.get(spreadsheet_token)
        if stack:
            revision = stack.pop(0)
            if revision is not None:
                result["properties"]["revision"] = revision
        return result

    def read_sheet_rows(
        self,
        spreadsheet_token: str,
        sheet_id: str,
        row_count: int,
        column_count: int,
        *,
        chunk_rows: int | None = None,
        value_render_option: str = "FormattedValue",
        date_time_render_option: str = "FormattedString",
    ) -> list[list[Any]]:
        self.read_calls.append(
            {
                "spreadsheet_token": spreadsheet_token,
                "sheet_id": sheet_id,
                "row_count": row_count,
                "column_count": column_count,
                "chunk_rows": chunk_rows,
            }
        )
        rows = self.rows_by_token.get(spreadsheet_token, {}).get(sheet_id)
        if rows is None:
            raise FeishuError(f"子表不存在：{sheet_id}")
        return copy.deepcopy(rows[:row_count])

    def batch_update_values(
        self, spreadsheet_token: str, value_ranges: list[dict[str, Any]]
    ) -> dict[str, Any]:
        self.batch_update_calls.append(copy.deepcopy(value_ranges))
        if self.fail_batch_update is not None:
            raise self.fail_batch_update
        sheets = self.rows_by_token.get(spreadsheet_token, {})
        for item in value_ranges:
            match = _CELL_RANGE.match(str(item.get("range") or ""))
            if not match:
                raise AssertionError(f"假客户端只支持单单元格范围：{item}")
            sheet_id, letters, row_text, end_letters, end_row = match.groups()
            if end_letters is not None and (
                end_letters != letters or end_row != row_text
            ):
                raise AssertionError(f"假客户端只支持单单元格范围：{item}")
            rows = sheets.get(sheet_id)
            if rows is None:
                raise FeishuError(f"子表不存在：{sheet_id}")
            row_index = int(row_text) - 1
            column_index = _column_index(letters) - 1
            while len(rows) <= row_index:
                rows.append([])
            row = rows[row_index]
            while len(row) <= column_index:
                row.append(None)
            values = item.get("values") or [[""]]
            row[column_index] = values[0][0]
        return {"revision": 1}
