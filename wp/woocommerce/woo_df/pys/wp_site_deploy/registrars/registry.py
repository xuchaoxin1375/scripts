"""域名商适配器发现、配置解析与实例构建。

约定：新增域名商只需在 ``registrars/providers/`` 下增加 ``<name>.py``，导出
``create_provider(config_path, account)``；可选导出 ``PROVIDER_NAME``（默认取模块名）
与 ``default_config_candidates()``（用于自动发现默认配置）。模块会被自动导入并注册。
"""

from __future__ import annotations

import contextlib
import importlib
import inspect
import pkgutil
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from .base import RegistrarConfigError, RegistrarError, RegistrarProvider

ProviderFactory = Callable[..., RegistrarProvider]
DefaultCandidates = Callable[[], Sequence[Path]]
_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_-]*$")


@dataclass(frozen=True)
class RegistrarSpec:
    """一次显式域名商配置：名称、配置文件路径、账号选择与可选代理。"""

    name: str
    config_path: Path | None = None
    account: str = ""
    proxy: str = ""


@dataclass(frozen=True)
class _Registration:
    name: str
    factory: ProviderFactory
    default_config_candidates: DefaultCandidates | None = None


_REGISTRY: dict[str, _Registration] = {}
_DISCOVERED = False


def register_provider(
    name: str,
    factory: ProviderFactory,
    *,
    default_config_candidates: DefaultCandidates | None = None,
    replace: bool = False,
) -> None:
    """注册一个域名商适配器工厂（供适配器模块或测试使用）。"""
    key = str(name or "").strip().lower()
    if not _NAME_PATTERN.fullmatch(key):
        raise RegistrarConfigError(f"域名商标识不合法：{name!r}")
    if not callable(factory):
        raise RegistrarConfigError(f"域名商 {key!r} 的工厂不可调用")
    if key in _REGISTRY and not replace:
        raise RegistrarConfigError(f"域名商适配器重复注册：{key}")
    _REGISTRY[key] = _Registration(
        name=key,
        factory=factory,
        default_config_candidates=default_config_candidates,
    )


def register_provider_module(module: object) -> None:
    """按适配器模块约定注册（模块需导出 ``create_provider``）。"""
    module_name = getattr(module, "__name__", "").rsplit(".", 1)[-1]
    name = str(getattr(module, "PROVIDER_NAME", "") or module_name).strip().lower()
    factory = getattr(module, "create_provider", None)
    if not callable(factory):
        raise RegistrarConfigError(
            f"域名商模块 {module_name} 缺少可调用的 create_provider(config_path, account)"
        )
    defaults = getattr(module, "default_config_candidates", None)
    register_provider(
        name,
        cast(ProviderFactory, factory),
        default_config_candidates=(
            cast(DefaultCandidates, defaults) if callable(defaults) else None
        ),
    )


def discover_providers() -> None:
    """导入 ``registrars.providers`` 下的所有适配器模块。

    默认按适配器名称排序，但把 Spaceship 放在首位：它通常是历史主账号，
    可避免自动发现全部域名商后为每个主流域名先请求其他域名商。
    """
    global _DISCOVERED
    if _DISCOVERED:
        return
    from . import providers as providers_pkg

    infos = [
        info
        for info in pkgutil.iter_modules(providers_pkg.__path__)
        if not info.name.startswith("_")
    ]
    infos.sort(key=lambda info: (info.name != "spaceship", info.name))
    for info in infos:
        module = importlib.import_module(f"{__package__}.providers.{info.name}")
        if getattr(module, "PROVIDER_NAME", None) is None and not callable(
            getattr(module, "create_provider", None)
        ):
            continue
        register_provider_module(module)
    _DISCOVERED = True


def available_providers() -> list[str]:
    discover_providers()
    return sorted(_REGISTRY)


def resolve_registrar_config_path(
    name: str,
    explicit: str | Path | None = None,
) -> Path | None:
    """解析指定域名商的配置文件；显式路径必须存在，否则检查默认候选。"""
    discover_providers()
    key = str(name or "").strip().lower()
    if explicit not in (None, ""):
        path = Path(str(explicit)).expanduser()
        if not path.exists():
            raise RegistrarConfigError(f"域名商 {key} 配置文件不存在：{path}")
        return path
    registration = _REGISTRY.get(key)
    if registration is None or registration.default_config_candidates is None:
        return None
    for candidate in registration.default_config_candidates():
        path = Path(candidate).expanduser()
        if path.exists():
            return path
    return None


