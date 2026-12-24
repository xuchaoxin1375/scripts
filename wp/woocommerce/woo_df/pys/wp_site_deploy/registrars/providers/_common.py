"""域名商适配器共用的配置读取、HTTP 传输与请求节流工具。

本模块文件名以下划线开头，注册表不会把它当作适配器自动加载。
"""

from __future__ import annotations

import contextlib
import csv
import io
import json
import logging
import os
import random
import re
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Protocol

import requests

from ...paths import deploy_configs_dir
from ...text_codec import TextDecodeError, decode_text_bytes
from ..base import (
    RegistrarAuthError,
    RegistrarConfigError,
    RegistrarConnectionError,
    RegistrarDomain,
    RegistrarError,
    RegistrarRateLimitError,
    validate_proxy_url,
)

DEFAULT_TIMEOUT = 20.0
USER_AGENT = "wp_site_deploy"
ANSI_PATTERN = re.compile(r"[^a-z0-9]")
READ_MAX_RETRIES = 2
RETRY_BASE_DELAY = 0.5
RETRY_MAX_DELAY = 8.0
RETRY_MAX_AFTER = 10.0
_RETRY_LOGGER = logging.getLogger("wp_site_deploy.registrars")


def normalize_domain_key(domain: str) -> str:
    return str(domain or "").strip().lower().rstrip(".")


def normalize_header(value: object) -> str:
    return ANSI_PATTERN.sub("", str(value or "").strip().lower())


def _cell_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, (list, tuple)):
        return ";".join(_cell_text(item) for item in value if _cell_text(item))
    return str(value).strip()


def _read_table_rows(path: Path, *, force_xlsx: bool = False) -> list[list[object]]:
    suffix = path.suffix.lower()
    if force_xlsx or suffix in (".xlsx", ".xlsm"):
        try:
            from openpyxl import load_workbook
        except ImportError as exc:  # pragma: no cover - 环境问题
            raise RegistrarConfigError(
                f"读取 {path} 需要 openpyxl，请先执行: python -m pip install openpyxl"
            ) from exc
        try:
            workbook = load_workbook(path, read_only=True, data_only=True)
        except Exception as exc:
            raise RegistrarConfigError(f"配置文件读取失败：{path}（{exc}）") from exc
        try:
            if not workbook.worksheets:
                raise RegistrarConfigError(f"配置文件中没有工作表：{path}")
            sheet = workbook.worksheets[0]
            return [list(row) for row in sheet.iter_rows(values_only=True)]
        finally:
            workbook.close()
    if suffix == ".xls":
        raise RegistrarConfigError(f"不支持旧版 .xls 配置，请另存为 .xlsx 或 CSV：{path}")
    try:
        decoded = decode_text_bytes(path.read_bytes())
    except OSError as exc:
        raise RegistrarConfigError(f"配置文件读取失败：{path}（{exc}）") from exc
    except TextDecodeError as exc:
        raise RegistrarConfigError(f"配置文件编码无法识别：{path}（{exc}）") from exc
    try:
        return [list(row) for row in csv.reader(io.StringIO(decoded.text))]
    except csv.Error as exc:
        raise RegistrarConfigError(f"配置文件不是合法 CSV：{path}（{exc}）") from exc


def _records_from_table(path: Path, rows: Sequence[Sequence[object]]) -> list[dict[str, str]]:
    header_index = -1
    header: list[str] = []
    for index, row in enumerate(rows):
        cells = [_cell_text(value) for value in row]
        if any(cells):
            header_index = index
            header = [normalize_header(value) for value in cells]
            break
    if header_index < 0:
        raise RegistrarConfigError(f"配置文件为空：{path}")
    columns = [(index, name) for index, name in enumerate(header) if name]
    if not columns:
        raise RegistrarConfigError(f"配置文件缺少表头：{path}")
    names = [name for _index, name in columns]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise RegistrarConfigError(
            f"配置文件表头存在重复列（{'、'.join(duplicates)}）：{path}"
        )
    records: list[dict[str, str]] = []
    for row in rows[header_index + 1 :]:
        record = {
            name: _cell_text(row[index]) if index < len(row) else ""
            for index, name in columns
        }
        if any(record.values()):
            records.append(record)
    return records


