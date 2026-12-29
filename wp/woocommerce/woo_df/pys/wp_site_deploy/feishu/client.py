"""飞书开放平台最小客户端：tenant_access_token、电子表格读取与单元格回写。

只实现本仓库需要的接口，不对顶层抛出未脱敏的请求信息；App Secret、token
不写入日志。详细接口说明见仓库文档《飞书在线表格自动化说明》。
"""

from __future__ import annotations

import os
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Self
from urllib.parse import quote

import requests

from ..errors import ConfigError, DeployError
from . import config as feishu_config

DEFAULT_BASE_URL = "https://open.feishu.cn/open-apis"
_TOKEN_ENV_ID = "FEISHU_APP_ID"
_TOKEN_ENV_SECRET = "FEISHU_APP_SECRET"
_READ_RETRY_STATUSES = {429, 500, 502, 503, 504}


class FeishuError(DeployError):
    """飞书接口调用失败；保存错误码与 log_id，消息中不含凭据。"""

    def __init__(
        self,
        message: str,
        *,
        code: int | None = None,
        log_id: str = "",
        status: int | None = None,
        path: str = "",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.log_id = log_id
        self.status = status
        self.path = path


def column_letter(index: int) -> str:
    """把 1 开始的列序号转换为 A1 字母，例如 1 -> A、27 -> AA。"""
    if index < 1:
        raise ConfigError(f"列序号必须从 1 开始：{index}")
    letters = ""
    while index:
        index, remainder = divmod(index - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters


def _permission_hint(code: int | None) -> str:
    if code == 99991672:
        return "；请检查应用身份权限 scope 是否已开通并发布"
    if code in {1310213, 131006, 1063002}:
        return "；请检查应用或用户对目标表格/知识库的文档权限"
    return ""


def _header_value(headers: Any, name: str) -> str:
    if not headers:
        return ""
    if hasattr(headers, "get"):
        value = headers.get(name)
        if value is None:
            value = headers.get(name.lower())
        if value is not None:
            return str(value)
    return ""


class FeishuClient:
    """飞书电子表格读取与回写客户端。"""

    def __init__(
        self,
        app_id: str | None = None,
        app_secret: str | None = None,
        *,
        base_url: str | None = None,
        config_path: str | Path | None = None,
        use_config_file: bool = True,
        session: Any = None,
        timeout: float = 30.0,
        max_retries: int = 2,
        sleep: Any = time.sleep,
        clock: Any = time.time,
        chunk_rows: int = 500,
        token_margin: float = 300.0,
    ) -> None:
        if not use_config_file and config_path not in (None, ""):
            raise ConfigError("use_config_file=False 时不能同时指定 config_path。")
        resolved_id = (
            app_id if app_id is not None else os.environ.get(_TOKEN_ENV_ID, "")
        ).strip()
        resolved_secret = (
            app_secret
            if app_secret is not None
            else os.environ.get(_TOKEN_ENV_SECRET, "")
        ).strip()
        config: feishu_config.FeishuConfig | None = None
        config_env_set = bool(
            os.environ.get(feishu_config.ENV_CONFIG_PATH, "").strip()
        )
        if use_config_file and (
            config_path not in (None, "")
            or config_env_set
            or not resolved_id
            or not resolved_secret
        ):
            config = feishu_config.load_feishu_config(config_path)
            if not resolved_id:
                resolved_id = config.app_id
            if not resolved_secret:
                resolved_secret = config.app_secret
        if not resolved_id or not resolved_secret:
            raise ConfigError(
                f"缺少飞书应用凭据：请设置环境变量 {_TOKEN_ENV_ID} 与 {_TOKEN_ENV_SECRET}，"
                f"或在本地未提交配置 {feishu_config.FEISHU_CONFIG_FILENAME}"
                f"（{feishu_config.ENV_CONFIG_PATH} 可覆盖路径）中配置 app_id、app_secret；"
                "不要把凭据写入仓库文件或命令行示例。"
            )
        resolved_base_url = (
            base_url
            if base_url is not None
            else (
                config.base_url
                if config is not None and config.base_url
                else DEFAULT_BASE_URL
            )
        ).strip().rstrip("/") or DEFAULT_BASE_URL
        self._app_id = resolved_id
        self._app_secret = resolved_secret
        self._base_url = resolved_base_url
        self._session = session if session is not None else requests.Session()
        self._owns_session = session is None
        self.timeout = float(timeout)
        self.max_retries = max(0, int(max_retries))
        self._sleep = sleep
        self._clock = clock
        self.chunk_rows = max(1, int(chunk_rows))
        self._token_margin = max(0.0, float(token_margin))
        self._token = ""
        self._token_expires_at = 0.0

    def close(self) -> None:
        """关闭内部创建的 HTTP 会话；外部注入的 session 由调用方管理。"""
        if self._owns_session and hasattr(self._session, "close"):
            self._session.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    # ------------------------------------------------------------------ HTTP
    def _error_from_payload(
        self,
        payload: Mapping[str, Any],
        *,
        status: int,
        path: str,
    ) -> FeishuError:
        code_raw = payload.get("code")
        code: int | None
        try:
            code = int(code_raw) if code_raw is not None else None
        except (TypeError, ValueError):
            code = None
        message = str(payload.get("msg") or "").strip()
        error_obj = payload.get("error")
        log_id = ""
        if isinstance(error_obj, Mapping):
            log_id = str(error_obj.get("log_id") or "").strip()
        if not log_id:
            log_id = str(payload.get("log_id") or "").strip()
        parts = [f"飞书接口错误（{path}）"]
        if code is not None:
            parts.append(f"code={code}")
        if status:
            parts.append(f"HTTP {status}")
        if message:
            parts.append(message)
        if log_id:
            parts.append(f"log_id={log_id}")
        text = "：".join([parts[0], "，".join(parts[1:])]) if len(parts) > 1 else parts[0]
        text += _permission_hint(code)
        return FeishuError(
            text, code=code, log_id=log_id, status=status or None, path=path
        )

    def _send_json(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json_body: Mapping[str, Any] | None = None,
        auth: bool = True,
        retry: bool = True,
    ) -> dict[str, Any]:
        attempts = self.max_retries + 1 if retry else 1
        last_error: Exception | None = None
        for attempt in range(attempts):
            headers = {"Content-Type": "application/json; charset=utf-8"}
            if auth:
                headers["Authorization"] = f"Bearer {self.tenant_access_token()}"
            url = f"{self._base_url}{path}"
            try:
                response = self._session.request(
                    method,
                    url,
                    headers=headers,
                    params=dict(params) if params else None,
                    json=dict(json_body) if json_body is not None else None,
                    timeout=self.timeout,
                )
            except (requests.RequestException, OSError) as exc:
                last_error = exc
                if retry and attempt + 1 < attempts:
                    self._sleep(min(2.0 * (attempt + 1), 10.0))
                    continue
                raise FeishuError(
                    f"请求飞书接口失败（{path}）：{exc.__class__.__name__}；"
                    "请检查网络与代理设置后重试"
                ) from exc

            status = int(getattr(response, "status_code", 0) or 0)
            response_headers = getattr(response, "headers", {}) or {}
            try:
                payload = response.json()
            except ValueError:
                payload = None

            if (
                retry
                and status in _READ_RETRY_STATUSES
                and attempt + 1 < attempts
            ):
                retry_after = 0.0
                raw_retry = _header_value(response_headers, "Retry-After")
                try:
                    retry_after = float(raw_retry)
                except (TypeError, ValueError):
                    retry_after = 0.0
                delay = (
                    min(max(retry_after, 0.0), 10.0)
                    if retry_after > 0
                    else min(2.0 * (attempt + 1), 10.0)
                )
                if delay > 0:
                    self._sleep(delay)
                continue

            if not isinstance(payload, Mapping):
                if status >= 400 or payload is None:
                    raise FeishuError(
                        f"飞书接口返回无效响应（{path}，HTTP {status or '未知'}）；"
                        "请稍后重试或检查接口地址与代理设置",
                        status=status or None,
                        path=path,
                    )
                payload = dict(payload)

            code = payload.get("code")
            if code not in (0, None):
                raise self._error_from_payload(payload, status=status, path=path)
            if status >= 400:
                raise self._error_from_payload(payload, status=status, path=path)
            if code is None:
                raise FeishuError(
                    f"飞书接口响应缺少 code 字段（{path}）",
                    status=status or None,
                    path=path,
                )
            return dict(payload)

        raise FeishuError(
            f"请求飞书接口失败（{path}）：{last_error.__class__.__name__ if last_error else '未知错误'}"
        )

    def tenant_access_token(self) -> str:
        """获取并缓存应用身份 tenant_access_token。"""
        now = float(self._clock())
        if self._token and now < self._token_expires_at:
            return self._token
        payload = self._send_json(
            "POST",
            "/auth/v3/tenant_access_token/internal",
            json_body={"app_id": self._app_id, "app_secret": self._app_secret},
            auth=False,
            retry=True,
        )
        data = payload.get("data")
        token = payload.get("tenant_access_token")
        expire_raw = payload.get("expire")
        if isinstance(data, Mapping):
            token = token or data.get("tenant_access_token")
            expire_raw = expire_raw if expire_raw is not None else data.get("expire")
        if not isinstance(token, str) or not token.strip():
            raise FeishuError("获取 tenant_access_token 失败：响应缺少 token")
        try:
            expire = int(expire_raw) if expire_raw is not None else 7200
        except (TypeError, ValueError):
            expire = 7200
        margin = min(self._token_margin, max(0.0, expire * 0.1))
        self._token = token.strip()
        self._token_expires_at = now + max(0.0, expire - margin)
        return self._token

    # ------------------------------------------------------------- endpoints
    def resolve_wiki_node(self, node_token: str) -> dict[str, Any]:
        """通过知识库节点 token 查询节点信息，返回 ``data.node``。"""
        token = str(node_token or "").strip()
        if not token:
            raise ConfigError("知识库节点 token 不能为空")
        payload = self._send_json(
            "GET", "/wiki/v2/spaces/get_node", params={"token": token}
        )
        data = payload.get("data")
        node = data.get("node") if isinstance(data, Mapping) else None
        if not isinstance(node, Mapping):
            raise FeishuError("获取知识库节点信息失败：响应缺少 node")
        return dict(node)

    def get_metainfo(self, spreadsheet_token: str) -> dict[str, Any]:
        """读取电子表格元数据（v2 metainfo），包含 revision 与子表列表。"""
        token = str(spreadsheet_token or "").strip()
        if not token:
            raise ConfigError("电子表格 token 不能为空")
        payload = self._send_json(
            "GET",
            f"/sheets/v2/spreadsheets/{quote(token, safe='')}/metainfo",
        )
        data = payload.get("data")
        if not isinstance(data, Mapping):
            raise FeishuError("获取电子表格元数据失败：响应缺少 data")
        return dict(data)

    def get_values_range(
        self,
        spreadsheet_token: str,
        range_ref: str,
        *,
        value_render_option: str = "FormattedValue",
        date_time_render_option: str = "FormattedString",
        user_id_type: str = "open_id",
    ) -> dict[str, Any]:
        """读取指定范围的单元格数据。"""
        token = str(spreadsheet_token or "").strip()
        if not token:
            raise ConfigError("电子表格 token 不能为空")
        params: dict[str, Any] = {}
        if value_render_option:
            params["valueRenderOption"] = value_render_option
        if date_time_render_option:
            params["dateTimeRenderOption"] = date_time_render_option
        if user_id_type:
            params["user_id_type"] = user_id_type
        payload = self._send_json(
            "GET",
            f"/sheets/v2/spreadsheets/{quote(token, safe='')}/values/"
            f"{quote(str(range_ref), safe='')}",
            params=params,
        )
        data = payload.get("data")
        if not isinstance(data, Mapping):
            raise FeishuError("读取电子表格范围失败：响应缺少 data")
        return dict(data)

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
        """按行分块读取整张子表的已用区域，返回等长行数组。

        单元格为空时以 ``None`` 占位；返回行数与 ``row_count`` 一致，
        便于调用方保留源表行号映射。
        """
        rows_total = int(row_count or 0)
        cols_total = int(column_count or 0)
        if rows_total <= 0 or cols_total <= 0:
            return []
        size = max(1, int(chunk_rows if chunk_rows is not None else self.chunk_rows))
        last_col = column_letter(cols_total)
        all_rows: list[list[Any]] = []
        for start in range(1, rows_total + 1, size):
            end = min(rows_total, start + size - 1)
            range_ref = f"{sheet_id}!A{start}:{last_col}{end}"
            data = self.get_values_range(
                spreadsheet_token,
                range_ref,
                value_render_option=value_render_option,
                date_time_render_option=date_time_render_option,
            )
            value_range = data.get("valueRange")
            values = (
                value_range.get("values")
                if isinstance(value_range, Mapping)
                else None
            )
            chunk = list(values) if isinstance(values, list) else []
            expected = end - start + 1
            for offset in range(expected):
                raw_row = chunk[offset] if offset < len(chunk) else []
                row = list(raw_row) if isinstance(raw_row, list) else [raw_row]
                if len(row) < cols_total:
                    row.extend([None] * (cols_total - len(row)))
                all_rows.append(row[:cols_total])
        return all_rows

    def batch_update_values(
        self,
        spreadsheet_token: str,
        value_ranges: Sequence[Mapping[str, Any]],
    ) -> dict[str, Any]:
        """批量更新多个单元格范围；写请求不自动重试。"""
        token = str(spreadsheet_token or "").strip()
        if not token:
            raise ConfigError("电子表格 token 不能为空")
        normalized: list[dict[str, Any]] = []
        for item in value_ranges:
            if not isinstance(item, Mapping):
                raise ConfigError("写入范围必须是包含 range 与 values 的对象")
            range_ref = str(item.get("range") or "").strip()
            values = item.get("values")
            if not range_ref or not isinstance(values, list):
                raise ConfigError("写入范围缺少 range 或 values")
            normalized.append({"range": range_ref, "values": values})
        if not normalized:
            return {}
        payload = self._send_json(
            "POST",
            f"/sheets/v2/spreadsheets/{quote(token, safe='')}/values_batch_update",
            json_body={"valueRanges": normalized},
            retry=False,
        )
        data = payload.get("data")
        return dict(data) if isinstance(data, Mapping) else {}