def _ensure_registered(name: str) -> _Registration:
    discover_providers()
    key = str(name or "").strip().lower()
    if not _NAME_PATTERN.fullmatch(key):
        raise RegistrarConfigError(f"域名商标识不合法：{name!r}")
    if key not in _REGISTRY:
        try:
            module = importlib.import_module(f"{__package__}.providers.{key}")
        except ModuleNotFoundError as exc:
            known = "、".join(sorted(_REGISTRY)) or "(无)"
            raise RegistrarConfigError(
                f"未接入域名商适配器 {key!r}；已发现适配器：{known}"
            ) from exc
        register_provider_module(module)
    return _REGISTRY[key]


def _factory_accepts_proxy(factory: ProviderFactory) -> bool:
    try:
        signature = inspect.signature(factory)
    except (TypeError, ValueError):
        return False
    for parameter in signature.parameters.values():
        if parameter.kind is inspect.Parameter.VAR_KEYWORD:
            return True
        if parameter.name == "proxy" and parameter.kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        ):
            return True
    return False


def build_providers(
    specs: Sequence[RegistrarSpec] = (),
    *,
    discover_defaults: bool = True,
    skip_invalid_defaults: bool = False,
    warnings: list[str] | None = None,
    proxies: Mapping[str, str] | None = None,
) -> list[RegistrarProvider]:
    """根据显式配置与默认配置发现构建域名商客户端列表。

    ``skip_invalid_defaults=True`` 时，自动发现但配置不可用（例如缺少
    api key/token）的域名商会记录警告并跳过，不影响其他可用域名商；
    显式通过 ``--registrar-config`` 指定的配置仍严格报错。
    ``proxies`` 按域名商标识提供显式代理 URL；适配器工厂需接受 ``proxy``
    关键字参数，否则配置代理时会直接报错。
    """
    discover_providers()
    proxy_map = {
        str(name or "").strip().lower(): str(url or "").strip()
        for name, url in (proxies or {}).items()
        if str(name or "").strip() and str(url or "").strip()
    }
    explicit_names = {str(spec.name or "").strip().lower() for spec in specs}
    merged: dict[str, RegistrarSpec] = {}
    for spec in specs:
        key = str(spec.name or "").strip().lower()
        _ensure_registered(key)
        if key in merged:
            raise RegistrarConfigError(f"重复指定域名商配置：{key}")
        config_path = resolve_registrar_config_path(key, spec.config_path)
        proxy = str(spec.proxy or proxy_map.get(key, "") or "").strip()
        merged[key] = RegistrarSpec(
            key, config_path, str(spec.account or "").strip(), proxy
        )

    if discover_defaults:
        for name in _REGISTRY:
            if name in merged:
                continue
            path = resolve_registrar_config_path(name, None)
            if path is not None:
                merged[name] = RegistrarSpec(
                    name, path, "", proxy_map.get(name, "")
                )

    providers: list[RegistrarProvider] = []
    try:
        for spec in merged.values():
            registration = _REGISTRY[spec.name]
            path = spec.config_path
            if path is None:
                path = resolve_registrar_config_path(spec.name, None)
            if path is None:
                raise RegistrarConfigError(
                    f"域名商 {spec.name!r} 未找到配置文件；"
                    f"请用 --registrar-config {spec.name}=/path/to/config 指定"
                )
            accepts_proxy = _factory_accepts_proxy(registration.factory)
            if spec.proxy and not accepts_proxy:
                raise RegistrarConfigError(
                    f"域名商 {spec.name!r} 适配器暂不支持独立代理配置。"
                )
            try:
                if accepts_proxy:
                    provider = registration.factory(
                        path, spec.account, proxy=spec.proxy
                    )
                else:
                    provider = registration.factory(path, spec.account)
                providers.append(provider)
            except RegistrarConfigError as exc:
                if skip_invalid_defaults and spec.name not in explicit_names:
                    message = (
                        f"已跳过自动发现的域名商 {spec.name!r} 配置"
                        f"（{path.name}）：{exc}"
                    )
                    if warnings is not None:
                        warnings.append(message)
                    continue
                raise
            except RegistrarError:
                raise
            except Exception as exc:
                raise RegistrarConfigError(
                    f"加载域名商 {spec.name!r} 失败：{exc}"
                ) from exc
    except Exception:
        close_providers(providers)
        raise
    return providers


def close_providers(providers: Sequence[RegistrarProvider]) -> None:
    for provider in providers:
        close = getattr(provider, "close", None)
        if callable(close):
            with contextlib.suppress(Exception):
                close()
