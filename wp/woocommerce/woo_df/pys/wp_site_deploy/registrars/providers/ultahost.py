"""Ultahost 域名商适配器（域名归属查询与 NS 更新）。

凭据为单个 API Key（``x-api-key``），配置文件兼容 ``domain_accounts/ultahost.csv``
中的 ``account,password,api_key`` 列。

Ultahost 官方 API 不返回当前名称服务器，写后也无法回读：域名查询只用于确认归属
与取得域名 ID，返回 ``nameservers_known=False``；写入请求成功且响应回显的
``domainid`` 与 ``ns1..ns5`` 与目标一致时按成功处理（``verified=True``，结果记
``updated``）；只有请求异常、结果不明或响应回显不一致时记未确认。
"""

from __future__ import annotations

import os
import re
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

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
    proxy_from_env,
    retry_after_from_headers,
    safe_message,
    select_accounts,
)

PROVIDER_NAME = "ultahost"
CAPABILITIES = frozenset({"nameservers.update", "domains.lookup"})
DEFAULT_BASE_URL = "https://bill.ultahost.com/client-api/v1"
DEFAULT_REQUEST_INTERVAL = 1.0
PAGE_SIZE = 100
AUTH_MESSAGE = "Ultahost API Key 无效、只读或无权访问该资源。"
RATE_LIMIT_MESSAGE = "Ultahost API 限流（每个 API Key 每分钟 60 次），请稍后重试。"
CF_CHALLENGE_MESSAGE = (
    "Ultahost API 被 Cloudflare 挑战拦截；"
    "请配置 registrars.ultahost.proxy、--ultahost-proxy 或 ULTAHOST_PROXY，"
    "或改用可访问该 API 的网络后重试。"
)
ACCEPTED_NAMESERVER_MESSAGE = (
    "Ultahost API 已接受名称服务器更新请求（响应回显与目标一致；"
    "无回读接口，按成功处理）。"
)
MISMATCHED_NAMESERVER_MESSAGE = (
    "Ultahost API 返回成功，但响应回显与目标不一致，无法确认是否已提交目标名称服务器；"
    "请到 Ultahost 控制台核对。"
)


@dataclass(frozen=True)
class UltahostAccount:
    name: str
    api_key: str


@dataclass
class _Runtime:
    name: str
    account: UltahostAccount
    guard: RequestGuard
    domains_lock: threading.Lock = field(default_factory=threading.Lock)
    domains: dict[str, str] | None = None


def _parse_accounts(
    records: Sequence[Mapping[str, str]], config_path: Path
) -> list[UltahostAccount]:
    accounts: list[UltahostAccount] = []
    total = len(records)
    for index, record in enumerate(records, start=1):
        name = account_label(record, index=index, total=total, label="Ultahost")
        api_key = cell(
            record,
            "api_key",
            "apikey",
            "key",
            "api",
            "api_token",
            "apitoken",
            "token",
            "access_token",
        )
        if not api_key:
            raise RegistrarConfigError(
                f"Ultahost 配置账号 {name!r} 缺少 api_key：{config_path}"
            )
        accounts.append(UltahostAccount(name=name, api_key=api_key))
    return dedupe_accounts(accounts)


def default_config_candidates() -> list[Path]:
    return account_config_candidates("ultahost")


