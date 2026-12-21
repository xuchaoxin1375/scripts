"""Spaceship 域名商适配器（内置 API 域名商适配器之一）。

实现要点：
- 配置支持 JSON/CSV/XLSX，多账号归属查询；
- 首次查询时按账号拉取一次域名列表建立索引，后续域名本地匹配，避免每个域名
  都对全部账号做详情探测；显式指定账号时只使用该账号；
- 每个账号独立节流，读请求有界重试，写请求不自动重发；写入异常时先回读对账；
- 只有确认不存在（``SpaceshipNotFoundError``/``DomainNotFoundError``）才返回
  ``None``，鉴权/网络/限流等错误向上抛出，避免被误判为“需手动改 NS”。
"""

from __future__ import annotations

import argparse
import logging
import os
import threading
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ... import deps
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
    validate_nameservers,
)
from ._common import (
    RequestGuard,
    guarded_call,
    guarded_read,
    normalize_domain_key,
)

PROVIDER_NAME = "spaceship"
CAPABILITIES = frozenset(
    {"nameservers.read", "nameservers.update", "domains.lookup"}
)
DEFAULT_REQUEST_INTERVAL = 1.0
_INDEX_WORKERS = 3
_LOGGER = logging.getLogger("wp_site_deploy.registrars")


@dataclass
class _AccountRuntime:
    name: str
    guard: RequestGuard


def _account_names(config: Mapping[str, Any]) -> list[str]:
    raw = config.get("accounts")
    names: list[str] = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict) and item.get("account"):
                names.append(str(item["account"]))
            elif isinstance(item, dict):
                names.extend(str(name) for name in item)
    elif isinstance(raw, dict):
        names.extend(str(name) for name in raw)
    return names


def load_spaceship_client(config_path: Path, account: str = "") -> Any:
    """按配置文件与账号选择加载 ``spaceship_api.APIClient``。

    关闭底层库的自动重试，由适配器统一控制：读请求有界重试，写请求不重发。
    """
    spaceship = deps.spaceship()
    try:
        raw_config = spaceship.load_config(str(config_path))
    except Exception as exc:
        raise RegistrarConfigError(
            f"读取 Spaceship 配置失败：{config_path}（{exc}）"
        ) from exc

    names = _account_names(raw_config)
    requested = str(account or "").strip()
    if requested and names and requested not in names:
        raise RegistrarConfigError(
            f"Spaceship 配置中不存在账号 {requested!r}；可用账号：{'、'.join(names)}"
        )
    default_account = str(raw_config.get("account") or "").strip()
    if not requested and not default_account:
        raise RegistrarConfigError(
            "未指定 Spaceship 账号，且配置中没有默认 account；请用 --ss-account 指定。"
        )

    namespace = argparse.Namespace(
        account=requested,
        list_accounts=False,
        api_key="",
        api_secret="",
    )
    try:
        auth = spaceship.get_auth(str(config_path), namespace)
        return spaceship.APIClient(auth=auth, max_retries=0)
    except Exception as exc:
        raise RegistrarConfigError(
            f"读取 Spaceship 配置失败：{config_path}（{exc}）"
        ) from exc


def default_config_candidates() -> list[Path]:
    """Spaceship 默认配置查找顺序（兼容既有 CSV 优先规则）。"""
    candidates: list[Path] = []
    env_path = os.environ.get("SP_CONFIG_PATH", "").strip()
    if env_path:
        candidates.append(Path(env_path).expanduser())
    base = deploy_configs_dir()
    candidates.extend(
        [
            base / "spaceship_config.csv",
            base / "domain_accounts" / "spaceship.csv",
            base / "spaceship_config.json",
            base / "registrars" / "spaceship_config.csv",
            base / "registrars" / "spaceship_config.json",
        ]
    )
    return candidates


