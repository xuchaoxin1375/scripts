"""NameSilo 域名商适配器（NS 读取、更新与回读）。

凭据为单个 API Key，配置文件兼容 ``domain_accounts/namesilo.csv`` 中的
``account,password,api_key`` 列。自动化请求统一走 ``/apibatch``，按官方建议
默认每 1 秒最多发出 1 次请求；错误消息不拼接带 key 的 URL。
"""

from __future__ import annotations

import logging
import os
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
    retry_after_from_headers,
    safe_message,
    select_accounts,
)

PROVIDER_NAME = "namesilo"
CAPABILITIES = frozenset(
    {"nameservers.read", "nameservers.update", "domains.lookup"}
)
DEFAULT_BASE_URL = "https://www.namesilo.com/apibatch"
DEFAULT_REQUEST_INTERVAL = 1.0
SERVICE_FAILURE_THRESHOLD = 5
SERVICE_CIRCUIT_OPEN_MESSAGE = (
    "NameSilo API 连续出现 5xx/超时，已熔断本次运行；恢复后重跑即可继续。"
)
AUTH_MESSAGE = "NameSilo API Key 无效或已失效。"
RATE_LIMIT_MESSAGE = "NameSilo API 触发限流，请稍后重试。"
BATCH_POLICY_NOTE = "自动化请求必须使用 /apibatch。"
_LOGGER = logging.getLogger("wp_site_deploy.registrars")


@dataclass(frozen=True)
class NamesiloAccount:
    name: str
    api_key: str


@dataclass
class _Runtime:
    name: str
    account: NamesiloAccount
    guard: RequestGuard
    domains_lock: threading.Lock = field(default_factory=threading.Lock)
    domains: set[str] | None = None


def _parse_accounts(
    records: Sequence[Mapping[str, str]], config_path: Path
) -> list[NamesiloAccount]:
    accounts: list[NamesiloAccount] = []
    total = len(records)
    for index, record in enumerate(records, start=1):
        name = account_label(record, index=index, total=total, label="NameSilo")
        api_key = cell(
            record,
            "api_key",
            "apikey",
            "key",
            "api",
            "api_token",
            "apitoken",
            "token",
        )
        if not api_key:
            raise RegistrarConfigError(
                f"NameSilo 配置账号 {name!r} 缺少 api_key：{config_path}"
            )
        accounts.append(NamesiloAccount(name=name, api_key=api_key))
    return dedupe_accounts(accounts)


def default_config_candidates() -> list[Path]:
    return account_config_candidates("namesilo")


