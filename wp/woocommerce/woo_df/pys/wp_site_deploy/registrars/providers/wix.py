"""Wix 域名商适配器（域名资产发现、NS 更新与响应回显核对）。

凭据为 Wix 账号级 API Key 与 Account ID，配置文件兼容
``domain_accounts/wix.csv`` 中的 ``account,password,api_key,account_id,domains``
列（``password`` 与 ``domains`` 忽略）。

- 域名归属通过 ``POST /premium-assets/v2/premium-assets/query`` 自动发现，
  使用 ``Authorization``、``wix-account-id`` 与 ``targetAccountId`` 头；
- API 不返回当前委派 NS，且 ``GET /domains/v1/registered-domains/{domain}``
  当前因平台权限返回 403，因此 ``find_domain`` 返回 ``nameservers_known=False``；
- NS 写入使用 ``PATCH /domains/v1/registered-domains/{domain}``，仅接受恰好
  2 个不同 NS，``fieldMask`` 为 ``nameServers``；写入请求不自动重发，响应中
  ``registeredDomain.nameServers`` 与目标一致时按成功处理（类似 Ultahost 的
  无回读语义），缺失或不一致时记为未确认。
"""

from __future__ import annotations

import os
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

from ..base import (
    RegistrarAuthError,
    RegistrarConfigError,
    RegistrarConnectionError,
    RegistrarDomain,
    RegistrarError,
    RegistrarProvider,
    RegistrarRateLimitError,
    RegistrarUpdateResult,
    normalize_nameservers,
    proxy_mapping_from_url,
    validate_nameservers,
)
from ._common import (
    DomainCache,
    HttpResult,
    HttpSender,
    HttpTransport,
    RequestGuard,
    account_config_candidates,
    account_label,
    cell,
    dedupe_accounts,
    guarded_call,
    guarded_read,
    load_config_records,
    lookup_cached,
    normalize_domain_key,
    parse_retry_after,
    retry_after_from_headers,
    select_accounts,
)

PROVIDER_NAME = "wix"
CAPABILITIES = frozenset({"nameservers.update", "domains.lookup"})
DEFAULT_BASE_URL = "https://www.wixapis.com"
DEFAULT_REQUEST_INTERVAL = 1.0
PREMIUM_ASSETS_LIMIT = 100
MAX_ASSET_PAGES = 20
PREMIUM_AUTH_MESSAGE = (
    "Wix API Key 无效或缺少 Premium Subscriptions"
    "（Manage Premium Subscriptions）权限，或无权访问该账号。"
)
DOMAINS_AUTH_MESSAGE = (
    "Wix API Key 无效或缺少 Domains（Manage Domains）权限，或无权访问该账号。"
)
RATE_LIMIT_MESSAGE = "Wix API 限流，请稍后重试。"
ACCEPTED_NAMESERVER_MESSAGE = (
    "Wix API 已接受名称服务器更新请求（响应回显与目标一致；"
    "当前 NS 与回读接口仍返回 403，按成功处理）。"
)
MISMATCHED_NAMESERVER_MESSAGE = (
    "Wix API 返回成功，但响应回显与目标不一致，无法确认是否已提交目标名称服务器；"
    "请到 Wix 控制台核对。"
)
UNCONFIRMED_NAMESERVER_MESSAGE = (
    "Wix API 返回成功，但响应未回显目标名称服务器，且当前无法通过 API 回读确认；"
    "请到 Wix 控制台或注册局参考核对。"
)


@dataclass(frozen=True)
class WixAccount:
    name: str
    api_key: str
    account_id: str


@dataclass
class _Runtime:
    name: str
    account: WixAccount
    guard: RequestGuard
    domains_lock: threading.Lock = field(default_factory=threading.Lock)
    domains: set[str] | None = None


