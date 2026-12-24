#!/usr/bin/env python3
"""spaceship_api.py — Spaceship 域名管理 API 客户端(CLI + 可复用库)

设计约定(2.0)
--------------
1. **stdout 只放数据**,stderr 只放诊断。所有进度/警告走 ``logging``,
   因此 ``... > out.json`` / ``| jq`` 拿到的永远是干净数据。
   默认级别为 ``INFO``:正常执行输出过程日志与结果摘要(含输出文件的绝对路径)、
   警告与长任务进度(批量导出每 5 秒一行),``-q`` 只保留警告及以上,
   ``-v`` / ``-vv`` 看请求明细(DEBUG),也可用 ``--log-level`` 显式指定。
2. **库不打印、不交互、不退出**。模块导入无副作用;需要交互的选择逻辑
   只在显式传入 CLI 参数时启用(且非 TTY 时报错而不是卡住)。
3. **错误是类型化的**。网络/鉴权/权限/限流/未找到分别抛不同异常,并携带
   HTTP 状态码与 ``detail``,不再出现 "请求失败" 这种无信息量的话。
4. **只重试幂等请求**。GET/PUT/DELETE 遇 429/5xx/连接错误按指数退避重试,
   POST(注册/续费/转移)一律不重试,避免重复下单。
5. **多账号并发不共享可变状态**。每个账号一个客户端实例,
   ``update_nameservers`` 不再偷偷改写 ``self.api_key``(旧实现存在串号风险)。
6. **日志可分级、可定向**。logger 层级 ``spaceship_api`` / ``.http`` / ``.health``,
   级别阶梯 ``DEBUG → INFO → NOTICE → WARNING → ERROR``;
   支持 ``--log-level http=DEBUG``、``--log-json``、滚动文件与 TTY 彩色;
   颜色与 JSON 互斥,重定向时不会污染文件。

开发参考 Spaceship API 文档: https://docs.spaceship.dev/

经验备注(踩坑记录)
-------------------
- **域名被取消**(最严重的一级,不只是 suspend),API 可能完全查不到该域名,
  此时 ``get-domain`` 返回 None / 退出码 3 是正常的,不代表代理有问题。
- **运行环境的代理**若配置不当,会表现为 ``unreachable``(超时/连接失败),
  即使域名确实存在且正常。先查 ``HTTP_PROXY``/``HTTPS_PROXY``/DNS。
- **账号被封禁/注销**时,Spaceship 通常直接吊销 API 凭证并返回 **401**,
  而不是 403。因此 ``invalid_credentials`` 需要同时怀疑"key 被删"和"账号没了"。
- **转移码不是所有域名都能取**:已过期/赎回期,以及因滥用被 suspend 的域名,
  ``GET /domains/{domain}/transfer/auth-code`` 会返回 422;这类域名不会被自动解锁,
  ``export-transfer-codes`` 会逐条记录错误并继续处理其他域名。
  需要单独关闭这些域名的转移锁时用 ``unlock-domains``(默认 dry-run)。
- 官方没有账号状态端点,``check_account_health`` 是基于探测的推断,
  不是权威结论;它把"403 且连不存在的域名也 403"作为账号级拦截的判据。
"""

from __future__ import annotations

import argparse
import copy
import csv
import io
import json
import logging
import math
import os
import random
import sys
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from logging.handlers import RotatingFileHandler
from threading import Event, Lock, Semaphore
from typing import Any, Self

try:  # 依赖缺失时给出可执行的修复命令,而不是裸 ImportError 堆栈
    import requests
    from requests.adapters import HTTPAdapter
except ImportError as exc:  # pragma: no cover - 环境问题
    raise SystemExit(
        "缺少依赖 requests,请先执行: python -m pip install requests"
    ) from exc

__all__ = [
    "DEFAULT_CONFIG_PATH",
    "DEFAULT_CSV_FIELDS",
    "DEPLOY_CONFIGS",
    "DOMAIN_STATUS_CHOICES",
    "LOG",
    "LOG_HEALTH",
    "LOG_HTTP",
    "TRANSFER_CSV_FIELDS",
    "UNLOCK_CSV_FIELDS",
    "VERSION",
    "APIClient",
    "AccountHealth",
    "ConfigError",
    "DomainNotFoundError",
    "HealthStatus",
    "SpaceshipAPIError",
    "SpaceshipAuthError",
    "SpaceshipConnectionError",
    "SpaceshipError",
    "SpaceshipForbiddenError",
    "SpaceshipNotFoundError",
    "SpaceshipRateLimitError",
    "days_until_expiration",
    "default_transfer_csv_path",
    "default_unlock_csv_path",
    "domain_problems",
    "domain_to_csv_row",
    "domain_transfer_lock_status",
    "export_domains_to_csv",
    "export_health_to_csv",
    "export_transfer_codes_to_csv",
    "export_unlock_report_to_csv",
    "filter_domains_by_status",
    "filter_out_expired",
    "format_problem_summary",
    "get_auth",
    "is_abnormal_domain",
    "is_expired_domain",
    "is_normal_domain",
    "is_suspended_domain",
    "load_config",
    "main",
    "normalize_to_account_rows",
    "parse_expiration_date",
    "parse_level",
    "resolve_csv_fields",
    "resolve_default_config_path",
    "setup_logging",
]

VERSION = "2.3.0"

# ---------------------------------------------------------------- 常量与路径

# 跨平台 home 目录(不依赖 pathlib,保持与旧脚本一致的行为)
HOME = os.environ.get("USERPROFILE") or os.environ.get("HOME") or os.path.expanduser("~")
DESKTOP = os.path.join(HOME, "Desktop")
_DESKTOP_DEPLOY_CONFIGS = os.path.join(DESKTOP, "deploy_configs")
_REPO_DEPLOY_CONFIGS = os.path.abspath(
    os.path.join(
        os.path.dirname(__file__),
        "..",
        "..",
        "..",
        "..",
        "..",
        "..",
        "configs",
        "deploy_configs",
    )
)


def _resolve_deploy_configs() -> str:
    """选择配置目录：环境变量 > 任一目录的 CSV > 备用 CSV > JSON > 桌面默认。"""
    env = os.environ.get("DEPLOY_CONFIGS")
    if env:
        return env
    bases = (_DESKTOP_DEPLOY_CONFIGS, _REPO_DEPLOY_CONFIGS)
    for relative in (
        "spaceship_config.csv",
        os.path.join("domain_accounts", "spaceship.csv"),
        "spaceship_config.json",
    ):
        for base in bases:
            if os.path.exists(os.path.join(base, relative)):
                return base
    return _DESKTOP_DEPLOY_CONFIGS


DEPLOY_CONFIGS = _resolve_deploy_configs()
#: 默认配置文件名:优先 CSV,其次备用路径 domain_accounts/spaceship.csv,最后回退 JSON。
_DEFAULT_CONFIG_FILENAMES = ("spaceship_config.csv", "spaceship_config.json")
_DEFAULT_CONFIG_FALLBACK = os.path.join("domain_accounts", "spaceship.csv")
DEFAULT_CONFIG_PATH = os.path.join(DEPLOY_CONFIGS, _DEFAULT_CONFIG_FILENAMES[0])

BASE_URL = "https://spaceship.dev/api/v1"

# 连接/读取超时(秒)。Spaceship 单次响应通常在 1s 内,30s 已非常宽松。
CONNECT_TIMEOUT = 10.0
READ_TIMEOUT = 30.0
TIMEOUT = READ_TIMEOUT  # 兼容旧名字

DEFAULT_MAX_RETRIES = 3
BACKOFF_BASE = 1.0
BACKOFF_CAP = 30.0
RETRY_STATUS = frozenset({429, 500, 502, 503, 504})
IDEMPOTENT_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "PUT", "DELETE"})
PAGE_SIZE = 100
MAX_PAGES = 500  # 防御性上限:防止服务端分页异常导致死循环
#: 批量列出域名时,进度行之间的最短间隔(秒);首尾行不受限制
LIST_PROGRESS_INTERVAL = 2.0

# 转移码批量导出的并发与进度。官方限流:取码/改锁 5 次/域名/300 秒,
# 域名列表 300 次/用户/300 秒;单账号并发压低到 4,避免触发账号级限流。
DEFAULT_TRANSFER_WORKERS = 8
DEFAULT_TRANSFER_ACCOUNT_WORKERS = 4
TRANSFER_PROGRESS_INTERVAL = 5.0

# 域名 CSV 导出的默认列(顺序即 CSV 列顺序,可用 --csv-fields 自定义子集)
DEFAULT_CSV_FIELDS = [
    "account",
    "name",
    "unicodeName",
    "registrationDate",
    "expirationDate",
    "autoRenew",
    "isPremium",
    "lifecycleStatus",
    "verificationStatus",
    "eppStatuses",
    "suspensions",
    "nsProvider",
    "nameservers",
    "privacyLevel",
    "problems",
    # 派生状态:按导出时刻计算,便于在 Excel 里直接筛选
    "isExpired",
    "daysUntilExpiry",
    "isSuspended",
    "lockStatus",
    # API 原始字段中此前未落表的补充
    "privacyContactForm",
    "registrantContactId",
    "adminContactId",
    "techContactId",
    "billingContactId",
    "contactAttributes",
    "exportedAt",
]
ALLOWED_CSV_FIELDS = frozenset(DEFAULT_CSV_FIELDS)

# 转移码导出的 CSV 列(顺序即列顺序)。
#: authCode / authCodeExpires 属于敏感凭据,只写文件,不写日志。
TRANSFER_CSV_FIELDS = [
    "account",
    "name",
    "unicodeName",
    "registrationDate",
    "expirationDate",
    "lifecycleStatus",
    "verificationStatus",
    "eppStatuses",
    "problems",
    "lockStatusBefore",
    "unlockResult",
    "lockStatusAfter",
    "authCode",
    "authCodeExpires",
    "status",
    "error",
    "checkedAt",
]

# 批量解锁报告列(不含转移码,可安全用于复核)。
UNLOCK_CSV_FIELDS = [
    "account",
    "name",
    "lifecycleStatus",
    "expirationDate",
    "problems",
    "lockStatusBefore",
    "unlockResult",
    "lockStatusAfter",
    "status",
    "error",
    "checkedAt",
]

# 域名状态过滤可选值
#   all       全部
#   normal    正常 = 未停用且未过期(具备建站的基本条件)
#   suspended 被停用
#   abnormal  异常 = **不可用** = 停用 ∪ 过期(不能建站提供访问的都算)
#   expired   仅已过期(不论是否被停用)
DOMAIN_STATUS_CHOICES = ("all", "normal", "suspended", "abnormal", "expired")

#: 这些验证状态算失败;仅作为风险信号,不影响"是否可用"的判定
FAILED_VERIFICATION = frozenset({"failed", "rejected", "declined"})

HEALTH_CSV_FIELDS = [
    "account",
    "status",
    "usable",
    "httpStatus",
    "domainTotal",
    "suspendedCount",
    "expiredCount",
    "suspensionReasons",
    "latencyMs",
    "detail",
    "checkedAt",
    "error",
]

# 退出码(供 shell / CI 判断)
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_CONFIG = 2
EXIT_NOT_FOUND = 3
EXIT_AUTH = 4
EXIT_UNREACHABLE = 5

# 联系人字段:CLI 用 snake_case,API 要 camelCase,统一在这里映射
CONTACT_FIELD_MAP = {
    "first_name": "firstName",
    "last_name": "lastName",
    "email": "email",
    "country": "country",
    "phone": "phone",
    "organization": "organization",
    "address1": "address1",
    "address2": "address2",
    "city": "city",
    "state_province": "stateProvince",
    "postal_code": "postalCode",
    "phone_ext": "phoneExt",
    "fax": "fax",
    "fax_ext": "faxExt",
    "tax_number": "taxNumber",
}

LOGGER_NAMESPACE = "spaceship_api"
LOG = logging.getLogger(LOGGER_NAMESPACE)
LOG.addHandler(logging.NullHandler())  # 库被 import 时保持静默
# 子 logger:继承 spaceship_api 的 handler,但可单独设级别(--log-level http=DEBUG)
LOG_HTTP = logging.getLogger("spaceship_api.http")
LOG_HEALTH = logging.getLogger("spaceship_api.health")


# ---------------------------------------------------------------- 异常体系


class SpaceshipError(Exception):
    """本模块所有异常的基类。"""


class ConfigError(SpaceshipError, ValueError):
    """配置文件缺失/格式错误。

    同时继承 ``ValueError``,以便既有调用方
    ``except (OSError, ValueError)`` 仍能捕获(domain_fix 依赖此行为)。
    """


class SpaceshipAPIError(SpaceshipError):
    """服务端返回了非 2xx 响应。"""

    def __init__(
        self,
        status_code: int,
        detail: str = "",
        *,
        code: str = "",
        method: str = "",
        endpoint: str = "",
        request_id: str = "",
        retry_after: float | None = None,
        payload: Any = None,
    ) -> None:
        self.status_code = status_code
        self.detail = detail or ""
        self.code = code or ""
        self.method = method
        self.endpoint = endpoint
        self.request_id = request_id
        self.retry_after = retry_after
        self.payload = payload
        super().__init__(self._message())

    def _message(self) -> str:
        parts = [f"HTTP {self.status_code}"]
        if self.code:
            parts.append(f"code={self.code}")
        if self.detail:
            parts.append(self.detail)
        if self.request_id:
            parts.append(f"requestId={self.request_id}")
        head = f"{self.method} {self.endpoint}".strip()
        prefix = f"{head}: " if head else ""
        return prefix + " | ".join(parts)

    def __str__(self) -> str:  # 已含完整上下文
        return self._message()

    @property
    def is_auth_error(self) -> bool:
        return self.status_code == 401

    @property
    def is_forbidden(self) -> bool:
        return self.status_code == 403

    @property
    def is_rate_limited(self) -> bool:
        return self.status_code == 429


class SpaceshipAuthError(SpaceshipAPIError):
    """401:key/secret 无效、被撤销或缺失。"""


class SpaceshipForbiddenError(SpaceshipAPIError):
    """403:scope 不足,或账号被限制/封禁。"""


class SpaceshipNotFoundError(SpaceshipAPIError):
    """404:对象不存在。"""


class SpaceshipRateLimitError(SpaceshipAPIError):
    """429:超出速率限制。``retry_after`` 为服务端建议的等待秒数。"""


class SpaceshipConnectionError(SpaceshipError):
    """网络层失败(超时、DNS、代理、TLS)。"""

    def __init__(self, message: str, *, endpoint: str = "", cause: Any = None) -> None:
        self.endpoint = endpoint
        self.cause = cause
        text = f"{endpoint}: {message}" if endpoint else message
        super().__init__(text)


class DomainNotFoundError(SpaceshipError):
    """域名不在任何已配置账号下(本地判定,非 HTTP 404)。"""


def _select_probe_failure(
    failed: Sequence[tuple[str, SpaceshipError]],
) -> SpaceshipError:
    """从探测失败中选一个代表性异常,决定最终退出码(鉴权 > 网络 > 其他)。"""
    for kind in (SpaceshipAuthError, SpaceshipForbiddenError):
        for _name, exc in failed:
            if isinstance(exc, kind):
                return exc
    for _name, exc in failed:
        if isinstance(exc, SpaceshipConnectionError):
            return exc
    for _name, exc in failed:
        if isinstance(exc, SpaceshipAPIError):
            return exc
    return failed[0][1]


def _probe_failure_error(
    domain: str,
    failed: Sequence[tuple[str, SpaceshipError]],
    not_found: int,
) -> SpaceshipError:
    """把多账号探测失败汇总成与主失败类型一致的异常。"""
    details = "; ".join(f"{name}: {exc}" for name, exc in failed)
    suffix = f"; 其余 {not_found} 个账号未找到" if not_found else ""
    message = (
        f"无法确认域名 {domain} 的归属: "
        f"{len(failed)} 个账号探测失败({details}){suffix}"
    )
    primary = _select_probe_failure(failed)
    if isinstance(primary, (SpaceshipAuthError, SpaceshipForbiddenError)):
        return type(primary)(primary.status_code, message)
    if isinstance(primary, SpaceshipConnectionError):
        return SpaceshipConnectionError(
            message, endpoint=primary.endpoint, cause=primary
        )
    if isinstance(primary, SpaceshipAPIError):
        return type(primary)(
            primary.status_code,
            message,
            code=primary.code,
            method=primary.method,
            endpoint=primary.endpoint,
            request_id=primary.request_id,
            retry_after=primary.retry_after,
            payload=primary.payload,
        )
    if isinstance(primary, ConfigError):
        return ConfigError(message)
    return primary


# ---------------------------------------------------------------- 账号健康


class HealthStatus(str, Enum):
    """账号健康状态。取值同时用于 JSON/CSV 输出。"""

    HEALTHY = "healthy"  # 可正常调用,无停用域名
    DEGRADED = "degraded"  # 可调用,但存在被停用域名
    SUSPECTED_BANNED = "suspected_banned"  # 403 且鉴权探测也失败,或全部域名被停用
    FORBIDDEN = "forbidden"  # 403 但账号鉴权本身正常(多为 scope 不足)
    INVALID_CREDENTIALS = "invalid_credentials"  # 401
    RATE_LIMITED = "rate_limited"  # 429,账号本身正常
    UPSTREAM_ERROR = "upstream_error"  # 5xx
    UNREACHABLE = "unreachable"  # 超时/连接失败(常见于代理配置不当)
    CONFIG_ERROR = "config_error"  # 本地配置问题(缺 key 等)
    UNKNOWN = "unknown"


#: 这些状态下账号仍可继续干活(限流只是暂时)
USABLE_STATUSES = frozenset(
    {HealthStatus.HEALTHY, HealthStatus.DEGRADED, HealthStatus.RATE_LIMITED}
)


@dataclass
class AccountHealth:
    """单个账号的健康检查结果。"""

    account: str
    status: HealthStatus
    detail: str = ""
    http_status: int | None = None
    latency_ms: float | None = None
    domain_total: int | None = None
    suspended_count: int | None = None
    expired_count: int | None = None
    suspension_reasons: dict[str, int] = field(default_factory=dict)
    checked_at: str = ""
    error: str = ""

    @property
    def usable(self) -> bool:
        return self.status in USABLE_STATUSES

    def to_dict(self) -> dict[str, Any]:
        return {
            "account": self.account,
            "status": self.status.value,
            "usable": self.usable,
            "httpStatus": self.http_status,
            "latencyMs": None if self.latency_ms is None else round(self.latency_ms, 1),
            "domainTotal": self.domain_total,
            "suspendedCount": self.suspended_count,
            "expiredCount": self.expired_count,
            "suspensionReasons": dict(self.suspension_reasons),
            "detail": self.detail,
            "checkedAt": self.checked_at,
            "error": self.error,
        }

    def summary_line(self) -> str:
        """一行摘要,供人读表格使用。"""
        bits = [f"{self.account:<12}", f"{self.status.value:<20}"]
        bits.append(f"http={self.http_status if self.http_status is not None else '-':<4}")
        if self.domain_total is not None:
            bits.append(f"domains={self.domain_total}")
        if self.suspended_count:
            bits.append(f"suspended={self.suspended_count}")
        if self.latency_ms is not None:
            bits.append(f"{self.latency_ms:.0f}ms")
        if self.detail:
            bits.append(self.detail)
        return "  ".join(bits)


# ---------------------------------------------------------------- 小工具


def _now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def _mask(value: str | None, keep: int = 4) -> str:
    """脱敏,日志里只保留尾部若干位。"""
    text = str(value or "")
    if len(text) <= keep:
        return "****"
    return f"***{text[-keep:]}"


def _to_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, (tuple, set)):
        return list(value)
    return [value]


# ---------------------------------------------------------------- 日志
#
# 设计:
# - 日志只写 stderr(和可选的滚动文件),永不写 stdout —— stdout 留给数据。
# - 两级控制:logger 级别负责过滤,handler 级别设为 NOTSET,
#   这样 `--log-level http=DEBUG` 才能让子模块的 DEBUG 穿过全局 INFO 的 handler。
# - 终端是 TTY 才上色,重定向到文件/管道时自动关闭;`NO_COLOR` 环境变量优先。
# - `setup_logging` 幂等:重复调用只会重建本模块自己装的 handler,不会叠加。

_LOG_HANDLERS: list[logging.Handler] = []
#: 结果级日志:只用于"这一趟干了什么、结果写到哪",介于 INFO 与 WARNING 之间。
#: 默认级别就是它,所以正常执行只看到 1~2 行结论,进度噪音全部留在 INFO/DEBUG。
NOTICE_LEVEL = 25
logging.addLevelName(NOTICE_LEVEL, "NOTICE")

_LEVEL_COLORS = {
    logging.DEBUG: "\x1b[36m",  # cyan
    logging.INFO: "\x1b[32m",  # green
    NOTICE_LEVEL: "\x1b[1;36m",  # bold cyan
    logging.WARNING: "\x1b[33m",  # yellow
    logging.ERROR: "\x1b[31m",  # red
    logging.CRITICAL: "\x1b[1;31m",  # bold red
}
_RESET = "\x1b[0m"
_LEVEL_ALIASES = {
    "WARN": "WARNING",
    "FATAL": "CRITICAL",
    "ERR": "ERROR",
    "DBG": "DEBUG",
    "INF": "INFO",
}
#: logging 模块没有 NOTICE,需要单独登记才能被 parse_level 识别
_EXTRA_LEVELS = {"NOTICE": NOTICE_LEVEL}
#: 这些第三方 logger 在 DEBUG 下极其吵闹(每次连接都刷一行),固定压到 WARNING
_NOISY_LOGGERS = (
    "urllib3",
    "urllib3.connectionpool",
    "requests",
    "charset_normalizer",
)


def notice(message: str, *args: Any) -> None:
    """输出结果级日志(默认级别下可见)。

    用于"导出完成 → 文件路径"这类用户真正关心的结论,
    与 INFO(过程)区分开,避免默认输出啰嗦。
    """
    # 先把 stdout 冲掉,保证管道下"数据 → 结论"的先后顺序不乱
    try:
        sys.stdout.flush()
    except (OSError, ValueError):
        pass
    LOG.log(NOTICE_LEVEL, message, *args)


def parse_level(value: Any, default: int | None = logging.INFO) -> int | None:
    """把 ``DEBUG`` / ``warn`` / ``20`` 之类的写法转成 logging 级别。

    Args:
        value: 级别名称或数值
        default: 无法解析时的返回值(传 None 表示让调用方自行处理错误)

    Returns:
        int 级别,或 default
    """
    if isinstance(value, bool):  # bool 是 int 子类,单独挡掉
        return default
    if isinstance(value, int):
        return value
    text = str(value or "").strip().upper()
    if not text:
        return default
    text = _LEVEL_ALIASES.get(text, text)
    if text in _EXTRA_LEVELS:
        return _EXTRA_LEVELS[text]
    level = getattr(logging, text, None)
    if isinstance(level, int):
        return level
    try:
        return int(text)
    except ValueError:
        return default


def _supports_color(stream: Any) -> bool:
    """仅在交互终端上启用 ANSI 颜色。"""
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("TERM", "").lower() == "dumb":
        return False
    isatty = getattr(stream, "isatty", None)
    if not callable(isatty):
        return False
    try:
        return bool(isatty())
    except (ValueError, OSError):  # 流已关闭等
        return False


class _ColorFormatter(logging.Formatter):
    """把级别名补齐到 7 字符并按级别上色(颜色不影响对齐)。"""

    def __init__(self, fmt: str, datefmt: str, use_color: bool = True) -> None:
        super().__init__(fmt=fmt, datefmt=datefmt)
        self.use_color = use_color

    def format(self, record: logging.LogRecord) -> str:
        # 复制一份,避免改坏同一条记录(文件 handler 可能同时在用)
        clone = copy.copy(record)
        name = f"{record.levelname:<7}"
        if self.use_color:
            color = _LEVEL_COLORS.get(record.levelno)
            if color:
                name = f"{color}{name}{_RESET}"
        clone.levelname = name
        return super().format(clone)


class _JsonFormatter(logging.Formatter):
    """一行一个 JSON,方便 ``--log-json | jq`` 或采集到日志系统。"""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(
                record.created, UTC
            ).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "thread": record.threadName,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def _clear_handlers() -> None:
    """移除本模块安装过的 handler(保留 NullHandler,它不产生输出)。"""
    global _LOG_HANDLERS
    for handler in list(LOG.handlers):
        if isinstance(handler, logging.NullHandler):
            continue
        LOG.removeHandler(handler)
        try:
            handler.close()
        except (OSError, ValueError):
            pass
    _LOG_HANDLERS = []


