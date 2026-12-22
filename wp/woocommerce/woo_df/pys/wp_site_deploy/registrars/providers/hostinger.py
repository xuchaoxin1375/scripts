"""Hostinger 域名商适配器（NS 读取、更新与回读）。

凭据为单个 API Token（Bearer），配置文件兼容 ``domain_accounts/hostiginer.csv``
中的 ``account,password,api_token`` 列。批量建站只读取域名归属、当前 NS 与更新 NS，
不调用购买、续费或 DNS 记录接口。
"""

from __future__ import annotations

import os
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

from ...paths import deploy_configs_dir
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

PROVIDER_NAME = "hostinger"
CAPABILITIES = frozenset(
    {"nameservers.read", "nameservers.update", "domains.lookup"}
)
DEFAULT_BASE_URL = "https://developers.hostinger.com"
DEFAULT_REQUEST_INTERVAL = 0.8
API_LIMIT_MESSAGE = "Hostinger API 限流（每分钟 90 次），请稍后重试。"
AUTH_MESSAGE = "Hostinger API Token 无效或缺少 Domains 权限。"


@dataclass(frozen=True)
class HostingerAccount:
    name: str
    token: str


@dataclass
class _Runtime:
    name: str
    account: HostingerAccount
    guard: RequestGuard
    domains_lock: threading.Lock = field(default_factory=threading.Lock)
    domains: set[str] | None = None


def _parse_accounts(
    records: Sequence[Mapping[str, str]], config_path: Path
) -> list[HostingerAccount]:
    accounts: list[HostingerAccount] = []
    total = len(records)
    for index, record in enumerate(records, start=1):
        name = account_label(record, index=index, total=total, label="Hostinger")
        token = cell(
            record,
            "api_token",
            "apitoken",
            "token",
            "access_token",
            "api_key",
            "apikey",
            "key",
        )
        if not token:
            raise RegistrarConfigError(
                f"Hostinger 配置账号 {name!r} 缺少 api_token：{config_path}"
            )
        accounts.append(HostingerAccount(name=name, token=token))
    return dedupe_accounts(accounts)


def default_config_candidates() -> list[Path]:
    candidates = account_config_candidates("hostinger", aliases=("hostiginer",))
    base = deploy_configs_dir()
    legacy = base / "hostiginer.csv"
    if legacy not in candidates:
        candidates.insert(1, legacy)
    return candidates


