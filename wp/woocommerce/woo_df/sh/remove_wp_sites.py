"""批量移除本机宝塔站点、数据库、面板记录与残留配置。

用法:
    /usr/bin/btpython remove_wp_sites.py -s <sites.txt> [选项]

工作模式:
    默认删除       获取状态目录单写者锁 -> 只读预检 -> 逐站 panelSite.DeleteSite(multiple=1)
                   清理面板记录与配置 -> nginx -t 后统一重载一次 -> 有界并行删除站点顶层目录、
                   DROP DATABASE 精确库名、清理日志与状态标记 -> 最终校验并写状态/结果
    --dry-run      只读预检，stdout 输出计划 TSV，不删除、不创建状态或日志目录
    --report       只读对账，stdout 输出状态 TSV，stderr 输出汇总，不写任何文件

退出码: 0 全部成功/跳过；1 失败/冲突/重载或校验失败；2 参数、输入、面板或数据库预检错误；
        130/143 被 SIGINT/SIGTERM 中断。

说明:
    - 仅适用于本机 Linux 宝塔环境，通过 /usr/bin/btpython 运行；需要 root 权限。
    - 密码通过子进程环境变量 MYSQL_PWD 传递，不写入命令行参数与日志。
    - 旧 remove_wp_sites.sh 保持原样共存，不由此脚本修改或停用。
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import getpass
import json
import os
import queue
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field, fields
from datetime import datetime
from pathlib import Path
from typing import (
    Any,
)

PANEL_DIR = Path("/www/server/panel")
PANEL_CLASS_DIR = PANEL_DIR / "class"
DEFAULT_PROJECT_ROOTS = (Path("/www/wwwroot"), Path("/wwwdata/wwwroot"))
DEFAULT_NGINX_CONF_DIR = Path("/www/server/panel/vhost/nginx")
DEFAULT_APACHE_CONF_DIR = Path("/www/server/panel/vhost/apache")
DEFAULT_REWRITE_DIR = Path("/www/server/panel/vhost/rewrite")
DEFAULT_CERT_DIR = Path("/www/server/panel/vhost/cert")
DEFAULT_OPEN_BASEDIR_NGINX_DIR = Path("/www/server/panel/vhost/open_basedir/nginx")
DEFAULT_OLS_DIR = Path("/www/server/panel/vhost/openlitespeed")
DEFAULT_WWWLOGS_DIR = Path("/www/wwwlogs")
DEFAULT_CREATE_STATE_DIR = Path(
    "/srv/uploads/uploader/recovery/baota_site_create_status"
)
DEFAULT_JOBS = 4
MAX_JOBS = 64
DEFAULT_PROGRESS_INTERVAL = 30
DEFAULT_HEARTBEAT_INTERVAL = 30
CHATTR_TIMEOUT = 600
RM_TIMEOUT = 1800
DB_DROP_TIMEOUT = 300
MYSQL_COMMAND_TIMEOUT = 60

PLAN_HEADER = (
    "domain\towner\tsite_path\tdb_name\tdb_exists\tpanel_site_id\tpanel_exists\t"
    "site_dir_exists\tresidual_count\taction\tnote"
)
REPORT_HEADER = (
    "domain\towner\tsite_path\tdb_name\tpanel_site_id\tsite_dir\tdb\tpanel\t"
    "residuals\tstate\treport_status\tnote"
)
RESULT_HEADER = (
    "domain\towner\tsite_path\tdb_name\tpanel_site_id\tstatus\tnote\telapsed_s\t"
    "log_file\tresult_file"
)
STATE_STATUSES = ("running", "success", "failed", "interrupted")
OWNER_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}$")
LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9_-]{0,61}[a-z0-9])?$")
PASSWORD_PROMPT = object()

STOP_SIGNAL = 0
_STOP_EVENT: threading.Event | None = None


def timestamp() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def timestamp_compact() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def format_duration(total_seconds: float) -> str:
    seconds = max(0, int(total_seconds))
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}h{minutes:02d}m{secs:02d}s"
    if minutes:
        return f"{minutes}m{secs:02d}s"
    return f"{secs}s"


def sanitize_field(value: Any, limit: int = 300) -> str:
    text = str(value).replace("\r", " ").replace("\n", " ").replace("\t", " ")
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


class Logger:
    def __init__(self, quiet: bool = False, verbose: bool = False) -> None:
        self.quiet = quiet
        self.verbose = verbose
        self._lock = threading.Lock()

    def _emit(self, line: str) -> None:
        with self._lock:
            print(line, file=sys.stderr, flush=True)

    def info(self, message: str) -> None:
        if not self.quiet:
            self._emit(f"[{timestamp()}] {message}")

    def debug(self, message: str) -> None:
        if self.verbose:
            self._emit(f"[{timestamp()}] [调试] {message}")

    def notice(self, message: str) -> None:
        self._emit(f"[{timestamp()}] {message}")

    def warning(self, message: str) -> None:
        self._emit(f"[{timestamp()}] 警告: {message}")

    def fatal(self, message: str, code: int = 1) -> None:
        self._emit(f"[{timestamp()}] 错误: {message}")
        raise SystemExit(code)


def atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.tmp.", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        raise


def is_safe_owner(owner: str) -> bool:
    return bool(owner and owner not in (".", "..") and OWNER_RE.fullmatch(owner))


def validate_domain(domain: str) -> str | None:
    if not domain:
        return "域名为空"
    if len(domain) > 253:
        return "域名长度超过 253"
    if domain.startswith(".") or domain.endswith(".") or ".." in domain:
        return "域名包含非法点号"
    for label in domain.split("."):
        if not LABEL_RE.fullmatch(label):
            return f"域名标签非法: {label}"
    return None


def normalize_path_text(path: Path | str) -> str:
    return os.path.normpath(os.path.abspath(str(path)))


def path_is_within(child: Path | str, parent: Path | str) -> bool:
    child_norm = normalize_path_text(child)
    parent_norm = normalize_path_text(parent)
    if child_norm == parent_norm:
        return True
    try:
        return os.path.commonpath([child_norm, parent_norm]) == parent_norm
    except ValueError:
        return False


def parse_site_list(
    input_path: Path, only_text: str | None = None
) -> tuple[list[str], list[str]]:
    try:
        text = input_path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise ValueError(f"无法读取名单文件 {input_path}: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise ValueError(f"名单文件不是有效 UTF-8: {input_path}: {exc}") from exc

    domains: list[str] = []
    warnings: list[str] = []
    seen: set[str] = set()
    errors: list[str] = []
    for line_no, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        domain = line.lower()
        error = validate_domain(domain)
        if error:
            errors.append(f"第{line_no}行 {line!r}: {error}")
            continue
        if domain in seen:
            warnings.append(f"名单第{line_no}行重复域名已去重: {domain}")
            continue
        seen.add(domain)
        domains.append(domain)
    if errors:
        detail = "; ".join(errors[:5])
        if len(errors) > 5:
            detail += f"; 其余 {len(errors) - 5} 行错误省略"
        raise ValueError(f"名单包含非法域名: {detail}")

    only_domains: list[str] = []
    if only_text:
        for raw in only_text.split(","):
            domain = raw.strip().lower()
            if not domain:
                continue
            error = validate_domain(domain)
            if error:
                raise ValueError(f"--only 域名非法 {raw!r}: {error}")
            if domain not in only_domains:
                only_domains.append(domain)
        if not only_domains:
            raise ValueError("--only 未包含有效域名")
        missing = [domain for domain in only_domains if domain not in seen]
        if missing:
            raise ValueError("--only 包含不在名单中的域名: " + ",".join(missing))
        only_set = set(only_domains)
        domains = [domain for domain in domains if domain in only_set]
    return domains, warnings


@dataclass(frozen=True)
class SystemPaths:
    nginx_conf_dir: Path
    apache_conf_dir: Path
    rewrite_dir: Path
    cert_dir: Path
    open_basedir_nginx_dir: Path
    ols_dir: Path
    logs_dir: Path


def default_paths() -> SystemPaths:
    return SystemPaths(
        nginx_conf_dir=DEFAULT_NGINX_CONF_DIR,
        apache_conf_dir=DEFAULT_APACHE_CONF_DIR,
        rewrite_dir=DEFAULT_REWRITE_DIR,
        cert_dir=DEFAULT_CERT_DIR,
        open_basedir_nginx_dir=DEFAULT_OPEN_BASEDIR_NGINX_DIR,
        ols_dir=DEFAULT_OLS_DIR,
        logs_dir=DEFAULT_WWWLOGS_DIR,
    )


def resolve_project_roots(values: Sequence[str]) -> list[Path]:
    raw = (
        [Path(value).expanduser() for value in values]
        if values
        else list(DEFAULT_PROJECT_ROOTS)
    )
    result: list[Path] = []
    seen: set[str] = set()
    for root in raw:
        normalized = Path(normalize_path_text(root))
        key = str(normalized)
        if key in seen:
            continue
        seen.add(key)
        result.append(normalized)
    return result


def resolve_create_state_dirs(values: Sequence[str], input_path: Path) -> list[Path]:
    if values:
        raw = [Path(value).expanduser() for value in values]
    else:
        raw = [
            DEFAULT_CREATE_STATE_DIR,
            input_path.parent / "baota_site_create_status",
        ]
    result: list[Path] = []
    seen: set[str] = set()
    for path in raw:
        normalized = Path(normalize_path_text(path))
        key = str(normalized)
        if key in seen:
            continue
        seen.add(key)
        result.append(normalized)
    return result


def config_residual_paths(domain: str, paths: SystemPaths) -> list[Path]:
    return [
        paths.nginx_conf_dir / f"{domain}.conf",
        paths.nginx_conf_dir / f"{domain}.conf.bak",
        paths.nginx_conf_dir / "well-known" / f"{domain}.conf",
        paths.nginx_conf_dir / "extension" / domain,
        paths.nginx_conf_dir / "proxy" / domain,
        paths.nginx_conf_dir / "dir_auth" / domain,
        paths.nginx_conf_dir / "redirect" / domain,
        paths.apache_conf_dir / f"{domain}.conf",
        paths.apache_conf_dir / f"{domain}.conf.bak",
        paths.apache_conf_dir / "extension" / domain,
        paths.apache_conf_dir / "proxy" / domain,
        paths.apache_conf_dir / "dir_auth" / domain,
        paths.apache_conf_dir / "redirect" / domain,
        paths.rewrite_dir / f"{domain}.conf",
        paths.open_basedir_nginx_dir / f"{domain}.conf",
        paths.cert_dir / domain,
        paths.ols_dir / f"{domain}.conf",
        paths.ols_dir / "detail" / f"{domain}.conf",
        paths.ols_dir / "detail" / "ssl" / f"{domain}.conf",
        paths.ols_dir / "detail" / f"{domain}_sub.conf",
        paths.ols_dir / "redirect" / domain,
        paths.ols_dir / "proxy" / domain,
    ]


def post_residual_file_paths(
    domain: str, paths: SystemPaths, create_state_dirs: Sequence[Path]
) -> list[Path]:
    result = [
        paths.logs_dir / f"{domain}.log",
        paths.logs_dir / f"{domain}.error.log",
    ]
    for state_dir in create_state_dirs:
        result.append(state_dir / f"{domain}.done")
        result.append(state_dir / f"{domain}.failed")
    return result


def existing_log_extras(domain: str, paths: SystemPaths) -> list[Path]:
    logs_dir = paths.logs_dir
    if not logs_dir.is_dir():
        return []
    prefix = f"{domain}-"
    result: list[Path] = []
    try:
        entries = sorted(logs_dir.iterdir(), key=lambda item: item.name)
    except OSError as exc:
        raise RuntimeError(f"无法读取日志目录 {logs_dir}: {exc}") from exc
    for entry in entries:
        name = entry.name
        if name.startswith(prefix) and name.endswith(".log"):
            result.append(entry)
    return result


def existing_residuals(
    domain: str, paths: SystemPaths, create_state_dirs: Sequence[Path]
) -> list[Path]:
    result: list[Path] = []
    seen: set[str] = set()
    candidates = config_residual_paths(domain, paths) + post_residual_file_paths(
        domain, paths, create_state_dirs
    )
    for path in candidates:
        key = str(path)
        if key not in seen and os.path.lexists(key):
            seen.add(key)
            result.append(path)
    for path in existing_log_extras(domain, paths):
        key = str(path)
        if key not in seen and os.path.lexists(key):
            seen.add(key)
            result.append(path)
    return result


def remove_residual_path(path: Path) -> bool:
    key = str(path)
    if not os.path.lexists(key):
        return False
    if os.path.islink(key) or not os.path.isdir(key):
        os.unlink(key)
    else:
        shutil.rmtree(key)
    return True


def cleanup_residual_set(
    domain: str,
    paths: SystemPaths,
    create_state_dirs: Sequence[Path],
    *,
    include_config: bool,
    include_post: bool,
) -> tuple[list[Path], list[str]]:
    candidates: list[Path] = []
    if include_config:
        candidates.extend(config_residual_paths(domain, paths))
    if include_post:
        candidates.extend(post_residual_file_paths(domain, paths, create_state_dirs))
        candidates.extend(existing_log_extras(domain, paths))
    removed: list[Path] = []
    errors: list[str] = []
    seen: set[str] = set()
    for path in candidates:
        key = str(path)
        if key in seen or not os.path.lexists(key):
            continue
        seen.add(key)
        try:
            remove_residual_path(path)
            removed.append(path)
        except OSError as exc:
            errors.append(f"{path}: {exc}")
    return removed, errors


def verify_residual_absent(
    domain: str, paths: SystemPaths, create_state_dirs: Sequence[Path]
) -> list[str]:
    issues: list[str] = []
    candidates = config_residual_paths(domain, paths) + post_residual_file_paths(
        domain, paths, create_state_dirs
    )
    for path in candidates:
        if os.path.lexists(str(path)):
            issues.append(f"残留未清除: {path}")
    for path in existing_log_extras(domain, paths):
        if os.path.lexists(str(path)):
            issues.append(f"残留未清除: {path}")
    return issues


@dataclass
class SiteState:
    domain: str = ""
    owner: str = ""
    site_path: str = ""
    db_name: str = ""
    panel_site_id: str = ""
    status: str = ""
    stage: str = ""
    note: str = ""
    run_id: str = ""
    started_at: str = ""
    updated_at: str = ""
    finished_at: str = ""
    log_file: str = ""
    result_file: str = ""


def state_file_path(state_dir: Path, domain: str) -> Path:
    return state_dir / "sites" / f"{domain}.json"


def read_state_file(state_dir: Path, domain: str) -> tuple[SiteState | None, str]:
    path = state_file_path(state_dir, domain)
    if not path.exists():
        return None, ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, f"状态文件无法解析: {exc}"
    if not isinstance(data, dict):
        return None, "状态文件格式无效"
    kwargs: dict[str, str] = {}
    for item in fields(SiteState):
        value = data.get(item.name, "")
        kwargs[item.name] = "" if value is None else str(value)
    state = SiteState(**kwargs)
    if state.domain != domain:
        return None, f"状态文件域名不一致: {state.domain or '<空>'}"
    if state.status not in STATE_STATUSES:
        return None, f"状态字段无效: status={state.status or '<空>'}"
    return state, ""


def write_state_file(state_dir: Path, state: SiteState) -> None:
    now = timestamp()
    state.updated_at = now
    if state.status in ("success", "failed", "interrupted") and not state.finished_at:
        state.finished_at = now
    data = {item.name: getattr(state, item.name) for item in fields(SiteState)}
    atomic_write_text(
        state_file_path(state_dir, state.domain),
        json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    )


@dataclass
class FsCandidate:
    owner: str
    path: Path
    is_symlink: bool = False


@dataclass
class SitePlan:
    domain: str
    owner: str = ""
    site_path: Path | None = None
    db_name: str = ""
    db_exists: bool = False
    panel_site_id: str = ""
    panel_site_name: str = ""
    panel_path: Path | None = None
    site_dir_exists: bool = False
    panel_db_record: bool = False
    residuals: list[Path] = field(default_factory=list)
    state: SiteState | None = None
    action: str = ""
    issues: list[str] = field(default_factory=list)
    note: str = ""

    @property
    def conflict(self) -> bool:
        return self.action == "conflict"


def scan_project_roots(
    project_roots: Sequence[Path], logger: Logger
) -> dict[str, list[FsCandidate]]:
    result: dict[str, list[FsCandidate]] = {}
    for root in project_roots:
        if not root.exists():
            logger.debug(f"项目根目录不存在，跳过: {root}")
            continue
        if not root.is_dir():
            raise RuntimeError(f"项目根路径不是目录: {root}")
        try:
            with os.scandir(root) as owner_iter:
                owners = sorted(owner_iter, key=lambda item: item.name)
        except OSError as exc:
            raise RuntimeError(f"无法扫描项目根目录 {root}: {exc}") from exc
        for owner_entry in owners:
            try:
                if not owner_entry.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            owner = owner_entry.name
            owner_path = Path(owner_entry.path)
            try:
                with os.scandir(owner_path) as site_iter:
                    sites = sorted(site_iter, key=lambda item: item.name)
            except OSError as exc:
                raise RuntimeError(f"无法扫描用户目录 {owner_path}: {exc}") from exc
            for site_entry in sites:
                try:
                    if site_entry.is_dir(follow_symlinks=False):
                        is_symlink = False
                    elif site_entry.is_symlink():
                        is_symlink = True
                    else:
                        continue
                except OSError:
                    continue
                key = site_entry.name.lower()
                result.setdefault(key, []).append(
                    FsCandidate(
                        owner=owner, path=Path(site_entry.path), is_symlink=is_symlink
                    )
                )
    for candidates in result.values():
        candidates.sort(key=lambda item: str(item.path))
    return result


def parse_panel_site_path(
    panel_path: Path, domain: str, project_roots: Sequence[Path]
) -> tuple[str, Path | None, str]:
    for root in sorted(project_roots, key=lambda item: len(str(item)), reverse=True):
        if not path_is_within(panel_path, root):
            continue
        rel = os.path.relpath(
            normalize_path_text(panel_path), normalize_path_text(root)
        )
        if rel == ".":
            return "", None, "panel_path_equals_project_root"
        parts = Path(rel).parts
        if len(parts) < 2:
            return "", None, f"panel_path_layout_invalid:{panel_path}"
        owner, domain_segment = parts[0], parts[1]
        if domain_segment.lower() != domain:
            return "", None, f"panel_path_domain_mismatch:{domain_segment}"
        if not is_safe_owner(owner):
            return "", None, f"panel_path_owner_invalid:{owner}"
        return owner, root / owner / domain_segment, ""
    return "", None, f"panel_path_outside_project_roots:{panel_path}"


def validate_state_site_path(
    site_path: Path,
    domain: str,
    project_roots: Sequence[Path],
    owner: str,
) -> bool:
    if not owner:
        return False
    for root in project_roots:
        expected = root / owner / domain
        if (
            normalize_path_text(site_path).lower()
            == normalize_path_text(expected).lower()
        ):
            return True
    return False


def build_plans(
    domains: Sequence[str],
    *,
    project_roots: Sequence[Path],
    paths: SystemPaths,
    create_state_dirs: Sequence[Path],
    panel_rows: Sequence[dict[str, str]],
    panel_db_rows: Sequence[dict[str, str]],
    db_names: set[str],
    state_dir: Path,
    logger: Logger,
) -> list[SitePlan]:
    panel_by_name: dict[str, list[dict[str, str]]] = {}
    for row in panel_rows:
        name = str(row.get("name", "")).strip().lower()
        if not name:
            continue
        panel_by_name.setdefault(name, []).append(row)
    panel_db_names: set[str] = {
        str(row.get("name", "")).strip()
        for row in panel_db_rows
        if str(row.get("name", "")).strip()
    }
    fs_index = scan_project_roots(project_roots, logger)
    db_lower_map: dict[str, list[str]] = {}
    for db_name in sorted(db_names):
        db_lower_map.setdefault(db_name.lower(), []).append(db_name)

    plans: list[SitePlan] = []
    for domain in domains:
        issues: list[str] = []
        state, state_error = read_state_file(state_dir, domain)
        if state_error:
            issues.append(f"state_invalid:{state_error}")
            state = None

        fs_candidates = fs_index.get(domain, [])
        fs_owner = ""
        fs_site_path: Path | None = None
        if len(fs_candidates) > 1:
            joined = ",".join(
                f"{item.owner}/{item.path.name}" for item in fs_candidates
            )
            issues.append(f"multiple_site_dirs:{joined}")
        if len(fs_candidates) >= 1:
            candidate = fs_candidates[0]
            fs_owner = candidate.owner
            fs_site_path = candidate.path
            if candidate.is_symlink:
                issues.append(f"site_dir_symlink:{candidate.path}")
            if not is_safe_owner(fs_owner):
                issues.append(f"invalid_owner:{fs_owner}")

        panel_matches = panel_by_name.get(domain, [])
        panel_row = panel_matches[0] if panel_matches else None
        if len(panel_matches) > 1:
            issues.append(f"duplicate_panel_sites:{len(panel_matches)}")
        panel_owner = ""
        panel_site_path: Path | None = None
        panel_path: Path | None = None
        if panel_row is not None:
            panel_path_text = str(panel_row.get("path", "")).strip()
            if panel_path_text:
                panel_path = Path(panel_path_text)
                panel_owner, panel_site_path, panel_path_error = parse_panel_site_path(
                    panel_path, domain, project_roots
                )
                if panel_path_error:
                    issues.append(panel_path_error)
            else:
                issues.append("panel_site_path_empty")

        if fs_owner and panel_owner and fs_owner != panel_owner:
            issues.append(f"owner_mismatch:fs={fs_owner},panel={panel_owner}")
        if (
            fs_site_path is not None
            and panel_site_path is not None
            and normalize_path_text(fs_site_path)
            != normalize_path_text(panel_site_path)
        ):
            issues.append("site_path_mismatch_between_fs_and_panel")
        if (
            panel_path is not None
            and panel_site_path is not None
            and not path_is_within(panel_path, panel_site_path)
        ):
            issues.append(f"panel_path_outside_site_dir:{panel_path}")

        owner = fs_owner or panel_owner
        site_path = fs_site_path or panel_site_path

        db_name = ""
        db_exists = False
        if owner:
            expected_db = f"{owner}_{domain}"
            actual_dbs = db_lower_map.get(expected_db.lower(), [])
            if len(actual_dbs) > 1:
                issues.append("duplicate_database_names_case_insensitive")
            if actual_dbs:
                db_name = actual_dbs[0]
                db_exists = True
            else:
                db_name = expected_db
        else:
            matches = sorted(
                {
                    db_name_item
                    for db_name_item in db_names
                    if db_name_item.lower().endswith(f"_{domain}")
                }
            )
            if len(matches) > 1:
                issues.append("multiple_databases_match:" + ",".join(matches[:3]))
            elif len(matches) == 1:
                actual = matches[0]
                inferred_owner = actual[: len(actual) - len(domain) - 1]
                if not is_safe_owner(inferred_owner):
                    issues.append(f"invalid_owner_from_database:{inferred_owner}")
                else:
                    owner = inferred_owner
                    db_name = actual
                    db_exists = True

        if state is not None:
            state_owner = state.owner.strip()
            state_site_path = Path(state.site_path) if state.site_path.strip() else None
            state_db_name = state.db_name.strip()
            if state_owner:
                if not is_safe_owner(state_owner):
                    issues.append(f"state_owner_invalid:{state_owner}")
                elif owner and owner != state_owner:
                    issues.append(
                        f"state_owner_mismatch:state={state_owner},current={owner}"
                    )
                elif not owner:
                    owner = state_owner
            if state_site_path is not None:
                if not state_owner:
                    issues.append("state_site_path_without_owner")
                elif not validate_state_site_path(
                    state_site_path, domain, project_roots, state_owner
                ):
                    issues.append(f"state_site_path_invalid:{state_site_path}")
                elif site_path is not None and normalize_path_text(
                    site_path
                ) != normalize_path_text(state_site_path):
                    issues.append("state_site_path_mismatch")
                elif site_path is None:
                    site_path = state_site_path
            if state_db_name:
                if owner and state_db_name.lower() != f"{owner}_{domain}".lower():
                    issues.append(
                        f"state_db_name_mismatch:state={state_db_name},expected={owner}_{domain}"
                    )
                elif db_name and db_name.lower() != state_db_name.lower():
                    issues.append(
                        f"state_db_name_mismatch:state={state_db_name},current={db_name}"
                    )
                elif not db_name:
                    db_name = state_db_name
                    db_exists = bool(db_lower_map.get(state_db_name.lower()))

        if db_name and db_name.lower() in db_lower_map:
            db_exists = True

        residuals = existing_residuals(domain, paths, create_state_dirs)
        panel_site_id = str(panel_row.get("id", "")) if panel_row else ""
        panel_site_name = str(panel_row.get("name", "")) if panel_row else ""
        plan = SitePlan(
            domain=domain,
            owner=owner,
            site_path=site_path,
            db_name=db_name,
            db_exists=db_exists,
            panel_site_id=panel_site_id,
            panel_site_name=panel_site_name,
            panel_path=panel_path,
            site_dir_exists=bool(fs_candidates),
            panel_db_record=bool(db_name and db_name in panel_db_names),
            residuals=residuals,
            state=state,
            issues=issues,
        )

        if issues:
            plan.action = "conflict"
            plan.note = "; ".join(issues)
        elif state is not None and state.status == "success":
            remaining: list[str] = []
            if panel_row is not None:
                remaining.append("panel")
            if fs_candidates:
                remaining.append("site_dir")
            if db_exists:
                remaining.append("database")
            if residuals:
                remaining.append(f"residuals={len(residuals)}")
            if plan.panel_db_record:
                remaining.append("panel_database_record")
            if remaining:
                plan.action = "conflict"
                plan.issues.append(
                    "state_success_but_artifacts_remain:" + ",".join(remaining)
                )
                plan.note = "; ".join(plan.issues)
            else:
                plan.action = "skip_done"
                plan.note = "already_removed"
        elif state is not None and state.status in ("failed", "interrupted", "running"):
            plan.action = "remove"
            plan.note = f"resume_{state.status}"
        else:
            if (
                not fs_candidates
                and panel_row is None
                and not db_exists
                and not residuals
                and not owner
                and not db_name
            ):
                plan.action = "skip_not_found"
                plan.note = "not_found"
            else:
                plan.action = "remove"
                plan.note = ""
        plans.append(plan)
    return plans


class PanelBackend:
    def __init__(self) -> None:
        for path in (str(PANEL_DIR), str(PANEL_CLASS_DIR)):
            if path not in sys.path:
                sys.path.insert(0, path)
        try:
            import database as database_module  # type: ignore
            import panelSite  # type: ignore
            import public  # type: ignore
        except Exception as exc:
            raise RuntimeError(
                f"无法加载宝塔面板模块，请在本机宝塔环境通过 /usr/bin/btpython 运行: {exc}"
            ) from exc
        self.public = public
        self.database_module = database_module
        self.panel_site = panelSite.panelSite()

    def list_sites(self) -> list[dict[str, str]]:
        rows = self.public.M("sites").field("id,name,path").select() or []
        return [
            {
                "id": str(row.get("id", "")),
                "name": str(row.get("name", "")),
                "path": str(row.get("path", "")),
            }
            for row in rows
        ]

    def list_database_records(self) -> list[dict[str, str]]:
        rows = self.public.M("databases").field("id,name").select() or []
        return [
            {"id": str(row.get("id", "")), "name": str(row.get("name", ""))}
            for row in rows
        ]

    def delete_site(self, site_id: str, site_name: str) -> tuple[bool, str]:
        args = self.public.dict_obj()
        args.id = site_id
        args.webname = site_name
        args.path = "0"
        args.database = "0"
        args.ftp = "0"
        try:
            result = self.panel_site.DeleteSite(args, multiple=1)
        except Exception as exc:  # noqa: BLE001 - report panel API errors per site
            return False, sanitize_field(exc)
        if isinstance(result, dict):
            return bool(result.get("status")), sanitize_field(result.get("msg", ""))
        return bool(result), sanitize_field(result)

    def delete_database_record(self, db_name: str) -> tuple[bool, str]:
        try:
            rows = (
                self.public.M("databases")
                .where("name=?", (db_name,))
                .field("id,name")
                .select()
                or []
            )
        except Exception as exc:  # noqa: BLE001 - report panel API errors
            return False, sanitize_field(exc)
        if not rows:
            return True, "absent"
        for row in rows:
            args = self.public.dict_obj()
            args.id = row.get("id")
            args.name = row.get("name", db_name)
            try:
                result = self.database_module.database().DeleteDatabase(args)
            except Exception as exc:  # noqa: BLE001 - report panel API errors
                return False, sanitize_field(exc)
            if isinstance(result, dict) and not result.get("status"):
                return False, sanitize_field(result.get("msg", ""))
        return True, "removed"

    def check_nginx_config(self) -> tuple[bool, str]:
        try:
            webserver = self.public.get_webserver()
        except Exception:  # noqa: BLE001 - fall back to nginx check
            webserver = "nginx"
        if webserver != "nginx":
            return True, f"skip:{webserver}"
        nginx_bin = shutil.which("nginx") or "/www/server/nginx/sbin/nginx"
        try:
            result = subprocess.run(
                [nginx_bin, "-t"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, sanitize_field(exc)
        output = sanitize_field((result.stdout or "") + (result.stderr or ""))
        return result.returncode == 0, output

    def reload_webserver(self) -> tuple[bool, str]:
        try:
            webserver = self.public.get_webserver()
        except Exception:  # noqa: BLE001 - fall back to panel reload
            webserver = "nginx"
        if webserver == "nginx":
            nginx_bin = shutil.which("nginx") or "/www/server/nginx/sbin/nginx"
            try:
                result = subprocess.run(
                    [nginx_bin, "-s", "reload"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=60,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                return False, sanitize_field(exc)
            output = sanitize_field((result.stdout or "") + (result.stderr or ""))
            return result.returncode == 0, output
        try:
            self.public.serviceReload()
        except Exception as exc:  # noqa: BLE001 - report panel API errors
            return False, sanitize_field(exc)
        return True, "reloaded"


@dataclass
class CommandResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""
    interrupted: bool = False
    timed_out: bool = False
    elapsed: float = 0.0


class ProcessRegistry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._procs: dict[int, subprocess.Popen[str]] = {}

    def register(self, proc: subprocess.Popen[str]) -> None:
        with self._lock:
            self._procs[proc.pid] = proc

    def unregister(self, proc: subprocess.Popen[str]) -> None:
        with self._lock:
            self._procs.pop(proc.pid, None)

    def terminate_all(self, grace: float = 5.0) -> None:
        with self._lock:
            procs = list(self._procs.values())
        for proc in procs:
            terminate_process_group(proc, grace)


def terminate_process_group(proc: subprocess.Popen[str], grace: float = 5.0) -> None:
    if proc.poll() is not None:
        return
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, signal.SIGTERM)
    try:
        proc.wait(timeout=grace)
        return
    except subprocess.TimeoutExpired:
        pass
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=5)


def run_tracked_command(
    command: Sequence[str],
    *,
    timeout: float | None,
    stop_event: threading.Event | None = None,
    registry: ProcessRegistry | None = None,
) -> CommandResult:
    started = time.monotonic()
    try:
        proc = subprocess.Popen(
            list(command),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            start_new_session=True,
        )
    except OSError as exc:
        return CommandResult(
            returncode=127, stderr=str(exc), elapsed=time.monotonic() - started
        )
    if registry is not None:
        registry.register(proc)
    try:
        while True:
            try:
                stdout, stderr = proc.communicate(timeout=0.2)
                return CommandResult(
                    returncode=proc.returncode,
                    stdout=stdout or "",
                    stderr=stderr or "",
                    elapsed=time.monotonic() - started,
                )
            except subprocess.TimeoutExpired:
                elapsed = time.monotonic() - started
                if stop_event is not None and stop_event.is_set():
                    terminate_process_group(proc, grace=5.0)
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        proc.communicate(timeout=5)
                    return CommandResult(
                        returncode=proc.returncode
                        if proc.returncode is not None
                        else -15,
                        interrupted=True,
                        elapsed=time.monotonic() - started,
                    )
                if timeout is not None and elapsed >= timeout:
                    terminate_process_group(proc, grace=5.0)
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        proc.communicate(timeout=5)
                    return CommandResult(
                        returncode=proc.returncode
                        if proc.returncode is not None
                        else -15,
                        timed_out=True,
                        elapsed=time.monotonic() - started,
                    )
    finally:
        if registry is not None:
            registry.unregister(proc)
        if proc.poll() is None:
            terminate_process_group(proc, grace=1.0)


class MysqlClient:
    def __init__(
        self,
        host: str = "",
        port: str = "",
        user: str = "",
        password: str | None = None,
    ) -> None:
        self.mysql_bin = shutil.which("mysql") or "mysql"
        self.host = host
        self.port = port
        self.user = user
        self.password = password
        self.env = os.environ.copy()
        if password is not None:
            self.env["MYSQL_PWD"] = password

    def _base_command(self) -> list[str]:
        command = [self.mysql_bin, "-N", "-B", "--raw"]
        if self.host:
            command.extend(["-h", self.host])
        if self.port:
            command.extend(["-P", str(self.port)])
        if self.user:
            command.extend(["-u", self.user])
        return command

    def _run_simple(self, sql: str, timeout: int) -> tuple[int, str, str]:
        try:
            result = subprocess.run(
                self._base_command() + ["-e", sql],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                env=self.env,
                check=False,
            )
        except FileNotFoundError as exc:
            raise RuntimeError("找不到 mysql 客户端命令") from exc
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"mysql 命令超时 ({timeout}s)") from exc
        except OSError as exc:
            raise RuntimeError(f"执行 mysql 客户端失败: {exc}") from exc
        return result.returncode, result.stdout or "", result.stderr or ""

    def test_connection(self) -> str:
        rc, stdout, stderr = self._run_simple("SELECT VERSION();", timeout=15)
        if rc != 0:
            raise RuntimeError(
                f"MySQL 连接测试失败 rc={rc}: {sanitize_field(stderr or stdout)}"
            )
        lines = [line.strip() for line in stdout.splitlines() if line.strip()]
        return lines[-1] if lines else ""

    def list_databases(self) -> set[str]:
        rc, stdout, stderr = self._run_simple(
            "SELECT SCHEMA_NAME FROM information_schema.SCHEMATA;",
            timeout=MYSQL_COMMAND_TIMEOUT,
        )
        if rc != 0:
            raise RuntimeError(
                f"读取 MySQL 数据库列表失败: {sanitize_field(stderr or stdout)}"
            )
        return {line.strip() for line in stdout.splitlines() if line.strip()}

    @staticmethod
    def build_drop_sql(db_name: str) -> str:
        ident = db_name.replace("`", "``")
        literal = db_name.replace("\\", "\\\\").replace("'", "''")
        return (
            "SET SESSION lock_wait_timeout=30; "
            f"DROP DATABASE IF EXISTS `{ident}`; "
            "SELECT COUNT(*) FROM information_schema.SCHEMATA "
            f"WHERE SCHEMA_NAME='{literal}';"
        )

    def drop_database(
        self,
        db_name: str,
        *,
        stop_event: threading.Event | None = None,
        registry: ProcessRegistry | None = None,
        log_cb: Callable[[str], None] | None = None,
    ) -> tuple[bool, str]:
        sql = self.build_drop_sql(db_name)
        result = run_tracked_command(
            self._base_command() + ["-e", sql],
            timeout=DB_DROP_TIMEOUT,
            stop_event=stop_event,
            registry=registry,
        )
        if log_cb is not None:
            log_cb(
                f"命令[mysql drop] rc={result.returncode} elapsed={result.elapsed:.2f}s"
                f"{' interrupted=1' if result.interrupted else ''}"
                f"{' timeout=1' if result.timed_out else ''}"
            )
            if result.stdout.strip():
                for line in result.stdout.splitlines():
                    log_cb(f"mysql stdout: {line}")
            if result.stderr.strip():
                for line in result.stderr.splitlines():
                    log_cb(f"mysql stderr: {line}")
        if result.interrupted:
            raise InterruptedError("MySQL 删除数据库被中断")
        if result.timed_out:
            return False, f"mysql 执行超时 ({DB_DROP_TIMEOUT}s)"
        if result.returncode != 0:
            return (
                False,
                f"mysql rc={result.returncode}: {sanitize_field(result.stderr or result.stdout)}",
            )
        lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
        if not lines or lines[-1] != "0":
            return False, f"数据库仍存在: {db_name}"
        return True, "dropped"


class SiteLog:
    def __init__(self, path: Path, prefix: str, logger: Logger) -> None:
        self.path = path
        self.prefix = prefix
        self.logger = logger
        self._handle: Any | None = None
        self._stack = contextlib.ExitStack()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            handle = path.open("a", encoding="utf-8", newline="\n")
            self._handle = self._stack.enter_context(handle)
        except OSError as exc:
            self._stack.close()
            logger.warning(f"无法打开单站日志 {path}: {exc}")

    def line(self, message: str, *, echo: Any = None) -> None:
        full = f"[{timestamp()}] {self.prefix}{message}"
        if self._handle is not None:
            try:
                self._handle.write(full + "\n")
                self._handle.flush()
            except OSError:
                pass
        should_echo = echo is True or (echo is None and self.logger.verbose)
        if should_echo:
            self.logger.debug(f"{self.prefix}{message}")
        elif echo == "warn":
            self.logger.warning(f"{self.prefix}{message}")

    def output(self, label: str, text: str) -> None:
        for raw in (text or "").splitlines():
            self.line(f"{label}: {raw}", echo=True)

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self._stack.close()
        self._handle = None


def append_log_line(
    path: Path | str, prefix: str, message: str, logger: Logger
) -> None:
    log_path = Path(path)
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(f"[{timestamp()}] {prefix}{message}\n")
    except OSError as exc:
        logger.warning(f"无法追加单站日志 {log_path}: {exc}")


def sanitize_tsv_value(value: Any, limit: int = 500) -> str:
    text = str(value).replace("\t", " ").replace("\r", " ").replace("\n", " ")
    return text[:limit]


def write_result_row(results_dir: Path, domain: str, fields_list: Sequence[str]) -> str:
    row = "\t".join(sanitize_tsv_value(item) for item in fields_list)
    atomic_write_text(results_dir / f"{domain}.tsv", row + "\n")
    return row


def update_results_snapshot(
    results_file: Path, results_dir: Path, domains: Sequence[str]
) -> None:
    lines = [RESULT_HEADER]
    for domain in domains:
        row_file = results_dir / f"{domain}.tsv"
        if not row_file.is_file():
            continue
        try:
            content = row_file.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if content:
            lines.append(content.splitlines()[0])
    atomic_write_text(results_file, "\n".join(lines) + "\n")


@dataclass
class SiteOutcome:
    plan: SitePlan
    status: str
    stage: str = ""
    note: str = ""
    stages: dict[str, float] = field(default_factory=dict)
    stage_status: dict[str, str] = field(default_factory=dict)
    elapsed: float = 0.0
    log_file: str = ""
    started_at: str = ""
    task_index: int = 0
    task_total: int = 0
    worker_label: str = ""


class RunStats:
    def __init__(self, total: int) -> None:
        self.lock = threading.Lock()
        self.total = total
        self.success = 0
        self.failed = 0
        self.already_removed = 0
        self.not_found = 0
        self.interrupted = 0
        self.phase = "预检"
        self.phase_total = 0
        self.phase_completed = 0
        self.phase_started = time.monotonic()
        self.started_mono = time.monotonic()
        self.started_wall = time.time()
        self.active: dict[str, dict[str, Any]] = {}
        self.peak_active = 0
        self.recent_completions: deque[float] = deque()

    def set_phase(self, name: str, total: int) -> None:
        with self.lock:
            self.phase = name
            self.phase_total = total
            self.phase_completed = 0
            self.phase_started = time.monotonic()

    def bump_phase(self) -> None:
        with self.lock:
            self.phase_completed += 1

    def set_active(
        self,
        key: str,
        *,
        label: str,
        task_index: int,
        task_total: int,
        domain: str,
        stage: str,
    ) -> None:
        now = time.monotonic()
        with self.lock:
            self.active[key] = {
                "label": label,
                "task_index": task_index,
                "task_total": task_total,
                "domain": domain,
                "stage": stage,
                "stage_started": now,
                "started": now,
                "last_heartbeat": now,
            }
            self.peak_active = max(self.peak_active, len(self.active))

    def update_stage(self, key: str, stage: str) -> None:
        now = time.monotonic()
        with self.lock:
            item = self.active.get(key)
            if item is None:
                return
            item["stage"] = stage
            item["stage_started"] = now
            item["last_heartbeat"] = now

    def clear_active(self, key: str) -> None:
        with self.lock:
            self.active.pop(key, None)

    def record_result(self, status: str, *, count_rate: bool = True) -> None:
        with self.lock:
            if status == "success":
                self.success += 1
            elif status == "failed":
                self.failed += 1
            elif status == "interrupted":
                self.interrupted += 1
            elif status == "already_removed":
                self.already_removed += 1
                count_rate = False
            elif status == "not_found":
                self.not_found += 1
                count_rate = False
            if count_rate:
                now = time.time()
                self.recent_completions.append(now)
                while (
                    self.recent_completions and now - self.recent_completions[0] > 300
                ):
                    self.recent_completions.popleft()

    def reclassify(self, old_status: str, new_status: str) -> None:
        with self.lock:
            if old_status == "success":
                self.success = max(0, self.success - 1)
            elif old_status == "failed":
                self.failed = max(0, self.failed - 1)
            elif old_status == "interrupted":
                self.interrupted = max(0, self.interrupted - 1)
            if new_status == "success":
                self.success += 1
            elif new_status == "failed":
                self.failed += 1
            elif new_status == "interrupted":
                self.interrupted += 1

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "total": self.total,
                "success": self.success,
                "failed": self.failed,
                "already_removed": self.already_removed,
                "not_found": self.not_found,
                "interrupted": self.interrupted,
                "phase": self.phase,
                "phase_total": self.phase_total,
                "phase_completed": self.phase_completed,
                "phase_started": self.phase_started,
                "started_mono": self.started_mono,
                "started_wall": self.started_wall,
                "active_count": len(self.active),
                "peak_active": self.peak_active,
                "recent_completions": list(self.recent_completions),
            }

    def take_heartbeats(self, now: float, interval: float) -> list[dict[str, Any]]:
        with self.lock:
            result: list[dict[str, Any]] = []
            for item in self.active.values():
                if now - float(item["last_heartbeat"]) >= interval:
                    item["last_heartbeat"] = now
                    result.append(dict(item))
            return result


class ProgressReporter:
    def __init__(
        self,
        stats: RunStats,
        logger: Logger,
        *,
        progress_interval: int,
        heartbeat_interval: int,
        quiet: bool,
    ) -> None:
        self.stats = stats
        self.logger = logger
        self.progress_interval = max(1, progress_interval)
        self.heartbeat_interval = max(1, heartbeat_interval)
        self.quiet = quiet
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=3)

    def _run(self) -> None:
        last_progress = time.monotonic()
        while not self._stop.wait(1.0):
            now = time.monotonic()
            if not self.quiet and now - last_progress >= self.progress_interval:
                self.logger.info(build_progress_line(self.stats.snapshot(), now))
                last_progress = now
            if not self.quiet:
                for item in self.stats.take_heartbeats(
                    now, float(self.heartbeat_interval)
                ):
                    self.logger.info(
                        f"[心跳] {item['label']} 任务={item['task_index']}/{item['task_total']} "
                        f"domain={item['domain']} 阶段={item['stage']} "
                        f"阶段已用={now - float(item['stage_started']):.0f}s "
                        f"任务已用={now - float(item['started']):.0f}s"
                    )


def build_progress_line(snapshot: dict[str, Any], now: float) -> str:
    total = max(1, int(snapshot["total"]))
    success = int(snapshot["success"])
    failed = int(snapshot["failed"])
    already_removed = int(snapshot["already_removed"])
    not_found = int(snapshot["not_found"])
    interrupted = int(snapshot["interrupted"])
    skipped = already_removed + not_found
    completed = success + failed + already_removed + not_found + interrupted
    remaining = max(0, total - completed)
    phase_total = int(snapshot["phase_total"])
    phase_completed = int(snapshot["phase_completed"])
    pct = (phase_completed * 100.0 / phase_total) if phase_total else 0.0
    recent: list[float] = snapshot["recent_completions"]
    rate = 0.0
    if recent:
        window = (
            max(1.0, now - float(recent[0]))
            if len(recent) >= 2
            else max(1.0, now - float(snapshot["started_mono"]))
        )
        rate = len(recent) * 60.0 / window
    elif completed > 0:
        rate = completed * 60.0 / max(1.0, now - float(snapshot["started_mono"]))
    if remaining == 0:
        eta_text = "0s"
    elif completed >= 5 and rate > 0:
        eta_seconds = remaining * 60.0 / rate
        eta_text = f"约{format_duration(eta_seconds)}"
    else:
        eta_text = "未知(样本不足)"
    return (
        f"[进度] 阶段={snapshot['phase']} 本阶段={phase_completed}/{phase_total} ({pct:.1f}%) "
        f"成功={success} 失败={failed} 跳过={skipped}(已完成={already_removed},不存在={not_found}) "
        f"中断={interrupted} 活动={snapshot['active_count']} 速率={rate:.2f}站/min 预计剩余={eta_text}"
    )


@contextlib.contextmanager
def single_writer_lock(state_dir: Path, run_id: str, logger: Logger) -> Iterator[None]:
    state_dir.mkdir(parents=True, exist_ok=True)
    lock_path = state_dir / ".remove_wp_sites.lock"
    with open(lock_path, "a+", encoding="utf-8") as handle:
        try:
            handle.seek(0)
            previous = handle.read().strip()
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                holder = f"；持有者: {sanitize_field(previous)}" if previous else ""
                raise RuntimeError(
                    f"状态目录已有活动移除进程（锁文件: {lock_path}{holder}）"
                ) from exc
            handle.seek(0)
            handle.truncate()
            handle.write(
                f"run_id={run_id}\npid={os.getpid()}\nstarted_at={timestamp()}\n"
            )
            handle.flush()
            logger.info(f"已获取状态目录单写者锁: {lock_path}")
            yield
        finally:
            with contextlib.suppress(OSError):
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def remove_site_directory(
    site_path: Path,
    *,
    stop_event: threading.Event,
    registry: ProcessRegistry,
    log: SiteLog,
    on_stage: Callable[[str], None] | None = None,
    chattr_timeout: float = CHATTR_TIMEOUT,
    rm_timeout: float = RM_TIMEOUT,
) -> str:
    if not os.path.lexists(str(site_path)):
        return "absent"
    if os.path.islink(str(site_path)):
        raise RuntimeError(f"site_path_is_symlink:{site_path}")
    if stop_event.is_set():
        raise InterruptedError("删除站点目录前收到中断")
    if on_stage is not None:
        on_stage("files:chattr")
    chattr_bin = shutil.which("chattr")
    if chattr_bin:
        log.line(f"执行 chattr -R -ia -- {site_path}")
        result = run_tracked_command(
            [chattr_bin, "-R", "-ia", "--", str(site_path)],
            timeout=chattr_timeout,
            stop_event=stop_event,
            registry=registry,
        )
        if result.interrupted:
            raise InterruptedError("chattr 被中断")
        if result.stdout.strip():
            log.output("chattr stdout", result.stdout)
        if result.stderr.strip():
            log.output("chattr stderr", result.stderr)
        if result.timed_out:
            raise RuntimeError(f"chattr_timeout:{site_path}")
        if result.returncode != 0:
            log.line(f"chattr 返回 rc={result.returncode}，继续尝试 rm", echo="warn")
    else:
        log.line("未找到 chattr，跳过不可变属性处理", echo="warn")
    if stop_event.is_set():
        raise InterruptedError("执行 rm 前收到中断")
    if on_stage is not None:
        on_stage("files:rm")
    log.line(f"执行 rm -rf -- {site_path}")
    result = run_tracked_command(
        ["rm", "-rf", "--", str(site_path)],
        timeout=rm_timeout,
        stop_event=stop_event,
        registry=registry,
    )
    if result.interrupted:
        raise InterruptedError("rm 被中断")
    if result.stdout.strip():
        log.output("rm stdout", result.stdout)
    if result.stderr.strip():
        log.output("rm stderr", result.stderr)
    if result.timed_out:
        raise RuntimeError(f"rm_timeout:{site_path}")
    if result.returncode != 0:
        raise RuntimeError(
            f"rm_failed rc={result.returncode}: {sanitize_field(result.stderr or result.stdout)}"
        )
    if os.path.lexists(str(site_path)):
        raise RuntimeError(f"site_dir_still_exists:{site_path}")
    return "removed"


class RemovalRun:
    def __init__(
        self,
        *,
        plans: Sequence[SitePlan],
        input_path: Path,
        project_roots: Sequence[Path],
        paths: SystemPaths,
        create_state_dirs: Sequence[Path],
        backend: Any,
        db_client: Any,
        logger: Logger,
        args: argparse.Namespace,
        state_dir: Path,
        log_dir: Path,
        results_dir: Path,
        results_file: Path,
        run_id: str,
        stop_event: threading.Event,
        registry: ProcessRegistry,
    ) -> None:
        self.plans = list(plans)
        self.input_path = input_path
        self.project_roots = list(project_roots)
        self.paths = paths
        self.create_state_dirs = list(create_state_dirs)
        self.backend = backend
        self.db_client = db_client
        self.logger = logger
        self.args = args
        self.state_dir = state_dir
        self.log_dir = log_dir
        self.results_dir = results_dir
        self.results_file = results_file
        self.run_id = run_id
        self.stop_event = stop_event
        self.registry = registry
        self.stats = RunStats(len(self.plans))
        self.reporter = ProgressReporter(
            self.stats,
            logger,
            progress_interval=args.progress_interval,
            heartbeat_interval=args.heartbeat_interval,
            quiet=args.quiet,
        )
        self.result_rows: dict[str, str] = {}
        self.failed_items: list[tuple[SitePlan, str, str]] = []
        self.interrupted_items: list[tuple[SitePlan, str, str]] = []
        self.reload_status = "skipped"
        self.panel_elapsed = 0.0
        self.cleanup_elapsed = 0.0
        self.panel_changed = False
        self.started_at_by_domain: dict[str, str] = {}

    def log_path_for(self, domain: str) -> Path:
        return self.log_dir / f"{domain}.log"

    def _update_snapshot(self) -> None:
        try:
            update_results_snapshot(
                self.results_file,
                self.results_dir,
                [plan.domain for plan in self.plans],
            )
        except OSError as exc:
            self.logger.warning(f"重建最终结果清单失败: {exc}")

    def _write_running_state(
        self,
        plan: SitePlan,
        *,
        stage: str,
        started_at: str,
        preserve_started: bool = False,
    ) -> None:
        previous = plan.state
        started = started_at
        if preserve_started:
            preserved = self.started_at_by_domain.get(plan.domain)
            if not preserved and previous is not None and previous.started_at:
                preserved = previous.started_at
            if preserved:
                started = preserved
                self.started_at_by_domain[plan.domain] = preserved
            else:
                self.started_at_by_domain[plan.domain] = started_at
        else:
            self.started_at_by_domain[plan.domain] = started_at
        state = SiteState(
            domain=plan.domain,
            owner=plan.owner,
            site_path=str(plan.site_path) if plan.site_path is not None else "",
            db_name=plan.db_name,
            panel_site_id=plan.panel_site_id,
            status="running",
            stage=stage,
            note="",
            run_id=self.run_id,
            started_at=started,
            updated_at=timestamp(),
            log_file=str(self.log_path_for(plan.domain)),
            result_file=str(self.results_dir / f"{plan.domain}.tsv"),
        )
        try:
            write_state_file(self.state_dir, state)
        except OSError as exc:
            self.logger.warning(f"写入运行状态失败: domain={plan.domain} err={exc}")

    def _persist_site_result(
        self,
        plan: SitePlan,
        *,
        status: str,
        note: str,
        elapsed: float,
        log_file: str,
        started_at: str,
        stage: str,
        write_state: bool,
    ) -> tuple[str, str]:
        result_file = self.results_dir / f"{plan.domain}.tsv"
        row_fields = [
            plan.domain,
            plan.owner,
            str(plan.site_path) if plan.site_path is not None else "",
            plan.db_name,
            plan.panel_site_id,
            status,
            sanitize_field(note),
            f"{elapsed:.2f}",
            log_file,
            str(result_file),
        ]
        try:
            row = write_result_row(self.results_dir, plan.domain, row_fields)
            self.result_rows[plan.domain] = row
            if write_state:
                state = SiteState(
                    domain=plan.domain,
                    owner=plan.owner,
                    site_path=str(plan.site_path) if plan.site_path is not None else "",
                    db_name=plan.db_name,
                    panel_site_id=plan.panel_site_id,
                    status=status,
                    stage=stage,
                    note=sanitize_field(note),
                    run_id=self.run_id,
                    started_at=started_at
                    or self.started_at_by_domain.get(plan.domain, timestamp()),
                    updated_at=timestamp(),
                    finished_at=timestamp(),
                    log_file=log_file,
                    result_file=str(result_file),
                )
                write_state_file(self.state_dir, state)
            self._update_snapshot()
            return status, ""
        except OSError as exc:
            error_text = f"写入结果或状态失败: {exc}"
            self.logger.warning(f"domain={plan.domain} {error_text}")
            return "failed", error_text

    def _record_skip(self, plan: SitePlan, status_kind: str) -> None:
        note = "already_removed" if status_kind == "already_removed" else "not_found"
        log_file = ""
        _final_status, error = self._persist_site_result(
            plan,
            status="skipped",
            note=note,
            elapsed=0.0,
            log_file=log_file,
            started_at=timestamp(),
            stage="skipped",
            write_state=False,
        )
        if error:
            plan.note = error
        self.stats.record_result(status_kind, count_rate=False)

    def _finalize_outcome(
        self, outcome: SiteOutcome, *, write_state: bool = True
    ) -> None:
        plan = outcome.plan
        status = outcome.status
        note = outcome.note
        log_file = outcome.log_file or str(self.log_path_for(plan.domain))
        _final_status, error = self._persist_site_result(
            plan,
            status=status,
            note=note,
            elapsed=outcome.elapsed,
            log_file=log_file,
            started_at=outcome.started_at,
            stage=outcome.stage or "verify",
            write_state=write_state,
        )
        if error:
            note = f"{note}; {error}" if note else error
            status = "failed"
        self.stats.record_result(status)
        if status == "failed":
            self.failed_items.append((plan, sanitize_field(note), log_file))
            self.logger.warning(
                f"[任务 {outcome.task_index}/{outcome.task_total}]"
                f"{('[' + outcome.worker_label + ']') if outcome.worker_label else ''} "
                f"失败: domain={plan.domain} elapsed={outcome.elapsed:.1f}s "
                f"note={sanitize_field(note)} log={log_file}"
            )
        elif status == "interrupted":
            self.interrupted_items.append((plan, sanitize_field(note), log_file))
            self.logger.warning(
                f"[任务 {outcome.task_index}/{outcome.task_total}]"
                f"{('[' + outcome.worker_label + ']') if outcome.worker_label else ''} "
                f"中断: domain={plan.domain} elapsed={outcome.elapsed:.1f}s log={log_file}"
            )
        else:
            stage_text = ",".join(
                f"{key}={value:.2f}s" for key, value in sorted(outcome.stages.items())
            )
            self.logger.info(
                f"[任务 {outcome.task_index}/{outcome.task_total}]"
                f"{('[' + outcome.worker_label + ']') if outcome.worker_label else ''} "
                f"成功: domain={plan.domain} elapsed={outcome.elapsed:.1f}s"
                f"{(' ' + stage_text) if stage_text else ''}"
            )

    def _clean_config_phase1(
        self, plan: SitePlan, task_index: int, task_total: int
    ) -> tuple[bool, str, bool]:
        removed, errors = cleanup_residual_set(
            plan.domain,
            self.paths,
            self.create_state_dirs,
            include_config=True,
            include_post=False,
        )
        changed = bool(removed)
        if errors:
            return False, "config_cleanup_failed: " + "; ".join(errors[:3]), changed
        if plan.panel_db_record and plan.db_name:
            ok, msg = self.backend.delete_database_record(plan.db_name)
            if not ok:
                return False, f"panel_database_record_cleanup_failed: {msg}", changed
        if removed:
            append_log_line(
                self.log_path_for(plan.domain),
                f"[任务 {task_index}/{task_total}] domain={plan.domain} ",
                f"阶段[config] 已删除残留配置 {len(removed)} 项",
                self.logger,
            )
        return True, "", changed

    def _reload_webserver(self) -> tuple[bool, str]:
        ok, output = self.backend.check_nginx_config()
        if not ok:
            return False, f"nginx -t 失败: {sanitize_field(output)}"
        ok, output = self.backend.reload_webserver()
        if not ok:
            return False, f"Web 服务重载失败: {sanitize_field(output)}"
        return True, sanitize_field(output)

    def _cleanup_site_worker(
        self,
        plan: SitePlan,
        task_index: int,
        task_total: int,
        worker_index: int,
        worker_total: int,
    ) -> SiteOutcome:
        started_wall = time.time()
        started_at = timestamp()
        worker_label = f"worker {worker_index}/{worker_total}"
        prefix = (
            f"[{worker_label}][任务 {task_index}/{task_total}] domain={plan.domain} "
        )
        log = SiteLog(self.log_path_for(plan.domain), prefix, self.logger)
        key = f"worker:{worker_index}"
        stages: dict[str, float] = {}
        stage_status: dict[str, str] = {}
        status = "success"
        note = "removed"
        current_stage = "files"
        try:
            self._write_running_state(
                plan, stage="cleanup", started_at=started_at, preserve_started=True
            )
            if self.stop_event.is_set():
                raise InterruptedError("开始清理前收到中断")
            self.stats.set_active(
                key,
                label=worker_label,
                task_index=task_index,
                task_total=task_total,
                domain=plan.domain,
                stage="files",
            )

            stage_started = time.monotonic()
            log.line("阶段[files] 开始")
            if plan.site_path is not None:
                if not self._validate_plan_site_path(plan):
                    raise RuntimeError(
                        f"site_path_outside_allowed_layout:{plan.site_path}"
                    )
                stage_status["files"] = remove_site_directory(
                    plan.site_path,
                    stop_event=self.stop_event,
                    registry=self.registry,
                    log=log,
                    on_stage=lambda stage: self.stats.update_stage(key, stage),
                )
            else:
                stage_status["files"] = "not_applicable"
            stages["files"] = time.monotonic() - stage_started
            log.line(
                f"阶段[files] 完成 status={stage_status['files']} elapsed={stages['files']:.2f}s"
            )
            if self.stop_event.is_set():
                raise InterruptedError("数据库清理前收到中断")

            current_stage = "database"
            self.stats.update_stage(key, "database")
            stage_started = time.monotonic()
            log.line("阶段[database] 开始")
            if plan.db_name:
                if plan.db_exists:
                    ok, msg = self.db_client.drop_database(
                        plan.db_name,
                        stop_event=self.stop_event,
                        registry=self.registry,
                        log_cb=log.line,
                    )
                    log.line(
                        f"DROP DATABASE {plan.db_name}: ok={ok} msg={sanitize_field(msg)}"
                    )
                    if not ok:
                        raise RuntimeError(f"database_drop_failed: {msg}")
                    stage_status["database"] = "dropped"
                else:
                    stage_status["database"] = "absent"
            else:
                stage_status["database"] = "not_applicable"
            stages["database"] = time.monotonic() - stage_started
            log.line(
                f"阶段[database] 完成 status={stage_status['database']} "
                f"elapsed={stages['database']:.2f}s"
            )
            if self.stop_event.is_set():
                raise InterruptedError("残留清理前收到中断")

            current_stage = "residual"
            self.stats.update_stage(key, "residual")
            stage_started = time.monotonic()
            log.line("阶段[residual] 开始")
            removed, errors = cleanup_residual_set(
                plan.domain,
                self.paths,
                self.create_state_dirs,
                include_config=True,
                include_post=True,
            )
            for path in removed:
                log.line(f"已删除残留: {path}")
            for error in errors:
                log.line(f"残留删除失败: {error}", echo="warn")
            if errors:
                raise RuntimeError("residual_cleanup_failed: " + "; ".join(errors[:3]))
            stage_status["residual"] = "cleaned" if removed else "absent"
            stages["residual"] = time.monotonic() - stage_started
            log.line(
                f"阶段[residual] 完成 status={stage_status['residual']} "
                f"elapsed={stages['residual']:.2f}s"
            )
            if self.stop_event.is_set():
                raise InterruptedError("校验前收到中断")

            current_stage = "verify"
            self.stats.update_stage(key, "verify")
            stage_started = time.monotonic()
            log.line("阶段[verify] 开始")
            issues: list[str] = []
            if plan.site_path is not None and os.path.lexists(str(plan.site_path)):
                issues.append(f"site_dir_still_exists:{plan.site_path}")
            issues.extend(
                verify_residual_absent(plan.domain, self.paths, self.create_state_dirs)
            )
            if issues:
                raise RuntimeError("verification_failed: " + "; ".join(issues[:3]))
            stage_status["verify"] = "ok"
            stages["verify"] = time.monotonic() - stage_started
            log.line(f"阶段[verify] 通过 elapsed={stages['verify']:.2f}s")
        except InterruptedError as exc:
            status = "interrupted"
            note = sanitize_field(exc) or "interrupted"
            log.line(f"中断: {note}", echo="warn")
        except Exception as exc:  # noqa: BLE001 - report per-site errors
            status = "failed"
            note = sanitize_field(exc)
            log.line(f"失败: {note}", echo="warn")
        finally:
            self.stats.clear_active(key)
            log.close()
        elapsed = max(0.0, time.time() - started_wall)
        return SiteOutcome(
            plan=plan,
            status=status,
            stage=current_stage,
            note=note,
            stages=stages,
            stage_status=stage_status,
            elapsed=elapsed,
            log_file=str(self.log_path_for(plan.domain)),
            started_at=self.started_at_by_domain.get(plan.domain, started_at),
            task_index=task_index,
            task_total=task_total,
            worker_label=worker_label,
        )

    def _validate_plan_site_path(self, plan: SitePlan) -> bool:
        if plan.site_path is None:
            return True
        return validate_state_site_path(
            plan.site_path, plan.domain, self.project_roots, plan.owner
        )

    def _worker_loop(
        self,
        worker_index: int,
        worker_total: int,
        task_queue: queue.Queue[tuple[int, int, SitePlan]],
        result_queue: queue.Queue[SiteOutcome],
    ) -> None:
        worker_started = time.monotonic()
        processed = 0
        failed = 0
        self.logger.info(f"[worker {worker_index}/{worker_total}] 启动")
        try:
            while not self.stop_event.is_set():
                try:
                    task_index, task_total, plan = task_queue.get_nowait()
                except queue.Empty:
                    break
                outcome = self._cleanup_site_worker(
                    plan, task_index, task_total, worker_index, worker_total
                )
                result_queue.put(outcome)
                processed += 1
                if outcome.status != "success":
                    failed += 1
                task_queue.task_done()
        except Exception as exc:  # noqa: BLE001 - keep worker failures observable
            self.logger.warning(
                f"[worker {worker_index}/{worker_total}] 异常退出: {sanitize_field(exc)}"
            )
        finally:
            self.logger.info(
                f"[worker {worker_index}/{worker_total}] 结束 tasks={processed} "
                f"failed={failed} elapsed={time.monotonic() - worker_started:.1f}s"
            )

    def _final_verify(self, outcomes: Sequence[SiteOutcome]) -> None:
        success_outcomes = [item for item in outcomes if item.status == "success"]
        if not success_outcomes:
            return
        remaining_dbs: set[str] | None = None
        panel_names: set[str] | None = None
        panel_db_names: set[str] | None = None
        try:
            remaining_dbs = self.db_client.list_databases()
        except Exception as exc:  # noqa: BLE001 - verification failure is reported as failure
            self.logger.warning(f"最终校验读取数据库列表失败: {sanitize_field(exc)}")
        try:
            panel_names = {
                str(row.get("name", "")).strip().lower()
                for row in self.backend.list_sites()
                if str(row.get("name", "")).strip()
            }
        except Exception as exc:  # noqa: BLE001 - verification failure is reported as failure
            self.logger.warning(f"最终校验读取面板站点失败: {sanitize_field(exc)}")
        try:
            panel_db_names = {
                str(row.get("name", "")).strip()
                for row in self.backend.list_database_records()
                if str(row.get("name", "")).strip()
            }
        except Exception as exc:  # noqa: BLE001 - verification failure is reported as failure
            self.logger.warning(
                f"最终校验读取面板数据库记录失败: {sanitize_field(exc)}"
            )

        for outcome in success_outcomes:
            plan = outcome.plan
            issues: list[str] = []
            if plan.db_name:
                if remaining_dbs is None:
                    issues.append("database_verify_unavailable")
                elif plan.db_name in remaining_dbs:
                    issues.append(f"database_still_exists:{plan.db_name}")
            if panel_names is None:
                issues.append("panel_verify_unavailable")
            elif plan.domain in panel_names:
                issues.append("panel_site_still_exists")
            if plan.db_name:
                if panel_db_names is None:
                    issues.append("panel_database_verify_unavailable")
                elif plan.db_name in panel_db_names:
                    issues.append(f"panel_database_record_still_exists:{plan.db_name}")
            if plan.site_path is not None and os.path.lexists(str(plan.site_path)):
                issues.append(f"site_dir_still_exists:{plan.site_path}")
            issues.extend(
                verify_residual_absent(plan.domain, self.paths, self.create_state_dirs)
            )
            if not issues:
                continue
            note = "final_verification_failed: " + "; ".join(issues[:3])
            log_file = outcome.log_file or str(self.log_path_for(plan.domain))
            append_log_line(
                log_file,
                f"[任务 {outcome.task_index}/{outcome.task_total}] domain={plan.domain} ",
                note,
                self.logger,
            )
            final_status, error = self._persist_site_result(
                plan,
                status="failed",
                note=note,
                elapsed=outcome.elapsed,
                log_file=log_file,
                started_at=outcome.started_at,
                stage="verify",
                write_state=True,
            )
            if error:
                note = f"{note}; {error}"
            self.stats.reclassify("success", final_status)
            self.failed_items.append((plan, sanitize_field(note), log_file))
            self.logger.warning(
                f"[任务 {outcome.task_index}/{outcome.task_total}] 最终校验失败: "
                f"domain={plan.domain} note={sanitize_field(note)} log={log_file}"
            )
        self._update_snapshot()

    def run(self) -> int:
        pending = [plan for plan in self.plans if plan.action == "remove"]
        for plan in self.plans:
            if plan.action == "skip_done":
                self._record_skip(plan, "already_removed")
            elif plan.action == "skip_not_found":
                self._record_skip(plan, "not_found")

        self.reporter.start()
        try:
            if not pending:
                self._update_snapshot()
                return self._print_summary(interrupted_code=0)
            return self._run_pending(pending)
        finally:
            self.reporter.stop()

    def _run_pending(self, pending: Sequence[SitePlan]) -> int:
        panel_phase_started = time.monotonic()
        self.stats.set_phase("面板清理", len(pending))
        panel_results: dict[str, tuple[bool, str]] = {}
        panel_task_total = len(pending)
        pending_index = {
            plan.domain: index for index, plan in enumerate(pending, start=1)
        }
        for task_index, plan in enumerate(pending, start=1):
            if self.stop_event.is_set():
                break
            started_at = timestamp()
            self._write_running_state(plan, stage="panel", started_at=started_at)
            log = SiteLog(
                self.log_path_for(plan.domain),
                f"[任务 {task_index}/{panel_task_total}] domain={plan.domain} ",
                self.logger,
            )
            key = f"panel:{plan.domain}"
            try:
                if plan.panel_site_id:
                    self.stats.set_active(
                        key,
                        label=f"任务 {task_index}/{panel_task_total}",
                        task_index=task_index,
                        task_total=panel_task_total,
                        domain=plan.domain,
                        stage="panel:delete_site",
                    )
                    log.line(
                        f"开始 panelSite.DeleteSite site_id={plan.panel_site_id} "
                        f"name={plan.panel_site_name}"
                    )
                    ok, msg = self.backend.delete_site(
                        plan.panel_site_id, plan.panel_site_name
                    )
                    log.line(f"DeleteSite 返回 ok={ok} msg={sanitize_field(msg)}")
                    panel_results[plan.domain] = (ok, msg)
                    self.stats.clear_active(key)
                else:
                    panel_results[plan.domain] = (True, "panel_absent")
                    log.line("面板站点不存在，跳过面板删除")
            except Exception as exc:  # noqa: BLE001 - report per-site panel errors
                self.stats.clear_active(key)
                panel_results[plan.domain] = (False, sanitize_field(exc))
                log.line(f"DeleteSite 异常: {sanitize_field(exc)}", echo="warn")
            finally:
                self.stats.clear_active(key)
                log.close()

        refreshed_names: set[str] | None = None
        try:
            refreshed_names = {
                str(row.get("name", "")).strip().lower()
                for row in self.backend.list_sites()
                if str(row.get("name", "")).strip()
            }
        except Exception as exc:  # noqa: BLE001 - verification failure is reported as failure
            self.logger.warning(f"刷新面板站点列表失败: {sanitize_field(exc)}")
        panel_ok: dict[str, tuple[bool, str]] = {}
        self.panel_changed = False
        for plan in pending:
            if plan.domain not in panel_results:
                continue
            initial_ok, msg = panel_results[plan.domain]
            if plan.panel_site_id:
                if refreshed_names is None:
                    panel_ok[plan.domain] = (
                        initial_ok,
                        msg if not initial_ok else "panel_verify_unavailable",
                    )
                else:
                    still_present = plan.domain in refreshed_names
                    if not still_present:
                        panel_ok[plan.domain] = (
                            True,
                            "deleted" if initial_ok else "already_absent",
                        )
                    elif initial_ok:
                        panel_ok[plan.domain] = (False, "panel_site_still_exists")
                    else:
                        panel_ok[plan.domain] = (False, f"panel_delete_failed: {msg}")
                if initial_ok:
                    self.panel_changed = True
            else:
                if refreshed_names is not None and plan.domain in refreshed_names:
                    panel_ok[plan.domain] = (False, "panel_site_appeared_during_run")
                else:
                    panel_ok[plan.domain] = (True, "panel_absent")

        ready: list[SitePlan] = []
        interrupted_after_panel: list[SitePlan] = []
        for task_index, plan in enumerate(pending, start=1):
            if plan.domain not in panel_results:
                break
            ok, note = panel_ok.get(plan.domain, (False, "panel_stage_missing"))
            if not ok:
                outcome = SiteOutcome(
                    plan=plan,
                    status="failed",
                    stage="panel",
                    note=note,
                    elapsed=0.0,
                    log_file=str(self.log_path_for(plan.domain)),
                    started_at=self.started_at_by_domain.get(plan.domain, timestamp()),
                    task_index=task_index,
                    task_total=panel_task_total,
                )
                append_log_line(
                    self.log_path_for(plan.domain),
                    f"[任务 {task_index}/{panel_task_total}] domain={plan.domain} ",
                    f"面板清理失败: {note}",
                    self.logger,
                )
                self._finalize_outcome(outcome)
                self.stats.bump_phase()
                continue
            if self.stop_event.is_set():
                interrupted_after_panel.append(plan)
                continue
            config_ok, config_note, config_changed = self._clean_config_phase1(
                plan, task_index, panel_task_total
            )
            if config_changed:
                self.panel_changed = True
            if not config_ok:
                outcome = SiteOutcome(
                    plan=plan,
                    status="failed",
                    stage="config",
                    note=config_note,
                    elapsed=0.0,
                    log_file=str(self.log_path_for(plan.domain)),
                    started_at=self.started_at_by_domain.get(plan.domain, timestamp()),
                    task_index=task_index,
                    task_total=panel_task_total,
                )
                append_log_line(
                    self.log_path_for(plan.domain),
                    f"[任务 {task_index}/{panel_task_total}] domain={plan.domain} ",
                    f"配置残留清理失败: {config_note}",
                    self.logger,
                )
                self._finalize_outcome(outcome)
                self.stats.bump_phase()
                continue
            self.logger.info(
                f"[任务 {task_index}/{panel_task_total}] 面板/配置清理完成: "
                f"domain={plan.domain} site_id={plan.panel_site_id or '-'} "
                f"panel={note} config_removed={config_changed}"
            )
            append_log_line(
                self.log_path_for(plan.domain),
                f"[任务 {task_index}/{panel_task_total}] domain={plan.domain} ",
                f"面板/配置清理完成 panel={note} config_changed={int(config_changed)}",
                self.logger,
            )
            self.stats.bump_phase()
            ready.append(plan)
        self.panel_elapsed = time.monotonic() - panel_phase_started

        need_reload = bool(ready or interrupted_after_panel or self.panel_changed)
        reload_error = ""
        if need_reload:
            self.stats.set_phase("Web 服务重载", 1)
            ok, output = self._reload_webserver()
            if ok:
                self.reload_status = "ok"
                self.logger.info(
                    f"nginx -t 与服务重载完成{(': ' + output) if output and self.logger.verbose else ''}"
                )
            else:
                self.reload_status = "failed"
                reload_error = output
                self.logger.warning(f"Web 服务重载失败: {output}")
            self.stats.bump_phase()
        else:
            self.reload_status = "skipped"

        if self.stop_event.is_set():
            for plan in ready + interrupted_after_panel:
                task_index = pending_index[plan.domain]
                outcome = SiteOutcome(
                    plan=plan,
                    status="interrupted",
                    stage="panel_done",
                    note="interrupted_after_panel_cleanup",
                    elapsed=0.0,
                    log_file=str(self.log_path_for(plan.domain)),
                    started_at=self.started_at_by_domain.get(plan.domain, timestamp()),
                    task_index=task_index,
                    task_total=panel_task_total,
                )
                append_log_line(
                    self.log_path_for(plan.domain),
                    f"[任务 {task_index}/{panel_task_total}] domain={plan.domain} ",
                    "中断: 已完成面板清理，未开始文件/数据库清理",
                    self.logger,
                )
                self._finalize_outcome(outcome)
            return self._print_summary(
                interrupted_code=128 + STOP_SIGNAL if STOP_SIGNAL else 130
            )

        if reload_error:
            for plan in ready + interrupted_after_panel:
                task_index = pending_index[plan.domain]
                outcome = SiteOutcome(
                    plan=plan,
                    status="failed",
                    stage="reload",
                    note=f"webserver_reload_failed: {reload_error}",
                    elapsed=0.0,
                    log_file=str(self.log_path_for(plan.domain)),
                    started_at=self.started_at_by_domain.get(plan.domain, timestamp()),
                    task_index=task_index,
                    task_total=panel_task_total,
                )
                append_log_line(
                    self.log_path_for(plan.domain),
                    f"[任务 {task_index}/{panel_task_total}] domain={plan.domain} ",
                    f"Web 服务重载失败，未开始文件/数据库清理: {reload_error}",
                    self.logger,
                )
                self._finalize_outcome(outcome)
            return self._print_summary(interrupted_code=0)

        if not ready:
            return self._print_summary(interrupted_code=0)

        cleanup_phase_started = time.monotonic()
        cleanup_total = len(ready)
        self.stats.set_phase("并行清理", cleanup_total)
        task_queue: queue.Queue[tuple[int, int, SitePlan]] = queue.Queue()
        result_queue: queue.Queue[SiteOutcome] = queue.Queue()
        for task_index, plan in enumerate(ready, start=1):
            task_queue.put((task_index, cleanup_total, plan))
        worker_total = min(self.args.jobs, cleanup_total)
        self.logger.info(
            f"[启动] 并行清理阶段: 待处理={cleanup_total} worker={worker_total}/{self.args.jobs} "
            f"(jobs={self.args.jobs})"
        )
        threads: list[threading.Thread] = []
        for worker_index in range(1, worker_total + 1):
            thread = threading.Thread(
                target=self._worker_loop,
                args=(worker_index, worker_total, task_queue, result_queue),
                name=f"remove-wp-sites-worker-{worker_index}",
            )
            thread.start()
            threads.append(thread)

        outcomes: list[SiteOutcome] = []
        while True:
            try:
                outcome = result_queue.get(timeout=0.2)
            except queue.Empty:
                if (
                    all(not thread.is_alive() for thread in threads)
                    and result_queue.empty()
                ):
                    break
                continue
            outcomes.append(outcome)
            self._finalize_outcome(outcome)
            self.stats.bump_phase()
        for thread in threads:
            thread.join(timeout=1.0)
        self.cleanup_elapsed = time.monotonic() - cleanup_phase_started

        if self.stop_event.is_set():
            self._update_snapshot()
            return self._print_summary(
                interrupted_code=128 + STOP_SIGNAL if STOP_SIGNAL else 130
            )

        self.stats.set_phase("最终校验", 1)
        self._final_verify(outcomes)
        self.stats.bump_phase()
        self._update_snapshot()
        return self._print_summary(interrupted_code=0)

    def _print_summary(self, *, interrupted_code: int) -> int:
        snapshot = self.stats.snapshot()
        success = int(snapshot["success"])
        failed = int(snapshot["failed"])
        interrupted = int(snapshot["interrupted"])
        already_removed = int(snapshot["already_removed"])
        not_found = int(snapshot["not_found"])
        processed_pending = success + failed + interrupted
        pending_total = sum(1 for plan in self.plans if plan.action == "remove")
        unprocessed = max(0, pending_total - processed_pending)
        total_elapsed = max(0.0, time.monotonic() - float(snapshot["started_mono"]))
        completed_total = success + failed + interrupted + already_removed + not_found
        avg_rate = (
            (completed_total * 60.0 / total_elapsed) if total_elapsed > 0 else 0.0
        )
        self.logger.notice(
            f"[汇总] 输入站点={len(self.plans)} 待移除={pending_total} 成功={success} 失败={failed} "
            f"中断={interrupted} 跳过={already_removed + not_found}"
            f"(已完成={already_removed},不存在={not_found}) 未处理={unprocessed}"
        )
        self.logger.notice(
            f"[汇总] 总耗时={format_duration(total_elapsed)} 实际并发峰值={snapshot['peak_active']} "
            f"平均速率={avg_rate:.2f}站/min 面板阶段={self.panel_elapsed:.1f}s "
            f"并行清理阶段={self.cleanup_elapsed:.1f}s Web重载={self.reload_status}"
        )
        if self.failed_items:
            self.logger.notice(f"[汇总] 失败站点 ({len(self.failed_items)}):")
            for plan, note, log_file in self.failed_items:
                self.logger.notice(f"  {plan.domain} note={note} log={log_file}")
        if self.interrupted_items:
            self.logger.notice(f"[汇总] 中断站点 ({len(self.interrupted_items)}):")
            for plan, note, log_file in self.interrupted_items:
                self.logger.notice(f"  {plan.domain} note={note} log={log_file}")
        self.logger.notice(f"[汇总] 状态目录: {self.state_dir}")
        self.logger.notice(
            f"[汇总] 日志目录: {self.log_dir}，逐项结果: {self.results_dir}，"
            f"最终结果: {self.results_file}"
        )
        if (
            failed > 0
            or interrupted > 0
            or unprocessed > 0
            or self.reload_status == "failed"
        ):
            rerun_parts = [
                "btpython",
                str(Path(__file__).resolve()),
                "-s",
                str(self.input_path),
                "--state-dir",
                str(self.state_dir),
            ]
            if self.args.only:
                rerun_parts.extend(["--only", self.args.only])
            if self.args.db_host:
                rerun_parts.extend(["-H", self.args.db_host])
            if self.args.db_port:
                rerun_parts.extend(["-P", self.args.db_port])
            if self.args.db_user:
                rerun_parts.extend(["-u", self.args.db_user])
            if self.args.jobs != DEFAULT_JOBS:
                rerun_parts.extend(["--jobs", str(self.args.jobs)])
            self.logger.notice(
                "[汇总] 续跑命令: "
                + " ".join(shlex.quote(part) for part in rerun_parts)
            )
        if interrupted_code:
            return interrupted_code
        if failed > 0 or unprocessed > 0 or self.reload_status == "failed":
            return 1
        return 0


def print_plan_tsv(plans: Sequence[SitePlan]) -> None:
    print(PLAN_HEADER)
    for plan in plans:
        row = [
            plan.domain,
            plan.owner,
            str(plan.site_path) if plan.site_path is not None else "",
            plan.db_name,
            "1" if plan.db_exists else "0",
            plan.panel_site_id,
            "1" if plan.panel_site_id else "0",
            "1" if plan.site_dir_exists else "0",
            str(len(plan.residuals)),
            plan.action,
            sanitize_field(plan.note),
        ]
        print("\t".join(row))


def report_status_for(plan: SitePlan) -> str:
    if plan.action == "conflict":
        return "conflict"
    primary = bool(plan.panel_site_id or plan.site_dir_exists or plan.db_exists)
    if not primary and not plan.residuals:
        return "removed" if plan.state is not None else "not_found"
    if not primary and plan.residuals:
        return "residual_only"
    return "present"


def print_report_tsv(plans: Sequence[SitePlan]) -> dict[str, int]:
    counts = {
        "present": 0,
        "residual_only": 0,
        "removed": 0,
        "not_found": 0,
        "conflict": 0,
    }
    print(REPORT_HEADER)
    for plan in plans:
        status = report_status_for(plan)
        counts[status] = counts.get(status, 0) + 1
        row = [
            plan.domain,
            plan.owner,
            str(plan.site_path) if plan.site_path is not None else "",
            plan.db_name,
            plan.panel_site_id,
            "1" if plan.site_dir_exists else "0",
            "1" if plan.db_exists else "0",
            "1" if plan.panel_site_id else "0",
            str(len(plan.residuals)),
            plan.state.status if plan.state is not None else "none",
            status,
            sanitize_field(plan.note or "; ".join(plan.issues)),
        ]
        print("\t".join(row))
    return counts


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "在本机宝塔环境批量移除指定域名对应的站点顶层目录、精确数据库名、面板记录、"
            "vhost/rewrite/extension/SSL 配置与日志/状态标记残留。\n"
            "通过 /usr/bin/btpython 调用 panelSite.DeleteSite(multiple=1) 批量清理面板记录，"
            "统一执行 nginx -t 与重载一次；站点目录与数据库清理按 --jobs 有界并行。"
        ),
        epilog=(
            "前置条件:\n"
            "  - 仅可在本机宝塔 Linux 环境通过 /usr/bin/btpython 运行，需要 root 权限\n"
            "  - 需要 mysql 客户端、nginx 与 chattr；缺少 chattr 时跳过属性处理，删除失败按失败上报\n"
            "  - 名单文件每行一个域名，支持 UTF-8(BOM)、CRLF、空行与 # 注释；域名按小写校验并去重\n"
            "  - 完整清理范围: /www/wwwroot/<owner>/<domain> 顶层目录、数据库 <owner>_<domain>、\n"
            "    面板站点与域名记录、面板配置/残留文件、日志与 baota_site_create_status 标记\n"
            "  - --dry-run 与 --report 为只读模式，不创建状态目录、日志目录或结果文件\n"
            "  - 执行删除前建议先备份；脚本不提供暂停，中断后以同一命令续跑剩余项\n\n"
            "示例:\n"
            "  # 只读预览待删除计划\n"
            "  btpython /path/to/remove_wp_sites.py -s /path/to/old_sites.txt --dry-run\n\n"
            "  # 正式批量删除\n"
            "  btpython /path/to/remove_wp_sites.py -s /path/to/old_sites.txt\n\n"
            "  # 指定数据库连接参数与并发\n"
            "  btpython /path/to/remove_wp_sites.py -s /path/to/old_sites.txt \\\n"
            "    -H 127.0.0.1 -P 3306 -u root --jobs 8 --log-dir /path/to/logs\n\n"
            "  # 只读对账\n"
            "  btpython /path/to/remove_wp_sites.py -s /path/to/old_sites.txt --report\n"
        ),
    )
    parser.add_argument(
        "-s",
        "--site-list-file",
        required=True,
        help="待移除域名名单文件（每行一个域名）",
    )
    parser.add_argument(
        "-r",
        "--project-root",
        action="append",
        default=[],
        help="项目根目录，可多次使用（默认: /www/wwwroot 与 /wwwdata/wwwroot）",
    )
    parser.add_argument("-H", "--db-host", default="", help="MySQL 主机")
    parser.add_argument("-P", "--db-port", default="", help="MySQL 端口")
    parser.add_argument("-u", "--db-user", default="", help="MySQL 用户")
    parser.add_argument(
        "-p",
        "--db-password",
        nargs="?",
        const=PASSWORD_PROMPT,
        default=None,
        metavar="PASSWORD",
        help="MySQL 密码；省略参数值时交互输入；不指定时使用 mysql 客户端默认配置",
    )
    parser.add_argument(
        "-j",
        "--jobs",
        type=int,
        default=DEFAULT_JOBS,
        help=f"目录/数据库/残留清理并行 worker 数，范围 1-{MAX_JOBS}（默认: {DEFAULT_JOBS}）",
    )
    parser.add_argument(
        "--only",
        default="",
        help="只处理指定域名，逗号分隔；域名必须包含在名单中",
    )
    parser.add_argument(
        "--dry-run",
        "-n",
        action="store_true",
        help="只读预检并输出计划 TSV 到 stdout，不删除、不创建状态或日志目录",
    )
    parser.add_argument(
        "--report",
        action="store_true",
        help="只读对账，输出每站状态 TSV 到 stdout 与汇总到 stderr",
    )
    parser.add_argument(
        "--state-dir",
        help="持久状态目录（默认: <输入文件目录>/remove_wp_sites_state）",
    )
    parser.add_argument(
        "--log-dir",
        help="日志、逐项结果与最终结果目录（默认: <输入文件目录>/remove_wp_sites_logs_<时间戳>）",
    )
    parser.add_argument(
        "--results",
        help="最终结果 TSV 路径（默认: <日志目录>/results.tsv）",
    )
    parser.add_argument(
        "--create-state-dir",
        action="append",
        default=[],
        help=(
            "清理 baota_site_create_status 标记的目录，可重复；"
            "默认检查 /srv/uploads/uploader/recovery/baota_site_create_status "
            "与输入文件同级的 baota_site_create_status"
        ),
    )
    parser.add_argument(
        "--progress-interval",
        type=int,
        default=DEFAULT_PROGRESS_INTERVAL,
        help=f"周期进度汇总间隔秒数，范围 1-3600（默认: {DEFAULT_PROGRESS_INTERVAL}）",
    )
    parser.add_argument(
        "--heartbeat-interval",
        type=int,
        default=DEFAULT_HEARTBEAT_INTERVAL,
        help=f"长项心跳间隔秒数，范围 1-3600（默认: {DEFAULT_HEARTBEAT_INTERVAL}）",
    )
    parser.add_argument(
        "--quiet", action="store_true", help="仅输出错误、警告与最终汇总"
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true", help="输出调试信息与子命令输出摘要"
    )
    return parser


def validate_args(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    if args.quiet and args.verbose:
        parser.error("--quiet 与 --verbose 不能同时使用")
    if args.dry_run and args.report:
        parser.error("--dry-run 与 --report 不能同时使用")
    if args.jobs < 1 or args.jobs > MAX_JOBS:
        parser.error(f"--jobs 必须在 1-{MAX_JOBS} 之间")
    if args.progress_interval < 1 or args.progress_interval > 3600:
        parser.error("--progress-interval 必须在 1-3600 之间")
    if args.heartbeat_interval < 1 or args.heartbeat_interval > 3600:
        parser.error("--heartbeat-interval 必须在 1-3600 之间")
    if args.db_port and (
        not str(args.db_port).isdigit() or not (1 <= int(args.db_port) <= 65535)
    ):
        parser.error("--db-port 必须是 1-65535 的整数")
    input_path = Path(args.site_list_file).expanduser()
    if not input_path.is_file() or not os.access(input_path, os.R_OK):
        parser.error(f"名单文件不存在或不可读: {input_path}")
    if not args.dry_run and not args.report and os.geteuid() != 0:
        parser.error("删除模式需要 root 权限")


def _handle_signal(signum: int, _frame: Any) -> None:
    global STOP_SIGNAL
    if STOP_SIGNAL == 0:
        STOP_SIGNAL = signum
    if _STOP_EVENT is not None:
        _STOP_EVENT.set()


def resolve_password(raw: Any) -> str | None:
    if raw is PASSWORD_PROMPT:
        return getpass.getpass("请输入 MySQL 密码: ")
    if raw is None:
        return None
    return str(raw)


def main(argv: Sequence[str] | None = None) -> int:
    global STOP_SIGNAL, _STOP_EVENT
    if argv is None:
        argv = sys.argv[1:]
    parser = build_parser()
    args = parser.parse_args(argv)
    validate_args(args, parser)
    logger = Logger(quiet=args.quiet, verbose=args.verbose)
    input_path = Path(args.site_list_file).expanduser()
    try:
        domains, warnings = parse_site_list(input_path, args.only or "")
    except ValueError as exc:
        logger.fatal(str(exc), 2)
    for warning in warnings:
        logger.warning(warning)
    if not domains:
        logger.fatal("名单中没有有效域名", 2)

    project_roots = resolve_project_roots(args.project_root)
    create_state_dirs = resolve_create_state_dirs(args.create_state_dir, input_path)
    paths = default_paths()
    state_dir = (
        Path(args.state_dir).expanduser()
        if args.state_dir
        else input_path.parent / "remove_wp_sites_state"
    )
    timestamp_text = timestamp_compact()
    log_dir = (
        Path(args.log_dir).expanduser()
        if args.log_dir
        else input_path.parent / f"remove_wp_sites_logs_{timestamp_text}"
    )
    results_file = (
        Path(args.results).expanduser() if args.results else log_dir / "results.tsv"
    )
    results_dir = log_dir / "results.d"
    password = resolve_password(args.db_password)

    try:
        backend = PanelBackend()
    except RuntimeError as exc:
        logger.fatal(str(exc), 2)
    db_client = MysqlClient(
        host=str(args.db_host),
        port=str(args.db_port),
        user=str(args.db_user),
        password=password,
    )
    try:
        version = db_client.test_connection()
        logger.debug(f"MySQL 连接测试通过: {version}")
    except RuntimeError as exc:
        logger.fatal(str(exc), 2)

    def collect_snapshot() -> tuple[
        list[SitePlan], list[dict[str, str]], list[dict[str, str]]
    ]:
        try:
            panel_rows = backend.list_sites()
            panel_db_rows = backend.list_database_records()
            db_names = db_client.list_databases()
            plans = build_plans(
                domains,
                project_roots=project_roots,
                paths=paths,
                create_state_dirs=create_state_dirs,
                panel_rows=panel_rows,
                panel_db_rows=panel_db_rows,
                db_names=db_names,
                state_dir=state_dir,
                logger=logger,
            )
        except (RuntimeError, OSError) as exc:
            raise RuntimeError(str(exc)) from exc
        return plans, panel_rows, panel_db_rows

    try:
        if args.report:
            plans, _, _ = collect_snapshot()
            counts = print_report_tsv(plans)
            logger.notice(
                f"[对账] 输入={len(domains)} present={counts['present']} "
                f"residual_only={counts['residual_only']} removed={counts['removed']} "
                f"not_found={counts['not_found']} conflict={counts['conflict']}"
            )
            logger.notice(f"[对账] 名单文件: {input_path}")
            logger.notice(f"[对账] 状态目录: {state_dir}")
            return 0
        if args.dry_run:
            plans, _, _ = collect_snapshot()
            print_plan_tsv(plans)
            counts: dict[str, int] = {}
            conflicts: list[SitePlan] = []
            for plan in plans:
                counts[plan.action] = counts.get(plan.action, 0) + 1
                if plan.conflict:
                    conflicts.append(plan)
            logger.notice(
                f"[预检] 输入={len(domains)} 待移除={counts.get('remove', 0)} "
                f"已完成跳过={counts.get('skip_done', 0)} "
                f"不存在={counts.get('skip_not_found', 0)} 冲突={counts.get('conflict', 0)} "
                f"jobs={args.jobs}"
            )
            for plan in conflicts:
                logger.warning(f"冲突站点: domain={plan.domain} note={plan.note}")
            logger.notice(f"[预检] 名单文件: {input_path}")
            logger.notice(f"[预检] 状态目录: {state_dir}")
            return 1 if conflicts else 0
    except RuntimeError as exc:
        logger.fatal(str(exc), 2)

    STOP_SIGNAL = 0
    stop_event = threading.Event()
    _STOP_EVENT = stop_event
    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    run_id = f"{timestamp_text}-{os.getpid()}"
    registry = ProcessRegistry()
    try:
        with single_writer_lock(state_dir, run_id, logger):
            plans, _, _ = collect_snapshot()
            conflicts = [plan for plan in plans if plan.conflict]
            if conflicts:
                for plan in conflicts:
                    logger.warning(f"冲突站点: domain={plan.domain} note={plan.note}")
                logger.notice(
                    f"[预检] 发现 {len(conflicts)} 个冲突站点，未执行删除；"
                    "请核对名单、站点目录、面板路径、数据库或状态文件后重试"
                )
                return 1
            skip_done = sum(1 for plan in plans if plan.action == "skip_done")
            skip_not_found = sum(1 for plan in plans if plan.action == "skip_not_found")
            pending = sum(1 for plan in plans if plan.action == "remove")
            log_dir.mkdir(parents=True, exist_ok=True)
            results_dir.mkdir(parents=True, exist_ok=True)
            logger.info(
                f"[启动] run_id={run_id} input={input_path} total={len(domains)} "
                f"pending_remove={pending} already_removed={skip_done} not_found={skip_not_found} "
                f"jobs={args.jobs} project_roots={','.join(str(root) for root in project_roots)} "
                f"state_dir={state_dir} log_dir={log_dir} results={results_file} "
                f"progress_interval={args.progress_interval}s "
                f"heartbeat_interval={args.heartbeat_interval}s"
            )
            remover = RemovalRun(
                plans=plans,
                input_path=input_path,
                project_roots=project_roots,
                paths=paths,
                create_state_dirs=create_state_dirs,
                backend=backend,
                db_client=db_client,
                logger=logger,
                args=args,
                state_dir=state_dir,
                log_dir=log_dir,
                results_dir=results_dir,
                results_file=results_file,
                run_id=run_id,
                stop_event=stop_event,
                registry=registry,
            )
            return remover.run()
    except RuntimeError as exc:
        logger.fatal(str(exc), 1)
    except KeyboardInterrupt:
        logger.warning("收到中断信号")
        return 130
    finally:
        registry.terminate_all(grace=2.0)
        _STOP_EVENT = None


if __name__ == "__main__":
    raise SystemExit(main())
