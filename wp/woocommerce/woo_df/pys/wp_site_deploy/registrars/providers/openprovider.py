"""OpenProvider 域名商适配器（NS 读取、更新与回读）。

凭据支持用户名/密码登录换取 48 小时 Token（进程内缓存），或直接填写 API Token。
配置文件兼容 ``domain_accounts/openprovider.csv`` 中的 ``account,password,endpoint``
列；``endpoint`` 仅允许 OpenProvider 生产与沙箱 API 主机。

域名查询会按账号分页拉取一次列表并缓存域名 ID 与当前 NS；更新通过
``PUT /v1/domains/{id}`` 提交 ``name_servers``，若域名使用 ``ns_group`` 则同时发送
``ns_group: ""`` 清空分组，然后回读详情确认。

DNSSEC 当前仅支持读取实时状态与关闭（不支持重新开启）：先读取详情判断
``is_dnssec_enabled`` / ``dnssec``，已关闭时不发写请求；需要关闭时提交
``{is_dnssec_enabled: false, dnssec_keys: []}`` 并再次读取详情确认。
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from ..base import (
    RegistrarAuthError,
    RegistrarConfigError,
    RegistrarConnectionError,
    RegistrarDnssecResult,
    RegistrarDnssecSnapshot,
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
    retry_after_from_headers,
    safe_message,
    select_accounts,
)

PROVIDER_NAME = "openprovider"
CAPABILITIES = frozenset(
    {
        "nameservers.read",
        "nameservers.update",
        "domains.lookup",
        "dnssec.read",
        "dnssec.disable",
    }
)
DEFAULT_BASE_URL = "https://api.openprovider.eu/v1"
ALLOWED_ENDPOINT_HOSTS = {"api.openprovider.eu", "api.sandbox.openprovider.nl"}
DEFAULT_REQUEST_INTERVAL = 0.5
TOKEN_TTL_SECONDS = 47 * 60 * 60
PAGE_SIZE = 100
AUTH_MESSAGE = "OpenProvider 凭据无效或权限不足（API 未开启、IP 白名单或账号权限限制）。"
RATE_LIMIT_MESSAGE = "OpenProvider API 触发限流，请稍后重试。"
LOGIN_AUTH_MESSAGE = "OpenProvider 用户名/密码或 Token 无效，或 API 登录被拒绝。"


@dataclass(frozen=True)
class OpenProviderAccount:
    name: str
    username: str
    password: str
    token: str
    endpoint: str


@dataclass(frozen=True)
class _DomainRef:
    name: str
    id: str
    nameservers: tuple[str, ...]
    ns_group: str = ""


@dataclass
class _Runtime:
    name: str
    account: OpenProviderAccount
    guard: RequestGuard
    auth_lock: threading.Lock = field(default_factory=threading.Lock)
    domains_lock: threading.Lock = field(default_factory=threading.Lock)
    token: str = ""
    token_expires_at: float = 0.0
    domains: dict[str, _DomainRef] | None = None


class _ReauthRequired(Exception):
    pass


def _dnssec_snapshot(item: Mapping[str, Any]) -> RegistrarDnssecSnapshot:
    """解析 OpenProvider 详情中的 DNSSEC 字段，规则与 domain-dashboard 保持一致。"""
    raw_enabled = item.get("is_dnssec_enabled")
    enabled = raw_enabled if isinstance(raw_enabled, bool) else None
    raw_dnssec = item.get("dnssec")
    dnssec = raw_dnssec.strip() if isinstance(raw_dnssec, str) else None
    if not dnssec:
        dnssec = None
    text = dnssec.lower() if dnssec else None
    if enabled is True or text == "signeddelegation":
        status = "enabled"
    elif (
        enabled is False and (text == "unsigned" or dnssec is None)
    ) or (enabled is None and text == "unsigned"):
        status = "disabled"
    else:
        status = "unknown"
    return RegistrarDnssecSnapshot(
        status=status,
        is_dnssec_enabled=enabled,
        dnssec=dnssec,
    )


def _normalize_endpoint(raw: str) -> str:
    text = raw.strip()
    if not text:
        return os.environ.get("OPENPROVIDER_API_BASE", DEFAULT_BASE_URL).rstrip("/")
    candidate = text if "://" in text else f"https://{text}"
    try:
        parsed = urlsplit(candidate)
    except ValueError as exc:
        raise RegistrarConfigError("OpenProvider endpoint 不是有效 URL。") from exc
    if parsed.scheme != "https":
        raise RegistrarConfigError("OpenProvider endpoint 必须使用 https。")
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_ENDPOINT_HOSTS:
        raise RegistrarConfigError(
            f"OpenProvider endpoint 主机不受支持：{host or '(空)'}；"
            "仅支持 api.openprovider.eu 与 api.sandbox.openprovider.nl。"
        )
    return f"https://{host}/v1"


def _parse_accounts(
    records: Sequence[Mapping[str, str]], config_path: Path
) -> list[OpenProviderAccount]:
    accounts: list[OpenProviderAccount] = []
    total = len(records)
    for index, record in enumerate(records, start=1):
        name = account_label(record, index=index, total=total, label="OpenProvider")
        username = (
            cell(record, "account", "username", "user", "email", "login") or name
        )
        password = cell(record, "password", "pass")
        token = cell(
            record, "api_token", "apitoken", "token", "access_token"
        )
        endpoint = _normalize_endpoint(cell(record, "endpoint", "login_url", "url"))
        if password and not token:
            if not username:
                raise RegistrarConfigError(
                    f"OpenProvider 配置账号 {name!r} 缺少用户名：{config_path}"
                )
        elif token and not password:
            username = ""
        else:
            raise RegistrarConfigError(
                f"OpenProvider 配置账号 {name!r} 需要用户名/密码或 API Token（二选一）：{config_path}"
            )
        accounts.append(
            OpenProviderAccount(
                name=name,
                username=username,
                password=password,
                token=token,
                endpoint=endpoint,
            )
        )
    return dedupe_accounts(accounts)


def default_config_candidates() -> list[Path]:
    return account_config_candidates("openprovider")


class OpenProviderProvider(RegistrarProvider):
    name = PROVIDER_NAME
    capabilities = CAPABILITIES
    nameserver_limits = (2, 6)

    def __init__(
        self,
        accounts: Sequence[OpenProviderAccount],
        *,
        requested_account: str = "",
        transport: HttpSender | None = None,
        request_interval: float = DEFAULT_REQUEST_INTERVAL,
        proxy: str = "",
    ) -> None:
        if not accounts:
            raise RegistrarConfigError("OpenProvider 配置中没有可用账号")
        self._accounts = list(dedupe_accounts(accounts))
        self._runtimes = [
            _Runtime(account.name, account, RequestGuard(request_interval))
            for account in self._accounts
        ]
        self._active = select_accounts(
            self._runtimes, requested_account, label="OpenProvider"
        )
        self._transport: HttpSender = transport or HttpTransport(
            proxies=proxy_mapping_from_url(proxy, label="OpenProvider 代理")
        )
        self._cache = DomainCache()
        self._request_interval = max(0.0, float(request_interval))

    def describe(self) -> str:
        return (
            f"openprovider[账号={len(self._active)}/{len(self._runtimes)}，"
            f"间隔={self._request_interval:.2f}s]"
        )

    def _runtime(self, account: str = "") -> _Runtime:
        wanted = str(account or "").strip()
        if wanted:
            for runtime in self._runtimes:
                if runtime.name == wanted:
                    return runtime
            raise RegistrarError(f"OpenProvider 配置中不存在账号 {wanted!r}")
        return self._active[0]

    def _secrets(self, runtime: _Runtime) -> tuple[str, ...]:
        return tuple(
            item
            for item in (
                runtime.account.password,
                runtime.account.token,
                runtime.token,
            )
            if item
        )

    def _parse_envelope(self, runtime: _Runtime, result: HttpResult) -> Any:
        if result.status == 429:
            raise RegistrarRateLimitError(
                RATE_LIMIT_MESSAGE,
                retry_after=retry_after_from_headers(result.headers),
            )
        if result.status in (401, 403):
            raise RegistrarAuthError(AUTH_MESSAGE)
        if result.status == 404:
            raise RegistrarError("OpenProvider 资源不存在或不属于该账号。")
        if result.status >= 500:
            raise RegistrarConnectionError(
                f"OpenProvider API 服务暂时不可用（HTTP {result.status}）。"
            )
        data = result.data
        if not isinstance(data, Mapping) or "code" not in data:
            raise RegistrarError("OpenProvider API 返回了无法解析的响应。")
        raw_code = data.get("code")
        try:
            code = int(str(raw_code).strip())
        except (TypeError, ValueError) as exc:
            raise RegistrarError("OpenProvider API 响应缺少有效 code。") from exc
        desc = safe_message(
            data,
            "",
            secrets=self._secrets(runtime),
            keys=("desc", "description", "message", "error"),
        )
        if code == 10005:
            raise RegistrarAuthError(
                desc or f"OpenProvider API 鉴权失败或 IP/权限未开放（code {code}）。"
            )
        if code != 0:
            if "limit" in desc.lower():
                raise RegistrarRateLimitError(
                    desc,
                    retry_after=retry_after_from_headers(result.headers),
                )
            raise RegistrarError(desc or f"OpenProvider API 返回 code={code}。")
        if result.status >= 400:
            raise RegistrarError(f"OpenProvider API 返回 HTTP {result.status}。")
        return data.get("data")

    def _login(self, runtime: _Runtime) -> tuple[str, float]:
        payload = {
            "username": runtime.account.username,
            "password": runtime.account.password,
        }
        url = f"{runtime.account.endpoint}/auth/login"

        def attempt() -> tuple[str, float]:
            result = self._transport.request(
                "POST",
                url,
                headers={"Content-Type": "application/json"},
                json_body=payload,
            )
            if result.status == 429:
                raise RegistrarRateLimitError(
                    RATE_LIMIT_MESSAGE,
                    retry_after=retry_after_from_headers(result.headers),
                )
            if result.status in (401, 403):
                raise RegistrarAuthError(LOGIN_AUTH_MESSAGE)
            data = self._parse_envelope(runtime, result)
            token = data.get("token") if isinstance(data, Mapping) else None
            if not isinstance(token, str) or not token.strip():
                raise RegistrarAuthError("OpenProvider 登录响应缺少有效 token。")
            expires_at = time.time() + TOKEN_TTL_SECONDS
            raw_expires = data.get("expires_at") if isinstance(data, Mapping) else None
            if isinstance(raw_expires, str) and raw_expires.strip():
                try:
                    parsed = datetime.fromisoformat(raw_expires.strip())
                    if parsed.tzinfo is None:
                        parsed = parsed.replace(tzinfo=UTC)
                    expires_ts = parsed.timestamp()
                    expires_at = min(
                        expires_at,
                        max(time.time() + 60, expires_ts - 300),
                    )
                except ValueError:
                    pass
            return token, expires_at

        return guarded_call(runtime, attempt)

    def _auth_token(self, runtime: _Runtime) -> str:
        if runtime.account.token:
            return runtime.account.token
        with runtime.auth_lock:
            if runtime.token and runtime.token_expires_at > time.time():
                return runtime.token
            token, expires_at = self._login(runtime)
            runtime.token = token
            runtime.token_expires_at = expires_at
            return token

    def _reset_token(self, runtime: _Runtime) -> None:
        with runtime.auth_lock:
            runtime.token = ""
            runtime.token_expires_at = 0.0

    def _request_envelope(
        self,
        runtime: _Runtime,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json_body: Any = None,
        retry_auth: bool = True,
    ) -> Any:
        url = f"{runtime.account.endpoint}{path}"
        token = self._auth_token(runtime)
        headers = {"Authorization": f"Bearer {token}"}
        if json_body is not None:
            headers["Content-Type"] = "application/json"
        is_read = method.upper() in {"GET", "HEAD"}

        def run(operation: Any) -> Any:
            if is_read:
                return guarded_read(runtime, operation)
            return guarded_call(runtime, operation)

        def attempt() -> Any:
            result = self._transport.request(
                method,
                url,
                headers=headers,
                params=params,
                json_body=json_body,
            )
            if (
                result.status == 401
                and retry_auth
                and not runtime.account.token
            ):
                raise _ReauthRequired()
            return self._parse_envelope(runtime, result)

        try:
            return run(attempt)
        except _ReauthRequired:
            self._reset_token(runtime)
            token = self._auth_token(runtime)
            headers["Authorization"] = f"Bearer {token}"

            def retry_attempt() -> Any:
                result = self._transport.request(
                    method,
                    url,
                    headers=headers,
                    params=params,
                    json_body=json_body,
                )
                return self._parse_envelope(runtime, result)

            return run(retry_attempt)

    def _parse_nameservers(self, item: Mapping[str, Any]) -> tuple[str, ...]:
        raw = item.get("name_servers")
        if not isinstance(raw, list):
            return normalize_nameservers(raw)
        entries: list[tuple[int, str]] = []
        for record in raw:
            if isinstance(record, Mapping):
                seq_raw = record.get("seq_nr")
                try:
                    seq = int(seq_raw) if seq_raw is not None else 0
                except (TypeError, ValueError):
                    seq = 0
                name = record.get("name")
                if isinstance(name, str) and name.strip():
                    entries.append((seq, name))
            elif isinstance(record, str) and record.strip():
                entries.append((0, record))
        entries.sort(key=lambda pair: pair[0])
        return normalize_nameservers([name for _seq, name in entries])

    def _parse_domain_item(
        self,
        item: Mapping[str, Any],
        *,
        fallback_name: str = "",
        fallback_id: str = "",
    ) -> _DomainRef | None:
        domain_value = item.get("domain")
        if isinstance(domain_value, Mapping):
            base = str(domain_value.get("name") or "").strip().lower()
            ext = str(domain_value.get("extension") or "").strip().lower()
            name = f"{base}.{ext}" if base and ext else base
        else:
            name = ""
        name = normalize_domain_key(name or fallback_name)
        raw_id = item.get("id")
        domain_id = str(raw_id).strip() if raw_id is not None else fallback_id
        if not name or not domain_id:
            return None
        ns_group_raw = item.get("ns_group")
        ns_group = (
            ns_group_raw.strip()
            if isinstance(ns_group_raw, str) and ns_group_raw.strip()
            else ""
        )
        return _DomainRef(
            name=name,
            id=domain_id,
            nameservers=self._parse_nameservers(item),
            ns_group=ns_group,
        )

    def _ensure_domains(self, runtime: _Runtime) -> dict[str, _DomainRef]:
        existing = runtime.domains
        if existing is not None:
            return existing
        with runtime.domains_lock:
            if runtime.domains is not None:
                return runtime.domains
            domains: dict[str, _DomainRef] = {}
            offset = 0
            while True:
                data = self._request_envelope(
                    runtime,
                    "GET",
                    "/domains",
                    params={"limit": PAGE_SIZE, "offset": offset},
                )
                results = data.get("results") if isinstance(data, Mapping) else None
                if not isinstance(results, list):
                    raise RegistrarError("OpenProvider API 响应缺少域名列表。")
                if not results:
                    break
                for item in results:
                    if not isinstance(item, Mapping):
                        continue
                    ref = self._parse_domain_item(item)
                    if ref is not None:
                        domains[ref.name] = ref
                offset += len(results)
                raw_total = data.get("total") if isinstance(data, Mapping) else None
                if isinstance(raw_total, (int, float)) and offset >= int(raw_total):
                    break
            runtime.domains = domains
            return domains

    def _lookup_account(
        self, runtime: _Runtime, domain: str
    ) -> RegistrarDomain | None:
        domains = self._ensure_domains(runtime)
        ref = domains.get(normalize_domain_key(domain))
        if ref is None:
            return None
        return RegistrarDomain(
            domain=domain,
            account=runtime.name,
            nameservers=ref.nameservers,
            raw={"id": ref.id},
        )

    def find_domain(self, domain: str) -> RegistrarDomain | None:
        return lookup_cached(
            self._active,
            domain,
            self._lookup_account,
            self._cache,
        )

    def _owned_ref(
        self, domain: str, account: str = ""
    ) -> tuple[_Runtime, _DomainRef]:
        runtime = self._runtime(account)
        key = normalize_domain_key(domain)
        ref = self._ensure_domains(runtime).get(key)
        if ref is None:
            raise RegistrarError("域名不在该 OpenProvider 账号中。")
        return runtime, ref

    def _domain_detail(
        self, runtime: _Runtime, ref: _DomainRef
    ) -> Mapping[str, Any]:
        id_path = quote(ref.id, safe="")
        data = self._request_envelope(
            runtime, "GET", f"/domains/{id_path}"
        )
        if not isinstance(data, Mapping):
            raise RegistrarError("OpenProvider 域名详情响应无法解析。")
        return data

    def read_dnssec(
        self,
        domain: str,
        *,
        account: str = "",
    ) -> RegistrarDnssecSnapshot:
        runtime, ref = self._owned_ref(domain, account)
        return _dnssec_snapshot(self._domain_detail(runtime, ref))

    def disable_dnssec(
        self,
        domain: str,
        *,
        account: str = "",
    ) -> RegistrarDnssecResult:
        runtime, ref = self._owned_ref(domain, account)
        before = _dnssec_snapshot(self._domain_detail(runtime, ref))
        if before.status == "disabled":
            return RegistrarDnssecResult(
                verified=True,
                changed=False,
                before="disabled",
                readback="disabled",
            )
        id_path = quote(ref.id, safe="")
        try:
            self._request_envelope(
                runtime,
                "PUT",
                f"/domains/{id_path}",
                json_body={"is_dnssec_enabled": False, "dnssec_keys": []},
            )
        except RegistrarConnectionError as exc:
            return RegistrarDnssecResult(
                verified=False,
                changed=False,
                before=before.status,
                readback="",
                message=(
                    "OpenProvider 写入请求未收到响应，无法确认 DNSSEC 是否已关闭："
                    f"{exc}"
                ),
            )
        try:
            readback = _dnssec_snapshot(self._domain_detail(runtime, ref))
        except RegistrarError as exc:
            return RegistrarDnssecResult(
                verified=False,
                changed=False,
                before=before.status,
                readback="",
                message=f"OpenProvider 写入请求已成功，但回读失败：{exc}",
            )
        if readback.status == "disabled":
            return RegistrarDnssecResult(
                verified=True,
                changed=True,
                before=before.status,
                readback="disabled",
            )
        return RegistrarDnssecResult(
            verified=False,
            changed=False,
            before=before.status,
            readback=readback.status,
            message=(
                f"OpenProvider 写入请求已提交，但回读 DNSSEC 状态为 "
                f"{readback.status}，未确认关闭生效。"
            ),
        )

    def update_nameservers(
        self,
        domain: str,
        nameservers: Sequence[str],
        *,
        account: str = "",
    ) -> RegistrarUpdateResult:
        target = validate_nameservers(
            nameservers, provider="OpenProvider", limits=self.nameserver_limits
        )
        runtime = self._runtime(account)
        key = normalize_domain_key(domain)
        domains = self._ensure_domains(runtime)
        ref = domains.get(key)
        if ref is None:
            raise RegistrarError("域名不在该 OpenProvider 账号中。")
        id_path = quote(ref.id, safe="")
        body: dict[str, Any] = {
            "name_servers": [
                {"name": host, "seq_nr": index}
                for index, host in enumerate(target, start=1)
            ]
        }
        if ref.ns_group:
            body["ns_group"] = ""

        def apply_detail(item: Mapping[str, Any]) -> RegistrarUpdateResult:
            detail = self._parse_domain_item(
                item, fallback_name=key, fallback_id=ref.id
            )
            if detail is None:
                return RegistrarUpdateResult(
                    verified=False,
                    message="OpenProvider 写入请求已成功，但回读响应缺少域名详情。",
                )
            current = detail.nameservers
            if set(current) == set(target):
                updated_ref = _DomainRef(
                    name=key,
                    id=ref.id,
                    nameservers=current,
                    ns_group="",
                )
                domains[key] = updated_ref
                self._cache.set(
                    key,
                    RegistrarDomain(
                        domain=key,
                        account=runtime.name,
                        nameservers=current,
                        nameservers_known=True,
                    ),
                )
                return RegistrarUpdateResult(verified=True, nameservers=current)
            domains[key] = _DomainRef(
                name=key,
                id=ref.id,
                nameservers=current,
                ns_group=detail.ns_group,
            )
            self._cache.pop(key)
            return RegistrarUpdateResult(
                verified=False,
                nameservers=current,
                message=f"OpenProvider 回读 NS 与目标不一致：{list(current)}",
            )

        write_error: RegistrarConnectionError | None = None
        try:
            self._request_envelope(
                runtime,
                "PUT",
                f"/domains/{id_path}",
                json_body=body,
            )
        except RegistrarConnectionError as exc:
            write_error = exc
        self._cache.pop(key)

        try:
            detail_data = self._request_envelope(
                runtime, "GET", f"/domains/{id_path}"
            )
        except RegistrarError as exc:
            self._cache.pop(key)
            if write_error is not None:
                return RegistrarUpdateResult(
                    verified=False,
                    message=(
                        f"OpenProvider 写入请求结果未知（{write_error}）；"
                        f"写后回读失败（{exc}），请核对后重试。"
                    ),
                )
            return RegistrarUpdateResult(
                verified=False,
                message=f"OpenProvider 写入请求已成功，但回读失败：{exc}",
            )
        if not isinstance(detail_data, Mapping):
            self._cache.pop(key)
            return RegistrarUpdateResult(
                verified=False,
                message="OpenProvider 写入请求已成功，但回读响应无法解析。",
            )
        result = apply_detail(detail_data)
        if write_error is not None:
            if result.verified:
                return RegistrarUpdateResult(
                    verified=True,
                    nameservers=result.nameservers,
                    message="写入响应异常，但写后回读已确认 NS 与目标一致。",
                )
            return RegistrarUpdateResult(
                verified=False,
                nameservers=result.nameservers,
                message=(
                    f"OpenProvider 写入请求结果未知（{write_error}）；"
                    f"{result.message}"
                ),
            )
        return result

    def close(self) -> None:
        self._transport.close()


def create_provider(
    config_path: Path | None, account: str, *, proxy: str = ""
) -> OpenProviderProvider:
    if config_path is None:
        raise RegistrarConfigError("OpenProvider 适配器缺少配置文件路径")
    records = load_config_records(config_path, label="OpenProvider")
    accounts = _parse_accounts(records, config_path)
    return OpenProviderProvider(
        accounts, requested_account=account, proxy=proxy
    )
