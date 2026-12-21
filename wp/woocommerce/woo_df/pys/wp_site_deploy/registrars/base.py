"""域名商适配器公共契约。

新域名商适配器放在 ``registrars/providers/<name>.py``，按本文件约定实现；
批量 NS 更新逻辑由 ``registrars.engine`` 统一编排，不依赖具体域名商。

适配器约定：
- ``name`` 使用小写稳定标识，与配置文件名、``--registrar-config NAME=PATH`` 对应；
- ``find_domain`` 确认域名归属并读取当前 NS：确认不属于本域名商时返回 ``None``；
  鉴权、网络或无法判断时抛出异常（不要吞成 ``None``，否则会被误判为需手动改 NS）；
- ``update_nameservers`` 只在当前 NS 与目标不一致时由引擎调用，应幂等、线程安全；
- 日志与异常信息不得输出 API Key/Secret 等凭据。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar


class RegistrarError(RuntimeError):
    """域名商适配层的可预期错误基类。"""


class RegistrarConfigError(RegistrarError):
    """配置文件缺失、格式错误或账号不可用。"""


class RegistrarAuthError(RegistrarError):
    """凭据无效或权限不足。"""


class RegistrarConnectionError(RegistrarError):
    """网络错误或上游暂时不可用。"""


@dataclass(frozen=True)
class RegistrarDomain:
    """域名在某个 API 域名商中的归属与当前 nameservers。"""

    domain: str
    account: str = ""
    nameservers: tuple[str, ...] = ()
    raw: Mapping[str, Any] = field(default_factory=dict)


def normalize_nameservers(value: Any) -> tuple[str, ...]:
    """把响应对象/列表/分隔字符串归一化为小写、去尾点、去重的主机元组。"""
    if isinstance(value, Mapping):
        value = (
            value.get("hosts")
            or value.get("nameservers")
            or value.get("name_servers")
            or []
        )
    if isinstance(value, str):
        value = value.replace(";", ",").split(",")
    if not isinstance(value, (list, tuple, set)):
        return ()
    result: list[str] = []
    for item in value:
        text = str(item or "").strip().lower().rstrip(".")
        if text and text not in result:
            result.append(text)
    return tuple(result)


class RegistrarProvider(ABC):
    """API 域名商适配器接口。"""

    name: ClassVar[str] = ""
    capabilities: ClassVar[frozenset[str]] = frozenset(
        {"nameservers.read", "nameservers.update", "domains.lookup"}
    )

    @abstractmethod
    def find_domain(self, domain: str) -> RegistrarDomain | None:
        """返回域名归属账号与当前 NS；确认不属于本域名商时返回 ``None``。"""

    @abstractmethod
    def update_nameservers(
        self,
        domain: str,
        nameservers: Sequence[str],
        *,
        account: str = "",
    ) -> None:
        """把域名 NS 更新为给定主机列表（由引擎在需要变更时调用）。"""

    def close(self) -> None:
        """释放连接/会话；默认无操作。"""