class HostingerProvider(RegistrarProvider):
    name = PROVIDER_NAME
    capabilities = CAPABILITIES
    nameserver_limits = (2, 4)

    def __init__(
        self,
        accounts: Sequence[HostingerAccount],
        *,
        requested_account: str = "",
        transport: HttpSender | None = None,
        request_interval: float = DEFAULT_REQUEST_INTERVAL,
        base_url: str | None = None,
        proxy: str = "",
    ) -> None:
        if not accounts:
            raise RegistrarConfigError("Hostinger 配置中没有可用账号")
        self._accounts = list(dedupe_accounts(accounts))
        self._runtimes = [
            _Runtime(account.name, account, RequestGuard(request_interval))
            for account in self._accounts
        ]
        self._active = select_accounts(
            self._runtimes, requested_account, label="Hostinger"
        )
        self._transport: HttpSender = transport or HttpTransport(
            proxies=proxy_mapping_from_url(proxy, label="Hostinger 代理")
        )
        self._cache = DomainCache()
        self._request_interval = max(0.0, float(request_interval))
        self._base_url = (
            base_url
            if base_url is not None
            else os.environ.get("HOSTINGER_API_BASE", DEFAULT_BASE_URL)
        ).rstrip("/")

    def describe(self) -> str:
        return (
            f"hostinger[账号={len(self._active)}/{len(self._runtimes)}，"
            f"间隔={self._request_interval:.2f}s]"
        )

    def _runtime(self, account: str = "") -> _Runtime:
        wanted = str(account or "").strip()
        if wanted:
            for runtime in self._runtimes:
                if runtime.name == wanted:
                    return runtime
            raise RegistrarError(f"Hostinger 配置中不存在账号 {wanted!r}")
        return self._active[0]

    def _call(
        self,
        runtime: _Runtime,
        method: str,
        path: str,
        *,
        json_body: Any = None,
    ) -> Any:
        headers = {"Authorization": f"Bearer {runtime.account.token}"}
        is_read = method.upper() in {"GET", "HEAD"}

        def attempt() -> Any:
            result = self._transport.request(
                method,
                f"{self._base_url}{path}",
                headers=headers,
                json_body=json_body,
            )
            if result.status == 429:
                raise RegistrarRateLimitError(
                    API_LIMIT_MESSAGE,
                    retry_after=retry_after_from_headers(result.headers),
                )
            if result.status in (401, 403):
                raise RegistrarAuthError(AUTH_MESSAGE)
            if result.status >= 500:
                raise RegistrarConnectionError(
                    f"Hostinger API 服务暂时不可用（HTTP {result.status}）。"
                )
            return result

        if is_read:
            return guarded_read(runtime, attempt)
        return guarded_call(runtime, attempt)

    def _result_error(
        self, runtime: _Runtime, result: Any, fallback: str
    ) -> RegistrarError:
        message = safe_message(
            result.data, fallback, secrets=(runtime.account.token,)
        )
        if result.status >= 500:
            return RegistrarConnectionError(message)
        return RegistrarError(message)

    def _ensure_domains(self, runtime: _Runtime) -> set[str]:
        existing = runtime.domains
        if existing is not None:
            return existing
        with runtime.domains_lock:
            if runtime.domains is not None:
                return runtime.domains
            result = self._call(runtime, "GET", "/api/domains/v1/portfolio")
            if result.status != 200:
                raise self._result_error(
                    runtime,
                    result,
                    f"Hostinger 域名列表查询失败（HTTP {result.status}）。",
                )
            data = result.data
            if isinstance(data, Mapping):
                data = data.get("domains") or data.get("items") or []
            if not isinstance(data, list):
                raise RegistrarError("Hostinger API 返回了无法解析的域名列表。")
            domains = {
                normalize_domain_key(str(item.get("domain") or ""))
                for item in data
                if isinstance(item, Mapping) and item.get("domain")
            }
            runtime.domains = domains
            return domains

    def _nameservers_from_detail(self, data: Mapping[str, Any]) -> tuple[str, ...]:
        raw = data.get("name_servers")
        if isinstance(raw, Mapping):
            ordered = [
                raw.get(key)
                for key in ("ns1", "ns2", "ns3", "ns4", "ns5", "ns6")
                if isinstance(raw.get(key), str) and str(raw.get(key)).strip()
            ]
            if not ordered:
                ordered = [
                    value for value in raw.values() if isinstance(value, str)
                ]
            return normalize_nameservers(ordered)
        return normalize_nameservers(raw)

    def _lookup_account(
        self, runtime: _Runtime, domain: str
    ) -> RegistrarDomain | None:
        domains = self._ensure_domains(runtime)
        if normalize_domain_key(domain) not in domains:
            return None
        result = self._call(
            runtime,
            "GET",
            f"/api/domains/v1/portfolio/{quote(domain, safe='')}",
        )
        if result.status == 404:
            return None
        if result.status != 200:
            raise self._result_error(
                runtime,
                result,
                f"Hostinger 查询域名失败（HTTP {result.status}）。",
            )
        if not isinstance(result.data, Mapping):
            raise RegistrarError("Hostinger API 返回了无法解析的响应。")
        return RegistrarDomain(
            domain=domain,
            account=runtime.name,
            nameservers=self._nameservers_from_detail(result.data),
            raw={"status": result.data.get("status")},
        )

    def find_domain(self, domain: str) -> RegistrarDomain | None:
        return lookup_cached(
            self._active,
            domain,
            self._lookup_account,
            self._cache,
        )

    def _readback(
        self, runtime: _Runtime, domain: str, target: tuple[str, ...]
    ) -> RegistrarUpdateResult:
        try:
            info = self._lookup_account(runtime, domain)
        except RegistrarError as exc:
            self._cache.pop(domain)
            return RegistrarUpdateResult(
                verified=False,
                message=f"Hostinger 写入请求已成功，但回读失败：{exc}",
            )
        if info is None:
            self._cache.pop(domain)
            return RegistrarUpdateResult(
                verified=False,
                message="Hostinger 写入请求已成功，但回读不到该域名，无法确认是否生效。",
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
            message=f"Hostinger 回读 NS 与目标不一致：{list(current)}",
        )

    def update_nameservers(
        self,
        domain: str,
        nameservers: Sequence[str],
        *,
        account: str = "",
    ) -> RegistrarUpdateResult:
        target = validate_nameservers(
            nameservers, provider="Hostinger", limits=self.nameserver_limits
        )
        runtime = self._runtime(account)
        body = {
            "ns1": target[0],
            "ns2": target[1],
            **({"ns3": target[2]} if len(target) > 2 else {}),
            **({"ns4": target[3]} if len(target) > 3 else {}),
        }
        try:
            result = self._call(
                runtime,
                "PUT",
                f"/api/domains/v1/portfolio/{quote(domain, safe='')}/nameservers",
                json_body=body,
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
                    "Hostinger 写入请求结果未知（"
                    f"{exc}）；写后回读未确认目标 NS"
                    f"（{readback.message or '回读结果与目标不一致'}），请核对后重试。"
                ),
            )
        if result.status == 422:
            readback = self._readback(runtime, domain, target)
            if readback.verified:
                return RegistrarUpdateResult(
                    verified=True,
                    nameservers=readback.nameservers,
                    message="Hostinger 返回 422，但写后回读确认 NS 已与目标一致。",
                )
            raise self._result_error(
                runtime, result, "Hostinger 拒绝了名称服务器更新。"
            )
        if result.status not in (200, 201, 204):
            raise self._result_error(
                runtime,
                result,
                f"Hostinger 更新 NS 失败（HTTP {result.status}）。",
            )
        return self._readback(runtime, domain, target)

    def close(self) -> None:
        self._transport.close()


def create_provider(
    config_path: Path | None, account: str, *, proxy: str = ""
) -> HostingerProvider:
    if config_path is None:
        raise RegistrarConfigError("Hostinger 适配器缺少配置文件路径")
    records = load_config_records(config_path, label="Hostinger")
    accounts = _parse_accounts(records, config_path)
    return HostingerProvider(
        accounts, requested_account=account, proxy=proxy
    )
