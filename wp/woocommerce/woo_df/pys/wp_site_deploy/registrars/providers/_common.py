"""域名商适配器共用的配置读取、HTTP 传输与请求节流工具。

本模块文件名以下划线开头，注册表不会把它当作适配器自动加载。
"""

from __future__ import annotations

import contextlib
import csv
import json
import os
import re
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

import requests

from ...paths import deploy_configs_dir
from ..base import (
    RegistrarAuthError,
    RegistrarConfigError,
    RegistrarConnectionError,
    RegistrarDomain,
    RegistrarError,
    RegistrarRateLimitError,
)

DEFAULT_TIMEOUT = 20.0
USER_AGENT = "wp_site_deploy"
ANSI_PATTERN = re.compile(r"[^a-z0-9]")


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
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            return [list(row) for row in csv.reader(handle)]
    except UnicodeDecodeError as exc:
        raise RegistrarConfigError(f"配置文件不是 UTF-8 编码：{path}（{exc}）") from exc
    except csv.Error as exc:
        raise RegistrarConfigError(f"配置文件不是合法 CSV：{path}（{exc}）") from exc
    except OSError as exc:
        raise RegistrarConfigError(f"配置文件读取失败：{path}（{exc}）") from exc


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
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise RegistrarConfigError(f"配置文件不是合法 JSON：{path}（{exc}）") from exc
    except OSError as exc:
        raise RegistrarConfigError(f"配置文件读取失败：{path}（{exc}）") from exc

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
    try:
        with runtime.guard.slot():
            return operation()
    except (RegistrarAuthError, RegistrarRateLimitError) as exc:
        runtime.guard.trip(exc)
        raise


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

    def __init__(self, *, timeout: float = DEFAULT_TIMEOUT) -> None:
        self.timeout = timeout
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
        try:
            response = self._session().request(
                method,
                url,
                headers=request_headers,
                params=dict(params) if params else None,
                json=json_body,
                timeout=self.timeout,
                proxies=dict(proxies) if proxies else None,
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
    parsed = urlsplit(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise RegistrarConnectionError(
            f"{name} 配置无效：需要 http:// 或 https:// 代理 URL。"
        )
    return {"http": raw, "https": raw}