def _normalize_json_record(item: Mapping[str, object]) -> dict[str, str]:
    record: dict[str, str] = {}
    for key, value in item.items():
        name = normalize_header(key)
        if name:
            record[name] = _cell_text(value)
    return record


def _records_from_json(path: Path) -> list[dict[str, str]]:
    try:
        decoded = decode_text_bytes(path.read_bytes())
    except OSError as exc:
        raise RegistrarConfigError(f"配置文件读取失败：{path}（{exc}）") from exc
    except TextDecodeError as exc:
        raise RegistrarConfigError(f"配置文件编码无法识别：{path}（{exc}）") from exc
    try:
        data = json.loads(decoded.text)
    except json.JSONDecodeError as exc:
        raise RegistrarConfigError(f"配置文件不是合法 JSON：{path}（{exc}）") from exc

    raw_records: list[Mapping[str, object]] = []
    if isinstance(data, list):
        raw_records = [item for item in data if isinstance(item, Mapping)]
    elif isinstance(data, Mapping):
        accounts = data.get("accounts")
        if isinstance(accounts, list):
            raw_records = [item for item in accounts if isinstance(item, Mapping)]
        elif isinstance(accounts, Mapping):
            for name, entry in accounts.items():
                if isinstance(entry, Mapping):
                    merged = dict(entry)
                    merged.setdefault("account", str(name))
                    raw_records.append(merged)
        else:
            raw_records = [data]
    else:
        raise RegistrarConfigError(f"配置文件顶层必须是对象或数组：{path}")
    records = [
        record
        for record in (_normalize_json_record(item) for item in raw_records)
        if any(record.values())
    ]
    return records


def load_config_records(config_path: Path, *, label: str) -> list[dict[str, str]]:
    """读取 JSON / CSV / XLSX 账号配置，返回归一化列名的记录列表。"""
    path = Path(config_path).expanduser()
    if not path.exists():
        raise RegistrarConfigError(f"{label} 配置文件不存在：{path}")
    suffix = path.suffix.lower()
    if suffix == ".json":
        records = _records_from_json(path)
    else:
        json_like = False
        xlsx_like = False
        if suffix not in (".csv", ".xlsx", ".xlsm", ".xls"):
            try:
                head = path.read_bytes()[:4096].lstrip(b"\xef\xbb\xbf \t\r\n")
            except OSError as exc:
                raise RegistrarConfigError(f"配置文件读取失败：{path}（{exc}）") from exc
            if head.startswith((b"{", b"[")):
                json_like = True
            elif head.startswith(b"PK"):
                xlsx_like = True
        if json_like:
            records = _records_from_json(path)
        else:
            records = _records_from_table(
                path, _read_table_rows(path, force_xlsx=xlsx_like)
            )
    if not records:
        raise RegistrarConfigError(f"{label} 配置文件中没有有效账号：{path}")
    return records


def cell(record: Mapping[str, str], *aliases: str) -> str:
    for alias in aliases:
        key = normalize_header(alias)
        if not key:
            continue
        value = record.get(key, "").strip()
        if value:
            return value
    return ""


def account_label(
    record: Mapping[str, str],
    *,
    index: int,
    total: int,
    label: str,
) -> str:
    name = cell(record, "account", "label", "username", "user", "email", "login")
    if name:
        return name
    if total == 1:
        return "default"
    raise RegistrarConfigError(f"{label} 配置第 {index} 行缺少 account。")