class NamesiloProvider(RegistrarProvider):
    name = PROVIDER_NAME
    capabilities = CAPABILITIES
    nameserver_limits = (2, 13)

    def __init__(
        self,
        accounts: Sequence[NamesiloAccount],
        *,
        requested_account: str = "",
        transport: HttpSender | None = None,
        request_interval: float = DEFAULT_REQUEST_INTERVAL,
        base_url: str | None = None,
        proxy: str = "",
        service_failure_threshold: int = SERVICE_FAILURE_THRESHOLD,
    ) -> None:
        if not accounts:
            raise RegistrarConfigError("NameSilo 配置中没有可用账号")
        self._accounts = list(dedupe_accounts(accounts))
        # NameSilo 官方建议按 IP 限制约每秒 1 次请求：多账号共享节流状态，
        # 但认证/限流熔断仍按账号独立，避免一个账号失败阻断其他账号。
        shared_throttle = RequestGuard(request_interval)
        self._runtimes = [
            _Runtime(
                account.name,
                account,
                RequestGuard(request_interval, throttle=shared_throttle),
            )
            for account in self._accounts
        ]
        self._active = select_accounts(
            self._runtimes, requested_account, label="NameSilo"
        )
        self._transport: HttpSender = transport or HttpTransport(
            proxies=proxy_mapping_from_url(proxy, label="NameSilo 代理")
        )
        self._cache = DomainCache()
        self._request_interval = max(0.0, float(request_interval))
        self._base_url = (
            base_url
            if base_url is not None
            else os.environ.get("NAMESILO_API_BASE", DEFAULT_BASE_URL)
        ).rstrip("/")
        self._service_failure_threshold = max(1, int(service_failure_threshold))
        self._service_lock = threading.Lock()
        self._service_failures = 0
        self._service_circuit_open = False

    def _ensure_service_available(self) -> None:
        if self._service_circuit_open:
            raise RegistrarConnectionError(
                SERVICE_CIRCUIT_OPEN_MESSAGE, retryable=False
            )

    def _record_service_failure(self) -> None:
        opened = False
        with self._service_lock:
            if self._service_circuit_open:
                return
            self._service_failures += 1
            if self._service_failures >= self._service_failure_threshold:
                self._service_circuit_open = True
                opened = True
        if opened:
            _LOGGER.warning(
                "NameSilo API 连续 %d 次出现 5xx/超时，已熔断本次运行",
                self._service_failure_threshold,
            )

    def _record_service_success(self) -> None:
        with self._service_lock:
            if not self._service_circuit_open:
                self._service_failures = 0

    def describe(self) -> str:
        return (
            f"namesilo[账号={len(self._active)}/{len(self._runtimes)}，"
            f"间隔={self._request_interval:.2f}s/共享节流]"
        )

    def _runtime(self, account: str = "") -> _Runtime:
        wanted = str(account or "").strip()
        if wanted:
            for runtime in self._runtimes:
                if runtime.name == wanted:
                    return runtime
            raise RegistrarError(f"NameSilo 配置中不存在账号 {wanted!r}")
        return self._active[0]

    def _call(
        self,
        runtime: _Runtime,
        operation: str,
        params: Mapping[str, Any] | None = None,
        *,
        not_found_none: bool = False,
        idempotent_read: bool = True,
    ) -> Mapping[str, Any] | None:
        api_key = runtime.account.api_key
        query: dict[str, Any] = {
            "version": "1",
            "type": "json",
            "key": api_key,
        }
        if params:
            query.update(params)
        url = f"{self._base_url}/{operation}"

        def attempt() -> Mapping[str, Any] | None:
            self._ensure_service_available()
            try:
                result = self._transport.request("GET", url, params=query)
            except RegistrarConnectionError:
                self._record_service_failure()
                raise
            if result.status == 429:
                raise RegistrarRateLimitError(
                    RATE_LIMIT_MESSAGE,
                    retry_after=retry_after_from_headers(result.headers),
                )
            if result.status in (401, 403):
                raise RegistrarAuthError(AUTH_MESSAGE)
            if result.status >= 500:
                self._record_service_failure()
                raise RegistrarConnectionError(
                    f"NameSilo API 服务暂时不可用（HTTP {result.status}）。"
                )
            self._record_service_success()
            data = result.data
            reply = data.get("reply") if isinstance(data, Mapping) else None
            if not isinstance(reply, Mapping):
                raise RegistrarError("NameSilo API 返回了无法解析的响应。")
            try:
                code = int(str(reply.get("code", "")).strip())
            except (TypeError, ValueError) as exc:
                raise RegistrarError(
                    "NameSilo API 响应缺少有效的 reply.code。"
                ) from exc
            detail = safe_message(
                reply, "", secrets=(api_key,), keys=("detail",)
            )
            if code == 300:
                if result.status >= 400:
                    raise RegistrarError(
                        f"NameSilo API 返回 {result.status}，但业务码为 300。"
                    )
                return reply
            if code == 110:
                raise RegistrarAuthError(AUTH_MESSAGE)
            if code == 200:
                if not_found_none:
                    return None
                raise RegistrarError(
                    detail or "域名未激活，或不属于该 NameSilo 账号。"
                )
            if code == 108:
                raise RegistrarError(
                    detail or "NameSilo API 缺少必要参数。"
                )
            raise RegistrarError(
                detail or f"NameSilo API 返回业务码 {code}。{BATCH_POLICY_NOTE}"
            )

        if idempotent_read:
            return guarded_read(runtime, attempt)
        return guarded_call(runtime, attempt)

    def _ensure_domains(self, runtime: _Runtime) -> set[str]:
        existing = runtime.domains
        if existing is not None:
            return existing
        with runtime.domains_lock:
            if runtime.domains is not None:
                return runtime.domains
            domains: set[str] = set()
            page = 1
            collected = 0
            while True:
                reply = self._call(
                    runtime,
                    "listDomains",
                    {"pageSize": "1000", "page": str(page)},
                )
                if not isinstance(reply, Mapping):
                    raise RegistrarError("NameSilo 域名列表响应无法解析。")
                items = reply.get("domains") or []
                if not isinstance(items, list):
                    raise RegistrarError("NameSilo 域名列表响应无法解析。")
                if not items:
                    break
                for item in items:
                    if isinstance(item, Mapping) and item.get("domain"):
                        domains.add(normalize_domain_key(str(item["domain"])))
                    elif isinstance(item, str) and item.strip():
                        domains.add(normalize_domain_key(item))
                collected += len(items)
                pager = reply.get("pager")
                total: int | None = None
                if isinstance(pager, Mapping):
                    raw_total = pager.get("total")
                    if isinstance(raw_total, (int, float, str)):
                        try:
                            total = int(str(raw_total).strip())
                        except ValueError:
                            total = None
                if total is not None and collected >= total:
                    break
                if len(items) < 1000 and total is None:
                    break
                page += 1
            runtime.domains = domains
            return domains

    def _lookup_account(
        self, runtime: _Runtime, domain: str
    ) -> RegistrarDomain | None:
        domains = self._ensure_domains(runtime)
        if normalize_domain_key(domain) not in domains:
            return None
        reply = self._call(
            runtime,
            "getDomainInfo",
            {"domain": domain},
            not_found_none=True,
        )
        if reply is None:
            return None
        return RegistrarDomain(
            domain=domain,
            account=runtime.name,
            nameservers=normalize_nameservers(reply.get("nameservers")),
            raw={"status": reply.get("status")},
        )

    def _lookup_direct(
        self, runtime: _Runtime, domain: str
    ) -> RegistrarDomain | None:
        """按账号直接查询域名信息，不先拉取该账号的完整域名列表。"""
        reply = self._call(
            runtime,
            "getDomainInfo",
            {"domain": domain},
            not_found_none=True,
        )
        if reply is None:
            return None
        return RegistrarDomain(
            domain=domain,
            account=runtime.name,
            nameservers=normalize_nameservers(reply.get("nameservers")),
            raw={"status": reply.get("status")},
        )

    def _runtime_for_hint(self, account_hint: str) -> _Runtime | None:
        wanted = str(account_hint or "").strip().casefold()
        if not wanted:
            return None
        for runtime in self._active:
            if runtime.name.strip().casefold() == wanted:
                return runtime
        return None

    def find_domain(self, domain: str) -> RegistrarDomain | None:
        return lookup_cached(
            self._active,
            domain,
            self._lookup_account,
            self._cache,
        )

    def find_domain_with_account_hint(
        self, domain: str, account_hint: str
    ) -> RegistrarDomain | None:
        """优先按主表账号参考直接查询，避免扫描全部账号的域名列表。"""
        runtime = self._runtime_for_hint(account_hint)
        if runtime is None:
            return self.find_domain(domain)
        key = normalize_domain_key(domain)
        hit, cached = self._cache.get(key)
        if hit:
            return cached
        info = self._lookup_direct(runtime, key)
        if info is None:
            return self.find_domain(domain)
        self._cache.set(key, info)
        return info

    def _readback(
        self, runtime: _Runtime, domain: str, target: tuple[str, ...]
    ) -> RegistrarUpdateResult:
        try:
            info = self._lookup_account(runtime, domain)
        except RegistrarError as exc:
            self._cache.pop(domain)
            return RegistrarUpdateResult(
                verified=False,
                message=f"NameSilo 写入请求已成功，但回读失败：{exc}",
            )
        if info is None:
            self._cache.pop(domain)
            return RegistrarUpdateResult(
                verified=False,
                message="NameSilo 写入请求已成功，但回读不到该域名，无法确认是否生效。",
            )
        current = normalize_nameservers(info.nameservers)
        if set(current) == set(target):
            self._cache.set(
                domain,
                RegistrarDomain(
                    domain=domain,
                    account=runtime.name,
                    nameservers=current,
                    nameservers_known=True,
                ),
            )
            return RegistrarUpdateResult(verified=True, nameservers=current)
        self._cache.pop(domain)
        return RegistrarUpdateResult(
            verified=False,
            nameservers=current,
            message=f"NameSilo 回读 NS 与目标不一致：{list(current)}",
        )

    def update_nameservers(
        self,
        domain: str,
        nameservers: Sequence[str],
        *,
        account: str = "",
    ) -> RegistrarUpdateResult:
        target = validate_nameservers(
            nameservers, provider="NameSilo", limits=self.nameserver_limits
        )
        runtime = self._runtime(account)
        params: dict[str, str] = {"domain": domain}
        for index, host in enumerate(target, start=1):
            params[f"ns{index}"] = host
        try:
            self._call(
                runtime,
                "changeNameServers",
                params,
                idempotent_read=False,
            )
        except RegistrarConnectionError as exc:
            readback = self._readback(runtime, domain, target)
            if readback.verified:
                return RegistrarUpdateResult(
                    verified=True,
                    nameservers=readback.nameservers,
                    message="写入响应异常，但写后回读已确认 NS 与目标一致。",
                )
            return RegistrarUpdateResult(
                verified=False,
                nameservers=readback.nameservers,
                message=(
                    "NameSilo 写入请求结果未知（"
                    f"{exc}）；写后回读未确认目标 NS"
                    f"（{readback.message or '回读结果与目标不一致'}），请核对后重试。"
                ),
            )
        return self._readback(runtime, domain, target)

    def close(self) -> None:
        self._transport.close()


def create_provider(
    config_path: Path | None, account: str, *, proxy: str = ""
) -> NamesiloProvider:
    if config_path is None:
        raise RegistrarConfigError("NameSilo 适配器缺少配置文件路径")
    records = load_config_records(config_path, label="NameSilo")
    accounts = _parse_accounts(records, config_path)
    return NamesiloProvider(
        accounts, requested_account=account, proxy=proxy
    )