def _parse_accounts(
    records: Sequence[Mapping[str, str]], config_path: Path
) -> list[WixAccount]:
    accounts: list[WixAccount] = []
    total = len(records)
    for index, record in enumerate(records, start=1):
        name = account_label(record, index=index, total=total, label="Wix")
        api_key = cell(
            record,
            "api_key",
            "apikey",
            "wix_api_key",
            "wixapikey",
            "key",
            "api",
            "api_token",
            "apitoken",
            "token",
            "access_token",
        )
        if not api_key:
            raise RegistrarConfigError(
                f"Wix 配置账号 {name!r} 缺少 api_key：{config_path}"
            )
        account_id = cell(
            record,
            "account_id",
            "accountid",
            "wix_account_id",
            "wixaccountid",
        )
        if not account_id:
            raise RegistrarConfigError(
                f"Wix 配置账号 {name!r} 缺少 account_id（Wix Account ID）：{config_path}"
            )
        accounts.append(
            WixAccount(name=name, api_key=api_key, account_id=account_id)
        )
    return dedupe_accounts(accounts)


def default_config_candidates() -> list[Path]:
    return account_config_candidates("wix")


def _normalize_asset_domain(value: object) -> str:
    if not isinstance(value, str):
        return ""
    key = normalize_domain_key(value)
    if not key or "." not in key:
        return ""
    if not all(char.isalnum() or char in ".-" for char in key):
        return ""
    return key


def _api_error_code(data: Any) -> str:
    if not isinstance(data, Mapping):
        return ""
    details = data.get("details")
    if not isinstance(details, Mapping):
        return ""
    application = details.get("applicationError")
    if not isinstance(application, Mapping):
        return ""
    code = application.get("code")
    return code.strip().upper() if isinstance(code, str) else ""


def _error_detail(
    data: Any, fallback: str, *, secrets: Sequence[str] = ()
) -> str:
    text = ""
    if isinstance(data, Mapping):
        details = data.get("details")
        if isinstance(details, Mapping):
            application = details.get("applicationError")
            if isinstance(application, Mapping):
                for key in ("description", "message"):
                    value = application.get(key)
                    if isinstance(value, str) and value.strip():
                        text = " ".join(value.split())
                        break
        if not text:
            for key in ("message", "error", "description", "detail"):
                value = data.get(key)
                if isinstance(value, str) and value.strip():
                    text = " ".join(value.split())
                    break
    if not text:
        return fallback
    text = text[:300]
    for secret in secrets:
        secret_text = str(secret or "")
        if secret_text:
            text = text.replace(secret_text, "[REDACTED]")
    return text or fallback