def dedupe_accounts[T](accounts: Sequence[T]) -> list[T]:
    order: dict[str, int] = {}
    result: list[T] = []
    for account in accounts:
        name = str(getattr(account, "name", ""))
        if name in order:
            result[order[name]] = account
        else:
            order[name] = len(result)
            result.append(account)
    return result


def select_accounts[T](accounts: Sequence[T], requested: str, *, label: str) -> list[T]:
    if not accounts:
        raise RegistrarConfigError(f"{label} 配置中没有可用账号")
    wanted = str(requested or "").strip()
    if not wanted:
        return list(accounts)
    for account in accounts:
        if str(getattr(account, "name", "")) == wanted:
            return [account]
    names = "、".join(str(getattr(account, "name", "")) for account in accounts)
    raise RegistrarConfigError(
        f"{label} 配置中不存在账号 {wanted!r}；可用账号：{names}"
    )


def account_config_candidates(
    name: str,
    *,
    aliases: Sequence[str] = (),
) -> list[Path]:
    """默认配置候选：优先复用 domain_accounts 共享目录，再兼容 registrars 目录。"""
    base = deploy_configs_dir()
    candidates: list[Path] = []
    for provider_name in (name, *aliases):
        candidates.extend(
            [
                base / "domain_accounts" / f"{provider_name}.csv",
                base / "domain_accounts" / f"{provider_name}.json",
            ]
        )
    candidates.extend(
        [
            base / f"{name}_config.csv",
            base / "registrars" / f"{name}_config.csv",
            base / f"{name}_config.json",
            base / "registrars" / f"{name}_config.json",
        ]
    )
    seen: set[Path] = set()
    result: list[Path] = []
    for candidate in candidates:
        if candidate not in seen:
            seen.add(candidate)
            result.append(candidate)
    return result


