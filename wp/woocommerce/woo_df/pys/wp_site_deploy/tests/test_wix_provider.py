from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from wp_site_deploy.logging_utils import StageLogger
from wp_site_deploy.models import ZoneState
from wp_site_deploy.registrars import engine
from wp_site_deploy.registrars.base import (
    RegistrarAuthError,
    RegistrarConfigError,
    RegistrarError,
    RegistrarRateLimitError,
)
from wp_site_deploy.registrars.providers import wix
from wp_site_deploy.registrars.providers._common import (
    HttpResult,
    load_config_records,
)

ACCOUNT_ID = "11111111-1111-1111-1111-111111111111"
SECOND_ACCOUNT_ID = "22222222-2222-2222-2222-222222222222"


def _json_result(
    data: Any,
    status: int = 200,
    headers: dict[str, str] | None = None,
) -> HttpResult:
    text = json.dumps(data, ensure_ascii=False)
    return HttpResult(
        status=status,
        text=text,
        data=data,
        headers=headers or {"content-type": "application/json"},
    )


class FakeTransport:
    def __init__(self, handler: Any) -> None:
        self.handler = handler
        self.calls: list[dict[str, Any]] = []
        self.closed = False

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
        json_body: Any = None,
        proxies: Mapping[str, str] | None = None,
    ) -> HttpResult:
        call = {
            "method": method,
            "url": url,
            "headers": dict(headers or {}),
            "params": dict(params or {}),
            "json_body": json_body,
            "proxies": dict(proxies) if proxies else None,
        }
        self.calls.append(call)
        result = self.handler(call)
        if isinstance(result, HttpResult):
            return result
        return _json_result(result)

    def close(self) -> None:
        self.closed = True


def _logger() -> StageLogger:
    logger = logging.getLogger("wp_site_deploy.tests.wix_provider")
    logger.addHandler(logging.NullHandler())
    return StageLogger(logger, "NS")


def _assets_page(
    domains: list[Any],
    *,
    has_next: bool = False,
    next_cursor: str | None = None,
) -> dict[str, Any]:
    paging: dict[str, Any] = {"hasNext": has_next}
    if next_cursor is not None:
        paging["cursors"] = {"next": next_cursor}
    return {
        "premiumAssets": domains,
        "pagingMetadata": paging,
    }


def _domain_asset(domain: Any) -> dict[str, Any]:
    return {"status": "ACTIVE", "domainsData": {"domain": domain}}


def _provider(
    handler: Any,
    *,
    accounts: list[wix.WixAccount] | None = None,
    base_url: str = "https://wix.test",
) -> tuple[wix.WixProvider, FakeTransport]:
    transport = FakeTransport(handler)
    provider = wix.WixProvider(
        accounts or [wix.WixAccount("acc1", "w-key", ACCOUNT_ID)],
        transport=transport,
        request_interval=0.0,
        base_url=base_url,
    )
    return provider, transport