class UltahostProvider(RegistrarProvider):
    name = PROVIDER_NAME
    capabilities = CAPABILITIES
    nameserver_limits = (2, 5)

    def __init__(
        self,
        accounts: Sequence[UltahostAccount],
        *,
        requested_account: str = "",
        transport: HttpSender | None = None,
        request_interval: float = DEFAULT_REQUEST_INTERVAL,
        base_url: str | None = None,
        proxy: str = "",
    ) -> None:
        if not accounts:
            raise RegistrarConfigError("Ultahost 配置中没有可用账号")
        self._accounts = list(dedupe_accounts(accounts))
        self._runtimes = [
            _Runtime(account.name, account, RequestGuard(request_interval))
            for account in self._accounts
        ]
        self._active = select_accounts(
            self._runtimes, requested_account, label="Ultahost"
        )
        self._explicit_proxy = proxy_mapping_from_url(
            proxy, label="Ultahost 代理"
        ) if str(proxy or "").strip() else None
        self._transport: HttpSender = transport or HttpTransport()
        self._cache = DomainCache()
        self._request_interval = max(0.0, float(request_interval))
        self._base_url = (
            base_url
            if base_url is not None
            else os.environ.get("ULTAHOST_API_BASE", DEFAULT_BASE_URL)
        ).rstrip("/")

    def describe(self) -> str:
        return (
            f"ultahost[账号={len(self._active)}/{len(self._runtimes)}，"
            f"间隔={self._request_interval:.2f}s，无回读]"
        )

    def _runtime(self, account: str = "") -> _Runtime:
        wanted = str(account or "").strip()
        if wanted:
            for runtime in self._runtimes:
                if runtime.name == wanted:
                    return runtime
            raise RegistrarError(f"Ultahost 配置中不存在账号 {wanted!r}")
        return self._active[0]

    def _is_cloudflare_challenge(self, result: HttpResult) -> bool:
        if result.status not in (403, 503):
            return False
        mitigated = result.headers.get("cf-mitigated", "").lower()
        if "challenge" in mitigated:
            return True
        content_type = result.headers.get("content-type", "").lower()
        if "text/html" not in content_type:
            return False
        text = result.text
        return bool(
            re.search(r"<title>\s*Just a moment\.\.\.", text, re.IGNORECASE)
            or "challenges.cloudflare.com" in text
            or "cf-chl" in text
        )

    def _status_error(
        self,
        runtime: _Runtime,
        status: int,
        body: Mapping[str, Any],
        fallback: str,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> RegistrarError:
        api_key = runtime.account.api_key
        detail = safe_message(
            body,
            fallback,
            secrets=(api_key,),
            keys=("message", "error", "detail"),
        )
        if status in (401, 403):
            return RegistrarAuthError(AUTH_MESSAGE)
        if status == 404:
            return RegistrarError("域名不存在或不属于该 Ultahost 账号。")
        if status == 429:
            raw_retry = body.get("retry_after")
            retry_after: float | None = None
            if isinstance(raw_retry, (int, float)) and raw_retry >= 0:
                retry_after = float(raw_retry)
            else:
                retry_after = retry_after_from_headers(headers)
            if retry_after is not None:
                return RegistrarRateLimitError(
                    f"Ultahost API 限流（每个 API Key 每分钟 60 次），"
                    f"请约 {int(retry_after)} 秒后重试。",
                    retry_after=retry_after,
                )
            return RegistrarRateLimitError(RATE_LIMIT_MESSAGE)
        if status >= 500:
            return RegistrarConnectionError(detail)
        if status >= 400:
            return RegistrarError(detail)
        return RegistrarError(detail)

    def _request(
        self,
        runtime: _Runtime,
        method: str,
        *,
        params: Mapping[str, Any] | None = None,
        json_body: Mapping[str, Any] | None = None,
        fallback: str = "Ultahost API 请求失败。",
    ) -> Mapping[str, Any]:
        api_key = runtime.account.api_key
        headers = {"x-api-key": api_key}
        if json_body is not None:
            headers["Content-Type"] = "application/json"
        is_read = method.upper() in {"GET", "HEAD"}

        def attempt() -> Mapping[str, Any]:
            proxies = (
                self._explicit_proxy
                if self._explicit_proxy is not None
                else proxy_from_env("ULTAHOST_PROXY")
            )
            result = self._transport.request(
                method,
                self._base_url,
                headers=headers,
                params=params,
                json_body=json_body,
                proxies=proxies,
            )
            if self._is_cloudflare_challenge(result):
                raise RegistrarConnectionError(CF_CHALLENGE_MESSAGE, retryable=False)
            body: Mapping[str, Any] = (
                result.data if isinstance(result.data, Mapping) else {}
            )
            api_status: int | None = None
            raw_status = body.get("status")
            if isinstance(raw_status, (int, float)) or (
                isinstance(raw_status, str) and raw_status.strip().isdigit()
            ):
                api_status = int(raw_status)
            effective_status = result.status if result.status >= 400 else api_status
            if effective_status is not None and effective_status != 200:
                raise self._status_error(
                    runtime,
                    effective_status,
                    body,
                    fallback,
                    headers=result.headers,
                )
            if result.status >= 400:
                raise self._status_error(
                    runtime, result.status, body, fallback, headers=result.headers
                )
            if not isinstance(result.data, Mapping):
                text = result.text.lstrip()
                if text.startswith("<"):
                    raise RegistrarConnectionError(
                        "Ultahost API 返回了 HTML 响应，可能需要配置 "
                        "registrars.ultahost.proxy、--ultahost-proxy 或 ULTAHOST_PROXY。",
                        retryable=False,
                    )
                raise RegistrarError("Ultahost API 返回了无法解析的响应。")
            return body

        if is_read:
            return guarded_read(runtime, attempt)
        return guarded_call(runtime, attempt)

    def _ensure_domains(self, runtime: _Runtime) -> dict[str, str]:
        existing = runtime.domains
        if existing is not None:
            return existing
        with runtime.domains_lock:
            if runtime.domains is not None:
                return runtime.domains
            domains: dict[str, str] = {}
            offset = 0
            collected = 0
            total_records: int | None = None
            while True:
                body = self._request(
                    runtime,
                    "GET",
                    params={
                        "action": "get_domains",
                        "limit": str(PAGE_SIZE),
                        "offset": str(offset),
                    },
                    fallback="Ultahost 域名列表请求失败。",
                )
                data = body.get("data")
                if not isinstance(data, list):
                    raise RegistrarError("Ultahost API 响应缺少域名列表。")
                meta_raw = body.get("meta")
                meta: Mapping[str, Any] = (
                    meta_raw if isinstance(meta_raw, Mapping) else {}
                )
                page_items = [item for item in data if isinstance(item, Mapping)]
                for item in page_items:
                    raw_name = item.get("domain")
                    name = (
                        normalize_domain_key(raw_name)
                        if isinstance(raw_name, str)
                        else ""
                    )
                    raw_id = item.get("id")
                    try:
                        domain_id = int(str(raw_id).strip())
                    except (TypeError, ValueError):
                        domain_id = 0
                    if name and domain_id > 0:
                        domains[name] = str(domain_id)
                collected += len(page_items)
                raw_total = meta.get("total_records")
                if isinstance(raw_total, (int, float)):
                    total_records = int(raw_total)
                if not page_items:
                    break
                if total_records is not None and collected >= total_records:
                    break
                if meta.get("has_more") is False:
                    break
                raw_next = meta.get("next_offset")
                next_offset = (
                    int(raw_next)
                    if isinstance(raw_next, (int, float))
                    else offset + len(page_items)
                )
                if next_offset <= offset:
                    break
                offset = next_offset
            runtime.domains = domains
            return domains

    def _lookup_account(
        self, runtime: _Runtime, domain: str
    ) -> RegistrarDomain | None:
        domains = self._ensure_domains(runtime)
        key = normalize_domain_key(domain)
        domain_id = domains.get(key)
        if domain_id is None:
            return None
        return RegistrarDomain(
            domain=key,
            account=runtime.name,
            nameservers=(),
            raw={"id": domain_id},
            nameservers_known=False,
        )

    def find_domain(self, domain: str) -> RegistrarDomain | None:
        return lookup_cached(
            self._active,
            domain,
            self._lookup_account,
            self._cache,
        )

    def _echoed_nameservers_match(
        self,
        data: Any,
        domain_id: str,
        target: tuple[str, ...],
    ) -> bool:
        if not isinstance(data, Mapping):
            return False
        if str(data.get("domainid", "")).strip() != domain_id:
            return False
        echoed: list[str] = []
        for index in range(1, 6):
            value = data.get(f"ns{index}")
            if value is None or value == "":
                continue
            if not isinstance(value, str):
                return False
            normalized = normalize_nameservers([value])
            if not normalized:
                return False
            echoed.append(normalized[0])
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
            nameservers, provider="Ultahost", limits=self.nameserver_limits
        )
        runtime = self._runtime(account)
        key = normalize_domain_key(domain)
        domains = self._ensure_domains(runtime)
        domain_id = domains.get(key)
        if domain_id is None:
            raise RegistrarError("域名不在该 Ultahost 账号中。")
        body: dict[str, Any] = {
            "action": "update_nameservers",
            "domainid": int(domain_id) if domain_id.isdigit() else domain_id,
        }
        for index, host in enumerate(target, start=1):
            body[f"ns{index}"] = host
        try:
            response = self._request(
                runtime,
                "POST",
                json_body=body,
                fallback="Ultahost 拒绝了名称服务器更新；请检查域名状态与名称服务器。",
            )
        except RegistrarConnectionError as exc:
            return RegistrarUpdateResult(
                verified=False,
                message=(
                    f"Ultahost NS 更新请求结果未知（{exc}）；"
                    "API 无回读接口，请到 Ultahost 控制台核对后再重试。"
                ),
            )
        data = response.get("data")
        if self._echoed_nameservers_match(data, domain_id, target):
            return RegistrarUpdateResult(
                verified=True, message=ACCEPTED_NAMESERVER_MESSAGE
            )
        return RegistrarUpdateResult(
            verified=False, message=MISMATCHED_NAMESERVER_MESSAGE
        )

    def close(self) -> None:
        self._transport.close()


def create_provider(
    config_path: Path | None, account: str, *, proxy: str = ""
) -> UltahostProvider:
    if config_path is None:
        raise RegistrarConfigError("Ultahost 适配器缺少配置文件路径")
    records = load_config_records(config_path, label="Ultahost")
    accounts = _parse_accounts(records, config_path)
    return UltahostProvider(
        accounts, requested_account=account, proxy=proxy
    )
