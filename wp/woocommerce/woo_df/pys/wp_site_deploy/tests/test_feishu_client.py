from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import requests
from wp_site_deploy.errors import ConfigError
from wp_site_deploy.feishu.client import (
    FeishuClient,
    FeishuError,
    column_letter,
)


class FakeResponse:
    def __init__(
        self,
        status_code: int = 200,
        payload: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}

    def json(self) -> Any:
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class FakeSession:
    def __init__(self, responses: list[Any]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def request(self, method: str, url: str, **kwargs: Any) -> Any:
        self.calls.append({"method": method, "url": url, **kwargs})
        if not self.responses:
            raise AssertionError(f"没有配置响应：{method} {url}")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def test_column_letter() -> None:
    assert column_letter(1) == "A"
    assert column_letter(26) == "Z"
    assert column_letter(27) == "AA"
    with pytest.raises(ConfigError):
        column_letter(0)


def test_missing_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("FEISHU_APP_ID", raising=False)
    monkeypatch.delenv("FEISHU_APP_SECRET", raising=False)
    monkeypatch.delenv("FEISHU_CONFIG_PATH", raising=False)
    monkeypatch.setenv("DEPLOY_CONFIGS", str(tmp_path))
    with pytest.raises(ConfigError, match="缺少飞书应用凭据"):
        FeishuClient()


def test_tenant_token_cache_and_refresh() -> None:
    now = [1000.0]

    def clock() -> float:
        return now[0]

    session = FakeSession(
        [
            FakeResponse(payload={"code": 0, "tenant_access_token": "t-1", "expire": 7200}),
            FakeResponse(payload={"code": 0, "data": {"properties": {"revision": 1}}}),
            FakeResponse(payload={"code": 0, "data": {"properties": {"revision": 2}}}),
            FakeResponse(payload={"code": 0, "tenant_access_token": "t-2", "expire": 7200}),
            FakeResponse(payload={"code": 0, "data": {"properties": {"revision": 3}}}),
        ]
    )
    client = FeishuClient(
        "app-id",
        "app-secret",
        session=session,
        clock=clock,
        sleep=lambda _: None,
    )
    assert client.get_metainfo("sht1")["properties"]["revision"] == 1
    assert client.get_metainfo("sht1")["properties"]["revision"] == 2
    # 6900 秒后可刷新：1000 + 7200 - 300 = 7900
    now[0] = 8000.0
    assert client.get_metainfo("sht1")["properties"]["revision"] == 3
    token_calls = [call for call in session.calls if "tenant_access_token" in call["url"]]
    assert len(token_calls) == 2
    assert session.calls[1]["headers"]["Authorization"] == "Bearer t-1"
    assert session.calls[2]["headers"]["Authorization"] == "Bearer t-1"
    assert session.calls[4]["headers"]["Authorization"] == "Bearer t-2"
    # 请求体包含凭据，但异常/日志不暴露
    assert token_calls[0]["json"] == {"app_id": "app-id", "app_secret": "app-secret"}


def test_read_sheet_rows_chunks_and_pads() -> None:
    session = FakeSession(
        [
            FakeResponse(payload={"code": 0, "tenant_access_token": "t-1", "expire": 7200}),
            FakeResponse(
                payload={
                    "code": 0,
                    "data": {"valueRange": {"values": [["a", "b"], ["c"]]}},
                }
            ),
            FakeResponse(
                payload={
                    "code": 0,
                    "data": {"valueRange": {"values": [["d", "e"], ["f", "g"]]}},
                }
            ),
            FakeResponse(
                payload={
                    "code": 0,
                    "data": {"valueRange": {"values": [["h"]]}},
                }
            ),
        ]
    )
    client = FeishuClient("id", "secret", session=session, sleep=lambda _: None)
    rows = client.read_sheet_rows("sht1", "s01", 5, 2, chunk_rows=2)
    assert rows == [
        ["a", "b"],
        ["c", None],
        ["d", "e"],
        ["f", "g"],
        ["h", None],
    ]
    read_calls = session.calls[1:]
    assert [call["params"].get("range") for call in read_calls] == [None, None, None]
    urls = [call["url"] for call in read_calls]
    assert urls[0].endswith("/values/s01%21A1%3AB2")
    assert urls[1].endswith("/values/s01%21A3%3AB4")
    assert urls[2].endswith("/values/s01%21A5%3AB5")
    assert read_calls[0]["params"]["valueRenderOption"] == "FormattedValue"
    assert read_calls[0]["params"]["dateTimeRenderOption"] == "FormattedString"


def test_retry_only_for_read_and_retry_after() -> None:
    delays: list[float] = []
    session = FakeSession(
        [
            FakeResponse(payload={"code": 0, "tenant_access_token": "t-1", "expire": 7200}),
            FakeResponse(status_code=429, payload={}, headers={"Retry-After": "0.25"}),
            FakeResponse(payload={"code": 0, "data": {"properties": {"revision": 4}}}),
        ]
    )
    client = FeishuClient(
        "id", "secret", session=session, sleep=delays.append, max_retries=2
    )
    assert client.get_metainfo("sht1")["properties"]["revision"] == 4
    assert delays == [0.25]


def test_write_request_not_retried() -> None:
    session = FakeSession(
        [
            FakeResponse(payload={"code": 0, "tenant_access_token": "t-1", "expire": 7200}),
            FakeResponse(status_code=503, payload={"code": 1315201, "msg": "Server Error"}),
        ]
    )
    client = FeishuClient(
        "id", "secret", session=session, sleep=lambda _: None, max_retries=3
    )
    with pytest.raises(FeishuError, match="HTTP 503"):
        client.batch_update_values(
            "sht1", [{"range": "s01!A1", "values": [["x"]]}]
        )
    assert len(session.calls) == 2


def test_permission_error_message_and_no_secret_leak() -> None:
    session = FakeSession(
        [
            FakeResponse(payload={"code": 0, "tenant_access_token": "t-secret-token", "expire": 7200}),
            FakeResponse(
                status_code=400,
                payload={
                    "code": 99991672,
                    "msg": "No permission",
                    "error": {"log_id": "log-123"},
                },
            ),
        ]
    )
    client = FeishuClient("app-id", "super-secret", session=session)
    with pytest.raises(FeishuError) as exc_info:
        client.get_metainfo("sht1")
    message = str(exc_info.value)
    assert "99991672" in message
    assert "log-123" in message
    assert "应用身份权限" in message
    assert "super-secret" not in message
    assert "t-secret-token" not in message
    assert exc_info.value.code == 99991672
    assert exc_info.value.log_id == "log-123"


def test_network_error_retries_then_raises() -> None:
    session = FakeSession(
        [
            FakeResponse(payload={"code": 0, "tenant_access_token": "t-1", "expire": 7200}),
            requests.ConnectionError("boom"),
            requests.ConnectionError("boom"),
        ]
    )
    client = FeishuClient(
        "id", "secret", session=session, sleep=lambda _: None, max_retries=1
    )
    with pytest.raises(FeishuError, match="请求飞书接口失败"):
        client.get_metainfo("sht1")
    assert len(session.calls) == 3


def test_batch_update_sends_value_ranges() -> None:
    session = FakeSession(
        [
            FakeResponse(payload={"code": 0, "tenant_access_token": "t-1", "expire": 7200}),
            FakeResponse(payload={"code": 0, "data": {"revision": 9}}),
        ]
    )
    client = FeishuClient("id", "secret", session=session)
    result = client.batch_update_values(
        "sht1", [{"range": "s01!G2", "values": [["已部署"]]}]
    )
    assert result["revision"] == 9
    call = session.calls[1]
    assert call["method"] == "POST"
    assert call["url"].endswith("/sheets/v2/spreadsheets/sht1/values_batch_update")
    assert call["json"] == {
        "valueRanges": [{"range": "s01!G2", "values": [["已部署"]]}]
    }
    assert call["headers"]["Authorization"] == "Bearer t-1"
