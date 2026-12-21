"""Spaceship 域名商适配器（内置 API 域名商适配器之一）。

复用 ``spaceship_api``：
- 配置支持 JSON/CSV/XLSX，多账号归属查询；
- 当前账号查不到时并发探测其余已配置账号；
- 只有确认不存在（``SpaceshipNotFoundError``/``DomainNotFoundError``）才返回
  ``None``，鉴权/网络/限流等错误向上抛出，避免被误判为“需手动改 NS”。
"""

from __future__ import annotations

import argparse
import os
import threading
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from ... import deps
from ...paths import deploy_configs_dir
from ..base import (
    RegistrarConfigError,
    RegistrarDomain,
    RegistrarError,
    RegistrarProvider,
    RegistrarUpdateResult,
    normalize_nameservers,
)

PROVIDER_NAME = "spaceship"
CAPABILITIES = frozenset(
    {"nameservers.read", "nameservers.update", "domains.lookup"}
)
_LOOKUP_WORKERS = 8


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
    """按配置文件与账号选择加载 ``spaceship_api.APIClient``。"""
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
        return spaceship.APIClient(auth=auth)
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


def _is_not_found(exc: BaseException) -> bool:
    names = {cls.__name__ for cls in type(exc).__mro__}
    return bool(names & {"SpaceshipNotFoundError", "DomainNotFoundError"})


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
    ) -> None:
        self._client = client
        self._account = str(account or getattr(client, "account", "") or "")
        self.config_path = config_path
        self._cache: dict[str, RegistrarDomain | None] = {}
        self._cache_lock = threading.Lock()

    @property
    def account(self) -> str:
        return self._account or str(getattr(self._client, "account", "") or "")

    def _domain_from_response(
        self, domain: str, account: str, current: Any
    ) -> RegistrarDomain:
        return RegistrarDomain(
            domain=domain,
            account=account,
            nameservers=normalize_nameservers(current),
            raw=current if isinstance(current, Mapping) else {},
        )

    def find_domain(self, domain: str) -> RegistrarDomain | None:
        key = domain.strip().lower().rstrip(".")
        with self._cache_lock:
            if key in self._cache:
                return self._cache[key]

        current_account = self.account
        try:
            current = self._client.get_nameservers(key)
        except Exception as exc:
            if _is_not_found(exc):
                current = None
            else:
                raise
        if current is not None:
            info = self._domain_from_response(key, current_account, current)
            with self._cache_lock:
                self._cache[key] = info
            return info

        accounts = getattr(self._client, "accounts", None)
        names: list[str] = []
        if isinstance(accounts, Mapping):
            names = [str(name) for name in accounts if str(name) != current_account]
        if not names:
            with self._cache_lock:
                self._cache[key] = None
            return None

        errors: list[tuple[str, BaseException]] = []
        found: RegistrarDomain | None = None

        def _probe(name: str) -> tuple[str, Any]:
            client = self._client.for_account(name)
            return name, client.get_nameservers(key)

        with ThreadPoolExecutor(
            max_workers=max(1, min(_LOOKUP_WORKERS, len(names))),
            thread_name_prefix="ss-lookup",
        ) as pool:
            futures = {pool.submit(_probe, name): name for name in names}
            for future in as_completed(futures):
                name = futures[future]
                try:
                    owner, current_ns = future.result()
                except Exception as exc:  # noqa: BLE001 - 记录后继续其他账号
                    if _is_not_found(exc):
                        continue
                    errors.append((name, exc))
                    continue
                if current_ns is not None and found is None:
                    found = self._domain_from_response(owner, owner, current_ns)

        if found is not None:
            with self._cache_lock:
                self._cache[key] = found
            return found
        if errors:
            name, exc = errors[0]
            # 归属未知：不缓存，由上层按 error 处理；代理错误向上抛出。
            raise RegistrarError(f"探测账号 {name} 失败：{exc}") from exc
        with self._cache_lock:
            self._cache[key] = None
        return None

    def update_nameservers(
        self,
        domain: str,
        nameservers: Sequence[str],
        *,
        account: str = "",
    ) -> RegistrarUpdateResult:
        target = normalize_nameservers(nameservers)
        if len(target) < 2:
            raise RegistrarError("更新 NS 至少需要两个主机名")
        if len(target) > self.nameserver_limits[1]:
            raise RegistrarError(
                f"Spaceship 最多支持 {self.nameserver_limits[1]} 个名称服务器"
            )
        key = domain.strip().lower().rstrip(".")
        owner = str(account or self.account or "")
        self._client.update_nameservers(
            domain,
            "custom",
            list(target),
            account=owner or None,
        )
        with self._cache_lock:
            self._cache.pop(key, None)
        try:
            for_account = getattr(self._client, "for_account", None)
            client: Any = (
                for_account(owner)
                if owner and callable(for_account)
                else self._client
            )
            current = client.get_nameservers(key)
        except Exception as exc:  # noqa: BLE001 - 写入已成功，回读失败标记未确认
            return RegistrarUpdateResult(
                verified=False,
                message=f"Spaceship 写入请求已成功，但回读失败：{exc}",
            )
        if current is None:
            return RegistrarUpdateResult(
                verified=False,
                message="Spaceship 写入请求已成功，但回读不到该域名的 NS，无法确认是否生效。",
            )
        readback = normalize_nameservers(current)
        if set(readback) == set(target):
            with self._cache_lock:
                self._cache[key] = self._domain_from_response(
                    key, owner, current
                )
            return RegistrarUpdateResult(verified=True, nameservers=readback)
        return RegistrarUpdateResult(
            verified=False,
            nameservers=readback,
            message=f"Spaceship 回读 NS 与目标不一致：{list(readback)}",
        )

    def close(self) -> None:
        close = getattr(self._client, "close", None)
        if callable(close):
            close()


def create_provider(config_path: Path | None, account: str) -> SpaceshipProvider:
    if config_path is None:
        raise RegistrarConfigError("Spaceship 适配器缺少配置文件路径")
    client = load_spaceship_client(config_path, account)
    return SpaceshipProvider(client, account=account, config_path=config_path)