def _apply_level_overrides(specs: Iterable[str]) -> dict[str, int]:
    """应用 ``logger=LEVEL`` 形式的覆盖,返回 {logger 名: 级别}。

    Raises:
        ValueError: 格式错误或级别无法解析
    """
    applied: dict[str, int] = {}
    for spec in specs or []:
        name, _, level_text = str(spec).partition("=")
        name = name.strip()
        if not name or not level_text.strip():
            raise ValueError(f"--log-level 格式应为 LEVEL 或 LOGGER=LEVEL,收到 {spec!r}")
        level = parse_level(level_text, default=None)
        if level is None:
            raise ValueError(f"无法识别的日志级别 {level_text!r}(来自 {spec!r})")
        # 允许写 http=DEBUG 或 spaceship_api.http=DEBUG
        full_name = name if name.startswith(LOGGER_NAMESPACE) else f"{LOGGER_NAMESPACE}.{name}"
        logging.getLogger(full_name).setLevel(level)
        applied[full_name] = level
    return applied


def _reset_child_levels() -> None:
    """把子 logger 级别复位,避免上一次配置残留。"""
    for child in (LOG_HTTP, LOG_HEALTH):
        child.setLevel(logging.NOTSET)


def setup_logging(
    level: int | str | None = None,
    *,
    log_file: str = "",
    quiet: bool = False,
    verbose: int | bool = 0,
    json_logs: bool = False,
    no_color: bool = False,
    max_bytes: int = 5 * 1024 * 1024,
    backups: int = 3,
    stream: Any = None,
    level_overrides: Iterable[str] | None = None,
) -> int:
    """配置本模块的日志输出(幂等)。

    级别优先级:``level`` 参数 > ``verbose`` / ``quiet`` > 环境变量 ``SP_LOG_LEVEL``
    > 默认 ``INFO``(过程日志、结果摘要、长任务进度与警告)。

    Args:
        level: 显式级别(名称或数值);None 表示按下面规则推断
        log_file: 滚动日志文件路径(空则只输出到终端);默认也会读 ``SP_LOG_FILE``
        quiet: 只保留 WARNING 及以上
        verbose: 0=默认(INFO);1+=DEBUG(请求明细)
        json_logs: 终端输出改为一行一个 JSON
        no_color: 关闭 ANSI 颜色(非 TTY 时本来就不上色)
        max_bytes: 单个日志文件大小上限,超出后滚动
        backups: 保留的历史日志文件数量
        stream: 自定义输出流(测试用,默认 sys.stderr)
        level_overrides: ``["http=DEBUG", "health=WARNING"]`` 形式的按模块覆盖

    Returns:
        实际生效的级别(int)
    """
    explicit = parse_level(level, default=None) if level is not None else None
    if level is not None and explicit is None:
        raise ValueError(f"无法识别的日志级别 {level!r}")

    verbosity = int(verbose or 0)
    if explicit is not None:
        effective = explicit
    elif verbosity >= 1:
        effective = logging.DEBUG
    elif quiet:
        effective = logging.WARNING
    else:
        env_level = parse_level(os.environ.get("SP_LOG_LEVEL"), default=None)
        effective = env_level if env_level is not None else logging.INFO

    _clear_handlers()
    _reset_child_levels()
    LOG.setLevel(effective)
    LOG.propagate = False

    console_stream = stream or sys.stderr
    use_color = not (no_color or json_logs) and _supports_color(console_stream)

    console = logging.StreamHandler(console_stream)
    # handler 不设级别,过滤统一交给 logger,否则子模块 DEBUG 会被全局 INFO 挡掉
    console.setLevel(logging.NOTSET)
    if json_logs:
        console.setFormatter(_JsonFormatter())
    else:
        console.setFormatter(
            _ColorFormatter(
                fmt="%(asctime)s %(levelname)s %(message)s",
                datefmt="%H:%M:%S",
                use_color=use_color,
            )
        )
    LOG.addHandler(console)
    _LOG_HANDLERS.append(console)

    file_path = log_file or os.environ.get("SP_LOG_FILE", "")
    if file_path:
        parent = os.path.dirname(os.path.abspath(file_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        file_handler = RotatingFileHandler(
            file_path,
            maxBytes=max(0, int(max_bytes)),
            backupCount=max(0, int(backups)),
            encoding="utf-8",
        )
        file_handler.setLevel(logging.NOTSET)
        file_handler.setFormatter(
            logging.Formatter(
                fmt="%(asctime)s %(levelname)-7s [%(threadName)s] %(name)s: %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
        )
        LOG.addHandler(file_handler)
        _LOG_HANDLERS.append(file_handler)

    for name in _NOISY_LOGGERS:
        logging.getLogger(name).setLevel(max(effective, logging.WARNING))

    _apply_level_overrides(level_overrides or [])

    LOG.debug(
        "日志已配置: level=%s stream=%s file=%s json=%s color=%s",
        logging.getLevelName(effective),
        type(console_stream).__name__,
        file_path or "-",
        json_logs,
        use_color,
    )
    return effective


# ---------------------------------------------------------------- 域名判定


def is_suspended_domain(domain: Any) -> bool:
    """域名是否被停用(``suspensions`` 非空即视为被停用)。"""
    if not isinstance(domain, dict):
        return False
    return bool(domain.get("suspensions"))


def is_normal_domain(domain: Any, *, now: datetime | None = None) -> bool:
    """域名是否正常(未停用且未过期),即具备建站的基本条件。

    过期域名即使仍处于宽限期、解析暂时还在,也不归入正常范畴;
    只判断是否被停用请用 :func:`is_suspended_domain`。
    这里只判断域名状态,不检查 DNS 解析、nameserver 或站点是否已部署。

    Args:
        domain: 域名对象
        now: 判定基准时间(默认当前 UTC 时间;测试或批量判定时可统一传入)
    """
    return not is_abnormal_domain(domain, now=now)


def domain_transfer_lock_status(domain: Any) -> str:
    """从 ``eppStatuses`` 判断转移锁状态。

    Returns:
        ``locked``(含 ``clientTransferProhibited``)/ ``unlocked`` / ``unknown``
        (列表缺失,无法判断)。
    """
    if not isinstance(domain, Mapping):
        return "unknown"
    statuses = domain.get("eppStatuses")
    if not isinstance(statuses, (list, tuple, set)):
        return "unknown"
    lowered = {str(item).strip().lower() for item in statuses}
    return "locked" if "clienttransferprohibited" in lowered else "unlocked"


def _is_fatal_transfer_error(exc: SpaceshipError) -> bool:
    """账号级失败:继续请求只会得到同样的错误,应停止本账号。"""
    if isinstance(
        exc,
        (
            SpaceshipAuthError,
            SpaceshipForbiddenError,
            SpaceshipRateLimitError,
            SpaceshipConnectionError,
        ),
    ):
        return True
    return isinstance(exc, SpaceshipAPIError) and exc.status_code >= 500


def parse_expiration_date(value: Any) -> datetime | None:
    """解析 ``expirationDate`` 为带时区的时间,失败返回 None。

    兼容 ISO-8601(含 Z/毫秒/时区偏移)、空格分隔与纯日期;无时区按 UTC 处理。
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    candidate = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    parsed: datetime | None
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        parsed = None
    if parsed is None:
        for fmt in (
            "%Y-%m-%dT%H:%M:%S.%fZ",
            "%Y-%m-%dT%H:%M:%SZ",
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d",
        ):
            try:
                parsed = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _sort_domain_items(
    items: Iterable[Mapping[str, Any]], order_by: str
) -> list[Mapping[str, Any]]:
    """按用户请求的字段本地排序。

    全量分页固定用 ``name`` 作为 API 排序键(域名唯一,分页稳定),
    拉取完成后再在本地恢复 ``--order-by`` 的展示顺序。
    """
    key = (order_by or "").strip()
    seq = list(items)
    if not key or key == "name":
        return sorted(seq, key=lambda item: str(item.get("name") or "").lower())
    if key in ("expirationDate", "registrationDate"):
        fallback = datetime.min.replace(tzinfo=UTC)

        def date_key(item: Mapping[str, Any]) -> tuple[bool, datetime]:
            parsed = parse_expiration_date(item.get(key))
            return (parsed is None, parsed or fallback)

        return sorted(seq, key=date_key)

    def text_key(item: Mapping[str, Any]) -> tuple[bool, str]:
        value = item.get(key)
        return (value is None or value == "", str(value or ""))

    return sorted(seq, key=text_key)


def is_expired_domain(domain: Any, now: datetime | None = None) -> bool:
    """域名是否已过期(``expirationDate <= now``)。

    缺少或无法解析 expirationDate 时返回 False(保留,避免误删)。
    """
    if not isinstance(domain, dict):
        return False
    expired_at = parse_expiration_date(domain.get("expirationDate", ""))
    if expired_at is None:
        return False
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    return expired_at <= current


def days_until_expiration(domain: Any, now: datetime | None = None) -> int | None:
    """距离到期还有多少天;已过期返回负数,缺少/无法解析日期返回 None。

    取整规则保证结果与 :func:`is_expired_domain` 的判定一致:

    - 未到期:向上取整(还剩不足 1 天算 1 天);
    - 已过期:向下取整(过期不足 1 天算 -1 天);
    - 恰好到期:0。

    Args:
        domain: 域名对象
        now: 判定基准时间(默认当前 UTC 时间)

    Returns:
        天数整数,或 None(无 expirationDate / 无法解析)
    """
    if not isinstance(domain, dict):
        return None
    expired_at = parse_expiration_date(domain.get("expirationDate", ""))
    if expired_at is None:
        return None
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    delta_days = (expired_at - current).total_seconds() / 86400.0
    return math.ceil(delta_days) if delta_days >= 0 else math.floor(delta_days)


def filter_out_expired(
    items: Iterable[Any], now: datetime | None = None
) -> tuple[list[Any], list[Any]]:
    """剔除已过期域名,返回 (保留列表, 被剔除列表)。"""
    current = now or datetime.now(UTC)
    kept: list[Any] = []
    dropped: list[Any] = []
    for item in items or []:
        (dropped if is_expired_domain(item, now=current) else kept).append(item)
    return kept, dropped


def parse_filter_tokens(values: Iterable[str] | str | None) -> list[str]:
    """把 ``--suspension-reason`` / ``--lifecycle`` 的取值规整成小写 token 列表。

    支持重复传参和逗号分隔,例如 ``["grace1,grace2"]`` 或
    ``["grace1", "grace2"]`` 都得到 ``["grace1", "grace2"]``。
    """
    if values is None:
        return []
    if isinstance(values, str):
        values = [values]
    tokens: list[str] = []
    for value in values:
        for part in str(value).split(","):
            token = part.strip().lower()
            if token and token not in tokens:
                tokens.append(token)
    return tokens


#: 兼容旧名字(README 早期版本 / 外部脚本可能引用)
parse_reason_tokens = parse_filter_tokens


def domain_matches_lifecycle(domain: Any, tokens: Sequence[str]) -> bool:
    """域名生命周期是否命中任一 token(不区分大小写,子串匹配)。

    ``grace`` 会同时命中 ``grace1`` / ``grace2``。
    """
    if not tokens:
        return True
    if not isinstance(domain, Mapping):
        return False
    value = str(domain.get("lifecycleStatus") or "").strip().lower()
    if not value:
        return False
    return any(str(token).strip().lower() in value for token in tokens)


def domain_matches_reasons(domain: Any, tokens: Sequence[str]) -> bool:
    """域名是否命中任一停用原因 token(不区分大小写,子串匹配)。

    子串匹配是为了让 ``--suspension-reason raa`` 也能命中 ``raaVerification``;
    精确原因码见 ``_suspension_reasons()``。
    """
    if not tokens:
        return True
    if not isinstance(domain, Mapping):
        return False
    codes = [code.lower() for code in _suspension_reasons(domain)]
    if not codes:
        return False
    return any(
        str(token).strip().lower() in code for token in tokens for code in codes
    )


def domain_problems(domain: Any, *, now: datetime | None = None) -> list[str]:
    """列出域名**不可用**的原因;空列表表示域名状态正常(未停用且未过期)。

    判定只看域名状态:**它现在还能不能用于建站**;DNS 解析与站点部署不在检查范围。

    - ``suspended``:``suspensions`` 非空 —— 被注册局/注册商停用
      (滥用投诉、法院要求、RAA 验证失败),解析会被 clientHold 掐断。
    - ``expired``:``expirationDate <= now`` —— 已到期未续费,不能再继续提供服务。

    过期后处于宽限期(grace1/grace2)还是赎回期(redemption)只是"过期多久"的细节,
    不影响"已过期即不可用"这个判定;想知道具体阶段用 ``--lifecycle``。

    验证失败(``verificationStatus``)但尚未被停用的域名此刻仍能访问,
    因此**不算不可用**,只作为风险信号留在 CSV 的 ``verificationStatus`` 列。

    Args:
        domain: 域名对象
        now: 过期判定的基准时间(默认当前 UTC 时间)

    Returns:
        形如 ``["suspended"]`` / ``["expired"]`` / ``["suspended", "expired"]`` 的列表
    """
    if not isinstance(domain, Mapping):
        return []
    problems: list[str] = []
    if is_suspended_domain(domain):
        problems.append("suspended")
    if is_expired_domain(domain, now=now):
        problems.append("expired")
    return problems


def is_abnormal_domain(domain: Any, *, now: datetime | None = None) -> bool:
    """域名是否异常(= 不可用,见 :func:`domain_problems`)。"""
    return bool(domain_problems(domain, now=now))


def summarize_problems(items: Iterable[Any]) -> dict[str, int]:
    """统计一批域名的不可用原因分布,返回 ``{标签: 数量}``(按数量降序)。

    同一域名可能同时命中两个标签(既停用又过期),因此标签数量之和
    可能大于域名数。需要互斥归类请用 :func:`format_problem_summary`。
    """
    counter: Counter[str] = Counter()
    for domain in items or []:
        counter.update(domain_problems(domain))
    return dict(counter.most_common())


#: 归类的优先级:同一域名只归入最靠前的一类,保证各项相加等于总数
_PRIMARY_PROBLEM_ORDER = ("suspended", "expired")


def _primary_problem(problems: Sequence[str]) -> str:
    """从标签列表中取一个主因(互斥),用于摘要计数。"""
    for key in _PRIMARY_PROBLEM_ORDER:
        if key in problems:
            return key
    return problems[0] if problems else ""


def format_problem_summary(items: Iterable[Any]) -> str:
    """把不可用原因分布格式化成一行中文摘要(互斥归类,合计等于域名数)。

    例:``共 2012 个(停用 1370 / 过期 642)``;其中"过期"指**仅过期、未被停用**的,
    两项互斥相加等于总数。
    """
    seq = [domain for domain in items or [] if is_abnormal_domain(domain)]
    if not seq:
        return ""
    counter = Counter(_primary_problem(domain_problems(domain)) for domain in seq)
    detail = " / ".join(
        f"{_problem_label(code)} {count}" for code, count in counter.most_common()
    )
    return f"共 {len(seq)} 个({detail})"


def _problem_label(code: str) -> str:
    """不可用原因 → 中文短名。"""
    fixed = {"suspended": "停用", "expired": "过期"}
    return fixed.get(code, code)


def filter_domains_by_status(
    items: Iterable[Any],
    status: str = "all",
    exclude_expired: bool = False,
    reasons: Sequence[str] | None = None,
    lifecycle: Sequence[str] | None = None,
) -> list[Any]:
    """按状态 / 停用原因 / 生命周期 / 是否过期过滤域名列表。

    Args:
        items: 域名对象列表(元素为 dict,或极简的 str 域名)
        status: ``all`` | ``normal`` | ``suspended`` | ``abnormal`` | ``expired``
            (``normal`` = 未停用且未过期,过期域名默认不算正常;
            ``abnormal`` = 停用 ∪ 过期)
        exclude_expired: 为 True 时额外剔除已过期域名
            (``normal`` 已默认剔除过期,该参数对其他状态仍有意义)
        reasons: 停用原因 token(见 :func:`parse_filter_tokens`);非空时
            自动只保留被停用的域名
        lifecycle: 生命周期 token(如 ``grace1`` / ``redemption``),子串匹配

    Raises:
        ValueError: status 非法
    """
    status = (status or "all").lower()
    if status not in DOMAIN_STATUS_CHOICES:
        raise ValueError(f"status 必须为 {DOMAIN_STATUS_CHOICES} 之一,当前为 {status!r}")
    tokens = list(reasons or [])
    if tokens:
        status = "suspended"  # 指定原因时,非停用域名没有意义
    lifecycle_tokens = list(lifecycle or [])

    seq = list(items or [])
    if status == "normal":
        seq = [d for d in seq if is_normal_domain(d)]
    elif status == "suspended":
        seq = [d for d in seq if is_suspended_domain(d)]
    elif status == "abnormal":
        seq = [d for d in seq if is_abnormal_domain(d)]
    elif status == "expired":
        seq = [d for d in seq if is_expired_domain(d)]
    if tokens:
        seq = [d for d in seq if domain_matches_reasons(d, tokens)]
    if lifecycle_tokens:
        seq = [d for d in seq if domain_matches_lifecycle(d, lifecycle_tokens)]
    if exclude_expired:
        seq, _ = filter_out_expired(seq)
    return seq


def _suspension_reasons(domain: Mapping[str, Any]) -> list[str]:
    """提取 suspensions 里的 reasonCode(去重保序)。"""
    reasons: list[str] = []
    for item in _as_list(domain.get("suspensions")):
        code = ""
        if isinstance(item, Mapping):
            code = str(item.get("reasonCode") or item.get("reason") or "").strip()
            if not code:
                code = json.dumps(dict(item), ensure_ascii=False)
        elif item is not None:
            code = str(item).strip()
        if code and code not in reasons:
            reasons.append(code)
    return reasons


# ---------------------------------------------------------------- CSV 导出


def _format_suspensions(domain: Mapping[str, Any]) -> str:
    """suspensions 格式化为 CSV 友好字符串(多个 reasonCode 用 ';' 连接)。"""
    reasons = _suspension_reasons(domain)
    if reasons:
        return ";".join(reasons)
    sus = domain.get("suspensions")
    if not sus:
        return ""
    return str(sus) if not isinstance(sus, (list, dict)) else json.dumps(sus, ensure_ascii=False)


def _format_list_field(value: Any) -> str:
    """eppStatuses / hosts 这类列表字段格式化为 ';' 连接字符串。"""
    if not value:
        return ""
    if isinstance(value, (list, tuple)):
        return ";".join(str(v) for v in value)
    return str(value)


def _format_bool(value: Any) -> str:
    """布尔值统一写成 ``TRUE`` / ``FALSE``;缺失或空值返回空串。

    兼容 API 返回真正的 bool 与表格/JSON 里偶尔出现的字符串形式。
    """
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if value is None:
        return ""
    text = str(value).strip()
    if not text:
        return ""
    lowered = text.lower()
    if lowered in {"false", "0", "no", "off"}:
        return "FALSE"
    if lowered in {"true", "1", "yes", "on"}:
        return "TRUE"
    return text


def domain_to_csv_row(
    domain: Any,
    account: str = "",
    fields: Sequence[str] | None = None,
    *,
    now: datetime | None = None,
    exported_at: str = "",
) -> dict[str, Any]:
    """把单个域名对象转换为 CSV 行字典(键顺序与 fields 一致)。

    Args:
        domain: 域名对象(或纯域名字符串)
        account: 账号名;为空时尝试读取域名对象里的 account
        fields: 输出列;空值使用 :data:`DEFAULT_CSV_FIELDS`
        now: 派生状态(isExpired / daysUntilExpiry / problems)的判定基准时间
        exported_at: 导出快照时间;空值使用当前 UTC 时间

    Returns:
        按 ``fields`` 顺序排列的行字典
    """
    cols = list(fields) if fields else list(DEFAULT_CSV_FIELDS)
    if isinstance(domain, str):
        domain = {"name": domain}
    if not isinstance(domain, dict):
        domain = {"name": str(domain)}

    current = now or datetime.now(UTC)
    nameservers = domain.get("nameservers") or {}
    if not isinstance(nameservers, dict):
        nameservers = {}
    privacy = domain.get("privacyProtection") or {}
    if not isinstance(privacy, dict):
        privacy = {}
    contacts = domain.get("contacts") or {}
    if not isinstance(contacts, dict):
        contacts = {}

    full_row: dict[str, Any] = {
        "account": account or domain.get("account") or domain.get("_account") or "",
        "name": domain.get("name", ""),
        "unicodeName": domain.get("unicodeName", ""),
        "registrationDate": domain.get("registrationDate", ""),
        "expirationDate": domain.get("expirationDate", ""),
        "autoRenew": domain.get("autoRenew", ""),
        "isPremium": domain.get("isPremium", ""),
        "lifecycleStatus": domain.get("lifecycleStatus", ""),
        "verificationStatus": domain.get("verificationStatus", ""),
        "eppStatuses": _format_list_field(domain.get("eppStatuses")),
        "suspensions": _format_suspensions(domain),
        "nsProvider": nameservers.get("provider", ""),
        "nameservers": _format_list_field(nameservers.get("hosts")),
        "privacyLevel": privacy.get("level", ""),
        # 综合异常标签:一行看出"为什么这条不正常"(正常则空)
        "problems": ";".join(domain_problems(domain, now=current)),
        # 派生状态:与 problems 使用同一基准时间,避免边界时刻自相矛盾
        "isExpired": _format_bool(is_expired_domain(domain, now=current)),
        "daysUntilExpiry": days_until_expiration(domain, now=current),
        "isSuspended": _format_bool(is_suspended_domain(domain)),
        "lockStatus": domain_transfer_lock_status(domain),
        # API 原始字段补充
        "privacyContactForm": _format_bool(privacy.get("contactForm")),
        "registrantContactId": contacts.get("registrant", ""),
        "adminContactId": contacts.get("admin", ""),
        "techContactId": contacts.get("tech", ""),
        "billingContactId": contacts.get("billing", ""),
        "contactAttributes": _format_list_field(contacts.get("attributes")),
        "exportedAt": exported_at or _now_iso(),
    }
    return {key: full_row.get(key, "") for key in cols}


def resolve_csv_fields(csv_fields_arg: str | Sequence[str] | None) -> list[str]:
    """解析 ``--csv-fields`` 参数,空值返回默认列。

    Raises:
        ValueError: 含未知列名
    """
    if not csv_fields_arg:
        return list(DEFAULT_CSV_FIELDS)
    if isinstance(csv_fields_arg, str):
        fields = [part.strip() for part in csv_fields_arg.split(",") if part.strip()]
    else:
        fields = [str(part).strip() for part in csv_fields_arg if str(part).strip()]
    if not fields:
        return list(DEFAULT_CSV_FIELDS)
    unknown = [f for f in fields if f not in ALLOWED_CSV_FIELDS]
    if unknown:
        raise ValueError(f"未知 CSV 列: {unknown},可用列为: {DEFAULT_CSV_FIELDS}")
    return fields


def normalize_to_account_rows(
    payload: Any, default_account: str = ""
) -> list[tuple[str, dict[str, Any]]]:
    """把各种形态的查询结果归一化为 ``[(account, domain_dict), ...]``。

    兼容:
    - ``{"items": [...]}``               单账号 list_domains 返回
    - ``[...]``                          域名对象列表(dict 或 str)
    - ``[{"account":..,"domains":{...}}]``  all-accounts 分组结果
    - ``[{"account":..,"domain":{...}}]``   suspended-all 结果
    - ``[{"account":..,"name":..}]``        健康检查/CSV 行
    """
    rows: list[tuple[str, dict[str, Any]]] = []
    if payload is None:
        return rows

    def push(account: str, item: Any) -> None:
        if isinstance(item, str):
            rows.append((account or default_account, {"name": item}))
        elif isinstance(item, dict):
            acct = item.get("account") or item.get("_account") or account or default_account
            rows.append((acct, item))

    if isinstance(payload, dict):
        if isinstance(payload.get("items"), list):
            for item in payload["items"]:
                push(default_account, item)
            return rows
        # 单个分组条目 {"account":..,"domains":{...}} —— 常见于按账号导出的中间结果
        if "domains" in payload:
            doms = payload.get("domains")
            if isinstance(doms, dict):
                doms = doms.get("items") or []
            for item in doms or []:
                push(str(payload.get("account") or ""), item)
            return rows
        if "name" in payload or "domain" in payload:
            item = payload
            if "domain" in payload and "name" not in payload:
                raw = payload.get("domain")
                item = raw if isinstance(raw, dict) else {"name": str(raw)}
            push(default_account, item)
        return rows

    if not isinstance(payload, (list, tuple)):
        return rows

    for entry in payload:
        if not isinstance(entry, dict):
            push(default_account, entry)
            continue
        account = str(entry.get("account") or "")
        if "domains" in entry:
            doms = entry.get("domains")
            if isinstance(doms, dict):
                doms = doms.get("items") or []
            for item in doms or []:
                push(account, item)
        elif "domain" in entry:
            item = entry.get("domain")
            if isinstance(item, str):
                row: dict[str, Any] = {"name": item}
                if entry.get("registrationDate"):
                    row["registrationDate"] = entry["registrationDate"]
                # 让 CSV 的 suspensions 列能显示原因(列表项本身是简化的)
                codes = entry.get("reasonCodes")
                if codes:
                    row["suspensions"] = [{"reasonCode": code} for code in codes]
                push(account, row)
            else:
                push(account, item)
        else:
            push(account or default_account, entry)
    return rows


def resolve_output_path(path: str) -> str:
    """把输出路径规范成绝对路径(展开 ``~``、相对路径转绝对)。

    所有"写文件"的入口都先走这里,保证最终提示给用户的是可直接复制打开的完整路径。
    """
    return os.path.abspath(os.path.expanduser(str(path)))


def export_domains_to_csv(
    payload: Any,
    csv_path: str,
    fields: Sequence[str] | None = None,
    default_account: str = "",
) -> tuple[str, int]:
    """把域名查询结果导出为 CSV(调用前自行过滤)。

    所有行共用同一个导出时刻:``exportedAt`` 相同,``isExpired`` /
    ``daysUntilExpiry`` / ``problems`` 也按同一基准时间计算,避免跨行不一致。

    Returns:
        (绝对路径, 写入行数)
    """
    cols = list(fields) if fields else list(DEFAULT_CSV_FIELDS)
    unknown = [f for f in cols if f not in ALLOWED_CSV_FIELDS]
    if unknown:
        raise ValueError(f"未知 CSV 列: {unknown},可用列为: {DEFAULT_CSV_FIELDS}")

    rows = normalize_to_account_rows(payload, default_account=default_account)
    target = resolve_output_path(csv_path)
    parent = os.path.dirname(target)
    if parent:
        os.makedirs(parent, exist_ok=True)
    now = datetime.now(UTC)
    exported_at = now.replace(microsecond=0).isoformat()
    with open(target, "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        writer.writeheader()
        for account, domain in rows:
            writer.writerow(
                domain_to_csv_row(
                    domain,
                    account=account,
                    fields=cols,
                    now=now,
                    exported_at=exported_at,
                )
            )
    return target, len(rows)


def default_transfer_csv_path(now: datetime | None = None) -> str:
    """转移码表格的默认路径(桌面,仓库外,避免误提交)。

    文件名带来源与本地时间:``spaceship_transfer_codes_YYYYMMDD_HHMMSS.csv``。
    """
    stamp = (now or datetime.now()).strftime("%Y%m%d_%H%M%S")
    return os.path.join(DESKTOP, "transfer_codes", f"spaceship_transfer_codes_{stamp}.csv")


def default_unlock_csv_path(now: datetime | None = None) -> str:
    """批量解锁报告的默认路径(桌面,仓库外)。

    文件名带来源与本地时间:``spaceship_unlock_report_YYYYMMDD_HHMMSS.csv``。
    """
    stamp = (now or datetime.now()).strftime("%Y%m%d_%H%M%S")
    return os.path.join(
        DESKTOP, "transfer_codes", f"spaceship_unlock_report_{stamp}.csv"
    )


def _transfer_code_row(domain: Any, account: str = "") -> dict[str, Any]:
    """把域名对象转换成转移码表格的初始行。"""
    item = domain if isinstance(domain, Mapping) else {}
    return {
        "account": account or str(item.get("account") or ""),
        "name": str(item.get("name") or ""),
        "unicodeName": str(item.get("unicodeName") or ""),
        "registrationDate": str(item.get("registrationDate") or ""),
        "expirationDate": str(item.get("expirationDate") or ""),
        "lifecycleStatus": str(item.get("lifecycleStatus") or ""),
        "verificationStatus": str(item.get("verificationStatus") or ""),
        "eppStatuses": _format_list_field(item.get("eppStatuses")),
        "problems": ";".join(domain_problems(item)),
        "lockStatusBefore": domain_transfer_lock_status(item),
        "unlockResult": "skipped",
        "lockStatusAfter": "",
        "authCode": "",
        "authCodeExpires": "",
        "status": "pending",
        "error": "",
        "checkedAt": _now_iso(),
    }


def _dedupe_transfer_domains(
    domains: Iterable[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    """按域名名称去重(忽略大小写),保留首次出现顺序。"""
    result: list[Mapping[str, Any]] = []
    seen: set[str] = set()
    for item in domains:
        if not isinstance(item, Mapping):
            continue
        key = str(item.get("name") or "").strip().lower()
        if key and key in seen:
            LOG.debug("跳过重复域名: %s", item.get("name"))
            continue
        if key:
            seen.add(key)
        result.append(item)
    return result


def _set_transfer_row_skipped(row: dict[str, Any], reason: str) -> None:
    """把一行标记为账号级失败后跳过(保留取码前状态)。"""
    row["unlockResult"] = "skipped"
    row["lockStatusAfter"] = row["lockStatusBefore"]
    row["status"] = "skipped"
    row["error"] = f"账号级失败后跳过: {reason}" if reason else "账号级失败后跳过"
    row["authCode"] = ""
    row["authCodeExpires"] = ""


def _skipped_transfer_row(
    domain: Mapping[str, Any], account: str, reason: str
) -> dict[str, Any]:
    """构造一行未执行任务的 ``skipped`` 记录。"""
    row = _transfer_code_row(domain, account=account)
    _set_transfer_row_skipped(row, reason)
    return row


def _format_eta(seconds: float) -> str:
    """把剩余秒数格式化成 ``MM:SS`` 或 ``H:MM:SS``。"""
    total = max(0, round(seconds))
    minutes, sec = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{sec:02d}" if hours else f"{minutes:02d}:{sec:02d}"


class _ProgressThrottle:
    """按时间节流进度输出;第一次调用立即放行。"""

    def __init__(self, interval: float = LIST_PROGRESS_INTERVAL) -> None:
        self.interval = max(0.5, float(interval))
        self._last = 0.0

    def ready(self) -> bool:
        now = time.monotonic()
        if now - self._last >= self.interval:
            self._last = now
            return True
        return False


#: 域名分页进度回调:(已拉取页数, 已获取条数, 服务端总数|None)
_PageProgressCallback = Callable[[int, int, int | None], None]
#: 多账号进度回调:
#: (已完成账号数, 账号总数, 已发现域名数, 失败账号数, 最近完成账号, 该账号域名数)
_AccountsProgressCallback = Callable[[int, int, int, int, str, int], None]


class _TransferProgress:
    """批量转移码的进度日志(线程安全,按时间节流)。

    只经由 ``LOG`` 写 stderr,不影响 stdout 的数据输出;默认级别下可见。
    """

    def __init__(
        self, total: int, *, interval: float = TRANSFER_PROGRESS_INTERVAL
    ) -> None:
        self.total = max(0, int(total))
        self.interval = max(0.5, float(interval))
        self.done = 0
        self.counts: Counter[str] = Counter()
        self.started = time.monotonic()
        self._last_emit = self.started
        self._lock = Lock()

    def advance(self, status: str) -> None:
        """记录一个完成项;距上次输出超过间隔时打印一行进度。"""
        with self._lock:
            self.done += 1
            self.counts[str(status or "unknown")] += 1
            now = time.monotonic()
            if now - self._last_emit < self.interval:
                return
            self._last_emit = now
            self._emit_locked(now)

    def _emit_locked(self, now: float) -> None:
        elapsed = max(now - self.started, 1e-9)
        rate = self.done / elapsed
        remaining = max(self.total - self.done, 0)
        eta = remaining / rate if rate > 0 else 0.0
        percent = (self.done / self.total * 100) if self.total else 100.0
        LOG.log(
            NOTICE_LEVEL,
            "进度 %d/%d (%.1f%%),成功 %d,部分成功 %d,失败 %d,跳过 %d,"
            "%.1f 个/秒,剩余约 %s",
            self.done,
            self.total,
            percent,
            self.counts.get("ok", 0),
            self.counts.get("partial", 0),
            self.counts.get("error", 0),
            self.counts.get("skipped", 0),
            rate,
            _format_eta(eta),
        )


def export_transfer_codes_to_csv(
    rows: Iterable[Mapping[str, Any]],
    csv_path: str,
    fields: Sequence[str] | None = None,
) -> tuple[str, int]:
    """把表格导出为 CSV(``utf-8-sig``,Excel 可直接打开)。

    行内含转移码等敏感字段时,文件属于敏感凭据:POSIX 下尽量收紧为 ``0600``。

    Returns:
        (绝对路径, 写入行数)
    """
    cols = list(fields) if fields else list(TRANSFER_CSV_FIELDS)
    items = [dict(row) for row in rows]
    target = resolve_output_path(csv_path)
    parent = os.path.dirname(target)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(target, "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        writer.writeheader()
        for row in items:
            writer.writerow({key: row.get(key, "") for key in cols})
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    return target, len(items)


def export_unlock_report_to_csv(
    rows: Iterable[Mapping[str, Any]], csv_path: str
) -> tuple[str, int]:
    """把批量解锁报告导出为 CSV(不含转移码)。"""
    return export_transfer_codes_to_csv(rows, csv_path, fields=UNLOCK_CSV_FIELDS)


def export_health_to_csv(
    results: Iterable[AccountHealth], csv_path: str
) -> tuple[str, int]:
    """把账号健康检查结果导出为 CSV。

    Returns:
        (绝对路径, 写入行数)
    """
    items = list(results)
    target = resolve_output_path(csv_path)
    parent = os.path.dirname(target)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(target, "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=HEALTH_CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        for item in items:
            row = item.to_dict()
            row["suspensionReasons"] = ";".join(
                f"{k}:{v}" for k, v in item.suspension_reasons.items()
            )
            writer.writerow({k: row.get(k, "") for k in HEALTH_CSV_FIELDS})
    return target, len(items)


# ---------------------------------------------------------------- HTTP 客户端


class APIClient:
    """Spaceship API 客户端。

    单个实例绑定一组凭证。多账号并发时请为每个账号创建独立实例
    (``for_account`` / ``list_domains_from_all_accounts`` 已按此实现)。
    """

    def __init__(
        self,
        api_key: str = "",
        api_secret: str = "",
        account: str = "",
        auth: Mapping[str, Any] | None = None,
        timeout: float | tuple[float, float] = (CONNECT_TIMEOUT, READ_TIMEOUT),
        max_retries: int = DEFAULT_MAX_RETRIES,
        base_url: str = BASE_URL,
        session: Any = None,
    ) -> None:
        self.auth: dict[str, Any] = dict(auth or {})
        self.accounts: dict[str, dict[str, str]] = self._parse_accounts(self.auth)
        self.account: str = account or str(self.auth.get("account") or "")
        self.api_key: str = api_key or self.accounts.get(self.account, {}).get("api_key", "")
        self.api_secret: str = (
            api_secret or self.accounts.get(self.account, {}).get("api_secret", "")
        )
        self.base_url: str = (base_url or BASE_URL).rstrip("/")
        self.timeout = timeout
        self.max_retries = max(0, int(max_retries))
        self.account_select_by_user = bool(self.auth.get("account_select_by_user"))

        # 兼容旧属性:最近一次批量查询的缓存结果
        self.domains_in_all_accounts: list[dict[str, Any]] = []
        self.suspended_domains: list[Any] = []

        self._session = session
        self._owns_session = session is None
        self._session_lock = Lock()
        self._client_cache: dict[str, APIClient] = {}
        self._client_lock = Lock()

    # -- 生命周期 -------------------------------------------------

    @property
    def session(self) -> Any:
        """惰性创建 requests.Session(连接池复用)。"""
        if self._session is None:
            with self._session_lock:
                if self._session is None:
                    self._session = self._build_session()
        return self._session

    def _build_session(self) -> Any:
        sess = requests.Session()
        # 关闭 urllib3 自带重试,重试策略统一由 _request 控制(可读 Retry-After)
        adapter = HTTPAdapter(
            pool_connections=10, pool_maxsize=32, max_retries=0, pool_block=False
        )
        sess.mount("https://", adapter)
        sess.mount("http://", adapter)
        sess.headers.update({"User-Agent": f"spaceship-api-client/{VERSION}"})
        return sess

    def close(self) -> None:
        with self._client_lock:
            children = list(self._client_cache.values())
            self._client_cache.clear()
        for child in children:
            child.close()
        if self._session is not None and self._owns_session:
            try:
                self._session.close()
            finally:
                self._session = None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def __repr__(self) -> str:
        return f"APIClient(account={self.account!r}, key={_mask(self.api_key)})"

    # -- 账号配置 -------------------------------------------------

    @staticmethod
    def _parse_accounts(auth: Mapping[str, Any]) -> dict[str, dict[str, str]]:
        """把配置文件里的 accounts 归一化为 {账号名: {api_key, api_secret}}。"""
        parsed: dict[str, dict[str, str]] = {}
        for item in _normalize_accounts(auth.get("accounts") if auth else None):
            name = item.get("account", "")
            if name:
                parsed[name] = {
                    "api_key": item.get("api_key", ""),
                    "api_secret": item.get("api_secret", ""),
                }
        return parsed

    def get_accounts(self) -> dict[str, dict[str, str]]:
        """返回 {账号名: {api_key, api_secret}} 速查字典(保持旧行为)。"""
        self.accounts = self._parse_accounts(self.auth)
        return self.accounts

    def for_account(self, account_name: str) -> APIClient:
        """取得(并缓存)指定账号的独立客户端,线程安全。"""
        if account_name == self.account and self.api_key and self.api_secret:
            return self
        with self._client_lock:
            cached = self._client_cache.get(account_name)
            if cached is not None:
                return cached
            creds = self.accounts.get(account_name)
            if not creds:
                raise ConfigError(
                    f"账号 {account_name!r} 不在配置文件中;可用账号: {sorted(self.accounts)}"
                )
            client = APIClient(
                creds.get("api_key", ""),
                creds.get("api_secret", ""),
                account=account_name,
                auth=self.auth,
                timeout=self.timeout,
                max_retries=self.max_retries,
                base_url=self.base_url,
            )
            self._client_cache[account_name] = client
            return client

    # -- 请求核心 -------------------------------------------------

    def _headers(self) -> dict[str, str]:
        # 每次现读 self.api_key:兼容外部直接改写实例凭证的旧用法
        if not self.api_key or not self.api_secret:
            raise SpaceshipAuthError(
                401, "缺少 API Key/Secret(检查配置文件、环境变量 SP_KEY/SP_SECRET 或命令行参数)"
            )
        return {"X-API-Key": self.api_key, "X-API-Secret": self.api_secret}

    def _request(
        self,
        method: str,
        endpoint: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
        data: Any = None,
        headers: Mapping[str, str] | None = None,
        timeout: Any = None,
        retries: int | None = None,
        **kwargs: Any,
    ) -> Any:
        """发送请求并返回解析后的 JSON(或文本)。

        Raises:
            SpaceshipAuthError / SpaceshipForbiddenError / SpaceshipNotFoundError /
            SpaceshipRateLimitError / SpaceshipAPIError / SpaceshipConnectionError
        """
        method = method.upper()
        url = f"{self.base_url}{endpoint}"
        attempt_limit = self.max_retries if retries is None else max(0, int(retries))
        if method not in IDEMPOTENT_METHODS:
            attempt_limit = 0  # 非幂等请求绝不自动重试
        max_attempts = attempt_limit + 1
        req_headers = {**self._headers(), **(headers or {})}
        req_timeout = timeout or self.timeout

        last_exc: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            started = time.perf_counter()
            try:
                response = self.session.request(
                    method,
                    url,
                    headers=req_headers,
                    params=params,
                    json=json,
                    data=data,
                    timeout=req_timeout,
                    **kwargs,
                )
            except requests.RequestException as exc:
                last_exc = exc
                if attempt >= max_attempts:
                    raise SpaceshipConnectionError(
                        f"{type(exc).__name__}: {exc}",
                        endpoint=f"{method} {endpoint}",
                        cause=exc,
                    ) from exc
                delay = self._backoff(attempt)
                LOG.warning(
                    "%s %s 连接失败(%s),%.1fs 后重试(%d/%d)",
                    method,
                    endpoint,
                    type(exc).__name__,
                    delay,
                    attempt,
                    attempt_limit,
                )
                time.sleep(delay)
                continue

            LOG_HTTP.debug(
                "%s %s -> %s (%.0fms, 第 %d/%d 次)%s",
                method,
                endpoint,
                response.status_code,
                (time.perf_counter() - started) * 1000,
                attempt,
                max_attempts,
                f" params={dict(params)}" if params else "",
            )

            if response.status_code == 204 or response.status_code == 205:
                return None

            if 200 <= response.status_code < 300:
                return self._decode(response)

            error = self._build_error(response, method, endpoint)
            if response.status_code in RETRY_STATUS and attempt < max_attempts:
                delay = error.retry_after or self._backoff(attempt)
                LOG.warning(
                    "%s %s 返回 %s,%s 后重试(%d/%d)",
                    method,
                    endpoint,
                    response.status_code,
                    f"{delay:.1f}s",
                    attempt,
                    attempt_limit,
                )
                time.sleep(delay)
                continue
            raise error

        raise SpaceshipConnectionError(  # pragma: no cover - 理论不可达
            "重试次数耗尽", endpoint=f"{method} {endpoint}", cause=last_exc
        )

    @staticmethod
    def _backoff(attempt: int) -> float:
        """指数退避 + 抖动,避免多线程同时重试造成尖峰。"""
        raw = min(BACKOFF_CAP, BACKOFF_BASE * (2 ** (attempt - 1)))
        return raw * (0.5 + random.random() * 0.5)

    @staticmethod
    def _decode(response: Any) -> Any:
        if not response.content:
            return None
        content_type = response.headers.get("Content-Type", "")
        if "json" in content_type.lower():
            try:
                return response.json()
            except ValueError:
                return response.text
        text = response.text
        stripped = text.strip()
        if stripped[:1] in ("{", "["):
            try:
                return json.loads(stripped)
            except ValueError:
                return text
        return text

    @staticmethod
    def _build_error(response: Any, method: str, endpoint: str) -> SpaceshipAPIError:
        detail = ""
        code = ""
        payload: Any = None
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if isinstance(payload, Mapping):
            detail = str(
                payload.get("detail")
                or payload.get("message")
                or payload.get("title")
                or ""
            ).strip()
            code = str(payload.get("code") or payload.get("errorCode") or "").strip()
        if not detail:
            detail = (response.text or "").strip()[:500]

        request_id = ""
        for header in ("spaceship-request-id", "x-request-id", "request-id"):
            if response.headers.get(header):
                request_id = response.headers[header]
                break

        retry_after = _to_float(response.headers.get("Retry-After"))
        if retry_after is None:
            retry_after = _to_float(response.headers.get("X-RateLimit-Reset"))

        status = response.status_code
        common = {
            "code": code,
            "method": method,
            "endpoint": endpoint,
            "request_id": request_id,
            "retry_after": retry_after,
            "payload": payload,
        }
        if status == 401:
            return SpaceshipAuthError(status, detail or "鉴权失败", **common)
        if status == 403:
            return SpaceshipForbiddenError(
                status, detail or "无权限(scope 不足或账号受限)", **common
            )
        if status == 404:
            return SpaceshipNotFoundError(status, detail or "对象不存在", **common)
        if status == 429:
            return SpaceshipRateLimitError(status, detail or "超出速率限制", **common)
        return SpaceshipAPIError(status, detail, **common)

    # -- 域名分页 -------------------------------------------------

    def _list_domains(self, take: int = 15, skip: int = 0, order_by: str = "expirationDate") -> Any:
        """单次请求域名列表(保留旧方法名)。"""
        params = {"take": take, "skip": skip, "orderBy": order_by}
        return self._request("GET", "/domains", params=params)

    def _paged_domains(
        self,
        *,
        skip: int = 0,
        limit: int | None = None,
        page_size: int = PAGE_SIZE,
        order_by: str = "expirationDate",
        max_pages: int = MAX_PAGES,
        progress: _PageProgressCallback | None = None,
    ) -> tuple[list[dict[str, Any]], int | None]:
        """按游标翻页拉取域名,返回 (items, 服务端 total)。"""
        page_size = max(1, min(int(page_size), 100))
        collected: list[dict[str, Any]] = []
        cursor = max(0, int(skip))
        server_total: int | None = None
        pages = 0

        while pages < max_pages:
            payload = self._request(
                "GET", "/domains", params={"take": page_size, "skip": cursor, "orderBy": order_by}
            )
            if isinstance(payload, Mapping):
                items = list(payload.get("items") or [])
                if server_total is None and isinstance(payload.get("total"), int):
                    server_total = payload["total"]
            elif isinstance(payload, list):
                items = payload
            else:
                items = []

            if not items:
                break
            collected.extend(items)
            cursor += len(items)
            pages += 1
            if progress is not None:
                progress(pages, len(collected), server_total)

            if limit is not None and len(collected) >= limit:
                break
            if len(items) < page_size:
                break
            if server_total is not None and cursor >= server_total:
                break

        if pages >= max_pages:
            LOG.warning(
                "账号 %s 分页达到上限 %d 页,结果可能不完整(已取 %d 条)",
                self.account or "-",
                max_pages,
                len(collected),
            )
        if limit is not None:
            collected = collected[:limit]
        return collected, server_total

    def list_domains(
        self,
        take: int = 0,
        skip: int = 0,
        order_by: str = "expirationDate",
        progress: _PageProgressCallback | None = None,
    ) -> dict[str, Any]:
        """列出域名。

        Args:
            take: 最多返回条数;0 表示尽可能多(自动翻页)
            skip: 服务端跳过的条数(真实生效,不再被二次切片)
            order_by: 排序字段
            progress: 每拉完一页时回调 ``(页数, 已获取条数, 服务端总数|None)``

        Returns:
            ``{"items": [...], "total": 本次返回条数, "accountTotal": 服务端总数|None}``
        """
        limit = int(take) if take and int(take) > 0 else None
        # INFO = 粗粒度进度(每个阶段一行);逐账号/逐请求的细节留给 DEBUG
        LOG.info("账号 %s:拉取域名(take=%s, skip=%s)", self.account or "-", take, skip)
        # 全量分页(take=0)用 name 作为稳定排序键:expirationDate 等字段存在
        # 大量相同值,服务端按 skip/take 翻页时同值项顺序不稳定,会漏域名或重复。
        paged = limit is None
        api_order_by = "name" if paged else order_by
        items, server_total = self._paged_domains(
            skip=skip, limit=limit, order_by=api_order_by, progress=progress
        )
        if paged:
            items = _sort_domain_items(items, order_by)
        LOG.debug("账号 %s:取得 %d 个域名", self.account or "-", len(items))
        return {"items": items, "total": len(items), "accountTotal": server_total}

    def iter_domains(
        self, order_by: str = "expirationDate", page_size: int = PAGE_SIZE
    ) -> Iterator[dict[str, Any]]:
        """流式遍历全部域名,避免一次性占用大量内存。

        为保证分页完整,内部固定按 ``name`` 拉取;``order_by`` 仅为兼容旧签名,
        不再影响流式输出的顺序。
        """
        if order_by != "name":
            LOG.debug("iter_domains 固定按 name 分页,忽略 order_by=%s", order_by)
        cursor = 0
        pages = 0
        page_size = max(1, min(int(page_size), 100))
        while pages < MAX_PAGES:
            payload = self._request(
                "GET",
                "/domains",
                params={"take": page_size, "skip": cursor, "orderBy": "name"},
            )
            items = payload.get("items") if isinstance(payload, Mapping) else payload
            items = list(items or [])
            if not items:
                return
            yield from items
            cursor += len(items)
            pages += 1
            if len(items) < page_size:
                return

    def fetch_all_domains(self, order_by: str = "expirationDate") -> list[dict[str, Any]]:
        """取回当前账号全部域名对象。"""
        return self.list_domains(take=0, skip=0, order_by=order_by)["items"]

    def list_domains_names_only(
        self, take: int = 10, skip: int = 0, order_by: str = "expirationDate"
    ) -> list[str]:
        """只返回域名名称列表。"""
        result = self.list_domains(take=take, skip=skip, order_by=order_by)
        return [d.get("name", "") for d in result.get("items", []) if isinstance(d, dict)]

    # -- 账号健康检查 ---------------------------------------------

    def check_account_health(self, *, deep: bool = False) -> AccountHealth:
        """检查当前账号的健康状态。

        官方 API 没有"账号状态"端点,因此采用**只读探测 + 域名停用聚合**:

        1. ``GET /domains?take=1`` 作为主探测,按状态码分类
           (401 凭证失效 / 403 受限 / 429 限流 / 5xx 上游 / 超时 网络)。
        2. 若返回 403,再请求一个**不存在的域名**:404/400/422 说明鉴权本身
           通过,403 只是 scope 不足;仍然 403 则判定为账号级限制(疑似封禁)。
        3. ``deep=True`` 时拉取全部域名,统计 suspensions 数量与 reasonCode;
           全部域名被停用时判为 SUSPECTED_BANNED。

        Args:
            deep: 是否做全量域名停用统计(请求数 = 域名数/100 + 1)

        Returns:
            AccountHealth
        """
        health = self._probe_health(deep=deep)
        LOG_HEALTH.debug(
            "账号 %s 健康检查完成: status=%s http=%s domains=%s suspended=%s detail=%s",
            health.account or "-",
            health.status.value,
            health.http_status,
            health.domain_total,
            health.suspended_count,
            health.detail or "-",
        )
        return health

    def _probe_health(self, *, deep: bool = False) -> AccountHealth:
        """探测实现(不写日志,由 check_account_health 统一收口)。"""
        health = AccountHealth(
            account=self.account or "",
            status=HealthStatus.UNKNOWN,
            checked_at=_now_iso(),
        )
        if not self.api_key or not self.api_secret:
            health.status = HealthStatus.CONFIG_ERROR
            health.detail = "缺少 API Key/Secret"
            return health

        started = time.perf_counter()
        try:
            payload = self._request(
                "GET",
                "/domains",
                params={"take": 1, "skip": 0, "orderBy": "expirationDate"},
                retries=0,  # 健康探测要快,失败即分类,不做长退避
            )
        except SpaceshipAuthError as exc:
            health.status = HealthStatus.INVALID_CREDENTIALS
            health.http_status = exc.status_code
            health.error = str(exc)
            health.detail = "401:key/secret 无效、被撤销,或账号已被封禁/注销(API 无法区分)"
            return health
        except SpaceshipForbiddenError as exc:
            health.http_status = exc.status_code
            health.error = str(exc)
            authorized = self._probe_authorization()
            if authorized is False:
                health.status = HealthStatus.SUSPECTED_BANNED
                health.detail = "403 且鉴权探测同样被拒,账号可能被限制/封禁"
            else:
                health.status = HealthStatus.FORBIDDEN
                health.detail = "403:API Key 缺少所需 scope(domains:read)"
            return health
        except SpaceshipRateLimitError as exc:
            health.status = HealthStatus.RATE_LIMITED
            health.http_status = exc.status_code
            health.error = str(exc)
            wait = f",建议等待 {exc.retry_after:.0f}s" if exc.retry_after else ""
            health.detail = f"触发速率限制{wait}(账号本身可用)"
            return health
        except SpaceshipAPIError as exc:
            health.status = (
                HealthStatus.UPSTREAM_ERROR
                if exc.status_code >= 500
                else HealthStatus.UNKNOWN
            )
            health.http_status = exc.status_code
            health.error = str(exc)
            health.detail = exc.detail or "服务端返回异常状态"
            return health
        except SpaceshipConnectionError as exc:
            health.status = HealthStatus.UNREACHABLE
            health.error = str(exc)
            health.detail = "无法连接 Spaceship(检查代理/网络/DNS)"
            return health

        health.latency_ms = (time.perf_counter() - started) * 1000
        health.http_status = 200
        server_total = payload.get("total") if isinstance(payload, Mapping) else None
        if isinstance(server_total, int):
            health.domain_total = server_total

        if not deep:
            health.status = HealthStatus.HEALTHY
            if server_total == 0:
                health.detail = "账号可用,名下暂无域名"
            else:
                health.detail = "账号可用"
            return health

        return self._deep_health(health, started)

    def _deep_health(self, health: AccountHealth, started: float) -> AccountHealth:
        """补充全量域名统计(停用数量/原因/过期数量)。"""
        try:
            items = self.fetch_all_domains()
        except SpaceshipError as exc:
            health.status = HealthStatus.DEGRADED
            health.detail = f"基础探测通过,但全量拉取失败: {exc}"
            return health

        total = len(items)
        suspended = [d for d in items if is_suspended_domain(d)]
        expired = sum(1 for d in items if is_expired_domain(d))
        reasons: Counter[str] = Counter()
        for domain in suspended:
            for code in _suspension_reasons(domain) or ["unknown"]:
                reasons[code] += 1

        health.domain_total = total
        health.suspended_count = len(suspended)
        health.expired_count = expired
        health.suspension_reasons = dict(reasons)
        health.latency_ms = (time.perf_counter() - started) * 1000

        if total == 0:
            health.status = HealthStatus.HEALTHY
            health.detail = "账号可用,名下暂无域名"
        elif not suspended:
            health.status = HealthStatus.HEALTHY
            health.detail = "账号可用,无被停用域名"
        elif len(suspended) == total and total >= 2:
            health.status = HealthStatus.SUSPECTED_BANNED
            health.detail = f"全部 {total} 个域名均被停用,疑似账号级封禁或批量验证失败"
        else:
            health.status = HealthStatus.DEGRADED
            health.detail = f"{len(suspended)}/{total} 个域名被停用"
        return health

    def _probe_authorization(self) -> bool | None:
        """探测"鉴权是否通过":用一个必然不存在的域名。

        Returns:
            True  = 鉴权通过(404/400/422 等业务错误)
            False = 仍然 403,说明是账号级拦截
            None  = 无法判定(401/网络错误)
        """
        probe_domain = f"spaceship-health-probe-{uuid.uuid4().hex[:10]}.com"
        try:
            self._request("GET", f"/domains/{probe_domain}", retries=0)
            return True
        except SpaceshipForbiddenError:
            return False
        except SpaceshipAuthError:
            return None
        except SpaceshipNotFoundError:
            return True
        except SpaceshipAPIError:
            return True  # 400/422 等:请求已通过鉴权
        except SpaceshipConnectionError:
            return None

    def check_all_accounts_health(
        self, *, deep: bool = False, workers: int = 8
    ) -> list[AccountHealth]:
        """并发检查配置文件中全部账号的健康状态。"""
        names = sorted(self.accounts)
        if not names:
            raise ConfigError("配置文件中没有可用账号(accounts 为空)")
        LOG.info("开始检查 %d 个账号的健康状态(deep=%s)", len(names), deep)

        def probe(name: str) -> AccountHealth:
            try:
                return self.for_account(name).check_account_health(deep=deep)
            except SpaceshipError as exc:
                return AccountHealth(
                    account=name,
                    status=HealthStatus.CONFIG_ERROR,
                    detail=str(exc),
                    error=str(exc),
                    checked_at=_now_iso(),
                )

        results: list[AccountHealth] = []
        with ThreadPoolExecutor(max_workers=max(1, min(workers, len(names)))) as pool:
            futures = {pool.submit(probe, name): name for name in names}
            for future in as_completed(futures):
                results.append(future.result())
        results.sort(key=lambda item: item.account)
        return results

    # -- 停用域名 -------------------------------------------------

    def list_suspended_domains(
        self,
        mode: str = "current",
        config: Mapping[str, Any] | None = None,
        output: str = "",
        brief: bool = True,
        reasons: Sequence[str] | None = None,
        exclude_expired: bool = False,
    ) -> list[Any]:
        """列出被停用的域名(可按停用原因过滤)。

        Args:
            mode: ``current`` 当前账号 / ``all`` 所有账号
            config: mode=all 时使用(缺省用 self.auth)
            output: 非空则把结果写成 JSON 文件
            brief: True 时只保留域名与原因码,False 时保留完整域名对象
            reasons: 停用原因 token(见 :func:`parse_reason_tokens`),
                如 ``["raaVerification"]``;为空表示不限原因
            exclude_expired: 为 True 时剔除已过期域名

        Returns:
            brief 模式: ``[{"account","domain","reasonCodes","registrationDate"}]``
            完整模式: ``[{"account","domain": <完整对象>,"reasonCodes"}]``
        """
        tokens = list(reasons or [])
        self.suspended_domains = []

        def collect(account: str, domain: Mapping[str, Any]) -> None:
            if not is_suspended_domain(domain):
                return
            if not domain_matches_reasons(domain, tokens):
                return
            if exclude_expired and is_expired_domain(domain):
                return
            codes = _suspension_reasons(domain)
            if brief:
                self.suspended_domains.append(
                    {
                        "account": account,
                        "domain": domain.get("name", ""),
                        "reasonCodes": codes,
                        "registrationDate": domain.get("registrationDate", ""),
                    }
                )
            else:
                self.suspended_domains.append(
                    {"account": account, "domain": dict(domain), "reasonCodes": codes}
                )

        if mode == "current":
            for domain in self.fetch_all_domains():
                collect(self.account or "", domain)
        elif mode == "all":
            auth = config or self.auth
            if not auth:
                raise ConfigError("mode='all' 需要提供配置(含 accounts)")
            for entry in self.list_domains_from_all_accounts(auth, names_only=False):
                if entry.get("error"):
                    LOG.warning("账号 %s 查询失败: %s", entry.get("account"), entry["error"])
                    continue
                items = entry.get("domains", {}).get("items", [])
                for domain in items:
                    collect(str(entry.get("account") or ""), domain)
        else:
            raise ValueError("mode 参数必须为 'current' 或 'all'")

        if tokens:
            LOG.debug(
                "按停用原因过滤: %s,命中 %d 个域名", ",".join(tokens), len(self.suspended_domains)
            )
        if output:
            written = _write_json(output, self.suspended_domains)
            notice(
                "已保存 %d 个被停用域名 → %s", len(self.suspended_domains), written
            )
        return self.suspended_domains

    @staticmethod
    def is_suspended(domain: Any) -> bool:
        return is_suspended_domain(domain)

    @staticmethod
    def is_normal(domain: Any) -> bool:
        return is_normal_domain(domain)

    def list_filtered_domains(
        self,
        take: int = 0,
        skip: int = 0,
        order_by: str = "expirationDate",
        status: str = "all",
        exclude_expired: bool = False,
    ) -> dict[str, Any]:
        """列出当前账号下按状态过滤后的域名。"""
        result = self.list_domains(take=take, skip=skip, order_by=order_by)
        items = filter_domains_by_status(
            result.get("items", []), status=status, exclude_expired=exclude_expired
        )
        return {"items": items, "total": len(items)}

    def list_normal_domains(
        self, take: int = 0, skip: int = 0, order_by: str = "expirationDate",
        exclude_expired: bool = False,
    ) -> dict[str, Any]:
        """列出当前账号下的正常域名(未停用且未过期)。"""
        return self.list_filtered_domains(
            take=take, skip=skip, order_by=order_by, status="normal",
            exclude_expired=exclude_expired,
        )

    # -- 导出 -----------------------------------------------------

    def export_domains_to_csv(
        self, payload: Any, csv_path: str, fields: Sequence[str] | None = None,
        default_account: str = "",
    ) -> tuple[str, int]:
        """导出域名到 CSV(实例方法,转发到模块函数)。"""
        return export_domains_to_csv(
            payload, csv_path, fields=fields,
            default_account=default_account or self.account or "",
        )

    def export_normal_domains_to_csv(
        self,
        csv_path: str,
        take: int = 0,
        skip: int = 0,
        order_by: str = "expirationDate",
        fields: Sequence[str] | None = None,
        mode: str = "current",
        config: Mapping[str, Any] | None = None,
        exclude_expired: bool = False,
    ) -> tuple[str, int]:
        """一键导出正常域名(未停用且未过期)到 CSV(最常用入口)。"""
        if mode == "all":
            results = self.list_domains_from_all_accounts(
                config or self.auth, names_only=False
            )
            grouped: list[dict[str, Any]] = []
            for entry in results:
                doms = entry.get("domains", {})
                items = doms.get("items", []) if isinstance(doms, dict) else (doms or [])
                kept = filter_domains_by_status(
                    items, status="normal", exclude_expired=exclude_expired
                )
                grouped.append(
                    {
                        "account": entry.get("account", ""),
                        "domains": {"items": kept, "total": len(kept)},
                        "total": len(kept),
                    }
                )
            return export_domains_to_csv(grouped, csv_path, fields=fields)

        result = self.list_normal_domains(
            take=take, skip=skip, order_by=order_by, exclude_expired=exclude_expired
        )
        return export_domains_to_csv(
            result, csv_path, fields=fields, default_account=self.account or ""
        )

    # -- 多账号 ---------------------------------------------------

    def list_domains_from_all_accounts(
        self,
        config: Mapping[str, Any] | None,
        output: str = "",
        names_only: bool = False,
        progress: _AccountsProgressCallback | None = None,
    ) -> list[dict[str, Any]]:
        """并发获取所有账号的域名列表。

        Args:
            progress: 每完成一个账号时回调
                ``(已完成账号数, 账号总数, 已发现域名数, 失败账号数,
                最近完成账号, 该账号域名数)``

        Returns:
            ``[{"account":.., "domains": {...}|[...], "total": n, "error": ""}]``
            单个账号失败不会中断整体,失败信息写在 ``error`` 字段。
        """
        auth = config or self.auth or {}
        accounts = _normalize_accounts(auth.get("accounts"))
        if not accounts:
            raise ConfigError("配置文件中没有可用账号(accounts 为空)")
        LOG.info("开始查询 %d 个账号的域名", len(accounts))

        def fetch(entry: Mapping[str, Any]) -> dict[str, Any]:
            name = str(entry.get("account") or "")
            try:
                client = self.for_account(name) if name in self.accounts else APIClient(
                    entry.get("api_key", ""), entry.get("api_secret", ""),
                    account=name, auth=self.auth, timeout=self.timeout,
                    max_retries=self.max_retries, base_url=self.base_url,
                )
                domains: Any
                if names_only:
                    domains = client.list_domains_names_only(take=0, skip=0)
                else:
                    domains = client.list_domains(take=0, skip=0)
                total = len(domains) if isinstance(domains, list) else len(
                    domains.get("items", [])
                )
                LOG.debug("账号 %s 完成,共 %d 个域名", name, total)
                return {"account": name, "domains": domains, "total": total, "error": ""}
            except SpaceshipError as exc:
                LOG.warning("账号 %s 查询失败: %s", name, exc)
                return {
                    "account": name,
                    "domains": {"items": [], "total": 0},
                    "total": 0,
                    "error": str(exc),
                }

        results: list[dict[str, Any]] = []
        found = 0
        failed = 0
        with ThreadPoolExecutor(max_workers=max(1, min(8, len(accounts)))) as pool:
            futures = [pool.submit(fetch, entry) for entry in accounts]
            for future in as_completed(futures):
                result = future.result()
                results.append(result)
                domains = result.get("domains")
                if isinstance(domains, Mapping):
                    account_domains = len(domains.get("items") or [])
                elif isinstance(domains, (list, tuple)):
                    account_domains = len(domains)
                else:
                    account_domains = 0
                found += account_domains
                if result.get("error"):
                    failed += 1
                if progress is not None:
                    progress(
                        len(results),
                        len(accounts),
                        found,
                        failed,
                        str(result.get("account") or ""),
                        account_domains,
                    )
        results.sort(key=lambda item: item.get("account", ""))

        self.domains_in_all_accounts = results
        if output:
            written = _write_json(output, results)
            notice("已保存 %d 个账号的域名列表 → %s", len(results), written)
        return results

    # -- 域名详情 -------------------------------------------------

    def get_domain(self, domain: str) -> dict[str, Any] | None:
        """查询域名详情;不存在返回 None。

        Raises:
            SpaceshipAuthError / SpaceshipForbiddenError / SpaceshipConnectionError
            (鉴权或网络问题必须暴露,不能静默当成"域名不存在")
        """
        try:
            result = self._request("GET", f"/domains/{domain}")
        except SpaceshipNotFoundError:
            LOG.info("账号 %s 中不存在域名 %s", self.account or "-", domain)
            return None
        LOG.info("账号 %s 命中域名 %s", self.account or "-", domain)
        return result if isinstance(result, dict) else None

    def get_domain_from_all_accounts(
        self, domain: str, auth: Mapping[str, Any] | None = None
    ) -> dict[str, Any] | None:
        """在所有已配置账号中查找域名。

        逐账号探测并输出结果(INFO);探测失败(401/403/429/5xx/网络等)记录
        WARNING 并计入失败账号。只有所有可查询账号都确认不存在时才返回 None;
        若未找到但部分账号探测失败,无法确认归属,按主失败类型抛出异常。

        Returns:
            ``{"account": ..., "domain_info": {...}}`` 或 None(所有账号均 404)

        Raises:
            ConfigError: 没有可用账号或凭证
            SpaceshipAuthError / SpaceshipForbiddenError: 未找到且存在鉴权/权限失败
            SpaceshipConnectionError: 未找到且存在网络失败
            SpaceshipAPIError: 未找到且存在其他账号级失败(429/5xx 等)
        """
        auth = auth or self.auth or {}
        accounts = _normalize_accounts(auth.get("accounts"))
        if not accounts and not (self.api_key and self.api_secret):
            raise ConfigError("没有可用账号,无法查询域名归属")

        failed: list[tuple[str, SpaceshipError]] = []
        found: dict[str, Any] | None = None
        not_found = 0

        # 1) 先用当前凭证(命中率最高)
        if self.api_key and self.api_secret:
            probe_failed = False
            try:
                info = self.get_domain(domain)
            except SpaceshipError as exc:
                probe_failed = True
                failed.append((self.account or "-", exc))
                LOG.warning(
                    "账号 %s 探测 %s 失败: %s", self.account or "-", domain, exc
                )
                info = None
            if info:
                found = {"account": self.account, "domain_info": info}
            elif not probe_failed:
                not_found += 1

        # 2) 并发遍历其余账号(跳过已探测过的当前账号);收集全部结果,
        #    这样即使命中也能提示失败的账号,未命中时才能按失败类型报错。
        targets = [
            entry for entry in accounts
            if str(entry.get("account") or "") != self.account
        ]
        if targets:
            def probe(
                entry: Mapping[str, Any],
            ) -> tuple[str, dict[str, Any] | None, SpaceshipError | None]:
                name = str(entry.get("account") or "")
                try:
                    client = self.for_account(name) if name in self.accounts else APIClient(
                        entry.get("api_key", ""), entry.get("api_secret", ""),
                        account=name, auth=self.auth, timeout=self.timeout,
                        max_retries=self.max_retries, base_url=self.base_url,
                    )
                    return name, client.get_domain(domain), None
                except SpaceshipError as exc:
                    return name, None, exc

            with ThreadPoolExecutor(max_workers=max(1, min(16, len(targets)))) as pool:
                futures = [pool.submit(probe, entry) for entry in targets]
                for future in as_completed(futures):
                    name, info, exc = future.result()
                    if exc is not None:
                        failed.append((name, exc))
                        LOG.warning("账号 %s 探测 %s 失败: %s", name, domain, exc)
                    elif info:
                        if found is None:
                            found = {"account": name, "domain_info": info}
                    else:
                        not_found += 1

        if found is not None:
            if failed:
                LOG.warning(
                    "域名 %s 已在账号 %s 找到;另有 %d 个账号探测失败: %s",
                    domain,
                    found.get("account") or "-",
                    len(failed),
                    ", ".join(name for name, _exc in failed),
                )
            return found
        if failed:
            raise _probe_failure_error(domain, failed, not_found)
        return None

    # -- nameservers ----------------------------------------------

    def get_nameservers(self, domain: str) -> Any:
        """返回域名的 nameservers 对象(通常含 provider/hosts),不存在返回 None。"""
        info = self.get_domain(domain)
        if isinstance(info, dict):
            return info.get("nameservers")
        return None

    def update_nameservers(
        self, domain: str, provider: str, hosts: Sequence[str] | None = None,
        auth: Mapping[str, Any] | None = None,
        account: str | None = None,
    ) -> Any:
        """更新域名 nameservers。

        默认先定位域名所属账号,再用**该账号的独立客户端**提交,不修改 self 的凭证,
        因此可安全地在多线程中共享同一个 client 调用。
        调用方已知归属账号时传 ``account``,可跳过全账号归属扫描。
        归属扫描中部分账号鉴权/网络失败时,按失败类型抛出对应异常,不误报为域名不存在。
        """
        if account:
            owner_account = account
        else:
            owner = self.get_domain_from_all_accounts(domain, auth)
            if not owner:
                raise DomainNotFoundError(f"域名 {domain} 不在任何已配置账号下")
            owner_account = str(owner.get("account") or "")
        return self.update_nameservers_in_account(domain, provider, hosts, owner_account)

    def update_nameservers_in_account(
        self, domain: str, provider: str, hosts: Sequence[str] | None = None,
        account: str = "",
    ) -> Any:
        """向已知归属账号提交 nameservers 更新，跳过全账号扫描。"""
        target = self.for_account(account) if account else self
        LOG.debug("域名 %s 归属账号 %s", domain, account or "-")

        payload: dict[str, Any] = {"provider": provider}
        if provider == "custom":
            cleaned = [h.strip() for h in (hosts or []) if str(h).strip()]
            if len(cleaned) < 2:
                raise ValueError("provider='custom' 至少需要 2 个 nameserver 主机")
            payload["hosts"] = cleaned
        return target._request("PUT", f"/domains/{domain}/nameservers", json=payload)

    # -- 域名生命周期 ---------------------------------------------

    def register_domain(
        self, domain: str, auto_renew: bool = True, privacy_level: str = "high",
        **extra: Any,
    ) -> Any:
        """注册域名(异步操作,返回 202 的响应体)。"""
        payload: dict[str, Any] = {
            "autoRenew": auto_renew,
            "privacyProtection": {"level": privacy_level},
        }
        payload.update(extra)
        return self._request("POST", f"/domains/{domain}", json=payload)

    def delete_domain(self, domain: str) -> Any:
        """删除域名(官方标注 501,当前多为未实现)。"""
        return self._request("DELETE", f"/domains/{domain}")

    def renew_domain(self, domain: str, years: int, current_expiration_date: str) -> Any:
        """续费域名(异步)。"""
        payload = {"years": years, "currentExpirationDate": current_expiration_date}
        return self._request("POST", f"/domains/{domain}/renew", json=payload)

    def restore_domain(self, domain: str) -> Any:
        """恢复域名(异步)。"""
        return self._request("POST", f"/domains/{domain}/restore")

    def transfer_domain(self, domain: str, auth_code: str) -> Any:
        """转入域名。"""
        payload = {"name": domain, "authCode": auth_code}
        return self._request("POST", f"/domains/{domain}/transfer", json=payload)

    def get_transfer_auth_code(self, domain: str) -> dict[str, Any]:
        """获取域名的转移授权码(EPP/Auth Code)。

        Returns:
            ``{"authCode": "...", "expires": "..."}``;``expires`` 可能缺失。
        """
        payload = self._request("GET", f"/domains/{domain}/transfer/auth-code")
        return dict(payload) if isinstance(payload, Mapping) else {"authCode": ""}

    def _transfer_code_for_domain(
        self, domain: Mapping[str, Any], *, unlock: bool = False
    ) -> tuple[dict[str, Any], str]:
        """处理单个域名:取码,成功后可选解锁。

        Returns:
            ``(row, fatal_error)``;``fatal_error`` 非空表示账号级失败。
        """
        row = _transfer_code_row(domain, account=self.account or "")
        name = str(row.get("name") or "").strip()
        if not name:
            row["status"] = "error"
            row["error"] = "域名为空"
            return row, ""

        # 1) 先取码:失败的域名不解锁
        try:
            payload = self.get_transfer_auth_code(name)
            code = str(payload.get("authCode") or "").strip()
            if not code:
                raise SpaceshipAPIError(200, "响应中没有 authCode")
        except SpaceshipError as exc:
            row["lockStatusAfter"] = row["lockStatusBefore"]
            row["status"] = "error"
            row["error"] = str(exc)
            fatal = (
                f"{type(exc).__name__}: {exc}"
                if _is_fatal_transfer_error(exc)
                else ""
            )
            return row, fatal

        row["authCode"] = code
        row["authCodeExpires"] = str(payload.get("expires") or "").strip()

        # 2) 取码成功后再决定是否解锁
        if not unlock:
            row["unlockResult"] = "skipped"
            row["lockStatusAfter"] = row["lockStatusBefore"]
            row["status"] = "ok"
            return row, ""

        if row["lockStatusBefore"] == "unlocked":
            row["unlockResult"] = "already-unlocked"
            row["lockStatusAfter"] = "unlocked"
            row["status"] = "ok"
            return row, ""

        try:
            self.lock_domain(name, False)
        except SpaceshipError as exc:
            row["unlockResult"] = "failed"
            row["lockStatusAfter"] = row["lockStatusBefore"]
            row["status"] = "partial"
            row["error"] = f"解锁失败: {exc}"
            fatal = (
                f"{type(exc).__name__}: {exc}"
                if _is_fatal_transfer_error(exc)
                else ""
            )
            return row, fatal

        row["unlockResult"] = "unlocked"
        row["lockStatusAfter"] = "unlocked"
        row["status"] = "ok"
        return row, ""

    def collect_transfer_codes(
        self,
        domains: Sequence[Mapping[str, Any]],
        *,
        unlock: bool = False,
        limit: int = 0,
    ) -> tuple[list[dict[str, Any]], str]:
        """逐个域名取转移码,并在取码成功后可选解锁(串行版本)。

        先取码再解锁:取码失败的域名保持原锁定状态,避免无意义地降低保护。
        单个域名失败不中断;401/403/429/网络/5xx 视为账号级失败,停止本账号,
        剩余域名标记为 ``skipped``。

        Args:
            domains: 域名对象列表(含 ``name`` / ``eppStatuses``)
            unlock: 是否在取码成功后执行 ``isLocked=false``
            limit: 每个账号最多处理多少个域名;0 表示全部

        Returns:
            ``(rows, fatal_error)``;``fatal_error`` 为空表示没有账号级失败。
        """
        selected = _dedupe_transfer_domains(domains)
        if limit > 0:
            selected = selected[:limit]
        rows: list[dict[str, Any]] = []
        for index, domain in enumerate(selected):
            row, fatal = self._transfer_code_for_domain(domain, unlock=unlock)
            rows.append(row)
            if fatal:
                self._mark_transfer_rows_skipped(rows, selected[index + 1:], fatal)
                return rows, fatal
        return rows, ""

    def _mark_transfer_rows_skipped(
        self,
        rows: list[dict[str, Any]],
        remaining: Sequence[Mapping[str, Any]],
        reason: str,
    ) -> None:
        """账号级失败后,把未处理的域名补成 ``skipped`` 行,保证表格完整。"""
        for domain in remaining:
            rows.append(_skipped_transfer_row(domain, self.account or "", reason))

    def lock_domain(self, domain: str, is_locked: bool) -> Any:
        """设置域名转移锁。"""
        return self._request(
            "PUT", f"/domains/{domain}/transfer/lock", json={"isLocked": bool(is_locked)}
        )

    def privacy_domain(self, domain: str, privacy_level: str, user_consent: bool) -> Any:
        """设置域名隐私保护。"""
        return self._request(
            "PUT",
            f"/domains/{domain}/privacy/preference",
            json={"privacyLevel": privacy_level, "userConsent": bool(user_consent)},
        )

    def email_protect(self, domain: str, contact_form: bool) -> Any:
        """设置域名邮箱保护。"""
        return self._request(
            "PUT",
            f"/domains/{domain}/privacy/email-protection-preference",
            json={"contactForm": bool(contact_form)},
        )

    # -- DNS ------------------------------------------------------

    def list_dns(
        self, domain: str, take: int = 100, skip: int = 0, order_by: str = "type"
    ) -> Any:
        """查询域名 DNS 记录。"""
        for name, value in (("take", take), ("skip", skip)):
            if not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} 必须是非负整数")
        return self._request(
            "GET",
            f"/dns/records/{domain}",
            params={"take": take, "skip": skip, "orderBy": order_by},
        )

    def add_dns(
        self, domain: str, type_: str, name: str, address: str, ttl: int = 3600
    ) -> Any:
        """添加 DNS 记录。"""
        payload = {
            "force": True,
            "items": [{"type": type_, "name": name, "address": address, "ttl": ttl}],
        }
        return self._request("PUT", f"/dns/records/{domain}", json=payload)

    def delete_dns(self, domain: str, type_: str, name: str, address: str) -> Any:
        """删除 DNS 记录。"""
        payload = [{"type": type_, "name": name, "address": address}]
        return self._request("DELETE", f"/dns/records/{domain}", json=payload)

    # -- 联系人 ---------------------------------------------------

    @staticmethod
    def _contact_payload(kwargs: Mapping[str, Any]) -> dict[str, Any]:
        """把 CLI 的 snake_case 参数映射成 API 的 camelCase,并丢弃无关键。"""
        payload: dict[str, Any] = {}
        for key, value in kwargs.items():
            if value is None:
                continue
            mapped = CONTACT_FIELD_MAP.get(key)
            if mapped is None:
                continue
            payload[mapped] = value
        return payload

    def save_contact(self, **kwargs: Any) -> Any:
        """创建联系人。"""
        payload = self._contact_payload(kwargs)
        if not payload:
            raise ValueError("联系人信息为空(至少需要 first_name/last_name/email)")
        return self._request("PUT", "/contacts", json=payload)

    def get_contact(self, contact_id: str) -> Any:
        return self._request("GET", f"/contacts/{contact_id}")

    def update_contact(self, contact_id: str, **kwargs: Any) -> Any:
        payload = self._contact_payload(kwargs)
        if not payload:
            raise ValueError("没有需要更新的联系人字段")
        return self._request("PUT", f"/contacts/{contact_id}", json=payload)

    def save_contact_attr(
        self, type_: str, euAdrLang: str | None = None, is_natural_person: bool | None = None
    ) -> Any:
        payload: dict[str, Any] = {"type": type_}
        if euAdrLang is not None:
            payload["euAdrLang"] = euAdrLang
        if is_natural_person is not None:
            payload["isNaturalPerson"] = bool(is_natural_person)
        return self._request("PUT", "/contacts/attributes", json=payload)

    def get_contact_attr(self, contact_id: str) -> Any:
        return self._request("GET", f"/contacts/attributes/{contact_id}")

    def get_async(self, operation_id: str) -> Any:
        """查询异步操作状态。"""
        return self._request("GET", f"/async-operations/{operation_id}")


# ---------------------------------------------------------------- 配置


def _write_json(path: str, payload: Any) -> str:
    """写 JSON 文件并返回**绝对路径**(调用方用它做最终提示)。"""
    target = resolve_output_path(path)
    parent = os.path.dirname(target)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(target, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    return target


def _normalize_accounts(raw: Any) -> list[dict[str, str]]:
    """把多种历史写法统一成 ``[{"account","api_key","api_secret"}]``。

    支持:
    - ``[{"account": "a", "api_key": "k", "api_secret": "s"}]``   (当前格式)
    - ``{"a": {"api_key": "k", "api_secret": "s"}}``              (字典格式)
    - ``[{"a": {"api_key": "k", "api_secret": "s"}}]``            (旧文档格式)
    - ``{"a": ["k", "s"]}``                                       (二元组格式)
    """
    result: list[dict[str, str]] = []

    def add(name: Any, key: Any, secret: Any) -> None:
        name_text = str(name or "").strip()
        if not name_text:
            return
        result.append(
            {
                "account": name_text,
                "api_key": str(key or "").strip(),
                "api_secret": str(secret or "").strip(),
            }
        )

    def add_mapping(name_hint: str, value: Mapping[str, Any]) -> None:
        add(
            value.get("account") or name_hint,
            value.get("api_key"),
            value.get("api_secret"),
        )

    if isinstance(raw, Mapping):
        for name, value in raw.items():
            if isinstance(value, Mapping):
                add_mapping(str(name), value)
            elif isinstance(value, (list, tuple)) and len(value) >= 2:
                add(name, value[0], value[1])
        return result

    if isinstance(raw, (list, tuple)):
        for entry in raw:
            if not isinstance(entry, Mapping):
                continue
            if "account" in entry:
                add_mapping("", entry)
            else:  # {"name": {...}} 旧格式
                for name, value in entry.items():
                    if isinstance(value, Mapping):
                        add_mapping(str(name), value)
    return result


CONFIG_TABLE_COLUMNS = ("account", "api_key", "api_secret")


def _normalize_config_header(value: Any) -> str:
    """表格配置表头归一化:去空白、转小写,空格/连字符转下划线。"""
    text = str(value or "").strip().lower()
    for char in ("-", " "):
        text = text.replace(char, "_")
    return text


def _config_cell_text(value: Any) -> str:
    """把 CSV/XLSX 单元格转成字符串;整数值的浮点数去掉 ``.0``。"""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


_UTF8_BOM = b"\xef\xbb\xbf"
_UTF32_BOMS = (b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")
_UTF16_BOMS = (b"\xff\xfe", b"\xfe\xff")


def _decode_text_bytes(raw: bytes) -> tuple[str, str]:
    """按 BOM/UTF-8/GB18030 解码文本，返回 (文本, 编码)。"""
    if raw.startswith(_UTF8_BOM):
        try:
            return raw.decode("utf-8-sig"), "utf-8-sig"
        except UnicodeDecodeError as exc:
            raise ValueError("文件带 UTF-8 BOM 但内容不是有效 UTF-8") from exc
    if raw.startswith(_UTF32_BOMS):
        try:
            return raw.decode("utf-32"), "utf-32"
        except UnicodeDecodeError as exc:
            raise ValueError("文件带 UTF-32 BOM 但内容不是有效 UTF-32") from exc
    if raw.startswith(_UTF16_BOMS):
        try:
            return raw.decode("utf-16"), "utf-16"
        except UnicodeDecodeError as exc:
            raise ValueError("文件带 UTF-16 BOM 但内容不是有效 UTF-16") from exc
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        pass
    try:
        return raw.decode("gb18030"), "gb18030"
    except UnicodeDecodeError as exc:
        raise ValueError(
            "编码无法识别（已尝试 UTF-8、UTF-16/UTF-32 与 GB18030/GB2312/GBK）"
        ) from exc


def _read_text_compat(path: str) -> tuple[str, str]:
    """读取用户文本文件，UTF-8 失败时回退 GB18030。"""
    with open(path, "rb") as fh:
        return _decode_text_bytes(fh.read())


def _read_csv_config_rows(config_path: str) -> list[tuple[Any, ...]]:
    """读取 CSV 配置的原始行(UTF-8/GB18030 等编码,兼容 Excel 导出)。"""
    try:
        text, _encoding = _read_text_compat(config_path)
    except OSError as exc:
        raise ConfigError(f"配置文件读取失败: {config_path} ({exc})") from exc
    except ValueError as exc:
        raise ConfigError(f"配置文件编码无法识别: {config_path} ({exc})") from exc
    try:
        return [tuple(row) for row in csv.reader(io.StringIO(text, newline=""))]
    except csv.Error as exc:
        raise ConfigError(f"配置文件不是合法 CSV: {config_path} ({exc})") from exc


def _read_xlsx_config_rows(config_path: str) -> list[tuple[Any, ...]]:
    """读取 XLSX 第一个工作表的原始行;openpyxl 为可选依赖。"""
    try:
        from openpyxl import load_workbook
    except ImportError as exc:  # pragma: no cover - 环境问题
        raise ConfigError(
            "读取 .xlsx 配置需要 openpyxl,请先执行: python -m pip install openpyxl"
        ) from exc

    try:
        workbook = load_workbook(config_path, read_only=True, data_only=True)
    except Exception as exc:
        raise ConfigError(
            f"配置文件读取失败: {config_path} ({exc});旧版 .xls 请另存为 .xlsx 或 CSV"
        ) from exc
    try:
        if not workbook.worksheets:
            raise ConfigError(f"配置文件中没有工作表: {config_path}")
        sheet = workbook.worksheets[0]
        return [tuple(row) for row in sheet.iter_rows(values_only=True)]
    finally:
        workbook.close()


def _table_config_from_rows(
    config_path: str, rows: Sequence[Sequence[Any]]
) -> dict[str, Any]:
    """把 CSV/XLSX 行转换为与 JSON 兼容的配置字典。

    表格约定:第一行非空行为表头,必须包含 ``account`` / ``api_key`` /
    ``api_secret``;每行一个账号,第一行数据为默认账号。其他列忽略。
    """
    header_index = -1
    headers: list[str] = []
    for index, row in enumerate(rows):
        cells = [_config_cell_text(value) for value in row]
        if any(cells):
            header_index = index
            headers = [_normalize_config_header(value) for value in cells]
            break
    if header_index < 0:
        raise ConfigError(f"配置文件为空: {config_path}")

    columns = [(index, name) for index, name in enumerate(headers) if name]
    header_names = {name for _index, name in columns}
    missing = [name for name in CONFIG_TABLE_COLUMNS if name not in header_names]
    if missing:
        raise ConfigError(
            f"配置文件缺少列 {missing}: {config_path};"
            "需要表头 account,api_key,api_secret"
        )

    accounts: list[dict[str, str]] = []
    positions: dict[str, int] = {}
    for row_number, row in enumerate(rows[header_index + 1:], start=header_index + 2):
        values = {
            name: _config_cell_text(row[index]) if index < len(row) else ""
            for index, name in columns
        }
        account = values.get("account", "")
        api_key = values.get("api_key", "")
        api_secret = values.get("api_secret", "")
        if not account and not api_key and not api_secret:
            continue
        if not account:
            raise ConfigError(f"配置文件第 {row_number} 行缺少 account: {config_path}")
        if not api_key or not api_secret:
            raise ConfigError(
                f"配置文件第 {row_number} 行账号 {account!r} 缺少 api_key 或 api_secret: "
                f"{config_path}"
            )
        entry = {"account": account, "api_key": api_key, "api_secret": api_secret}
        if account in positions:
            # 重名账号以后出现的凭证为准,但保持首次出现的位置
            accounts[positions[account]] = entry
        else:
            positions[account] = len(accounts)
            accounts.append(entry)

    if not accounts:
        raise ConfigError(f"配置文件中没有有效账号: {config_path}")
    default = accounts[0]
    return {
        "account": default["account"],
        "api_key": default["api_key"],
        "api_secret": default["api_secret"],
        "accounts": accounts,
    }


def _load_json_config(config_path: str) -> dict[str, Any]:
    """读取 JSON 配置,失败抛出带路径的 ConfigError。"""
    try:
        text, _encoding = _read_text_compat(config_path)
    except OSError as exc:
        raise ConfigError(f"配置文件读取失败: {config_path} ({exc})") from exc
    except ValueError as exc:
        raise ConfigError(f"配置文件编码无法识别: {config_path} ({exc})") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"配置文件不是合法 JSON: {config_path} ({exc})") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"配置文件顶层必须是对象: {config_path}")
    return data


def load_config(config_path: str) -> dict[str, Any]:
    """读取配置文件,支持 JSON / CSV / XLSX。

    - ``.json``:原有 JSON 结构(``account`` / ``accounts`` / ...)
    - ``.csv``:每行一个账号,表头 ``account,api_key,api_secret``;第一行数据为默认账号
    - ``.xlsx`` / ``.xlsm``:第一个工作表,表头与 CSV 相同;需要 ``openpyxl``
    - 其他扩展名:按内容判断(``{``/``[`` 开头视为 JSON,``PK`` 开头视为 XLSX,否则按 CSV)
    """
    if not config_path:
        raise ConfigError("未指定配置文件路径")
    if not os.path.exists(config_path):
        raise ConfigError(f"配置文件不存在: {config_path}")

    suffix = os.path.splitext(config_path)[1].lower()
    if suffix == ".json":
        return _load_json_config(config_path)
    if suffix == ".csv":
        return _table_config_from_rows(config_path, _read_csv_config_rows(config_path))
    if suffix in (".xlsx", ".xlsm"):
        return _table_config_from_rows(config_path, _read_xlsx_config_rows(config_path))
    if suffix == ".xls":
        raise ConfigError(
            f"不支持旧版 .xls 配置,请另存为 .xlsx 或 CSV: {config_path}"
        )

    # 未知扩展名:按内容判断,兼容 .conf / 无扩展名等旧用法
    try:
        with open(config_path, "rb") as fh:
            head = fh.read(4096)
    except OSError as exc:
        raise ConfigError(f"配置文件读取失败: {config_path} ({exc})") from exc
    stripped = head.lstrip(b"\xef\xbb\xbf \t\r\n")
    if stripped.startswith((b"{", b"[")):
        return _load_json_config(config_path)
    if stripped.startswith(b"PK"):
        return _table_config_from_rows(config_path, _read_xlsx_config_rows(config_path))
    return _table_config_from_rows(config_path, _read_csv_config_rows(config_path))


def resolve_default_config_path() -> str:
    """解析默认配置文件路径:CSV 优先,兼容 domain_accounts 备用路径。

    检查顺序:
    1. ``DEPLOY_CONFIGS/spaceship_config.csv``
    2. ``DEPLOY_CONFIGS/domain_accounts/spaceship.csv``
    3. ``DEPLOY_CONFIGS/spaceship_config.json``

    都不存在时返回标准 CSV 路径,让后续的“配置文件不存在”错误直接指向推荐格式。
    ``DEPLOY_CONFIGS`` 可用同名环境变量覆盖。
    """
    candidates = [
        os.path.join(DEPLOY_CONFIGS, _DEFAULT_CONFIG_FILENAMES[0]),
        os.path.join(DEPLOY_CONFIGS, _DEFAULT_CONFIG_FALLBACK),
        os.path.join(DEPLOY_CONFIGS, _DEFAULT_CONFIG_FILENAMES[1]),
    ]
    for path in candidates:
        if os.path.exists(path):
            return path
    return candidates[0]


def _select_account_interactive(names: Sequence[str], requested: str) -> str:
    """交互式选择账号;非 TTY 环境直接报错,避免脚本卡死。"""
    if not sys.stdin.isatty():
        raise ConfigError(
            f"账号 {requested!r} 不存在,且当前不是交互终端;可用账号: {list(names)}"
        )
    print("可用账号:", file=sys.stderr)
    for idx, name in enumerate(names, start=1):
        print(f"  {idx}. {name}", file=sys.stderr)
    try:
        choice = input(f"请选择账号(1-{len(names)}): ").strip()
        index = int(choice)
    except (EOFError, ValueError) as exc:
        raise ConfigError("无效的账号选择") from exc
    if not 1 <= index <= len(names):
        raise ConfigError(f"账号序号超出范围: {index}")
    return names[index - 1]


def get_auth(config_path: str, args: argparse.Namespace | None = None) -> dict[str, Any]:
    """加载配置并解析出最终使用的凭证。

    优先级(高 → 低):命令行参数 > 环境变量 > ``--account`` 指定 > 配置文件默认账号。

    Returns:
        原配置字典的副本,补齐 ``api_key`` / ``api_secret`` / ``account`` / ``accounts``
        (``accounts`` 已归一化为 list[dict])。

    Raises:
        ConfigError: 文件缺失/格式错误/账号不存在且无法交互选择
    """
    config = load_config(config_path)
    accounts = _normalize_accounts(config.get("accounts"))
    config["accounts"] = accounts
    names = [item["account"] for item in accounts]
    by_name = {item["account"]: item for item in accounts}

    # 兼容旧行为:update_nameservers.py 依赖 get_auth 处理 --list-accounts 后退出
    if args is not None and getattr(args, "list_accounts", False):
        for idx, name in enumerate(names, start=1):
            print(f"{idx}. {name}")
        raise SystemExit(EXIT_OK)

    key = ""
    secret = ""
    account_name = str(config.get("account") or "")

    requested = str(getattr(args, "account", "") or "").strip()
    if requested:
        account_name = requested if requested in by_name else _select_account_interactive(
            names, requested
        )
        config["account_select_by_user"] = True

    chosen = by_name.get(account_name)
    if chosen:
        key, secret = chosen["api_key"], chosen["api_secret"]

    env_key = os.environ.get("SP_KEY", "").strip()
    env_secret = os.environ.get("SP_SECRET", "").strip()
    if env_key and env_secret:
        key, secret = env_key, env_secret
        LOG.debug("使用环境变量 SP_KEY/SP_SECRET 中的凭证")

    if args is not None:
        arg_key = str(getattr(args, "api_key", "") or "").strip()
        arg_secret = str(getattr(args, "api_secret", "") or "").strip()
        if arg_key and arg_secret:
            key, secret = arg_key, arg_secret
            LOG.debug("使用命令行传入的凭证")

    config["api_key"] = key
    config["api_secret"] = secret
    config["account"] = account_name
    LOG.debug(
        "账号=%s key=%s secret=%s", account_name or "-", _mask(key), _mask(secret)
    )
    return config


# ---------------------------------------------------------------- CLI 输出


def emit_json(payload: Any) -> None:
    """把数据写到 stdout(唯一的机器可读输出通道)。"""
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _print_names(items: Iterable[Any]) -> None:
    for item in items or []:
        if isinstance(item, Mapping):
            print(item.get("name", ""))
        else:
            print(item)


def _filter_grouped(
    entries: Iterable[Mapping[str, Any]],
    status: str,
    exclude_expired: bool,
    reasons: Sequence[str] | None = None,
    lifecycle: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """对 all-accounts 的分组结果按状态/原因/生命周期过滤,保持分组结构。"""
    grouped: list[dict[str, Any]] = []
    for entry in entries or []:
        doms = entry.get("domains", {})
        items = doms.get("items", []) if isinstance(doms, Mapping) else (doms or [])
        kept = filter_domains_by_status(
            items,
            status=status,
            exclude_expired=exclude_expired,
            reasons=reasons,
            lifecycle=lifecycle,
        )
        grouped.append(
            {
                "account": entry.get("account", ""),
                "domains": {"items": kept, "total": len(kept)},
                "total": len(kept),
                "error": entry.get("error", ""),
            }
        )
    return grouped


def _print_health_table(results: Sequence[AccountHealth]) -> None:
    """人读表格(数据输出到 stdout)。"""
    if not results:
        print("(没有账号可检查)")
        return
    header = f"{'ACCOUNT':<14}{'STATUS':<20}{'HTTP':<6}{'DOMAINS':<9}{'SUSP':<6}{'LATENCY':<9}DETAIL"
    print(header)
    print("-" * len(header))
    for item in results:
        reasons = ""
        if item.suspension_reasons:
            top = sorted(item.suspension_reasons.items(), key=lambda kv: -kv[1])[:3]
            reasons = "  [" + ", ".join(f"{code}:{count}" for code, count in top) + "]"
        print(
            f"{item.account:<14}"
            f"{item.status.value:<20}"
            f"{(item.http_status if item.http_status is not None else '-'):<6}"
            f"{(item.domain_total if item.domain_total is not None else '-'):<9}"
            f"{(item.suspended_count if item.suspended_count is not None else '-'):<6}"
            f"{(f'{item.latency_ms:.0f}ms' if item.latency_ms is not None else '-'):<9}"
            f"{item.detail}{reasons}"
        )


# ---------------------------------------------------------------- CLI 命令


def _grouped_items(grouped: Iterable[Mapping[str, Any]]) -> list[Any]:
    """把 all-accounts 的分组结果摊平成域名列表。"""
    items: list[Any] = []
    for entry in grouped or []:
        doms = entry.get("domains")
        if isinstance(doms, Mapping):
            items.extend(doms.get("items") or [])
        elif isinstance(doms, (list, tuple)):
            items.extend(doms)
    return items


def _prune_empty_accounts(
    grouped: Sequence[Mapping[str, Any]], include_empty: bool = False
) -> tuple[list[dict[str, Any]], int]:
    """去掉没有命中域名的账号,返回 (保留的账号, 省略的数量)。

    查询失败的账号即使 0 条也保留 —— 错误必须可见,不能被"空结果"优化吞掉。
    """
    items = [dict(entry) for entry in grouped]
    if include_empty:
        return items, 0
    kept = [entry for entry in items if entry.get("total") or entry.get("error")]
    return kept, len(items) - len(kept)


def _omitted_hint(omitted: int) -> str:
    """省略账号时的说明后缀,让用户知道数据没丢。"""
    return f",另有 {omitted} 个账号无命中已省略" if omitted else ""


def cmd_list_domains(client: APIClient, args: argparse.Namespace, auth: dict[str, Any]) -> int:
    """list-domains:当前账号 / 所有账号 / 停用域名 三种链路。"""
    status = (args.status or "all").lower()
    exclude_expired = bool(args.exclude_expired)
    names_only = bool(args.names_only)
    export_csv = (args.export_csv or "").strip()
    json_output = (args.output or "").strip()
    from_all_given = args.from_all_accounts is not None
    from_all = (args.from_all_accounts or "").strip()
    if from_all_given:
        LOG.warning(
            "--from-all-accounts 已弃用,请改用 --all-accounts;"
            "导出用 --export-csv,保存 JSON 用 --output"
        )
    reasons = parse_filter_tokens(args.suspension_reason)
    if reasons:
        status = "suspended"
        LOG.info("按停用原因过滤: %s", ",".join(reasons))
    lifecycle_tokens = parse_filter_tokens(args.lifecycle)
    if lifecycle_tokens:
        LOG.info("按生命周期过滤: %s", ",".join(lifecycle_tokens))

    fields = resolve_csv_fields(args.csv_fields)
    if names_only and not args.csv_fields:
        fields = ["name"]

    # 兼容旧用法:--from-all-accounts xxx.csv
    if from_all and not export_csv and not json_output and from_all.lower().endswith(".csv"):
        export_csv, from_all = from_all, ""

    # 1) 被停用域名(旧入口,现支持按原因过滤)
    if args.list_suspended_domains:
        mode = args.list_suspended_domains[0]
        mode = mode if mode in ("current", "all") else "current"
        output = args.list_suspended_domains[1] if len(args.list_suspended_domains) > 1 else ""
        results = client.list_suspended_domains(
            mode=mode,
            config=auth,
            output=output,
            brief=args.brief,
            reasons=reasons,
            exclude_expired=exclude_expired,
        )
        if export_csv:
            if not args.csv_fields:
                fields = (
                    ["account", "name", "suspensions", "registrationDate"]
                    if args.brief
                    else list(DEFAULT_CSV_FIELDS)
                )
            written, count = export_domains_to_csv(results, export_csv, fields=fields)
            notice("已导出 %d 个被停用域名 → %s", count, written)
            return EXIT_OK
        if json_output and not output:
            written = _write_json(json_output, results)
            notice("已保存 %d 个被停用域名 → %s", len(results), written)
            return EXIT_OK
        if not output:
            emit_json(results)
        return EXIT_OK

    # 2) 所有账号
    if args.all_accounts or from_all_given:
        json_path = json_output or (
            from_all if from_all and not from_all.lower().endswith(".csv") else ""
        )
        account_entries = _normalize_accounts(auth.get("accounts"))
        notice(
            "开始查询域名:配置=%s,账号=全部(%d),状态=%s,输出=%s",
            args.config,
            len(account_entries),
            status,
            export_csv or json_path or "stdout",
        )
        throttle = _ProgressThrottle()
        started = time.monotonic()

        def all_progress(
            done: int,
            total_accounts: int,
            found: int,
            failed: int,
            account: str,
            account_domains: int,
        ) -> None:
            if done == total_accounts:
                notice(
                    "拉取完成:%d/%d 个账号,共 %d 个域名,失败 %d 个账号,"
                    "耗时 %.1f 秒;最近完成:%s(%d 个)",
                    done,
                    total_accounts,
                    found,
                    failed,
                    time.monotonic() - started,
                    account or "-",
                    account_domains,
                )
            elif throttle.ready():
                notice(
                    "拉取域名 %d/%d 个账号,已发现 %d 个域名,失败 %d 个账号;"
                    "最近完成:%s(%d 个)",
                    done,
                    total_accounts,
                    found,
                    failed,
                    account or "-",
                    account_domains,
                )

        raw = client.list_domains_from_all_accounts(
            auth, names_only=False, progress=all_progress
        )
        grouped_all = _filter_grouped(
            raw, status, exclude_expired, reasons, lifecycle_tokens
        )
        # 默认只保留有命中的账号,否则查 suspendCourt 这类稀有原因时会被空账号淹没
        grouped, omitted = _prune_empty_accounts(grouped_all, args.include_empty)
        total = sum(item["total"] for item in grouped)
        matched_accounts = sum(1 for item in grouped if item.get("total"))
        hint = _omitted_hint(omitted)
        failures = [item for item in grouped if item.get("error")]
        if failures:
            LOG.warning(
                "%d 个账号查询失败(%s),结果中不含这些账号的数据",
                len(failures),
                ", ".join(str(item.get("account", "")) for item in failures),
            )

        if status == "abnormal":
            summary = format_problem_summary(_grouped_items(grouped))
            if summary:
                notice("异常构成: %s", summary)
        if json_path:
            written = _write_json(json_path, grouped)
            notice(
                "已保存 %d 个域名(状态=%s,来自 %d 个账号%s) → %s",
                total,
                status,
                matched_accounts,
                hint,
                written,
            )
        if export_csv:
            written, count = export_domains_to_csv(grouped, export_csv, fields=fields)
            notice(
                "已导出 %d 个域名(状态=%s,来自 %d 个账号%s) → %s",
                count,
                status,
                matched_accounts,
                hint,
                written,
            )
            if names_only:
                for _, domain in normalize_to_account_rows(grouped):
                    print(domain.get("name", ""))
            elif not json_path:
                LOG.debug("已导出 CSV,未打印 JSON(需要请加 --output x.json)")
            return EXIT_OK if not failures else EXIT_ERROR
        if names_only:
            for _, domain in normalize_to_account_rows(grouped):
                print(domain.get("name", ""))
            if omitted:
                notice("命中 %d 个域名,来自 %d 个账号%s", total, matched_accounts, hint)
            return EXIT_OK if not failures else EXIT_ERROR
        if not json_path:
            emit_json(grouped)
            if omitted:
                notice("命中 %d 个域名,来自 %d 个账号%s", total, matched_accounts, hint)
        return EXIT_OK if not failures else EXIT_ERROR

    # 3) 当前账号
    take = 0 if args.all else args.take
    bulk = (
        bool(args.all)
        or not isinstance(take, int)
        or take <= 0
        or take > PAGE_SIZE
    )
    if bulk:
        notice(
            "开始查询域名:配置=%s,账号=%s,范围=%s,状态=%s,输出=%s",
            args.config,
            client.account or "-",
            "全部" if take <= 0 else f"前 {take} 条",
            status,
            export_csv or json_output or "stdout",
        )
        throttle = _ProgressThrottle()
        started = time.monotonic()

        def page_progress(pages: int, fetched: int, total: int | None) -> None:
            if pages == 1 or total is None or fetched >= total or throttle.ready():
                suffix = f"/{total}" if total is not None else ""
                notice(
                    "拉取域名:第 %d 页,已获取 %d%s 个",
                    pages,
                    fetched,
                    suffix,
                )

        result = client.list_domains(
            take=take, skip=args.skip, order_by=args.order_by, progress=page_progress
        )
    else:
        result = client.list_domains(take=take, skip=args.skip, order_by=args.order_by)
    raw_items = result.get("items", [])
    account_total = result.get("accountTotal")
    filter_active = status != "all" or bool(lifecycle_tokens) or exclude_expired
    if (
        filter_active
        and not args.all
        and isinstance(account_total, int)
        and account_total > len(raw_items)
    ):
        LOG.warning(
            "账号 %s 共 %d 个域名,本次只取回 %d 个;过滤结果可能不完整,请加 --all 查询全部",
            client.account or "-",
            account_total,
            len(raw_items),
        )

    items = filter_domains_by_status(
        raw_items,
        status=status,
        exclude_expired=exclude_expired,
        reasons=reasons,
        lifecycle=lifecycle_tokens,
    )
    filtered = {"items": items, "total": len(items)}
    if bulk:
        notice(
            "过滤完成:%d 个域名命中(状态=%s,剔除 %d 个),耗时 %.1f 秒",
            len(items),
            status,
            len(raw_items) - len(items),
            time.monotonic() - started,
        )

    if status == "abnormal":
        summary = format_problem_summary(items)
        if summary:
            notice("异常构成: %s", summary)

    if export_csv:
        written, count = export_domains_to_csv(
            filtered, export_csv, fields=fields, default_account=client.account or ""
        )
        notice("已导出 %d 个域名(状态=%s) → %s", count, status, written)
        if names_only:
            _print_names(items)
        return EXIT_OK
    if json_output:
        written = _write_json(json_output, filtered)
        notice("已保存 %d 个域名(状态=%s) → %s", len(items), status, written)
        if names_only:
            _print_names(items)
        return EXIT_OK
    if names_only:
        _print_names(items)
        return EXIT_OK
    emit_json(filtered)
    return EXIT_OK


def cmd_check_health(client: APIClient, args: argparse.Namespace, auth: dict[str, Any]) -> int:
    """check-account-health:探测账号可用性并聚合域名停用情况。"""
    if args.all_accounts:
        results = client.check_all_accounts_health(deep=args.deep, workers=args.workers)
    else:
        results = [client.check_account_health(deep=args.deep)]

    if args.csv:
        written, count = export_health_to_csv(results, args.csv)
        notice("已导出 %d 个账号的健康检查结果 → %s", count, written)
    if args.json:
        emit_json([item.to_dict() for item in results])
    else:
        _print_health_table(results)
        problems = [item for item in results if not item.usable]
        if problems:
            LOG.warning(
                "%d/%d 个账号不可用: %s",
                len(problems),
                len(results),
                ", ".join(f"{p.account}({p.status.value})" for p in problems),
            )
        else:
            degraded = [item for item in results if item.status is HealthStatus.DEGRADED]
            if degraded:
                notice(
                    "全部 %d 个账号可用,其中 %d 个存在被停用域名",
                    len(results),
                    len(degraded),
                )
            else:
                notice("全部 %d 个账号可用", len(results))

    bad = [item for item in results if not item.usable]
    if args.strict:
        bad = bad + [item for item in results if item.status is HealthStatus.DEGRADED]
    return EXIT_OK if not bad else EXIT_ERROR


def cmd_get_domain(client: APIClient, args: argparse.Namespace, auth: dict[str, Any]) -> int:
    all_accounts = bool(args.all_accounts)
    if args.from_all_accounts:
        LOG.warning("--from-all-accounts 已弃用,请改用 --all-accounts")
        all_accounts = True
    if all_accounts:
        found = client.get_domain_from_all_accounts(args.domain, auth)
        if not found:
            LOG.error("域名 %s 不在任何已配置账号下", args.domain)
            return EXIT_NOT_FOUND
        emit_json(found)
        return EXIT_OK
    info = client.get_domain(args.domain)
    if info is None:
        LOG.error("账号 %s 下未找到域名 %s", client.account or "-", args.domain)
        return EXIT_NOT_FOUND
    emit_json(info)
    return EXIT_OK


def cmd_get_nameservers(client: APIClient, args: argparse.Namespace, auth: dict[str, Any]) -> int:
    nameservers = client.get_nameservers(args.domain)
    if nameservers is None:
        LOG.error("账号 %s 下未找到域名 %s", client.account or "-", args.domain)
        return EXIT_NOT_FOUND
    emit_json(nameservers)
    return EXIT_OK


def cmd_update_nameservers(
    client: APIClient, args: argparse.Namespace, auth: dict[str, Any]
) -> int:
    result = client.update_nameservers(
        args.domain, args.provider, args.hosts, auth=auth
    )
    emit_json(result if result is not None else {"ok": True, "domain": args.domain})
    notice("已更新 %s 的 nameservers(provider=%s)", args.domain, args.provider)
    return EXIT_OK


def _simple_call(func_name: str, *arg_names: str):
    """生成"取参数 → 调方法 → 输出 JSON"的简单命令处理器。"""

    def handler(client: APIClient, args: argparse.Namespace, auth: dict[str, Any]) -> int:
        values = [getattr(args, name) for name in arg_names]
        result = getattr(client, func_name)(*values)
        if result is None:
            emit_json({"ok": True})
        else:
            emit_json(result)
        return EXIT_OK

    return handler


def cmd_register_domain(client: APIClient, args: argparse.Namespace, auth: dict[str, Any]) -> int:
    result = client.register_domain(args.domain, args.auto_renew, args.privacy_level)
    emit_json(result if result is not None else {"ok": True, "domain": args.domain})
    return EXIT_OK


def cmd_lock_domain(client: APIClient, args: argparse.Namespace, auth: dict[str, Any]) -> int:
    is_locked = not args.no_lock
    emit_json(client.lock_domain(args.domain, is_locked))
    return EXIT_OK


def _split_account_tokens(values: Sequence[str] | None) -> list[str]:
    """把 ``--accounts a,b`` / 重复传参拆成去重后的账号名列表。"""
    names: list[str] = []
    for value in values or []:
        for token in str(value).replace("，", ",").split(","):
            name = token.strip()
            if name and name not in names:
                names.append(name)
    return names


def _configured_account_names(auth: Mapping[str, Any]) -> list[str]:
    """返回配置中声明的账号名(去重,保持配置顺序)。"""
    return list(
        dict.fromkeys(
            str(item.get("account") or "")
            for item in _normalize_accounts(auth.get("accounts"))
            if item.get("account")
        )
    )


def _validate_account_names(names: Sequence[str], configured: Sequence[str]) -> None:
    """校验显式账号名;未知账号直接报错并列出可用账号。"""
    unknown = [name for name in names if name not in configured]
    if unknown:
        raise ConfigError(f"账号不存在: {unknown};可用账号: {list(configured)}")


def _resolve_transfer_accounts(
    client: APIClient, auth: Mapping[str, Any], args: argparse.Namespace
) -> list[str]:
    """解析转移码导出的目标账号:--accounts > --all-accounts > 当前账号。"""
    configured = _configured_account_names(auth)
    explicit = _split_account_tokens(getattr(args, "accounts", None))
    if explicit:
        if not configured:
            raise ConfigError(
                "--accounts 需要配置文件中的 accounts;当前只有命令行传入的单一凭证"
            )
        _validate_account_names(explicit, configured)
        return explicit
    if getattr(args, "all_accounts", False):
        if not configured:
            raise ConfigError("--all-accounts 需要配置文件中有 accounts")
        return configured
    current = str(client.account or "")
    return [current] if current else []


def _fetch_account_domains(
    client: APIClient, account: str
) -> dict[str, Any]:
    """拉取单个账号的域名列表;失败时返回 error,不抛出业务异常。"""
    try:
        target = client.for_account(account) if account else client
        LOG.info("账号 %s:拉取域名", account or "-")
        result = target.list_domains(take=0, skip=0)
        domains = list(result.get("items") or [])
        account_total = result.get("accountTotal")
        LOG.info(
            "账号 %s:共 %d 个域名(服务端 total=%s)",
            account or "-",
            len(domains),
            account_total if isinstance(account_total, int) else "-",
        )
        return {
            "account": account,
            "client": target,
            "domains": domains,
            "account_total": account_total,
            "error": "",
        }
    except SpaceshipError as exc:
        LOG.warning("账号 %s 拉取域名失败: %s", account or "-", exc)
        return {
            "account": account,
            "client": None,
            "domains": [],
            "account_total": None,
            "error": str(exc),
        }


@dataclass
class _TransferAccountState:
    """并发处理中单个账号的共享状态。"""

    account: str
    client: APIClient | None
    domains: list[Mapping[str, Any]]
    semaphore: Semaphore
    error: str = ""
    abort: Event = field(default_factory=Event)
    fatal: str = ""
    fatal_lock: Lock = field(default_factory=Lock)
    rows: list[tuple[int, dict[str, Any], bool]] = field(default_factory=list)


def _run_transfer_task(
    state: _TransferAccountState,
    index: int,
    domain: Mapping[str, Any],
    *,
    unlock: bool,
    progress: _TransferProgress,
) -> tuple[_TransferAccountState, int, dict[str, Any], bool]:
    """执行单个域名任务;返回 (账号状态, 序号, 行, 是否账号级失败)。"""
    if state.abort.is_set():
        row = _skipped_transfer_row(domain, state.account, state.fatal)
        progress.advance(str(row.get("status") or ""))
        return state, index, row, False

    with state.semaphore:
        # 排队期间账号可能已被其他任务判定为账号级失败,直接跳过
        if state.abort.is_set():
            row = _skipped_transfer_row(domain, state.account, state.fatal)
            progress.advance(str(row.get("status") or ""))
            return state, index, row, False
        if state.client is None:
            row = _skipped_transfer_row(
                domain, state.account, state.error or "账号不可用"
            )
            progress.advance(str(row.get("status") or ""))
            return state, index, row, False
        row, fatal = state.client._transfer_code_for_domain(domain, unlock=unlock)

    if fatal:
        with state.fatal_lock:
            if state.abort.is_set():
                # 账号已由其他任务判定为失败;已取到码的行保留,其余改为 skipped
                if not str(row.get("authCode") or ""):
                    _set_transfer_row_skipped(row, state.fatal)
            else:
                state.fatal = fatal
                state.abort.set()
    progress.advance(str(row.get("status") or ""))
    return state, index, row, bool(fatal)


def _finalize_transfer_account_rows(
    items: Sequence[tuple[int, dict[str, Any], bool]], fatal: str
) -> list[dict[str, Any]]:
    """按域名原顺序整理行;只保留最早一条账号级错误,其余改为 skipped。"""
    ordered = sorted(items, key=lambda item: item[0])
    if fatal:
        fatal_rows = [
            (index, row)
            for index, row, is_fatal in ordered
            if is_fatal
            and not str(row.get("authCode") or "")
            and str(row.get("status") or "") != "skipped"
        ]
        for _index, row in fatal_rows[1:]:
            _set_transfer_row_skipped(row, fatal)
    return [row for _index, row, _is_fatal in ordered]


def _find_git_root(start: str) -> str:
    """向上查找包含 ``.git`` 的目录;找不到返回空字符串。"""
    current = os.path.abspath(start)
    while True:
        if os.path.exists(os.path.join(current, ".git")):
            return current
        parent = os.path.dirname(current)
        if parent == current:
            return ""
        current = parent


def _warn_if_sensitive_output(path: str, what: str = "转移码表格") -> None:
    """敏感表格落进 Git 仓库时给出醒目警告(不阻止写入)。"""
    root = _find_git_root(os.getcwd())
    if not root:
        return
    target = os.path.abspath(path)
    try:
        inside = os.path.commonpath([target, root]) == root
    except ValueError:
        inside = False
    if inside:
        LOG.warning(
            "%s 位于 Git 仓库内(%s),属于敏感数据;请移到仓库外,且不要提交",
            what,
            path,
        )


def cmd_export_transfer_codes(
    client: APIClient, args: argparse.Namespace, auth: dict[str, Any]
) -> int:
    """export-transfer-codes:批量取转移码并可选解锁,导出 CSV 表格。"""
    accounts = _resolve_transfer_accounts(client, auth, args)
    if not accounts:
        raise ConfigError("没有可处理的账号:请用 --all-accounts、--accounts 或 -a 指定")
    started = time.monotonic()
    limit = max(0, int(args.limit or 0))
    unlock = bool(args.unlock)
    csv_path = (args.csv or "").strip() or default_transfer_csv_path()
    workers = max(1, int(args.workers or DEFAULT_TRANSFER_WORKERS))
    account_workers = max(
        1,
        min(int(args.account_workers or DEFAULT_TRANSFER_ACCOUNT_WORKERS), workers),
    )
    LOG.log(
        NOTICE_LEVEL,
        "开始导出转移码:配置=%s,账号=%d,总并发=%d,单账号并发=%d,解锁=%s,输出=%s",
        args.config,
        len(accounts),
        workers,
        account_workers,
        "是" if unlock else "否",
        csv_path,
    )
    if unlock:
        LOG.warning("已启用 --unlock:取码成功后将关闭转移锁(isLocked=false)")

    # 阶段 1:并发拉取各账号的域名列表。拉取期间账号级错误(401/403/429 等)
    # 会直接记为 account-error,不进入后续取码阶段。
    fetched: list[dict[str, Any]] = []
    phase1_workers = max(1, min(workers, len(accounts)))
    with ThreadPoolExecutor(max_workers=phase1_workers) as pool:
        futures = [
            pool.submit(_fetch_account_domains, client, account)
            for account in accounts
        ]
        last_emit = time.monotonic()
        for future in as_completed(futures):
            fetched.append(future.result())
            now = time.monotonic()
            if (
                now - last_emit >= TRANSFER_PROGRESS_INTERVAL
                or len(fetched) == len(accounts)
            ):
                last_emit = now
                found = sum(len(item.get("domains") or []) for item in fetched)
                failed = sum(1 for item in fetched if item.get("error"))
                LOG.log(
                    NOTICE_LEVEL,
                    "拉取域名 %d/%d 个账号,已发现 %d 个域名,失败 %d 个账号",
                    len(fetched),
                    len(accounts),
                    found,
                    failed,
                )

    # 全量导出前按唯一域名数量核对服务端 total,避免分页漏项被静默忽略。
    incomplete = False
    checked_accounts = 0
    nonempty_accounts = 0
    empty_accounts = 0
    server_total = 0
    unique_total = 0
    duplicate_total = 0
    unknown_total = 0
    for item in fetched:
        account = str(item.get("account") or "")
        if item.get("error"):
            continue
        raw = list(item.get("domains") or [])
        unique = _dedupe_transfer_domains(raw)
        duplicates = len(raw) - len(unique)
        duplicate_total += duplicates
        if limit > 0:
            continue
        total = item.get("account_total")
        if not isinstance(total, int):
            unknown_total += 1
            LOG.warning("账号 %s 未返回服务端 total,无法核对完整性", account or "-")
            continue
        checked_accounts += 1
        if total or unique:
            nonempty_accounts += 1
        else:
            empty_accounts += 1
        server_total += total
        unique_total += len(unique)
        delta = total - len(unique)
        if delta or duplicates:
            incomplete = True
            LOG.warning(
                "账号 %s 完整性异常:服务端 total=%d,唯一域名=%d,差值=%+d,重复=%d",
                account or "-",
                total,
                len(unique),
                delta,
                duplicates,
            )
        else:
            LOG.info("账号 %s 完整性核对通过:%d 个域名", account or "-", len(unique))

    # 阶段 2:所有账号的域名任务进入同一个全局线程池;单账号再用 Semaphore
    # 限制并发,避免某个账号域名多时把其他账号挤在后面或触发限流。
    states: list[_TransferAccountState] = []
    for item in fetched:
        domains = _dedupe_transfer_domains(item.get("domains") or [])
        if limit > 0:
            domains = domains[:limit]
        states.append(
            _TransferAccountState(
                account=str(item.get("account") or ""),
                client=item.get("client"),
                domains=domains,
                semaphore=Semaphore(account_workers),
                error=str(item.get("error") or ""),
            )
        )
    states.sort(key=lambda item: item.account)

    # 按域名序号轮转交错提交,避免大账号的任务排在队列最前面造成队头阻塞
    tasks: list[tuple[_TransferAccountState, int, Mapping[str, Any]]] = []
    longest = max((len(state.domains) for state in states), default=0)
    for index in range(longest):
        for state in states:
            if index < len(state.domains):
                tasks.append((state, index, state.domains[index]))

    total_tasks = len(tasks)
    task_workers = min(workers, total_tasks) if total_tasks else 0
    if total_tasks:
        LOG.log(
            NOTICE_LEVEL,
            "开始取码%s:%d 个域名,总并发 %d,单账号并发 %d",
            "并解锁" if unlock else "",
            total_tasks,
            task_workers,
            account_workers,
        )
        progress = _TransferProgress(total_tasks)
        with ThreadPoolExecutor(max_workers=task_workers) as pool:
            futures = [
                pool.submit(
                    _run_transfer_task,
                    state,
                    index,
                    domain,
                    unlock=unlock,
                    progress=progress,
                )
                for state, index, domain in tasks
            ]
            for future in as_completed(futures):
                state, index, row, fatal = future.result()
                state.rows.append((index, row, fatal))

    rows: list[dict[str, Any]] = []
    for state in states:
        state_rows = _finalize_transfer_account_rows(state.rows, state.fatal)
        if not state_rows and state.error:
            row = _transfer_code_row({}, account=state.account)
            row["status"] = "account-error"
            row["error"] = state.error
            rows.append(row)
        else:
            rows.extend(state_rows)
        if state.fatal:
            LOG.warning(
                "账号 %s 因账号级错误停止: %s", state.account or "-", state.fatal
            )

    written, count = export_transfer_codes_to_csv(rows, csv_path)
    _warn_if_sensitive_output(written)

    counts = Counter(str(row.get("status") or "") for row in rows)
    ok = counts.get("ok", 0)
    partial = counts.get("partial", 0)
    errors = counts.get("error", 0) + counts.get("account-error", 0)
    skipped = counts.get("skipped", 0)
    notice(
        "已导出 %d 个域名(成功 %d,部分成功 %d,失败 %d,跳过 %d) → %s",
        count,
        ok,
        partial,
        errors,
        skipped,
        written,
    )
    elapsed = max(time.monotonic() - started, 1e-9)
    rate = count / elapsed
    notice(
        "并发汇总:账号拉取并发=%d,取码并发=%d(上限 %d),单账号并发=%d;"
        "耗时=%.1f 秒,平均=%.1f 个/秒;可用 --workers/--account-workers 调整",
        phase1_workers,
        task_workers,
        workers,
        account_workers,
        elapsed,
        rate,
    )
    if unlock:
        notice("已对取码成功的域名执行解锁;如需恢复锁定,可用 lock-domain 单独处理。")
    if limit > 0:
        notice("完整性核对:本次使用 --limit,跳过全量核对")
    elif checked_accounts:
        delta = server_total - unique_total
        notice(
            "完整性核对:%d 个账号(有域名 %d,空账号 %d),服务端总数=%d,"
            "唯一域名=%d,差值=%+d,重复=%d",
            checked_accounts,
            nonempty_accounts,
            empty_accounts,
            server_total,
            unique_total,
            delta,
            duplicate_total,
        )
        if unknown_total:
            LOG.warning("%d 个账号未返回 total,完整性核对不完整", unknown_total)
        if incomplete:
            LOG.error("完整性核对未通过:导出可能不完整;请检查分页或重跑")
    else:
        notice("完整性核对:服务端未返回 total,跳过")
    LOG.warning("CSV 含转移码,属于敏感凭据:请勿提交到 Git、上传网盘或公开分享。")
    return (
        EXIT_OK
        if errors == 0 and skipped == 0 and partial == 0 and not incomplete
        else EXIT_ERROR
    )


# ---------------------------------------------------------------- 批量解锁转移锁


def _read_unlock_csv(path: str) -> list[dict[str, str]]:
    """读取批量解锁清单;``name`` 必需,``account`` 可选。"""
    target = os.path.abspath(os.path.expanduser(str(path)))
    if not os.path.exists(target):
        raise ConfigError(f"CSV 文件不存在: {target}")
    try:
        text, _encoding = _read_text_compat(target)
    except OSError as exc:
        raise ConfigError(f"CSV 读取失败: {target} ({exc})") from exc
    except ValueError as exc:
        raise ConfigError(f"CSV 编码无法识别: {target} ({exc})") from exc
    try:
        reader = csv.DictReader(io.StringIO(text, newline=""))
        fieldnames = [
            str(name).strip().lower()
            for name in (reader.fieldnames or [])
            if name is not None
        ]
        if "name" not in fieldnames:
            raise ValueError(f"CSV 缺少 name 列: {target}")
        records: list[dict[str, str]] = []
        for line_no, raw in enumerate(reader, start=2):
            record = {
                str(key).strip().lower(): str(value or "").strip()
                for key, value in raw.items()
                if key is not None
            }
            if not record.get("name"):
                raise ValueError(f"CSV 第 {line_no} 行缺少 name: {target}")
            records.append(record)
    except csv.Error as exc:
        raise ConfigError(f"CSV 解析失败: {target} ({exc})") from exc
    if not records:
        raise ValueError(f"CSV 没有数据行: {target}")
    return records


def _unlock_row(
    account: str,
    name: str,
    *,
    lifecycle: str = "",
    expiration: str = "",
    problems: str = "",
    lock_before: str = "unknown",
) -> dict[str, Any]:
    """构造批量解锁报告的一行。"""
    before = str(lock_before or "").strip().lower()
    if before not in ("locked", "unlocked"):
        before = "unknown"
    return {
        "account": account,
        "name": name,
        "lifecycleStatus": lifecycle,
        "expirationDate": expiration,
        "problems": problems,
        "lockStatusBefore": before,
        "unlockResult": "skipped",
        "lockStatusAfter": before,
        "status": "pending",
        "error": "",
        "checkedAt": _now_iso(),
    }


def _unlock_row_from_domain(domain: Any, account: str) -> dict[str, Any]:
    """把域名对象转换成批量解锁报告行。"""
    item = domain if isinstance(domain, Mapping) else {}
    return _unlock_row(
        account,
        str(item.get("name") or ""),
        lifecycle=str(item.get("lifecycleStatus") or ""),
        expiration=str(item.get("expirationDate") or ""),
        problems=";".join(domain_problems(item)),
        lock_before=domain_transfer_lock_status(item),
    )


def _unlock_row_from_record(record: Mapping[str, str], account: str) -> dict[str, Any]:
    """把 CSV 记录转换成批量解锁报告行。"""
    return _unlock_row(
        account,
        str(record.get("name") or ""),
        lifecycle=str(record.get("lifecyclestatus") or ""),
        expiration=str(record.get("expirationdate") or ""),
        problems=str(record.get("problems") or ""),
        lock_before=str(record.get("lockstatusbefore") or ""),
    )


def _set_unlock_row_skipped(row: dict[str, Any], reason: str) -> None:
    """账号级失败后把未执行的行标记为 ``skipped``。"""
    row["unlockResult"] = "skipped"
    row["lockStatusAfter"] = row["lockStatusBefore"]
    row["status"] = "skipped"
    row["error"] = f"账号级失败后跳过: {reason}" if reason else "账号级失败后跳过"


def _build_unlock_rows_from_csv(
    records: Sequence[Mapping[str, str]],
    auth: Mapping[str, Any],
    client: APIClient,
    explicit_accounts: Sequence[str],
) -> list[tuple[str, dict[str, Any]]]:
    """把 CSV 记录解析成 ``(账号, 报告行)``;未知账号与重复项在此处理。"""
    configured = _configured_account_names(auth)
    default_account = str(client.account or auth.get("account") or "")
    has_account_column = any("account" in record for record in records)
    if not has_account_column and explicit_accounts:
        if len(explicit_accounts) != 1:
            raise ConfigError("CSV 没有 account 列时,--accounts 只能指定一个账号")
        default_account = explicit_accounts[0]
    allowed = (
        set(explicit_accounts)
        if explicit_accounts and has_account_column
        else None
    )
    unknown: set[str] = set()
    rows: list[tuple[str, dict[str, Any]]] = []
    seen: set[tuple[str, str]] = set()
    filtered = 0
    duplicates = 0
    for record in records:
        account = str(record.get("account") or default_account).strip()
        if not account:
            raise ConfigError(
                "CSV 行缺少 account,且没有默认账号;请用 --accounts 或 -a 指定"
            )
        if allowed is not None and account not in allowed:
            filtered += 1
            continue
        if account not in configured and account != default_account:
            unknown.add(account)
            continue
        name = str(record.get("name") or "").strip()
        key = (account.lower(), name.lower())
        if key in seen:
            duplicates += 1
            continue
        seen.add(key)
        rows.append((account, _unlock_row_from_record(record, account)))
    if unknown:
        raise ConfigError(
            f"CSV 中的账号不存在: {sorted(unknown)};可用账号: {configured}"
        )
    if filtered:
        LOG.info("按 --accounts 过滤掉 %d 行", filtered)
    if duplicates:
        LOG.info("跳过 %d 行重复域名", duplicates)
    return rows


def _collect_unlock_scan_rows(
    client: APIClient,
    auth: Mapping[str, Any],
    args: argparse.Namespace,
    workers: int,
) -> tuple[
    list[str],
    list[tuple[str, dict[str, Any]]],
    dict[str, APIClient],
    int,
    bool,
]:
    """扫描账号当前域名,返回锁定域名行、客户端映射与完整性标记。"""
    accounts = _resolve_transfer_accounts(client, auth, args)
    if not accounts:
        raise ConfigError("没有可处理的账号:请用 --all-accounts、--accounts 或 -a 指定")
    phase1_workers = max(1, min(workers, len(accounts)))
    fetched: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=phase1_workers) as pool:
        futures = [
            pool.submit(_fetch_account_domains, client, account) for account in accounts
        ]
        last_emit = time.monotonic()
        for future in as_completed(futures):
            fetched.append(future.result())
            now = time.monotonic()
            if (
                now - last_emit >= TRANSFER_PROGRESS_INTERVAL
                or len(fetched) == len(accounts)
            ):
                last_emit = now
                found = sum(len(item.get("domains") or []) for item in fetched)
                failed = sum(1 for item in fetched if item.get("error"))
                LOG.log(
                    NOTICE_LEVEL,
                    "扫描账号 %d/%d,已发现 %d 个域名,失败 %d 个账号",
                    len(fetched),
                    len(accounts),
                    found,
                    failed,
                )

    fetched.sort(key=lambda item: str(item.get("account") or ""))
    rows: list[tuple[str, dict[str, Any]]] = []
    clients: dict[str, APIClient] = {}
    incomplete = False
    for item in fetched:
        account = str(item.get("account") or "")
        if item.get("error"):
            row = _unlock_row(account, "", lock_before="unknown")
            row["status"] = "account-error"
            row["unlockResult"] = "skipped"
            row["error"] = str(item["error"])
            rows.append((account, row))
            continue
        target = item.get("client")
        if isinstance(target, APIClient):
            clients[account] = target
        domains = _dedupe_transfer_domains(item.get("domains") or [])
        account_total = item.get("account_total")
        if isinstance(account_total, int):
            if len(domains) != account_total:
                incomplete = True
                LOG.warning(
                    "账号 %s 完整性异常:服务端 total=%d,唯一域名=%d,缺失=%d,重复=%d",
                    account or "-",
                    account_total,
                    len(domains),
                    max(account_total - len(domains), 0),
                    max(len(item.get("domains") or []) - len(domains), 0),
                )
        else:
            LOG.warning("账号 %s 未返回服务端 total,无法核对完整性", account or "-")
        locked = [
            domain
            for domain in domains
            if domain_transfer_lock_status(domain) == "locked"
        ]
        LOG.info(
            "账号 %s:共 %d 个域名,其中锁定 %d 个",
            account or "-",
            len(domains),
            len(locked),
        )
        for domain in locked:
            rows.append((account, _unlock_row_from_domain(domain, account)))
    return accounts, rows, clients, phase1_workers, incomplete


@dataclass
class _UnlockAccountState:
    """批量解锁中单个账号的共享状态。"""

    account: str
    client: APIClient | None
    semaphore: Semaphore
    error: str = ""
    abort: Event = field(default_factory=Event)
    fatal: str = ""
    fatal_lock: Lock = field(default_factory=Lock)


class _UnlockProgress:
    """批量解锁的进度日志(线程安全,按时间节流)。"""

    def __init__(
        self, total: int, *, interval: float = TRANSFER_PROGRESS_INTERVAL
    ) -> None:
        self.total = max(0, int(total))
        self.interval = max(0.5, float(interval))
        self.done = 0
        self.counts: Counter[str] = Counter()
        self.started = time.monotonic()
        self._last_emit = self.started
        self._lock = Lock()

    def advance(self, status: str) -> None:
        """记录一个完成项;距上次输出超过间隔时打印一行进度。"""
        with self._lock:
            self.done += 1
            self.counts[str(status or "unknown")] += 1
            now = time.monotonic()
            if now - self._last_emit < self.interval:
                return
            self._last_emit = now
            self._emit_locked(now)

    def _emit_locked(self, now: float) -> None:
        elapsed = max(now - self.started, 1e-9)
        rate = self.done / elapsed
        remaining = max(self.total - self.done, 0)
        eta = remaining / rate if rate > 0 else 0.0
        percent = (self.done / self.total * 100) if self.total else 100.0
        LOG.log(
            NOTICE_LEVEL,
            "解锁进度 %d/%d (%.1f%%),成功 %d,失败 %d,跳过 %d,"
            "%.1f 个/秒,剩余约 %s",
            self.done,
            self.total,
            percent,
            self.counts.get("ok", 0),
            self.counts.get("error", 0) + self.counts.get("account-error", 0),
            self.counts.get("skipped", 0),
            rate,
            _format_eta(eta),
        )


def _build_unlock_tasks(
    rows: Sequence[tuple[str, dict[str, Any]]],
    clients: Mapping[str, APIClient],
    account_workers: int,
) -> tuple[
    list[_UnlockAccountState],
    list[tuple[_UnlockAccountState, int, dict[str, Any]]],
]:
    """按账号分组并生成 ``(状态, 序号, 行)`` 任务。"""
    states: dict[str, _UnlockAccountState] = {}
    tasks: list[tuple[_UnlockAccountState, int, dict[str, Any]]] = []
    for index, (account, row) in enumerate(rows):
        state = states.get(account)
        if state is None:
            target = clients.get(account)
            error = "" if target is not None else str(row.get("error") or "账号不可用")
            state = _UnlockAccountState(
                account=account,
                client=target,
                semaphore=Semaphore(account_workers),
                error=error,
            )
            states[account] = state
        tasks.append((state, index, row))
    return list(states.values()), tasks


def _run_unlock_task(
    state: _UnlockAccountState,
    index: int,
    row: dict[str, Any],
    *,
    progress: _UnlockProgress,
) -> tuple[int, dict[str, Any], bool]:
    """执行单个域名解锁;返回 ``(序号, 行, 是否账号级失败)``。"""
    if state.abort.is_set():
        _set_unlock_row_skipped(row, state.fatal)
        progress.advance("skipped")
        return index, row, False

    with state.semaphore:
        if state.abort.is_set():
            _set_unlock_row_skipped(row, state.fatal)
            progress.advance("skipped")
            return index, row, False
        if state.client is None:
            row["unlockResult"] = "skipped"
            row["lockStatusAfter"] = row["lockStatusBefore"]
            row["status"] = "account-error"
            row["error"] = state.error or "账号不可用"
            progress.advance("account-error")
            return index, row, False

        name = str(row.get("name") or "").strip()
        if not name:
            row["unlockResult"] = "failed"
            row["status"] = "error"
            row["error"] = "域名为空"
            progress.advance("error")
            return index, row, False

        before = str(row.get("lockStatusBefore") or "unknown")
        if before == "unlocked":
            row["unlockResult"] = "already-unlocked"
            row["lockStatusAfter"] = "unlocked"
            row["status"] = "ok"
            progress.advance("ok")
            return index, row, False

        try:
            state.client.lock_domain(name, False)
        except SpaceshipError as exc:
            row["unlockResult"] = "failed"
            row["lockStatusAfter"] = before
            row["status"] = "error"
            row["error"] = str(exc)
            fatal = (
                f"{type(exc).__name__}: {exc}"
                if _is_fatal_transfer_error(exc)
                else ""
            )
            if fatal:
                with state.fatal_lock:
                    if state.abort.is_set():
                        _set_unlock_row_skipped(row, state.fatal)
                        fatal = ""
                    else:
                        state.fatal = fatal
                        state.abort.set()
            progress.advance(str(row.get("status") or ""))
            return index, row, bool(fatal)

        row["unlockResult"] = "unlocked"
        row["lockStatusAfter"] = "unlocked"
        row["status"] = "ok"
        progress.advance("ok")
        return index, row, False


def _finalize_unlock_rows(
    results: Sequence[tuple[int, dict[str, Any], bool]],
    states: Sequence[_UnlockAccountState],
) -> list[dict[str, Any]]:
    """按原顺序整理行;每个账号只保留最早一条账号级错误。"""
    ordered = sorted(results, key=lambda item: item[0])
    fatal_reasons = {state.account: state.fatal for state in states if state.fatal}
    seen_fatal: dict[str, int] = {}
    for _index, row, is_fatal in ordered:
        if not is_fatal:
            continue
        account = str(row.get("account") or "")
        count = seen_fatal.get(account, 0)
        if count:
            _set_unlock_row_skipped(row, fatal_reasons.get(account, ""))
        seen_fatal[account] = count + 1
    return [row for _index, row, _is_fatal in ordered]


def cmd_unlock_domains(
    client: APIClient, args: argparse.Namespace, auth: dict[str, Any]
) -> int:
    """unlock-domains:批量关闭域名转移锁;默认 dry-run,``--apply`` 才写入。"""
    started = time.monotonic()
    apply = bool(args.apply)
    workers = max(1, int(args.workers or DEFAULT_TRANSFER_WORKERS))
    account_workers = max(
        1,
        min(int(args.account_workers or DEFAULT_TRANSFER_ACCOUNT_WORKERS), workers),
    )
    csv_path = (args.csv or "").strip() or default_unlock_csv_path()
    from_csv = (getattr(args, "from_csv", "") or "").strip()
    explicit_accounts = _split_account_tokens(getattr(args, "accounts", None))
    if from_csv and getattr(args, "all_accounts", False):
        raise ValueError("--from-csv 不能与 --all-accounts 同时使用")
    if (
        not from_csv
        and not explicit_accounts
        and not getattr(args, "all_accounts", False)
        and not (client.api_key and client.api_secret)
    ):
        raise ConfigError(
            "缺少默认账号 API Key/Secret:请用 --accounts、--all-accounts 或配置默认账号"
        )

    LOG.log(
        NOTICE_LEVEL,
        "开始批量解锁转移锁:配置=%s,模式=%s,执行=%s,输出=%s",
        args.config,
        f"CSV({from_csv})" if from_csv else "账号扫描",
        "是" if apply else "否(dry-run)",
        csv_path,
    )
    if apply:
        LOG.warning("已启用 --apply:将关闭匹配域名的转移锁(isLocked=false)")
    else:
        LOG.warning("dry-run:不会修改任何域名;确认后加 --apply 执行")

    clients: dict[str, APIClient] = {}
    phase1_workers = 0
    incomplete = False
    scanned_accounts: list[str] = []

    if from_csv:
        records = _read_unlock_csv(from_csv)
        configured = _configured_account_names(auth)
        if explicit_accounts:
            _validate_account_names(explicit_accounts, configured)
        rows = _build_unlock_rows_from_csv(records, auth, client, explicit_accounts)
        for account, _row in rows:
            if account in clients:
                continue
            clients[account] = (
                client
                if account == str(client.account or "")
                else client.for_account(account)
            )
    else:
        scanned_accounts, rows, clients, phase1_workers, incomplete = (
            _collect_unlock_scan_rows(client, auth, args, workers)
        )

    if not rows:
        notice("没有可处理的域名:请检查 CSV 内容或 --accounts 过滤")
    states, tasks = _build_unlock_tasks(rows, clients, account_workers)
    task_workers = min(workers, len(tasks)) if tasks and apply else 0

    if not apply:
        for state, _index, row in tasks:
            if state.client is None:
                row["status"] = "account-error"
                row["unlockResult"] = "skipped"
                row["error"] = state.error
            elif str(row.get("lockStatusBefore") or "") == "unlocked":
                row["unlockResult"] = "already-unlocked"
                row["lockStatusAfter"] = "unlocked"
                row["status"] = "ok"
            else:
                row["unlockResult"] = "planned"
                row["status"] = "planned"
        result_rows = [row for _state, _index, row in tasks]
    elif tasks:
        progress = _UnlockProgress(len(tasks))
        with ThreadPoolExecutor(max_workers=task_workers) as pool:
            futures = [
                pool.submit(
                    _run_unlock_task,
                    state,
                    index,
                    row,
                    progress=progress,
                )
                for state, index, row in tasks
            ]
            results = [future.result() for future in as_completed(futures)]
        result_rows = _finalize_unlock_rows(results, states)
    else:
        result_rows = []

    written, count = export_unlock_report_to_csv(result_rows, csv_path)
    _warn_if_sensitive_output(written, "解锁报告")

    counts = Counter(str(row.get("status") or "") for row in result_rows)
    ok = counts.get("ok", 0)
    planned = counts.get("planned", 0)
    errors = counts.get("error", 0) + counts.get("account-error", 0)
    skipped = counts.get("skipped", 0)
    already = sum(
        1 for row in result_rows if row.get("unlockResult") == "already-unlocked"
    )

    if apply:
        notice(
            "解锁完成:成功 %d(原本已解锁 %d),失败 %d,跳过 %d → %s",
            ok,
            already,
            errors,
            skipped,
            written,
        )
    else:
        notice(
            "dry-run 完成:计划解锁 %d 个,原本已解锁 %d 个,异常 %d 个;"
            "未修改任何域名 → %s",
            planned,
            already,
            errors,
            written,
        )
    elapsed = max(time.monotonic() - started, 1e-9)
    if apply:
        rate = count / elapsed
        notice(
            "并发汇总:账号拉取并发=%d,解锁并发=%d(上限 %d),单账号并发=%d;"
            "耗时=%.1f 秒,平均=%.1f 个/秒;可用 --workers/--account-workers 调整",
            phase1_workers,
            task_workers,
            workers,
            account_workers,
            elapsed,
            rate,
        )
    else:
        notice(
            "并发汇总:账号拉取并发=%d,解锁并发=0(上限 %d),单账号并发=%d;"
            "耗时=%.1f 秒;dry-run 未发起解锁请求",
            phase1_workers,
            workers,
            account_workers,
            elapsed,
        )
    if scanned_accounts:
        notice("扫描账号 %d 个,生成 %d 行报告", len(scanned_accounts), count)
    if not apply:
        notice("确认无误后加 --apply 执行解锁")
    if incomplete:
        LOG.error("完整性核对未通过:扫描结果可能不完整;请重跑或检查分页")
        return EXIT_ERROR
    return EXIT_OK if errors == 0 and skipped == 0 else EXIT_ERROR


def cmd_save_contact(client: APIClient, args: argparse.Namespace, auth: dict[str, Any]) -> int:
    payload = {
        key: value
        for key, value in vars(args).items()
        if key in CONTACT_FIELD_MAP and value not in (None, "")
    }
    emit_json(client.save_contact(**payload))
    return EXIT_OK


def cmd_update_contact(client: APIClient, args: argparse.Namespace, auth: dict[str, Any]) -> int:
    payload = {
        key: value
        for key, value in vars(args).items()
        if key in CONTACT_FIELD_MAP and value not in (None, "")
    }
    emit_json(client.update_contact(args.contact_id, **payload))
    return EXIT_OK


# ---------------------------------------------------------------- 参数解析


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="spaceship_api.py",
        description="Spaceship API 客户端:域名 / DNS / 联系人 / 账号健康检查",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "常用场景:\n"
            "  1) 哪些账号不正常(封禁/限流/大面积停用)\n"
            "       spaceship_api.py check-account-health --all-accounts --deep\n\n"
            "  2) 哪些域名因 RAA 验证失败被停用\n"
            "       spaceship_api.py list-domains --all-accounts --suspension-reason raaVerification \\\n"
            "           --export-csv raa.csv\n\n"
            "  3) 某域名在哪个账号下\n"
            "       spaceship_api.py get-domain --all-accounts --domain example.com\n\n"
            "输出约定:数据写 stdout,诊断写 stderr(可安全重定向)。\n"
            "默认输出过程日志与结果摘要(含文件绝对路径)、警告与长任务进度;"
            "加 -v/-vv 看请求明细(DEBUG),-q 只保留警告。\n"
            "退出码:0 成功 / 1 业务失败 / 2 配置错误 / 3 不存在 / 4 鉴权 / 5 网络。\n"
            "完整说明见 README.md。"
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    parser.add_argument("--api-key", type=str, default="", help="Spaceship API Key(优先级最高)")
    parser.add_argument("--api-secret", type=str, default="", help="Spaceship API Secret")
    parser.add_argument(
        "--config",
        type=str,
        default=resolve_default_config_path(),
        help=(
            "配置文件路径(默认优先 spaceship_config.csv,回退 .json;"
            "XLSX 需要 openpyxl)"
        ),
    )
    parser.add_argument(
        "-a", "--account", type=str, default="",
        help="指定账号名;不存在时在交互终端下可选择",
    )
    parser.add_argument("--list-accounts", action="store_true", help="列出配置中的账号并退出")
    verbosity = parser.add_mutually_exclusive_group()
    verbosity.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help="增加日志详细度:默认 INFO(过程),-v/-vv 输出请求明细(DEBUG)",
    )
    verbosity.add_argument(
        "-q", "--quiet", action="store_true", help="只输出 WARNING 及以上(连结果摘要也不显示)"
    )
    parser.add_argument(
        "--log-level",
        action="append",
        default=[],
        metavar="LEVEL|LOGGER=LEVEL",
        help="日志级别,可重复;默认 INFO(过程日志与结果摘要)。"
        "支持 --log-level http=DEBUG 按子模块设置(http/health)",
    )
    parser.add_argument(
        "--log-json", action="store_true", help="日志输出为一行一个 JSON(便于 jq/采集)"
    )
    parser.add_argument("--no-color", action="store_true", help="禁用 ANSI 颜色")
    parser.add_argument("--log-file", type=str, default="", help="滚动日志文件路径")
    parser.add_argument(
        "--log-max-bytes", type=int, default=5 * 1024 * 1024, help="单个日志文件大小上限"
    )
    parser.add_argument("--log-backups", type=int, default=3, help="日志文件保留份数")
    parser.add_argument("--timeout", type=float, default=READ_TIMEOUT, help="单请求超时(秒)")
    parser.add_argument("--retries", type=int, default=DEFAULT_MAX_RETRIES, help="幂等请求重试次数")

    sub = parser.add_subparsers(dest="command", required=True, help="功能命令")

    # --- 域名 ---
    p = sub.add_parser(
        "list-domains",
        help="列出域名(支持按状态/停用原因过滤、导出 CSV)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例:\n"
            "  # 所有账号里被停用的域名,连同原因码导出 CSV\n"
            "  spaceship_api.py list-domains --all-accounts --status suspended --export-csv suspended.csv\n\n"
            "  # 所有异常域名 = 不可用(被停用 或 已过期)\n"
            "  spaceship_api.py list-domains --all-accounts --status abnormal --export-csv abnormal.csv\n\n"
            "  # 只看已过期的(想看是被停用还是纯过期,用 --status abnormal)\n"
            "  spaceship_api.py list-domains --all-accounts --status expired --export-csv expired.csv\n\n"
            "  # 只看 RAA 验证失败的域名(子串匹配,raa 也能命中 raaVerification)\n"
            "  spaceship_api.py list-domains --all-accounts --suspension-reason raaVerification \\\n"
            "      --export-csv raa.csv --csv-fields account,name,suspensions,expirationDate\n\n"
            "  # 单账号按原因过滤:必须加 --all(否则只查前 12 条)\n"
            "  spaceship_api.py -a ACCOUNT list-domains --suspension-reason abuse --all --names-only\n\n"
            "  # 同上但要完整详情(含 nameservers/verificationStatus 等)\n"
            "  spaceship_api.py list-domains --all-accounts --suspension-reason raaVerification \\\n"
            "      --output raa.json\n\n"
            "  # 只看宽限期(grace1/grace2):这些还能平价续费\n"
            "  spaceship_api.py list-domains --all-accounts --lifecycle grace \\\n"
            "      --export-csv grace.csv --csv-fields account,name,lifecycleStatus,expirationDate\n\n"
            "  # 只看赎回期(redemption):解析多已停,续费需付赎回费\n"
            "  spaceship_api.py list-domains --all-accounts --lifecycle redemption --names-only\n\n"
            "  # 正常域名 = 未停用且未过期,具备建站的基本条件\n"
            "  spaceship_api.py list-domains --all --status normal --export-csv normal.csv\n\n"
            "  # 正常域名,并额外保存 JSON\n"
            "  spaceship_api.py list-domains --all --status normal --output normal.json\n\n"
            "  # 只导出到期相关派生列,便于做续费计划\n"
            "  spaceship_api.py list-domains --all-accounts --export-csv expiry.csv \\\n"
            "      --csv-fields account,name,expirationDate,daysUntilExpiry,isExpired,autoRenew\n"
        ),
    )
    p.add_argument(
        "--take", type=int, default=12,
        help="返回条数(默认 12;0=全部,单账号过滤或导出全部时配合 --all)",
    )
    p.add_argument("--skip", type=int, default=0, help="跳过条数")
    p.add_argument(
        "--order-by", type=str, default="expirationDate",
        help="排序字段(默认 expirationDate;全量分页内部按 name 拉取后本地排序,"
        "避免同到期时间域名漏项)",
    )
    p.add_argument("--names-only", action="store_true", help="只输出域名,每行一个")
    p.add_argument(
        "--all", action="store_true",
        help="获取账号下全部域名;单账号过滤/导出前建议加上(--all-accounts 自动全量)",
    )
    p.add_argument("--all-accounts", action="store_true", help="查询配置中所有账号")
    # 兼容旧脚本:隐藏的弃用别名,新用法统一 --all-accounts + --export-csv/--output
    p.add_argument(
        "--from-all-accounts", type=str, default=None, nargs="?", const="",
        help=argparse.SUPPRESS,
    )
    p.add_argument(
        "--status", type=str, choices=list(DOMAIN_STATUS_CHOICES), default="all",
        help="按状态过滤:all 全部 / normal 正常=未停用且未过期(具备建站条件)/ "
        "suspended 被停用 / abnormal 异常=不可用(停用∪过期)/ "
        "expired 仅已过期",
    )
    p.add_argument(
        "--lifecycle",
        action="append",
        default=[],
        metavar="VALUE",
        help="按生命周期过滤(可重复或逗号分隔;子串匹配),如 grace1、grace2、"
        "redemption;写 grace 可同时命中 grace1/grace2",
    )
    p.add_argument(
        "--suspension-reason",
        action="append",
        default=[],
        metavar="REASON",
        help="按停用原因过滤(可重复或逗号分隔;子串匹配、不区分大小写),"
        "如 raaVerification、abuse、suspendCourt;指定后自动只查 suspended;"
        "单账号需同时加 --all(否则只查前 12 条)",
    )
    p.add_argument("--exclude-expired", action="store_true", help="额外剔除已过期域名")
    p.add_argument(
        "--include-empty",
        action="store_true",
        help="保留没有命中域名的账号(默认省略,避免结果被空账号淹没)",
    )
    p.add_argument("--export-csv", "--csv", dest="export_csv", type=str, default="", help="导出 CSV 路径")
    p.add_argument(
        "--csv-fields",
        type=str,
        default="",
        help="自定义 CSV 列,逗号分隔;默认含派生列 isExpired/daysUntilExpiry/"
        "isSuspended/lockStatus 与 privacyContactForm/联系人 ID/exportedAt",
    )
    p.add_argument("--output", "-o", type=str, default="", help="保存 JSON 的路径")
    p.add_argument(
        "--list-suspended-domains", nargs="+", default=[], metavar=("MODE", "OUT"),
        help="旧入口:列出被停用域名 current|all [输出文件路径];"
        "同样支持 --suspension-reason / --exclude-expired",
    )
    p.add_argument(
        "--brief", action="store_true",
        help="配合 --list-suspended-domains:只输出账号/域名/原因码/注册时间",
    )
    p.set_defaults(handler=cmd_list_domains)

    p = sub.add_parser(
        "check-account-health",
        aliases=["account-health", "health"],
        help="检查账号健康状态(封禁/限流/停用)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "状态含义:\n"
            "  healthy             200,无被停用域名\n"
            "  degraded            200,但有域名被停用(可用,建议按原因申诉)\n"
            "  suspected_banned    403 且鉴权探测也被拒,或全部域名被停用\n"
            "  forbidden           403,但鉴权正常(多为 key 缺 domains:read scope)\n"
            "  invalid_credentials 401,key 失效;账号被封/注销时也会是 401\n"
            "  rate_limited        429,账号正常,只是超频\n"
            "  upstream_error / unreachable  5xx / 网络不通(常见于代理配置)\n\n"
            "示例:\n"
            "  spaceship_api.py check-account-health --all-accounts --deep --csv health.csv\n"
            "  spaceship_api.py -a MENBO check-account-health --json\n"
            "  spaceship_api.py check-account-health --all-accounts --strict   # CI 用\n"
        ),
    )
    p.add_argument("--all-accounts", action="store_true", help="检查配置中的全部账号")
    p.add_argument("--deep", action="store_true", help="额外统计域名停用数量与原因(请求更多)")
    p.add_argument("--workers", type=int, default=8, help="--all-accounts 时的并发数")
    p.add_argument("--json", action="store_true", help="以 JSON 输出(便于程序处理)")
    p.add_argument("--csv", type=str, default="", help="导出 CSV 路径")
    p.add_argument("--strict", action="store_true", help="DEGRADED 也视为失败(退出码 1)")
    p.set_defaults(handler=cmd_check_health)

    p = sub.add_parser("get-domain", help="查询域名详情")
    p.add_argument("--domain", type=str, required=True)
    p.add_argument("--all-accounts", action="store_true", help="在所有账号中查找")
    # 兼容旧脚本:隐藏的弃用别名
    p.add_argument("--from-all-accounts", action="store_true", help=argparse.SUPPRESS)
    p.set_defaults(handler=cmd_get_domain)

    p = sub.add_parser("get-nameservers", help="查看域名 nameservers")
    p.add_argument("--domain", type=str, required=True)
    p.set_defaults(handler=cmd_get_nameservers)

    p = sub.add_parser("update-nameservers", help="更新域名 nameservers")
    p.add_argument("--domain", type=str, required=True)
    p.add_argument("--provider", type=str, choices=["basic", "custom"], required=True)
    p.add_argument("--hosts", type=str, nargs="*", help="custom 时必填,至少 2 个")
    p.set_defaults(handler=cmd_update_nameservers)

    p = sub.add_parser("register-domain", help="注册域名")
    p.add_argument("--domain", type=str, required=True)
    p.add_argument("--auto-renew", action="store_true", default=True, help="自动续费(默认开)")
    p.add_argument("--no-auto-renew", dest="auto_renew", action="store_false", help="关闭自动续费")
    p.add_argument("--privacy-level", type=str, choices=["public", "high"], default="high")
    p.set_defaults(handler=cmd_register_domain)

    p = sub.add_parser("delete-domain", help="删除域名(官方暂为 501)")
    p.add_argument("--domain", type=str, required=True)
    p.set_defaults(handler=_simple_call("delete_domain", "domain"))

    p = sub.add_parser("renew-domain", help="续费域名")
    p.add_argument("--domain", type=str, required=True)
    p.add_argument("--years", type=int, required=True)
    p.add_argument("--current-expiration-date", type=str, required=True)
    p.set_defaults(handler=_simple_call("renew_domain", "domain", "years", "current_expiration_date"))

    p = sub.add_parser("restore-domain", help="恢复域名")
    p.add_argument("--domain", type=str, required=True)
    p.set_defaults(handler=_simple_call("restore_domain", "domain"))

    p = sub.add_parser("transfer-domain", help="转入域名")
    p.add_argument("--domain", type=str, required=True)
    p.add_argument("--auth-code", type=str, required=True)
    p.set_defaults(handler=_simple_call("transfer_domain", "domain", "auth_code"))

    p = sub.add_parser("lock-domain", help="设置转移锁")
    p.add_argument("--domain", type=str, required=True)
    p.add_argument("--is-locked", action="store_true", help="加锁(默认)")
    p.add_argument("--no-lock", action="store_true", help="解锁")
    p.set_defaults(handler=cmd_lock_domain)

    p = sub.add_parser(
        "export-transfer-codes",
        aliases=["transfer-codes"],
        help="批量取转移码(EPP)并可选解锁,导出 CSV 表格",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "说明:\n"
            "  - 默认只读:只取码,不解锁;加 --unlock 才会关闭转移锁。\n"
            "  - 先取码后解锁:取码失败的域名保持原锁定状态。\n"
            "  - 每个域名最多 2 次请求(取码 + 解锁);单条失败不影响其他域名。\n"
            "  - 域名任务全局并发,单账号另有并发上限;默认每 5 秒输出一行进度。\n"
            "  - CSV 含转移码,请保存到仓库外,不要提交或公开分享。\n\n"
            "示例:\n"
            "  # 单账号小范围试跑(只读)\n"
            "  spaceship_api.py -a dezhe export-transfer-codes --limit 1 --csv test.csv\n\n"
            "  # 全部账号:取码并解锁,默认保存到桌面 transfer_codes/\n"
            "  spaceship_api.py export-transfer-codes --all-accounts --unlock\n\n"
            "  # 指定账号(逗号分隔或重复传参),并压低单账号并发\n"
            "  spaceship_api.py export-transfer-codes --accounts dezhe,WLL077 --unlock \\\n"
            "      --account-workers 2 --csv D:/backup/transfer_codes.csv\n"
        ),
    )
    p.add_argument("--all-accounts", action="store_true", help="处理配置中的全部账号")
    p.add_argument(
        "--accounts",
        action="append",
        default=[],
        metavar="NAME[,NAME...]",
        help="指定账号,可重复或逗号分隔(默认使用 -a/配置默认账号)",
    )
    p.add_argument(
        "--unlock",
        action="store_true",
        help="取码成功后关闭转移锁(isLocked=false);默认只读,不解锁",
    )
    p.add_argument(
        "--csv",
        type=str,
        default="",
        help="CSV 输出路径;默认保存到桌面 transfer_codes/spaceship_transfer_codes_<时间>.csv",
    )
    p.add_argument(
        "--limit",
        type=int,
        default=0,
        help="每个账号最多处理多少个域名(0=全部;用于小范围试跑)",
    )
    p.add_argument(
        "--workers",
        type=int,
        default=DEFAULT_TRANSFER_WORKERS,
        help=f"总并发域名任务数(默认 {DEFAULT_TRANSFER_WORKERS})",
    )
    p.add_argument(
        "--account-workers",
        type=int,
        default=DEFAULT_TRANSFER_ACCOUNT_WORKERS,
        help=(
            f"单账号并发上限(默认 {DEFAULT_TRANSFER_ACCOUNT_WORKERS},"
            "避免触发限流)"
        ),
    )
    p.set_defaults(handler=cmd_export_transfer_codes)

    p = sub.add_parser(
        "unlock-domains",
        help="批量关闭域名转移锁(默认 dry-run,加 --apply 执行)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "说明:\n"
            "  - 默认 dry-run:只生成计划和报告,不修改任何域名;加 --apply 才执行。\n"
            "  - 输入两种模式:--from-csv 读取域名清单;--all-accounts/--accounts 扫描账号当前锁定域名。\n"
            "  - CSV 至少需要 name 列;有 account 列时按账号路由,没有时使用 -a/默认账号。\n"
            "  - CSV 是锁状态快照,不会重新查询;需要实时状态请用账号扫描模式。\n"
            "  - 已解锁的域名会跳过;过期/赎回期/停用域名可能解锁失败,错误写入报告。\n"
            "  - 报告不含转移码;默认保存到桌面 transfer_codes/。\n\n"
            "示例:\n"
            "  # 按上一次导出的锁定域名清单 dry-run\n"
            "  spaceship_api.py unlock-domains --from-csv /path/to/locked_domains.csv\n\n"
            "  # 确认后执行\n"
            "  spaceship_api.py unlock-domains --from-csv /path/to/locked_domains.csv --apply\n\n"
            "  # 扫描全部账号当前锁定域名(dry-run)\n"
            "  spaceship_api.py unlock-domains --all-accounts\n"
        ),
    )
    p.add_argument(
        "--from-csv",
        type=str,
        default="",
        metavar="PATH",
        help="从 CSV 读取域名(name 必需,account 可选)",
    )
    p.add_argument(
        "--all-accounts", action="store_true", help="扫描配置中的全部账号"
    )
    p.add_argument(
        "--accounts",
        action="append",
        default=[],
        metavar="NAME[,NAME...]",
        help="指定账号,可重复或逗号分隔",
    )
    p.add_argument(
        "--apply",
        action="store_true",
        help="实际执行解锁;不加时只 dry-run",
    )
    p.add_argument(
        "--csv",
        type=str,
        default="",
        help=(
            "报告 CSV 输出路径;默认保存到桌面 "
            "transfer_codes/spaceship_unlock_report_<时间>.csv"
        ),
    )
    p.add_argument(
        "--workers",
        type=int,
        default=DEFAULT_TRANSFER_WORKERS,
        help=f"总并发域名任务数(默认 {DEFAULT_TRANSFER_WORKERS})",
    )
    p.add_argument(
        "--account-workers",
        type=int,
        default=DEFAULT_TRANSFER_ACCOUNT_WORKERS,
        help=(
            f"单账号并发上限(默认 {DEFAULT_TRANSFER_ACCOUNT_WORKERS},"
            "避免触发限流)"
        ),
    )
    p.set_defaults(handler=cmd_unlock_domains)

    p = sub.add_parser("privacy-domain", help="设置隐私保护")
    p.add_argument("--domain", type=str, required=True)
    p.add_argument("--privacy-level", type=str, choices=["public", "high"], required=True)
    p.add_argument("--user-consent", action="store_true")
    p.set_defaults(handler=_simple_call("privacy_domain", "domain", "privacy_level", "user_consent"))

    p = sub.add_parser("email-protect", help="设置邮箱保护")
    p.add_argument("--domain", type=str, required=True)
    p.add_argument("--contact-form", action="store_true")
    p.set_defaults(handler=_simple_call("email_protect", "domain", "contact_form"))

    # --- DNS ---
    p = sub.add_parser("list-dns", help="查询 DNS 记录")
    p.add_argument("--domain", type=str, required=True)
    p.add_argument("--take", type=int, default=100)
    p.add_argument("--skip", type=int, default=0)
    p.add_argument("--order-by", type=str, default="type")
    p.set_defaults(handler=_simple_call("list_dns", "domain", "take", "skip", "order_by"))

    p = sub.add_parser("add-dns", help="添加 DNS 记录")
    p.add_argument("--domain", type=str, required=True)
    p.add_argument("--type", type=str, required=True, help="A/AAAA/CNAME/MX/TXT…")
    p.add_argument("--name", type=str, required=True)
    p.add_argument("--address", type=str, required=True)
    p.add_argument("--ttl", type=int, default=3600)
    p.set_defaults(handler=_simple_call("add_dns", "domain", "type", "name", "address", "ttl"))

    p = sub.add_parser("delete-dns", help="删除 DNS 记录")
    p.add_argument("--domain", type=str, required=True)
    p.add_argument("--type", type=str, required=True)
    p.add_argument("--name", type=str, required=True)
    p.add_argument("--address", type=str, required=True)
    p.set_defaults(handler=_simple_call("delete_dns", "domain", "type", "name", "address"))

    # --- 联系人 ---
    def add_contact_fields(target: argparse.ArgumentParser, required: bool) -> None:
        req = {"required": True} if required else {"default": None}
        target.add_argument("--first-name", type=str, **req)
        target.add_argument("--last-name", type=str, **req)
        target.add_argument("--email", type=str, **req)
        target.add_argument("--country", type=str, **req)
        target.add_argument("--phone", type=str, **req)
        for flag in (
            "organization", "address1", "address2", "city", "state-province",
            "postal-code", "phone-ext", "fax", "fax-ext", "tax-number",
        ):
            target.add_argument(f"--{flag}", type=str, default=None)

    p = sub.add_parser("save-contact", help="创建联系人")
    add_contact_fields(p, required=True)
    p.set_defaults(handler=cmd_save_contact)

    p = sub.add_parser("get-contact", help="查询联系人")
    p.add_argument("--contact-id", type=str, required=True)
    p.set_defaults(handler=_simple_call("get_contact", "contact_id"))

    p = sub.add_parser("update-contact", help="更新联系人")
    p.add_argument("--contact-id", type=str, required=True)
    add_contact_fields(p, required=False)
    p.set_defaults(handler=cmd_update_contact)

    p = sub.add_parser("save-contact-attr", help="保存联系人属性")
    p.add_argument("--type", type=str, required=True)
    p.add_argument("--euAdrLang", type=str, default=None)
    p.add_argument("--is-natural-person", action="store_true")
    p.set_defaults(handler=_simple_call("save_contact_attr", "type", "euAdrLang", "is_natural_person"))

    p = sub.add_parser("get-contact-attr", help="查询联系人属性")
    p.add_argument("--contact-id", type=str, required=True)
    p.set_defaults(handler=_simple_call("get_contact_attr", "contact_id"))

    p = sub.add_parser("get-async", help="查询异步操作状态")
    p.add_argument("--operation-id", type=str, required=True)
    p.set_defaults(handler=_simple_call("get_async", "operation_id"))

    return parser


# ---------------------------------------------------------------- 入口


def _error_exit_code(exc: SpaceshipError) -> int:
    if isinstance(exc, (SpaceshipAuthError, SpaceshipForbiddenError)):
        return EXIT_AUTH
    if isinstance(exc, (SpaceshipNotFoundError, DomainNotFoundError)):
        return EXIT_NOT_FOUND
    if isinstance(exc, SpaceshipConnectionError):
        return EXIT_UNREACHABLE
    if isinstance(exc, ConfigError):
        return EXIT_CONFIG
    return EXIT_ERROR


def _split_log_levels(specs: Sequence[str]) -> tuple[str | None, list[str]]:
    """把重复的 ``--log-level`` 拆成 (全局级别, 按模块覆盖列表)。

    ``["DEBUG", "http=DEBUG"]`` → ``("DEBUG", ["http=DEBUG"])``;
    多个全局级别时以最后一个为准。
    """
    global_levels: list[str] = []
    overrides: list[str] = []
    for spec in specs or []:
        text = str(spec)
        (overrides if "=" in text else global_levels).append(text)
    return (global_levels[-1] if global_levels else None), overrides


def main(argv: Sequence[str] | None = None) -> int:
    """CLI 入口,返回进程退出码。"""
    parser = build_parser()
    args = parser.parse_args(argv)

    global_level, level_overrides = _split_log_levels(args.log_level)
    try:
        setup_logging(
            level=global_level,
            log_file=args.log_file,
            quiet=args.quiet,
            verbose=args.verbose,
            json_logs=args.log_json,
            no_color=args.no_color,
            max_bytes=args.log_max_bytes,
            backups=args.log_backups,
            level_overrides=level_overrides,
        )
    except (ValueError, OSError) as exc:
        # 此时日志还没配好,直接写 stderr
        print(f"日志配置错误: {exc}", file=sys.stderr)
        return EXIT_CONFIG

    LOG.debug(
        "命令=%s 配置=%s 账号=%s",
        args.command,
        args.config,
        args.account or "-",
    )

    try:
        auth = get_auth(args.config, args)
    except ConfigError as exc:
        LOG.error("%s", exc)
        return EXIT_CONFIG

    needs_creds = not (
        (args.command == "check-account-health" and args.all_accounts)
        or (
            args.command in ("export-transfer-codes", "transfer-codes")
            and (args.all_accounts or bool(getattr(args, "accounts", None)))
        )
        or args.command == "unlock-domains"
    )
    if needs_creds and not (auth.get("api_key") and auth.get("api_secret")):
        LOG.error(
            "缺少 API Key/Secret:请配置 %s,或设置 SP_KEY/SP_SECRET,或使用 --api-key/--api-secret",
            args.config,
        )
        return EXIT_CONFIG

    client = APIClient(
        auth.get("api_key", ""),
        auth.get("api_secret", ""),
        account=auth.get("account", "") or args.account or "",
        auth=auth,
        timeout=args.timeout,
        max_retries=args.retries,
    )

    handler = getattr(args, "handler", None)
    if handler is None:
        LOG.error("未知命令: %s", args.command)
        return EXIT_CONFIG

    try:
        return handler(client, args, auth)
    except SpaceshipError as exc:
        LOG.error("%s", exc)
        return _error_exit_code(exc)
    except ValueError as exc:  # 参数/CSV 列错误
        LOG.error("%s", exc)
        return EXIT_CONFIG
    except KeyboardInterrupt:
        LOG.warning("已中断")
        return 130
    except Exception as exc:
        if args.verbose:
            LOG.exception("未预期的错误")
        else:
            LOG.error("未预期的错误: %s(加 -v 查看完整堆栈)", exc)
        return EXIT_ERROR
    finally:
        client.close()


if __name__ == "__main__":
    sys.exit(main())