class DomainCache:
    """线程安全的域名查询缓存，同时缓存未命中（``None``）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._values: dict[str, RegistrarDomain | None] = {}

    def get(self, domain: str) -> tuple[bool, RegistrarDomain | None]:
        key = normalize_domain_key(domain)
        with self._lock:
            if key in self._values:
                return True, self._values[key]
        return False, None

    def set(self, domain: str, value: RegistrarDomain | None) -> None:
        key = normalize_domain_key(domain)
        with self._lock:
            self._values[key] = value

    def pop(self, domain: str) -> None:
        key = normalize_domain_key(domain)
        with self._lock:
            self._values.pop(key, None)


class _ThrottleState:
    def __init__(
        self,
        interval: float,
        clock: Callable[[], float],
        sleep: Callable[[float], None],
    ) -> None:
        self.interval = max(0.0, float(interval))
        self.clock = clock
        self.sleep = sleep
        self.lock = threading.Lock()
        self.last_request: float | None = None


class RequestGuard:
    """账号级请求节流与认证/限流熔断。

    节流状态可通过 ``throttle=`` 在多个账号间共享（例如按 IP 限流的 NameSilo），
    但熔断状态始终按账号独立，避免一个账号鉴权失败阻断其他账号。
    """

    def __init__(
        self,
        interval: float = 0.0,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        throttle: RequestGuard | None = None,
    ) -> None:
        self.interval = max(0.0, float(interval))
        self._throttle = (
            throttle._throttle
            if throttle is not None
            else _ThrottleState(interval, clock, sleep)
        )
        self._block_lock = threading.Lock()
        self._blocked: tuple[type[RegistrarError], str] | None = None

    def _raise_if_blocked(self) -> None:
        if self._blocked is not None:
            error_type, message = self._blocked
            raise error_type(message)

    @contextmanager
    def slot(self) -> Any:
        with self._block_lock:
            self._raise_if_blocked()
        throttle = self._throttle
        with throttle.lock:
            with self._block_lock:
                self._raise_if_blocked()
            if throttle.interval > 0 and throttle.last_request is not None:
                now = throttle.clock()
                delay = throttle.interval - (now - throttle.last_request)
                if delay > 0:
                    throttle.sleep(delay)
            throttle.last_request = throttle.clock()
            yield

    def trip(self, error: RegistrarError) -> None:
        if not isinstance(error, (RegistrarAuthError, RegistrarRateLimitError)):
            return
        with self._block_lock:
            if self._blocked is None:
                self._blocked = (type(error), str(error))


class HasGuard(Protocol):
    name: str
    guard: RequestGuard


def guarded_call[T](runtime: HasGuard, operation: Callable[[], T]) -> T:
    """执行写请求或不可重试操作：不自动重发，认证/限流错误触发账号熔断。"""
    try:
        with runtime.guard.slot():
            return operation()
    except (RegistrarAuthError, RegistrarRateLimitError) as exc:
        runtime.guard.trip(exc)
        raise


def parse_retry_after(value: object) -> float | None:
    """解析 Retry-After 头或 retry_after 字段（秒数或 HTTP 日期）。"""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    try:
        parsed = parsedate_to_datetime(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return max(0.0, parsed.timestamp() - time.time())
    except (TypeError, ValueError, OverflowError):
        return None


def retry_after_from_headers(
    headers: Mapping[str, str] | None,
    *,
    names: Sequence[str] = ("retry-after", "x-ratelimit-reset"),
) -> float | None:
    if not headers:
        return None
    lowered = {str(k).lower(): v for k, v in headers.items()}
    for name in names:
        if name in lowered:
            value = parse_retry_after(lowered[name])
            if value is not None:
                return value
    return None


def _retry_delay(error: RegistrarError, attempt: int) -> float | None:
    """计算读请求重试等待；Retry-After 超过自动等待预算时返回 None 交由人工重试。"""
    retry_after = getattr(error, "retry_after", None)
    if isinstance(retry_after, (int, float)):
        wait = max(0.0, float(retry_after))
        if wait > RETRY_MAX_AFTER:
            return None
        return wait
    raw = min(RETRY_MAX_DELAY, RETRY_BASE_DELAY * (2**attempt))
    return raw * (0.75 + random.random() * 0.25)


def guarded_read[T](
    runtime: HasGuard,
    operation: Callable[[], T],
    *,
    max_retries: int = READ_MAX_RETRIES,
) -> T:
    """执行幂等读请求：仅对临时连接错误/429 做有界重试。

    - 401/403 与其它业务错误立即失败；认证/限流会触发账号熔断；
    - 写请求应使用 ``guarded_call``，不自动重发，结果不明时由调用方回读确认。
    """
    attempt = 0
    while True:
        try:
            with runtime.guard.slot():
                return operation()
        except RegistrarAuthError as exc:
            runtime.guard.trip(exc)
            raise
        except RegistrarRateLimitError as exc:
            if attempt >= max_retries:
                runtime.guard.trip(exc)
                raise
            delay = _retry_delay(exc, attempt)
            if delay is None:
                runtime.guard.trip(exc)
                raise
            attempt += 1
            _RETRY_LOGGER.warning(
                "账号 %s 读请求触发限流，%.1f 秒后重试（%d/%d）：%s",
                getattr(runtime, "name", ""),
                delay,
                attempt,
                max_retries,
                exc,
            )
            time.sleep(delay)
        except RegistrarConnectionError as exc:
            if not getattr(exc, "retryable", True):
                raise
            if attempt >= max_retries:
                raise
            delay = _retry_delay(exc, attempt)
            assert delay is not None
            attempt += 1
            _RETRY_LOGGER.warning(
                "账号 %s 读请求临时失败，%.1f 秒后重试（%d/%d）：%s",
                getattr(runtime, "name", ""),
                delay,
                attempt,
                max_retries,
                exc,
            )
            time.sleep(delay)


def lookup_cached[RuntimeT: HasGuard](
    runtimes: Sequence[RuntimeT],
    domain: str,
    lookup: Callable[[RuntimeT, str], RegistrarDomain | None],
    cache: DomainCache,
) -> RegistrarDomain | None:
    key = normalize_domain_key(domain)
    hit, cached = cache.get(key)
    if hit:
        return cached
    errors: list[RegistrarError] = []
    for runtime in runtimes:
        try:
            info = lookup(runtime, key)
        except RegistrarError as exc:
            errors.append(exc)
            continue
        except Exception as exc:  # noqa: BLE001 - 单个账号异常继续其他账号
            errors.append(RegistrarError(str(exc) or type(exc).__name__))
            continue
        if info is not None:
            cache.set(key, info)
            return info
    if errors:
        raise errors[0]
    cache.set(key, None)
    return None


@dataclass(frozen=True)
class HttpResult:
    status: int
    text: str
    data: Any
    headers: Mapping[str, str]


class HttpSender(Protocol):
    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
        json_body: Any = None,
        proxies: Mapping[str, str] | None = None,
    ) -> HttpResult: ...

    def close(self) -> None: ...


class HttpTransport:
    """按线程复用 requests.Session 的轻量 JSON HTTP 客户端。"""

    def __init__(
        self,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        proxies: Mapping[str, str] | None = None,
    ) -> None:
        self.timeout = timeout
        self._default_proxies = dict(proxies) if proxies else None
        self._local = threading.local()
        self._sessions: list[requests.Session] = []
        self._lock = threading.Lock()

    def _session(self) -> requests.Session:
        session = getattr(self._local, "session", None)
        if session is None:
            session = requests.Session()
            self._local.session = session
            with self._lock:
                self._sessions.append(session)
        return session

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
        json_body: Any = None,
        proxies: Mapping[str, str] | None = None,
    ) -> HttpResult:
        request_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if headers:
            request_headers.update({str(k): str(v) for k, v in headers.items()})
        effective_proxies = (
            proxies if proxies is not None else self._default_proxies
        )
        try:
            response = self._session().request(
                method,
                url,
                headers=request_headers,
                params=dict(params) if params else None,
                json=json_body,
                timeout=self.timeout,
                proxies=dict(effective_proxies) if effective_proxies else None,
            )
        except requests.Timeout as exc:
            raise RegistrarConnectionError(
                "请求域名商 API 超时，请检查网络或代理配置。"
            ) from exc
        except requests.RequestException as exc:
            raise RegistrarConnectionError(
                "无法连接域名商 API，请检查网络或代理配置。"
            ) from exc
        text = response.text or ""
        data: Any = None
        if text.strip():
            try:
                data = response.json()
            except ValueError:
                data = None
        return HttpResult(
            status=int(response.status_code),
            text=text,
            data=data,
            headers={str(k).lower(): str(v) for k, v in response.headers.items()},
        )

    def close(self) -> None:
        with self._lock:
            sessions = list(self._sessions)
            self._sessions.clear()
        for session in sessions:
            with contextlib.suppress(Exception):
                session.close()


def safe_message(
    data: Any,
    fallback: str,
    *,
    secrets: Sequence[str] = (),
    keys: Sequence[str] = (
        "detail",
        "message",
        "error",
        "desc",
        "description",
        "title",
    ),
) -> str:
    text = ""
    if isinstance(data, Mapping):
        for key in keys:
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                text = " ".join(value.split())
                break
    if not text:
        return fallback
    text = text[:300]
    for secret in secrets:
        secret_text = str(secret or "")
        if secret_text:
            text = text.replace(secret_text, "[REDACTED]")
    return text or fallback


def proxy_from_env(name: str = "ULTAHOST_PROXY") -> Mapping[str, str] | None:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        text = validate_proxy_url(
            raw, label=name, error_type=RegistrarConnectionError
        )
    except RegistrarConnectionError as exc:
        raise RegistrarConnectionError(str(exc), retryable=False) from exc
    return {"http": text, "https": text}
