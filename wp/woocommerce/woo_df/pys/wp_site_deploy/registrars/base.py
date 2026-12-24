"""域名商适配器公共契约。

新域名商适配器放在 ``registrars/providers/<name>.py``，按本文件约定实现；
批量 NS 更新逻辑由 ``registrars.engine`` 统一编排，不依赖具体域名商。

适配器约定：
- ``name`` 使用小写稳定标识，与配置文件名、``--registrar-config NAME=PATH`` 对应；
- ``find_domain`` 确认域名归属并读取当前 NS：确认不属于本域名商时返回 ``None``；
  鉴权、网络或无法判断时抛出异常（不要吞成 ``None``，否则会被误判为需手动改 NS）；
- ``find_domain`` 无法读取当前 NS 时，返回 ``RegistrarDomain(..., nameservers_known=False)``；
- ``nameserver_limits`` 声明支持的 NS 数量范围，默认 ``(2, 6)``；
- ``update_nameservers`` 只在当前 NS 未知或与目标不一致时由引擎调用，应幂等、线程安全；
  可返回 ``RegistrarUpdateResult`` 报告写后回读结果，返回 ``None`` 时由引擎尝试回读；
- 支持 DNSSEC 的适配器声明 ``dnssec.read`` / ``dnssec.disable`` 能力并实现
  ``read_dnssec`` / ``disable_dnssec``；只读或未实现时保持默认异常即可，由引擎跳过或按不支持处理；
- 日志与异常信息不得输出 API Key/Secret 等凭据。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar
from urllib.parse import urlsplit


class RegistrarError(RuntimeError):
    """域名商适配层的可预期错误基类。"""


class RegistrarConfigError(RegistrarError):
    """配置文件缺失、格式错误或账号不可用。"""


class RegistrarAuthError(RegistrarError):
    """凭据无效或权限不足。"""


class RegistrarConnectionError(RegistrarError):
    """网络错误或上游暂时不可用。

    ``retryable=False`` 用于明确不应自动重试的连接类错误（如代理配置无效、
    Cloudflare 挑战页）；普通超时/5xx 默认可重试。
    """

    def __init__(self, message: str, *, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = retryable


class RegistrarRateLimitError(RegistrarError):
    """请求触发上游限流。"""

    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


def validate_proxy_url(
    raw: str,
    *,
    label: str = "代理",
    error_type: type[Exception] = RegistrarConfigError,
) -> str:
    """校验并规范化单个显式代理 URL；空字符串表示未配置。"""
    text = str(raw or "").strip()
    if not text:
        return ""
    parsed = urlsplit(text)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise error_type(
            f"{label} 配置无效：需要 http:// 或 https:// 代理 URL。"
        )
    return text


def proxy_mapping_from_url(
    raw: str,
    *,
    label: str = "代理",
    error_type: type[Exception] = RegistrarConfigError,
) -> dict[str, str] | None:
    """把显式代理 URL 转成 requests 的 http/https 映射。"""
    text = validate_proxy_url(raw, label=label, error_type=error_type)
    return {"http": text, "https": text} if text else None


@dataclass(frozen=True)
class RegistrarDomain:
    """域名在某个 API 域名商中的归属与当前 nameservers。"""

    domain: str
    account: str = ""
    nameservers: tuple[str, ...] = ()
    raw: Mapping[str, Any] = field(default_factory=dict)
    nameservers_known: bool = True


@dataclass(frozen=True)
class RegistrarUpdateResult:
    """NS 写入及回读结果。

    ``verified=True`` 表示已确认更新成功（回读确认，或服务商无回读接口/回读受阻但写入请求
    成功且响应一致，例如 Ultahost、Wix）；``verified=False`` 表示写入请求结果不明、
    无法确认成功或回读/回显不一致，引擎会记为 ``unverified``。
    """

    verified: bool = True
    nameservers: tuple[str, ...] = ()
    message: str = ""


@dataclass(frozen=True)
class RegistrarDnssecSnapshot:
    """域名在注册商侧的 DNSSEC 状态快照。

    ``status`` 取值为 ``enabled``、``disabled`` 或 ``unknown``；字段缺失或互相冲突时
    保守归为 ``unknown``（任一启用信号命中则归为 ``enabled``）。
    """

    status: str = "unknown"
    is_dnssec_enabled: bool | None = None
    dnssec: str | None = None


@dataclass(frozen=True)
class RegistrarDnssecResult:
    """DNSSEC 关闭及回读结果。

    ``verified=True`` 且 ``changed=False`` 表示读取时已经是关闭状态、未提交写请求；
    ``verified=True`` 且 ``changed=True`` 表示写入后回读确认已关闭；``verified=False``
    表示写入可能已提交但无法回读确认或回读不一致，引擎会记为 ``unverified``。
    """

    verified: bool = True
    changed: bool = False
    before: str = "unknown"
    readback: str = ""
    message: str = ""


def normalize_nameservers(value: Any) -> tuple[str, ...]:
    """把响应对象/列表/分隔字符串归一化为小写、去尾点、去重的主机元组。"""
    if isinstance(value, Mapping):
        value = (
            value.get("hosts")
            or value.get("nameservers")
            or value.get("nameserver")
            or value.get("name_servers")
            or []
        )
    if isinstance(value, str):
        value = value.replace(";", ",").split(",")
    if not isinstance(value, (list, tuple, set)):
        return ()
    result: list[str] = []
    for item in value:
        if isinstance(item, Mapping):
            item = (
                item.get("host")
                or item.get("nameserver")
                or item.get("name")
                or ""
            )
        text = str(item or "").strip().lower().rstrip(".")
        if text and text not in result:
            result.append(text)
    return tuple(result)


def validate_nameservers(
    nameservers: Sequence[str],
    *,
    provider: str,
    limits: tuple[int, int] = (2, 6),
) -> tuple[str, ...]:
    """校验目标 NS 数量与重复项，返回归一化后的主机元组。"""
    hosts = [
        str(item).strip().lower().rstrip(".")
        for item in nameservers
        if str(item).strip()
    ]
    if len(hosts) != len(set(hosts)):
        raise RegistrarError(f"{provider} 的名称服务器不能重复")
    target = normalize_nameservers(hosts)
    low, high = limits
    if len(target) < low:
        raise RegistrarError(f"{provider} 至少需要 {low} 个名称服务器")
    if len(target) > high:
        raise RegistrarError(f"{provider} 最多支持 {high} 个名称服务器")
    return target


class RegistrarProvider(ABC):
    """API 域名商适配器接口。"""

    name: ClassVar[str] = ""
    capabilities: ClassVar[frozenset[str]] = frozenset(
        {"nameservers.read", "nameservers.update", "domains.lookup"}
    )
    nameserver_limits: ClassVar[tuple[int, int]] = (2, 6)

    @abstractmethod
    def find_domain(self, domain: str) -> RegistrarDomain | None:
        """返回域名归属账号与当前 NS；确认不属于本域名商时返回 ``None``。"""

    def find_domain_with_account_hint(
        self, domain: str, account_hint: str
    ) -> RegistrarDomain | None:
        """按主表提供的注册商账号参考优先查找归属。

        默认忽略账号提示并走完整查找；支持账号定位的适配器可覆盖此方法，
        先查询指定账号，未命中时再回退完整查找。
        """
        return self.find_domain(domain)

    @abstractmethod
    def update_nameservers(
        self,
        domain: str,
        nameservers: Sequence[str],
        *,
        account: str = "",
    ) -> RegistrarUpdateResult | None:
        """把域名 NS 更新为给定主机列表（由引擎在需要变更时调用）。"""

    def read_dnssec(
        self,
        domain: str,
        *,
        account: str = "",
    ) -> RegistrarDnssecSnapshot:
        """实时读取域名 DNSSEC 状态；未实现 DNSSEC 能力的适配器应抛出异常。"""
        raise RegistrarError(
            f"{self.name or self.__class__.__name__} 未实现 DNSSEC 状态读取"
        )

    def disable_dnssec(
        self,
        domain: str,
        *,
        account: str = "",
    ) -> RegistrarDnssecResult:
        """关闭域名 DNSSEC 并回读确认；实现必须幂等并按状态避免重复写入。"""
        raise RegistrarError(
            f"{self.name or self.__class__.__name__} 未实现 DNSSEC 关闭"
        )

    def describe(self) -> str:
        """返回不含凭据的适配器摘要，供日志与结果输出使用。"""
        return self.name or self.__class__.__name__

    def close(self) -> None:
        """释放连接/会话；默认无操作。"""