class SpaceshipProvider(RegistrarProvider):
    """Spaceship nameservers 读写适配器。"""

    name = PROVIDER_NAME
    capabilities = CAPABILITIES
    nameserver_limits = (2, 6)

    def __init__(
        self,
        client: Any,
        *,
        account: str = "",
        config_path: Path | None = None,
        request_interval: float = DEFAULT_REQUEST_INTERVAL,
        account_filter: str = "",
    ) -> None:
        self._client = client
        self._account = str(account or getattr(client, "account", "") or "")
        self._account_filter = str(account_filter or "").strip()
        self.config_path = config_path
        self._request_interval = max(0.0, float(request_interval))

        raw_accounts = getattr(client, "accounts", None)
        if isinstance(raw_accounts, Mapping) and raw_accounts:
            available = [str(name) for name in raw_accounts]
        else:
            available = [self.account] if self.account else []
        if self._account_filter:
            if available and self._account_filter not in available:
                raise RegistrarConfigError(
                    f"Spaceship 配置中不存在账号 {self._account_filter!r}；"
                    f"可用账号：{'、'.join(available)}"
                )
            allowed = [self._account_filter]
        else:
            allowed = available
        if self._account in allowed:
            allowed = [self._account] + [name for name in allowed if name != self._account]
        self._allowed_accounts = allowed
        self._runtimes: dict[str, _AccountRuntime] = {
            name: _AccountRuntime(name, RequestGuard(self._request_interval))
            for name in allowed
        }
        self._cache: dict[str, RegistrarDomain | None] = {}
        self._cache_lock = threading.Lock()
        self._index_lock = threading.Lock()
        self._index_ready = False
        self._index: dict[str, tuple[str, Mapping[str, Any]]] = {}
        self._index_errors: dict[str, str] = {}

    @property
    def account(self) -> str:
        return self._account or str(getattr(self._client, "account", "") or "")

    def describe(self) -> str:
        count = len(self._allowed_accounts) or (1 if self.account else 0)
        scope = f"，限定账号={self._account_filter}" if self._account_filter else ""
        return (
            f"spaceship[账号={count}{scope}，"
            f"间隔={self._request_interval:.2f}s]"
        )

    def _runtime(self, account: str) -> _AccountRuntime:
        runtime = self._runtimes.get(account)
        if runtime is None:
            runtime = _AccountRuntime(
                account, RequestGuard(self._request_interval)
            )
            self._runtimes[account] = runtime
        return runtime

    @staticmethod
    def _map_exception(exc: BaseException) -> RegistrarError | None:
        names = {cls.__name__ for cls in type(exc).__mro__}
        if names & {"SpaceshipNotFoundError", "DomainNotFoundError"}:
            return None
        if "SpaceshipRateLimitError" in names:
            raw = getattr(exc, "retry_after", None)
            retry_after = float(raw) if isinstance(raw, (int, float)) else None
            return RegistrarRateLimitError(
                "Spaceship API 限流，请稍后重试。", retry_after=retry_after
            )
        if names & {"SpaceshipAuthError", "SpaceshipForbiddenError"}:
            return RegistrarAuthError("Spaceship API 凭据无效或权限不足。")
        if "SpaceshipConnectionError" in names:
            return RegistrarConnectionError(
                "无法连接 Spaceship API，请检查网络或代理。"
            )
        message = str(exc).strip() or type(exc).__name__
        return RegistrarError(message)

    def _call(
        self,
        account: str,
        operation: Any,
        *,
        read: bool = True,
        allow_not_found: bool = False,
    ) -> Any:
        runtime = self._runtime(account)

        def attempt() -> Any:
            try:
                return operation()
            except Exception as exc:
                mapped = self._map_exception(exc)
                if mapped is None:
                    if allow_not_found:
                        return None
                    raise RegistrarError(
                        "Spaceship 域名不存在或不属于该账号。"
                    ) from exc
                status_code = getattr(exc, "status_code", None)
                if isinstance(status_code, int):
                    mapped.status_code = status_code  # type: ignore[attr-defined]
                raise mapped from exc

        if read:
            return guarded_read(runtime, attempt)
        return guarded_call(runtime, attempt)

    def _client_for(self, account: str) -> Any:
        for_account = getattr(self._client, "for_account", None)
        if callable(for_account):
            return for_account(account)
        return self._client

    def _can_bulk_list(self) -> bool:
        for_account = getattr(self._client, "for_account", None)
        if callable(for_account) and self._allowed_accounts:
            try:
                client = self._client_for(self._allowed_accounts[0])
            except Exception:  # noqa: BLE001 - 退回逐账号探测
                return False
            return callable(getattr(client, "list_domains", None))
        return callable(getattr(self._client, "list_domains", None))

    def _load_account_index(
        self, account: str
    ) -> tuple[str, list[tuple[str, dict[str, Any]]] | BaseException]:
        try:
            client = self._client_for(account)

            def fetch() -> Any:
                list_fn = getattr(client, "list_domains", None)
                if not callable(list_fn):
                    raise RegistrarError("Spaceship 客户端不支持域名列表查询。")
                return list_fn(take=0)

            payload = self._call(account, fetch, read=True)
            if isinstance(payload, Mapping):
                items = payload.get("items") or []
            elif isinstance(payload, list):
                items = payload
            else:
                items = []
            found: list[tuple[str, dict[str, Any]]] = []
            for item in items:
                if not isinstance(item, Mapping):
                    continue
                key = normalize_domain_key(str(item.get("name") or ""))
                if key:
                    found.append((key, dict(item)))
            return account, found
        except Exception as exc:  # noqa: BLE001 - 单账号索引失败继续其他账号
            return account, exc

    def _ensure_index(self) -> None:
        if self._index_ready:
            return
        with self._index_lock:
            if self._index_ready:
                return
            names = self._allowed_accounts or (
                [self.account] if self.account else []
            )
            index: dict[str, tuple[str, Mapping[str, Any]]] = {}
            errors: dict[str, str] = {}
            if names:
                workers = max(1, min(_INDEX_WORKERS, len(names)))
                with ThreadPoolExecutor(
                    max_workers=workers, thread_name_prefix="ss-index"
                ) as pool:
                    futures = [
                        pool.submit(self._load_account_index, name)
                        for name in names
                    ]
                    for future in as_completed(futures):
                        name, result = future.result()
                        if isinstance(result, BaseException):
                            errors[name] = str(result) or type(result).__name__
                            continue
                        for key, item in result:
                            index.setdefault(key, (name, item))
            self._index = index
            self._index_errors = errors
            self._index_ready = True
            _LOGGER.info(
                "Spaceship 域名索引：账号=%d，成功=%d，失败=%d，域名=%d",
                len(names),
                len(names) - len(errors),
                len(errors),
                len(index),
            )
            for name, message in list(errors.items())[:5]:
                _LOGGER.warning("Spaceship 账号 %s 索引失败：%s", name, message)

    def _read_nameservers(self, account: str, key: str) -> tuple[Any, str]:
        try:
            client = self._client_for(account)

            def fetch() -> Any:
                get_ns = getattr(client, "get_nameservers", None)
                if callable(get_ns):
                    return get_ns(key)
                get_domain = getattr(client, "get_domain", None)
                if callable(get_domain):
                    info = get_domain(key)
                    if isinstance(info, Mapping):
                        return info.get("nameservers")
                    return None
                raise RegistrarError("Spaceship 客户端缺少域名详情能力。")

            return self._call(account, fetch, read=True, allow_not_found=True), ""
        except Exception as exc:  # noqa: BLE001 - 回读失败由调用方标记未确认
            return None, str(exc).strip() or exc.__class__.__name__

    def _cache_store(self, key: str, info: RegistrarDomain | None) -> None:
        with self._cache_lock:
            self._cache[key] = info

    def _cache_lookup(self, key: str) -> tuple[bool, RegistrarDomain | None]:
        with self._cache_lock:
            if key in self._cache:
                return True, self._cache[key]
        return False, None

    def _find_domain_indexed(self, key: str) -> RegistrarDomain | None:
        self._ensure_index()
        hit = self._index.get(key)
        if hit is None:
            if self._index_errors:
                detail = "；".join(
                    f"{name}: {message}"
                    for name, message in list(self._index_errors.items())[:3]
                )
                raise RegistrarError(
                    f"Spaceship 账号索引存在失败，无法确认域名归属（{detail}）"
                )
            self._cache_store(key, None)
            return None
        account, item = hit
        nameservers_raw = item.get("nameservers")
        nameservers_known = isinstance(nameservers_raw, Mapping)
        nameservers = (
            normalize_nameservers(nameservers_raw) if nameservers_known else ()
        )
        if not nameservers_known:
            current, message = self._read_nameservers(account, key)
            if message:
                raise RegistrarError(
                    f"Spaceship 读取域名 {key} 详情失败：{message}"
                )
            nameservers = normalize_nameservers(current)
            nameservers_known = current is not None
        info = RegistrarDomain(
            domain=key,
            account=account,
            nameservers=nameservers,
            raw=item,
            nameservers_known=nameservers_known,
        )
        self._cache_store(key, info)
        return info

    def _find_domain_direct(self, key: str) -> RegistrarDomain | None:
        current_account = self.account
        current = self._call(
            current_account,
            lambda: self._client.get_nameservers(key),
            read=True,
            allow_not_found=True,
        )
        if current is not None:
            info = RegistrarDomain(
                domain=key,
                account=current_account,
                nameservers=normalize_nameservers(current),
                raw=current if isinstance(current, Mapping) else {},
            )
            self._cache_store(key, info)
            return info

        names = [
            name
            for name in self._allowed_accounts
            if name != current_account
        ]
        if not names:
            raw_accounts = getattr(self._client, "accounts", None)
            if isinstance(raw_accounts, Mapping):
                names = [
                    str(name)
                    for name in raw_accounts
                    if str(name) != current_account
                ]
        if not names:
            self._cache_store(key, None)
            return None

        errors: list[tuple[str, BaseException]] = []
        found: RegistrarDomain | None = None

        def _probe(name: str) -> tuple[str, Any]:
            client = self._client_for(name)
            return name, self._call(
                name,
                lambda: client.get_nameservers(key),
                read=True,
                allow_not_found=True,
            )

        with ThreadPoolExecutor(
            max_workers=max(1, min(8, len(names))),
            thread_name_prefix="ss-lookup",
        ) as pool:
            futures = {pool.submit(_probe, name): name for name in names}
            for future in as_completed(futures):
                name = futures[future]
                try:
                    owner, current_ns = future.result()
                except Exception as exc:  # noqa: BLE001 - 记录后继续其他账号
                    errors.append((name, exc))
                    continue
                if current_ns is not None and found is None:
                    found = RegistrarDomain(
                        domain=key,
                        account=owner,
                        nameservers=normalize_nameservers(current_ns),
                        raw=current_ns if isinstance(current_ns, Mapping) else {},
                    )
        if found is not None:
            self._cache_store(key, found)
            return found
        if errors:
            name, exc = errors[0]
            raise RegistrarError(f"探测账号 {name} 失败：{exc}") from exc
        self._cache_store(key, None)
        return None

    def find_domain(self, domain: str) -> RegistrarDomain | None:
        key = normalize_domain_key(domain)
        hit, cached = self._cache_lookup(key)
        if hit:
            return cached
        if self._can_bulk_list():
            return self._find_domain_indexed(key)
        return self._find_domain_direct(key)

    def update_nameservers(
        self,
        domain: str,
        nameservers: Sequence[str],
        *,
        account: str = "",
    ) -> RegistrarUpdateResult:
        target = validate_nameservers(
            nameservers, provider="Spaceship", limits=self.nameserver_limits
        )
        key = normalize_domain_key(domain)
        owner = str(account or self.account or "").strip()
        if not owner:
            info = self.find_domain(key)
            if info is None:
                raise RegistrarError("域名不在已配置的 Spaceship 账号中。")
            owner = info.account
        with self._cache_lock:
            self._cache.pop(key, None)

        write_error: RegistrarError | None = None
        try:
            self._call(
                owner,
                lambda: self._client.update_nameservers(
                    key,
                    "custom",
                    list(target),
                    account=owner or None,
                ),
                read=False,
            )
        except RegistrarConnectionError as exc:
            write_error = exc
        except RegistrarError as exc:
            if getattr(exc, "status_code", None) == 422:
                write_error = exc
            else:
                raise

        current, readback_error = self._read_nameservers(owner, key)
        readback = normalize_nameservers(current)
        if not readback_error and set(readback) == set(target):
            self._cache_store(
                key,
                RegistrarDomain(
                    domain=key,
                    account=owner,
                    nameservers=readback,
                    nameservers_known=True,
                ),
            )
            if write_error is not None:
                return RegistrarUpdateResult(
                    verified=True,
                    nameservers=readback,
                    message=(
                        "Spaceship 写入响应异常，但写后回读已确认 NS 与目标一致。"
                    ),
                )
            return RegistrarUpdateResult(verified=True, nameservers=readback)

        if write_error is not None:
            if getattr(write_error, "status_code", None) == 422:
                raise write_error
            return RegistrarUpdateResult(
                verified=False,
                nameservers=readback,
                message=(
                    f"Spaceship 写入请求结果未知（{write_error}）；"
                    + (
                        f"写后回读失败（{readback_error}），请核对后重试。"
                        if readback_error
                        else f"写后回读 NS 与目标不一致：{list(readback)}"
                    )
                ),
            )

        if readback_error:
            return RegistrarUpdateResult(
                verified=False,
                message=f"Spaceship 写入请求已成功，但回读失败：{readback_error}",
            )
        if current is None:
            return RegistrarUpdateResult(
                verified=False,
                message="Spaceship 写入请求已成功，但回读不到该域名的 NS，无法确认是否生效。",
            )
        return RegistrarUpdateResult(
            verified=False,
            nameservers=readback,
            message=f"Spaceship 回读 NS 与目标不一致：{list(readback)}",
        )

    def close(self) -> None:
        close = getattr(self._client, "close", None)
        if callable(close):
            close()


def _request_interval_from_env() -> float:
    raw = os.environ.get("SPACESHIP_REQUEST_INTERVAL", "").strip()
    if not raw:
        return DEFAULT_REQUEST_INTERVAL
    try:
        return max(0.0, float(raw))
    except ValueError as exc:
        raise RegistrarConfigError(
            "SPACESHIP_REQUEST_INTERVAL 必须是数字（秒）。"
        ) from exc


def create_provider(config_path: Path | None, account: str) -> SpaceshipProvider:
    if config_path is None:
        raise RegistrarConfigError("Spaceship 适配器缺少配置文件路径")
    client = load_spaceship_client(config_path, account)
    return SpaceshipProvider(
        client,
        account=account or str(getattr(client, "account", "") or ""),
        config_path=config_path,
        request_interval=_request_interval_from_env(),
        account_filter=account,
    )