class WixProvider(RegistrarProvider):
    name = PROVIDER_NAME
    capabilities = CAPABILITIES
    nameserver_limits = (2, 2)

    def __init__(
        self,
        accounts: Sequence[WixAccount],
        *,
        requested_account: str = "",
        transport: HttpSender | None = None,
        request_interval: float = DEFAULT_REQUEST_INTERVAL,
        base_url: str | None = None,
        proxy: str = "",
    ) -> None:
        if not accounts:
            raise RegistrarConfigError("Wix 配置中没有可用账号")
        self._accounts = list(dedupe_accounts(accounts))
        self._runtimes = [
            _Runtime(account.name, account, RequestGuard(request_interval))
            for account in self._accounts
        ]
        self._active = select_accounts(
            self._runtimes, requested_account, label="Wix"
        )
        self._transport: HttpSender = transport or HttpTransport(
            proxies=proxy_mapping_from_url(proxy, label="Wix 代理")
        )
        self._cache = DomainCache()
        self._request_interval = max(0.0, float(request_interval))
        self._base_url = (
            base_url
            if base_url is not None
            else os.environ.get("WIX_API_BASE", DEFAULT_BASE_URL)
        ).rstrip("/")

    def describe(self) -> str:
        return (
            f"wix[账号={len(self._active)}/{len(self._runtimes)}，"
            f"间隔={self._request_interval:.2f}s，无回读]"
        )

    def _runtime(self, account: str = "") -> _Runtime:
        wanted = str(account or "").strip()
        if wanted:
            for runtime in self._runtimes:
                if runtime.name == wanted:
                    return runtime
            raise RegistrarError(f"Wix 配置中不存在账号 {wanted!r}")
        return self._active[0]

    def _request(
        self,
        runtime: _Runtime,
        method: str,
        path: str,
        *,
        auth_message: str,
        fallback: str,
        json_body: Any = None,
        extra_headers: Mapping[str, str] | None = None,
        read: bool = True,
    ) -> Mapping[str, Any]:
        headers = {
            "Authorization": runtime.account.api_key,
            "wix-account-id": runtime.account.account_id,
        }
        if extra_headers:
            headers.update(extra_headers)
        if json_body is not None:
            headers["Content-Type"] = "application/json"
        secrets = (runtime.account.api_key, runtime.account.account_id)

        def attempt() -> Mapping[str, Any]:
            result: HttpResult = self._transport.request(
                method,
                f"{self._base_url}{path}",
                headers=headers,
                json_body=json_body,
            )
            data = result.data if isinstance(result.data, Mapping) else {}
            api_code = _api_error_code(data)
            if result.status == 429:
                retry_after = parse_retry_after(data.get("retry_after"))
                if retry_after is None:
                    retry_after = retry_after_from_headers(result.headers)
                raise RegistrarRateLimitError(
                    RATE_LIMIT_MESSAGE, retry_after=retry_after
                )
            if result.status in (401, 403) or "PERMISSION_DENIED" in api_code:
                raise RegistrarAuthError(auth_message)
            if result.status >= 500:
                detail = _error_detail(
                    data,
                    f"Wix API 服务暂时不可用（HTTP {result.status}）。",
                    secrets=secrets,
                )
                raise RegistrarConnectionError(detail)
            if result.status >= 400:
                detail = _error_detail(data, fallback, secrets=secrets)
                if result.status == 404 or api_code == "DOMAINS_NOT_FOUND":
                    raise RegistrarError(
                        detail
                        if detail != fallback
                        else "域名不存在或不属于该 Wix 账号。"
                    )
                raise RegistrarError(detail)
            if not isinstance(result.data, Mapping):
                raise RegistrarError("Wix API 返回了无法解析的响应。")
            return result.data

        if read:
            return guarded_read(runtime, attempt)
        return guarded_call(runtime, attempt)

    @staticmethod
    def _premium_query_body(cursor: str | None) -> dict[str, Any]:
        if cursor is None:
            cursor_query: dict[str, Any] = {
                "filter": {"status": {"$in": ["ACTIVE", "NOT_ACTIVE"]}},
                "cursorPaging": {"limit": PREMIUM_ASSETS_LIMIT},
            }
        else:
            cursor_query = {
                "cursorPaging": {
                    "limit": PREMIUM_ASSETS_LIMIT,
                    "cursor": cursor,
                }
            }
        return {"cursorQuery": cursor_query, "includePermitted": False}

    def _ensure_domains(self, runtime: _Runtime) -> set[str]:
        existing = runtime.domains
        if existing is not None:
            return existing
        with runtime.domains_lock:
            if runtime.domains is not None:
                return runtime.domains
            domains: set[str] = set()
            cursor: str | None = None
            seen_cursors: set[str] = set()
            pages = 0
            while True:
                pages += 1
                payload = self._request(
                    runtime,
                    "POST",
                    "/premium-assets/v2/premium-assets/query",
                    auth_message=PREMIUM_AUTH_MESSAGE,
                    fallback="Wix Premium Assets 查询失败。",
                    json_body=self._premium_query_body(cursor),
                    extra_headers={"targetAccountId": runtime.account.account_id},
                )
                assets = payload.get("premiumAssets")
                if not isinstance(assets, list):
                    raise RegistrarError("Wix API 响应缺少 premiumAssets。")
                for item in assets:
                    if not isinstance(item, Mapping):
                        continue
                    domains_data = item.get("domainsData")
                    if not isinstance(domains_data, Mapping):
                        continue
                    key = _normalize_asset_domain(domains_data.get("domain"))
                    if key:
                        domains.add(key)
                paging = payload.get("pagingMetadata")
                paging_obj = paging if isinstance(paging, Mapping) else {}
                if paging_obj.get("hasNext") is not True:
                    break
                cursors = paging_obj.get("cursors")
                cursor_obj = cursors if isinstance(cursors, Mapping) else {}
                next_raw = cursor_obj.get("next")
                next_cursor = next_raw.strip() if isinstance(next_raw, str) else ""
                if not next_cursor or next_cursor in seen_cursors:
                    raise RegistrarError(
                        "Wix 域名资产分页游标缺失或重复，无法完整读取域名。"
                    )
                if pages >= MAX_ASSET_PAGES:
                    raise RegistrarError(
                        "Wix 域名资产超过 "
                        f"{MAX_ASSET_PAGES * PREMIUM_ASSETS_LIMIT} 条上限，"
                        "无法完整读取域名。"
                    )
                seen_cursors.add(next_cursor)
                cursor = next_cursor
            runtime.domains = domains
            return domains

    def _lookup_account(
        self, runtime: _Runtime, domain: str
    ) -> RegistrarDomain | None:
        domains = self._ensure_domains(runtime)
        key = normalize_domain_key(domain)
        if key not in domains:
            return None
        return RegistrarDomain(
            domain=key,
            account=runtime.name,
            nameservers=(),
            raw={"source": "premium-assets"},
            nameservers_known=False,
        )

    def find_domain(self, domain: str) -> RegistrarDomain | None:
        return lookup_cached(
            self._active,
            domain,
            self._lookup_account,
            self._cache,
        )

    @staticmethod
    def _echoed_nameservers_match(
        registered: Mapping[str, Any], domain: str, target: tuple[str, ...]
    ) -> bool:
        echoed_domain = registered.get("domain")
        if (
            isinstance(echoed_domain, str)
            and echoed_domain.strip()
            and normalize_domain_key(echoed_domain) != domain
        ):
            return False
        raw = registered.get("nameServers")
        if not isinstance(raw, list):
            return False
        echoed = normalize_nameservers(raw)
        if len(echoed) != len(target):
            return False
        return len(set(echoed)) == len(target) and set(echoed) == set(target)

    def update_nameservers(
        self,
        domain: str,
        nameservers: Sequence[str],
        *,
        account: str = "",
    ) -> RegistrarUpdateResult:
        target = validate_nameservers(
            nameservers, provider="Wix", limits=self.nameserver_limits
        )
        runtime = self._runtime(account)
        key = normalize_domain_key(domain)
        domains = self._ensure_domains(runtime)
        if key not in domains:
            raise RegistrarError("域名不在该 Wix 账号资产中。")
        body = {
            "registeredDomain": {"domain": key, "nameServers": list(target)},
            "fieldMask": "nameServers",
        }
        try:
            payload = self._request(
                runtime,
                "PATCH",
                f"/domains/v1/registered-domains/{quote(key, safe='')}",
                auth_message=DOMAINS_AUTH_MESSAGE,
                fallback=(
                    "Wix 拒绝了名称服务器更新；域名可能已停放、停用、过期或在转移中，"
                    "或名称服务器不合法。"
                ),
                json_body=body,
                read=False,
            )
        except RegistrarConnectionError as exc:
            return RegistrarUpdateResult(
                verified=False,
                message=(
                    f"Wix NS 更新请求结果未知（{exc}）；"
                    "当前无法通过 API 回读确认，请到 Wix 控制台或注册局参考核对后再重试。"
                ),
            )
        registered = payload.get("registeredDomain")
        if not isinstance(registered, Mapping):
            return RegistrarUpdateResult(
                verified=False, message=UNCONFIRMED_NAMESERVER_MESSAGE
            )
        if self._echoed_nameservers_match(registered, key, target):
            return RegistrarUpdateResult(
                verified=True,
                nameservers=target,
                message=ACCEPTED_NAMESERVER_MESSAGE,
            )
        raw = registered.get("nameServers")
        if isinstance(raw, list) and raw:
            echoed = normalize_nameservers(raw)
            if echoed:
                return RegistrarUpdateResult(
                    verified=False,
                    nameservers=echoed,
                    message=(
                        f"{MISMATCHED_NAMESERVER_MESSAGE}"
                        f"（回显：{list(echoed)}）"
                    ),
                )
        return RegistrarUpdateResult(
            verified=False, message=UNCONFIRMED_NAMESERVER_MESSAGE
        )

    def close(self) -> None:
        self._transport.close()


def create_provider(
    config_path: Path | None, account: str, *, proxy: str = ""
) -> WixProvider:
    if config_path is None:
        raise RegistrarConfigError("Wix 适配器缺少配置文件路径")
    records = load_config_records(config_path, label="Wix")
    accounts = _parse_accounts(records, config_path)
    return WixProvider(
        accounts, requested_account=account, proxy=proxy
    )