def test_wix_config_parses_required_fields_and_ignores_password_and_domains(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEPLOY_CONFIGS", str(tmp_path))
    csv_path = tmp_path / "wix.csv"
    csv_path.write_text(
        "account,password,api_key,account_id,domains\n"
        f"acc1,ignored,w-key,{ACCOUNT_ID},example.com;example.org\n",
        encoding="utf-8",
    )
    accounts = wix._parse_accounts(
        load_config_records(csv_path, label="Wix"), csv_path
    )
    assert accounts == [wix.WixAccount("acc1", "w-key", ACCOUNT_ID)]
    candidates = wix.default_config_candidates()
    assert tmp_path / "domain_accounts" / "wix.csv" in candidates
    assert tmp_path / "domain_accounts" / "wix.json" in candidates
    assert tmp_path / "registrars" / "wix_config.json" in candidates

    json_path = tmp_path / "wix.json"
    json_path.write_text(
        json.dumps(
            {
                "accounts": [
                    {
                        "account": "acc2",
                        "apiKey": "json-key",
                        "accountId": SECOND_ACCOUNT_ID,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    json_accounts = wix._parse_accounts(
        load_config_records(json_path, label="Wix"), json_path
    )
    assert json_accounts == [
        wix.WixAccount("acc2", "json-key", SECOND_ACCOUNT_ID)
    ]

    missing_key = tmp_path / "missing_key.csv"
    missing_key.write_text(
        f"account,api_key,account_id\nacc1,,{ACCOUNT_ID}\n",
        encoding="utf-8",
    )
    with pytest.raises(RegistrarConfigError, match="缺少 api_key"):
        wix._parse_accounts(
            load_config_records(missing_key, label="Wix"), missing_key
        )

    missing_account_id = tmp_path / "missing_account_id.csv"
    missing_account_id.write_text(
        "account,api_key,account_id\nacc1,w-key,\n", encoding="utf-8"
    )
    with pytest.raises(RegistrarConfigError, match="缺少 account_id"):
        wix._parse_accounts(
            load_config_records(missing_account_id, label="Wix"),
            missing_account_id,
        )

    with pytest.raises(RegistrarConfigError, match="缺少配置文件路径"):
        wix.create_provider(None, "")


def test_wix_find_domain_paginates_assets_and_caches_index() -> None:
    calls: list[dict[str, Any]] = []

    def handler(call: dict[str, Any]) -> Any:
        calls.append(call)
        assert call["method"] == "POST"
        assert call["url"] == (
            "https://wix.test/premium-assets/v2/premium-assets/query"
        )
        assert call["headers"]["Authorization"] == "w-key"
        assert call["headers"]["wix-account-id"] == ACCOUNT_ID
        assert call["headers"]["targetAccountId"] == ACCOUNT_ID
        assert call["headers"]["Content-Type"] == "application/json"
        body = call["json_body"]
        assert body["includePermitted"] is False
        if len(calls) == 1:
            assert body["cursorQuery"] == {
                "filter": {"status": {"$in": ["ACTIVE", "NOT_ACTIVE"]}},
                "cursorPaging": {"limit": 100},
            }
            return _json_result(
                _assets_page(
                    [
                        _domain_asset("Example.COM."),
                        {"status": "ACTIVE", "domainsData": {"domain": "bad domain"}},
                        {"status": "ACTIVE"},
                        _domain_asset("example.com"),
                    ],
                    has_next=True,
                    next_cursor="cursor-1",
                )
            )
        assert body["cursorQuery"] == {
            "cursorPaging": {"limit": 100, "cursor": "cursor-1"}
        }
        return _json_result(
            _assets_page([_domain_asset("second.example.org")])
        )

    provider, transport = _provider(handler)
    found = provider.find_domain("example.com")
    assert found is not None
    assert found.domain == "example.com"
    assert found.account == "acc1"
    assert found.nameservers == ()
    assert found.nameservers_known is False
    assert found.raw == {"source": "premium-assets"}
    assert len(transport.calls) == 2

    assert provider.find_domain("EXAMPLE.COM.") is not None
    assert provider.find_domain("second.example.org") is not None
    assert len(transport.calls) == 2
    assert provider.find_domain("missing.example") is None
    assert provider.find_domain("missing.example") is None
    assert len(transport.calls) == 2
    assert provider.describe().startswith("wix[账号=1/1，间隔=0.00s，无回读]")
    provider.close()
    assert transport.closed is True


def test_wix_asset_pagination_rejects_cursor_errors_and_page_limit() -> None:
    def missing_cursor(_call: dict[str, Any]) -> Any:
        return _json_result(
            _assets_page([_domain_asset("example.com")], has_next=True)
        )

    provider, _transport = _provider(missing_cursor)
    with pytest.raises(RegistrarError, match="游标缺失或重复"):
        provider.find_domain("example.com")

    repeat_calls = 0

    def repeated_cursor(_call: dict[str, Any]) -> Any:
        nonlocal repeat_calls
        repeat_calls += 1
        return _json_result(
            _assets_page([], has_next=True, next_cursor="same-cursor")
        )

    provider, _transport = _provider(repeated_cursor)
    with pytest.raises(RegistrarError, match="游标缺失或重复"):
        provider.find_domain("example.com")
    assert repeat_calls == 2

    page_calls = 0

    def endless_pages(_call: dict[str, Any]) -> Any:
        nonlocal page_calls
        page_calls += 1
        return _json_result(
            _assets_page(
                [], has_next=True, next_cursor=f"cursor-{page_calls}"
            )
        )

    provider, _transport = _provider(endless_pages)
    with pytest.raises(RegistrarError, match="超过 2000 条上限"):
        provider.find_domain("example.com")
    assert page_calls == 20

    def missing_assets(_call: dict[str, Any]) -> Any:
        return _json_result({"pagingMetadata": {"hasNext": False}})

    provider, _transport = _provider(missing_assets)
    with pytest.raises(RegistrarError, match="缺少 premiumAssets"):
        provider.find_domain("example.com")


def test_wix_auth_rate_limit_and_malformed_response_mapping() -> None:
    auth_calls = 0

    def forbidden(_call: dict[str, Any]) -> Any:
        nonlocal auth_calls
        auth_calls += 1
        return _json_result(
            {
                "message": "forbidden",
                "details": {
                    "applicationError": {
                        "code": "PERMISSION_DENIED",
                        "description": "missing scope",
                    }
                },
            },
            status=403,
        )

    provider, _transport = _provider(forbidden)
    with pytest.raises(RegistrarAuthError, match="Premium Subscriptions") as exc:
        provider.find_domain("example.com")
    assert "w-key" not in str(exc.value)
    assert ACCOUNT_ID not in str(exc.value)
    with pytest.raises(RegistrarAuthError):
        provider.find_domain("other.example")
    assert auth_calls == 1

    rate_calls = 0

    def limited(_call: dict[str, Any]) -> Any:
        nonlocal rate_calls
        rate_calls += 1
        return _json_result(
            {"message": "slow down", "retry_after": 30},
            status=429,
            headers={"retry-after": "30"},
        )

    provider, _transport = _provider(limited)
    with pytest.raises(RegistrarRateLimitError, match="限流") as exc:
        provider.find_domain("example.com")
    assert getattr(exc.value, "retry_after", None) == 30.0
    with pytest.raises(RegistrarRateLimitError):
        provider.find_domain("example.com")
    assert rate_calls == 1

    provider, _transport = _provider(
        lambda _call: HttpResult(
            status=200,
            text="<html>not json</html>",
            data=None,
            headers={"content-type": "text/html"},
        )
    )
    with pytest.raises(RegistrarError, match="无法解析"):
        provider.find_domain("example.com")


def test_wix_multi_account_lookup_continues_after_account_error() -> None:
    calls: list[dict[str, Any]] = []

    def handler(call: dict[str, Any]) -> Any:
        calls.append(call)
        if call["headers"]["Authorization"] == "bad-key":
            return _json_result(
                {"message": "denied"}, status=403
            )
        return _json_result(_assets_page([_domain_asset("example.com")]))

    accounts = [
        wix.WixAccount("acc1", "bad-key", ACCOUNT_ID),
        wix.WixAccount("acc2", "good-key", SECOND_ACCOUNT_ID),
    ]
    provider, _transport = _provider(handler, accounts=accounts)
    found = provider.find_domain("example.com")
    assert found is not None
    assert found.account == "acc2"
    assert len(calls) == 2
    with pytest.raises(RegistrarAuthError):
        provider.find_domain("missing.example")
    assert len(calls) == 2


def test_wix_update_nameservers_patch_body_echo_and_mismatch() -> None:
    def patched_provider(
        response: Any,
        *,
        patch_status: int = 200,
        patch_headers: dict[str, str] | None = None,
    ) -> tuple[wix.WixProvider, FakeTransport]:
        def handler(call: dict[str, Any]) -> Any:
            if call["method"] == "POST":
                return _json_result(
                    _assets_page([_domain_asset("example.com")])
                )
            assert call["method"] == "PATCH"
            assert call["url"] == (
                "https://wix.test/domains/v1/registered-domains/example.com"
            )
            assert call["headers"]["Authorization"] == "w-key"
            assert call["headers"]["wix-account-id"] == ACCOUNT_ID
            assert call["headers"]["Content-Type"] == "application/json"
            assert call["json_body"] == {
                "registeredDomain": {
                    "domain": "example.com",
                    "nameServers": ["ns1.example.net", "ns2.example.net"],
                },
                "fieldMask": "nameServers",
            }
            return _json_result(
                response, status=patch_status, headers=patch_headers
            )

        return _provider(handler)

    provider, transport = patched_provider(
        {
            "registeredDomain": {
                "domain": "example.com",
                "nameServers": ["NS1.Example.NET.", "ns2.example.net"],
            }
        }
    )
    assert provider.find_domain("example.com") is not None
    result = provider.update_nameservers(
        "example.com",
        ["ns1.example.net", "ns2.example.net"],
        account="acc1",
    )
    assert result.verified is True
    assert result.nameservers == ("ns1.example.net", "ns2.example.net")
    assert "已接受名称服务器更新请求" in result.message
    assert "按成功处理" in result.message
    assert all(call["method"] in {"POST", "PATCH"} for call in transport.calls)

    mismatch_provider, _ = patched_provider(
        {
            "registeredDomain": {
                "domain": "example.com",
                "nameServers": ["wrong.example.net", "ns2.example.net"],
            }
        }
    )
    mismatch_provider.find_domain("example.com")
    mismatch = mismatch_provider.update_nameservers(
        "example.com",
        ["ns1.example.net", "ns2.example.net"],
        account="acc1",
    )
    assert mismatch.verified is False
    assert "回显与目标不一致" in mismatch.message
    assert mismatch.nameservers == ("wrong.example.net", "ns2.example.net")

    missing_echo_provider, _ = patched_provider(
        {"registeredDomain": {"domain": "example.com"}}
    )
    missing_echo_provider.find_domain("example.com")
    missing_echo = missing_echo_provider.update_nameservers(
        "example.com",
        ["ns1.example.net", "ns2.example.net"],
        account="acc1",
    )
    assert missing_echo.verified is False
    assert "未回显目标名称服务器" in missing_echo.message

    missing_domain_provider, _ = patched_provider({})
    missing_domain_provider.find_domain("example.com")
    missing_domain = missing_domain_provider.update_nameservers(
        "example.com",
        ["ns1.example.net", "ns2.example.net"],
        account="acc1",
    )
    assert missing_domain.verified is False
    assert "未回显目标名称服务器" in missing_domain.message

    no_patch_calls: list[str] = []

    def invalid_only(call: dict[str, Any]) -> Any:
        no_patch_calls.append(call["method"])
        raise AssertionError("invalid NS counts must not send requests")

    invalid_provider, _ = _provider(invalid_only)
    for target in (
        ["ns1.example.net"],
        ["ns1.example.net", "ns2.example.net", "ns3.example.net"],
        ["ns1.example.net", "NS1.EXAMPLE.NET"],
    ):
        with pytest.raises(RegistrarError):
            invalid_provider.update_nameservers(
                "example.com", target, account="acc1"
            )
    assert no_patch_calls == []

    not_owned_provider, transport = _provider(
        lambda call: _json_result(
            _assets_page([_domain_asset("example.com")])
        )
    )
    not_owned_provider.find_domain("example.com")
    before = len(transport.calls)
    with pytest.raises(RegistrarError, match="不在该 Wix 账号资产中"):
        not_owned_provider.update_nameservers(
            "other.example",
            ["ns1.example.net", "ns2.example.net"],
            account="acc1",
        )
    assert len(transport.calls) == before


def test_wix_update_nameservers_rejections_redaction_and_unknown_result() -> None:
    def update_with(
        patch_result: Any,
    ) -> tuple[wix.WixProvider, FakeTransport, list[dict[str, Any]]]:
        patch_calls: list[dict[str, Any]] = []

        def handler(call: dict[str, Any]) -> Any:
            if call["method"] == "POST":
                return _json_result(
                    _assets_page([_domain_asset("example.com")])
                )
            patch_calls.append(call)
            return patch_result(call) if callable(patch_result) else patch_result

        provider, transport = _provider(handler)
        provider.find_domain("example.com")
        return provider, transport, patch_calls

    provider, _transport, patch_calls = update_with(
        _json_result(
            {
                "message": "forbidden",
                "details": {
                    "applicationError": {"code": "DOMAINS_PERMISSION_DENIED"}
                },
            },
            status=403,
        )
    )
    with pytest.raises(RegistrarAuthError, match="Domains（Manage Domains）"):
        provider.update_nameservers(
            "example.com",
            ["ns1.example.net", "ns2.example.net"],
            account="acc1",
        )
    with pytest.raises(RegistrarAuthError):
        provider.update_nameservers(
            "example.com",
            ["ns1.example.net", "ns2.example.net"],
            account="acc1",
        )
    assert len(patch_calls) == 1

    provider, _transport, _patch_calls = update_with(
        _json_result(
            {
                "details": {
                    "applicationError": {
                        "description": "rejected for w-key on " + ACCOUNT_ID
                    }
                }
            },
            status=422,
        )
    )
    with pytest.raises(RegistrarError) as exc:
        provider.update_nameservers(
            "example.com",
            ["ns1.example.net", "ns2.example.net"],
            account="acc1",
        )
    assert "rejected for" in str(exc.value)
    assert "[REDACTED]" in str(exc.value)
    assert "w-key" not in str(exc.value)
    assert ACCOUNT_ID not in str(exc.value)

    provider, _transport, patch_calls = update_with(
        _json_result({"message": "upstream error"}, status=500)
    )
    result = provider.update_nameservers(
        "example.com",
        ["ns1.example.net", "ns2.example.net"],
        account="acc1",
    )
    assert result.verified is False
    assert "结果未知" in result.message
    assert len(patch_calls) == 1

    provider, _transport, patch_calls = update_with(
        _json_result({"message": "slow down"}, status=429)
    )
    with pytest.raises(RegistrarRateLimitError, match="限流"):
        provider.update_nameservers(
            "example.com",
            ["ns1.example.net", "ns2.example.net"],
            account="acc1",
        )
    assert len(patch_calls) == 1


def test_wix_engine_marks_updated_when_patch_echo_matches() -> None:
    def handler(call: dict[str, Any]) -> Any:
        if call["method"] == "POST":
            return _json_result(_assets_page([_domain_asset("example.com")]))
        return _json_result(
            {
                "registeredDomain": {
                    "domain": "example.com",
                    "nameServers": ["ns1.example.net", "ns2.example.net"],
                }
            }
        )

    provider, _transport = _provider(handler)
    state = ZoneState(
        domain="example.com",
        nameservers=("ns1.example.net", "ns2.example.net"),
        registrar_hint="wix",
    )
    summary = engine.update_nameservers(
        providers=[provider],
        states=[state],
        workers=1,
        progress_interval=0,
        logger=_logger(),
    )
    assert state.ns_provider == "wix:acc1"
    assert state.ns_action == "updated"
    assert state.errors == []
    assert summary.updated == 1
    assert summary.failed == 0

    dry_state = ZoneState(
        domain="example.com",
        nameservers=("ns1.example.net", "ns2.example.net"),
        registrar_hint="wix",
    )
    dry_summary = engine.update_nameservers(
        providers=[provider],
        states=[dry_state],
        workers=1,
        progress_interval=0,
        dry_run=True,
        logger=_logger(),
    )
    assert dry_state.ns_action == "would-update"
    assert dry_summary.dry_run is True


def test_wix_provider_config_account_selection(tmp_path: Path) -> None:
    config = tmp_path / "wix.csv"
    config.write_text(
        "account,password,api_key,account_id,domains\n"
        f"acc1,ignored,key1,{ACCOUNT_ID},example.com\n"
        f"acc2,ignored,key2,{SECOND_ACCOUNT_ID},\n",
        encoding="utf-8",
    )
    provider = wix.create_provider(config, "acc2")
    assert provider.describe().startswith("wix[账号=1/2，")
    with pytest.raises(RegistrarConfigError, match="不存在账号"):
        wix.create_provider(config, "missing")
