#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按部署计划批量创建宝塔面板站点（本地 btpython 调用 panelSite）。

用法:
    /usr/bin/btpython create_baota_sites.py --plan <plan.tsv> [选项]

工作模式:
    默认创建       单写者锁定状态目录 -> 逐站预检 -> 调用 panelSite.AddSite(multiple=1)
                   创建站点并立即恢复 rewrite、补齐 .user.ini；全部结束后 nginx -t 并重载一次
    --dry-run      只读预检与批处理预览：stdout 输出待创建站点的宝塔批量格式行，不修改站点/状态
    --report       只读对账：stdout 输出每站状态 TSV，stderr 输出汇总；不修改任何状态或文件

退出码: 0 全部成功/跳过/修复；1 存在失败/冲突或 nginx 重载失败；2 参数或输入错误；130/143 被中断
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

PANEL_DIR = Path("/www/server/panel")
PANEL_CLASS_DIR = PANEL_DIR / "class"
DEFAULT_PLAN = ""
DEFAULT_PHP = "85"
DEFAULT_WWWROOT = Path("/www/wwwroot")
DEFAULT_REWRITE_TEMPLATE = Path("/www/sh/nginx_conf/RewriteRules.LF.conf")
DEFAULT_REWRITE_DIR = Path("/www/server/panel/vhost/rewrite")
DEFAULT_NGINX_CONF_DIR = Path("/www/server/panel/vhost/nginx")
DEFAULT_OPEN_BASEDIR_EXTRA = "/www"
PLAN_HEADER = (
    "source_domain\ttarget_domain\tuser\tlayer\tsite_path\tsql_path\tsite_size\tsql_size"
)
RESULT_HEADER = (
    "source_domain\ttarget_domain\tuser\tlayer\tstatus\tsite_id\tphp\tpath\tnote\tlog_file"
)
DOMAIN_RE = re.compile(r"^([\w-]{1,100}\.){1,24}[\w-]{1,63}$")
VALID_ACTIONS = ("create", "repair", "skip")
VALID_STATES = ("done", "failed")


@dataclass(frozen=True)
class SitePlan:
    source: str
    target: str
    user: str
    layer: str
    root: Path

    @property
    def alias(self) -> str:
        return f"www.{self.target}"

    @property
    def batch_domains(self) -> str:
        return f"{self.target},{self.alias}"


@dataclass
class Classification:
    site: SitePlan
    action: str
    report_status: str
    site_id: str = ""
    issues: Tuple[str, ...] = ()
    note: str = ""

    @property
    def conflict(self) -> bool:
        return self.action == "conflict"


def timestamp() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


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

    def info(self, message: str) -> None:
        if not self.quiet:
            print(f"[{timestamp()}] {message}", file=sys.stderr, flush=True)

    def debug(self, message: str) -> None:
        if self.verbose:
            print(f"[{timestamp()}] {message}", file=sys.stderr, flush=True)

    def notice(self, message: str) -> None:
        print(f"[{timestamp()}] {message}", file=sys.stderr, flush=True)

    def warn(self, message: str) -> None:
        print(f"[{timestamp()}] 警告: {message}", file=sys.stderr, flush=True)

    def fatal(self, message: str, code: int = 1) -> None:
        print(f"[{timestamp()}] 错误: {message}", file=sys.stderr, flush=True)
        raise SystemExit(code)


def atomic_write_bytes(path: Path, data: bytes, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.tmp.", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        raise


def atomic_write_text(path: Path, text: str, mode: int = 0o644) -> None:
    atomic_write_bytes(path, text.encode("utf-8"), mode)


def parse_kv_file(path: Path) -> Dict[str, str]:
    result: Dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return result
    for line in lines:
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        result[key.strip()] = value.strip()
    return result


def marker_lines(fields: Dict[str, Any]) -> str:
    order = [
        "source",
        "target",
        "user",
        "layer",
        "state",
        "path",
        "php",
        "domains",
        "site_id",
        "note",
        "log",
        "result",
        "updated_at",
        "updated_epoch",
    ]
    keys = [key for key in order if key in fields]
    keys.extend(key for key in fields if key not in keys)
    return "".join(f"{key}={sanitize_field(fields[key], 1000)}\n" for key in keys)


def read_state_marker(state_dir: Path, target: str) -> Tuple[str, Dict[str, str], float]:
    candidates: List[Tuple[float, str, Path]] = []
    for state in VALID_STATES:
        path = state_dir / f"{target}.{state}"
        if path.is_file():
            with contextlib.suppress(OSError):
                candidates.append((path.stat().st_mtime, state, path))
    if not candidates:
        return "", {}, 0.0
    candidates.sort(reverse=True)
    mtime, state, path = candidates[0]
    return state, parse_kv_file(path), mtime


def write_state_marker(
    state_dir: Path,
    site: SitePlan,
    state: str,
    php: str,
    fields: Dict[str, Any],
) -> None:
    data = {
        "source": site.source,
        "target": site.target,
        "user": site.user,
        "layer": site.layer,
        "state": state,
        "path": site.root,
        "php": php,
        "domains": site.batch_domains,
        "updated_at": timestamp(),
        "updated_epoch": time.time_ns(),
    }
    data.update(fields)
    marker = state_dir / f"{site.target}.{state}"
    atomic_write_text(marker, marker_lines(data))
    for other in VALID_STATES:
        if other == state:
            continue
        with contextlib.suppress(OSError):
            (state_dir / f"{site.target}.{other}").unlink()


def load_plan(plan_path: Path, wwwroot: Path) -> List[SitePlan]:
    text = plan_path.read_text(encoding="utf-8")
    lines = text.splitlines()
    if not lines:
        raise ValueError(f"计划文件为空: {plan_path}")
    if lines[0].strip() != PLAN_HEADER:
        raise ValueError(f"计划文件表头不匹配: {plan_path}")
    sites: List[SitePlan] = []
    seen_targets: set[str] = set()
    seen_sources: set[str] = set()
    for number, line in enumerate(lines[1:], start=2):
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) < 4:
            raise ValueError(f"计划第 {number} 行列数不足")
        source, target, user, layer = parts[:4]
        if not source or not target or not user or not layer:
            raise ValueError(f"计划第 {number} 行存在空字段")
        if not DOMAIN_RE.match(target):
            raise ValueError(f"计划第 {number} 行目标域名不合法: {target}")
        if target in seen_targets:
            raise ValueError(f"计划第 {number} 行目标域名重复: {target}")
        if source in seen_sources:
            raise ValueError(f"计划第 {number} 行源域名重复: {source}")
        seen_targets.add(target)
        seen_sources.add(source)
        sites.append(
            SitePlan(
                source=source,
                target=target,
                user=user,
                layer=layer,
                root=wwwroot / user / target / "wordpress",
            )
        )
    if not sites:
        raise ValueError(f"计划文件没有站点: {plan_path}")
    return sites


def select_sites(sites: Sequence[SitePlan], only: str) -> List[SitePlan]:
    if not only:
        return list(sites)
    wanted = [item.strip() for item in only.split(",") if item.strip()]
    if not wanted:
        raise ValueError("--only 参数为空")
    by_target = {site.target: site for site in sites}
    by_source = {site.source: site for site in sites}
    selected: List[SitePlan] = []
    seen: set[str] = set()
    missing: List[str] = []
    for item in wanted:
        site = by_target.get(item) or by_source.get(item)
        if site is None:
            missing.append(item)
            continue
        if site.target not in seen:
            seen.add(site.target)
            selected.append(site)
    if missing:
        raise ValueError(f"--only 未在计划中找到: {', '.join(missing)}")
    return selected


def run_command(command: Sequence[str], logger: Logger) -> Tuple[int, str]:
    try:
        proc = subprocess.run(
            list(command),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            check=False,
        )
    except OSError as exc:
        return 127, f"{type(exc).__name__}: {exc}"
    output = sanitize_field(proc.stdout or "")
    logger.debug(f"命令 {' '.join(command)} 返回 {proc.returncode}: {output}")
    return proc.returncode, output


class PanelBackend:
    def __init__(self) -> None:
        if not PANEL_DIR.is_dir() or not PANEL_CLASS_DIR.is_dir():
            raise RuntimeError(f"未找到宝塔面板目录: {PANEL_DIR}")
        for entry in (str(PANEL_DIR), str(PANEL_CLASS_DIR)):
            if entry not in sys.path:
                sys.path.insert(0, entry)
        try:
            import panelSite  # type: ignore
            import public  # type: ignore
        except Exception as exc:  # pragma: no cover - depends on panel runtime
            raise RuntimeError(
                f"无法导入宝塔面板模块，请使用 /usr/bin/btpython 运行: {exc}"
            ) from exc
        self.public = public
        self.panel = panelSite.panelSite()
        self.sites_by_name: Dict[str, Dict[str, Any]] = {}
        self.sites_by_path: Dict[str, Dict[str, Any]] = {}
        self.sites_by_id: Dict[str, Dict[str, Any]] = {}
        self.domains_by_name: Dict[str, Dict[str, Any]] = {}
        self.reload_maps()

    def reload_maps(self) -> None:
        self.sites_by_name.clear()
        self.sites_by_path.clear()
        self.sites_by_id.clear()
        self.domains_by_name.clear()
        site_rows = self.public.M("sites").field("id,name,path,status").select() or []
        for row in site_rows:
            site_id = str(row.get("id", ""))
            name = str(row.get("name", "")).lower()
            path = str(row.get("path", "")).rstrip("/")
            self.sites_by_name[name] = row
            self.sites_by_path[path] = row
            self.sites_by_id[site_id] = row
        domain_rows = self.public.M("domain").field("id,pid,name,port").select() or []
        for row in domain_rows:
            name = str(row.get("name", "")).lower()
            port = str(row.get("port", "80"))
            self.domains_by_name[f"{name}:{port}"] = row

    def site_count(self) -> int:
        return len(self.sites_by_id)

    def domain_count(self) -> int:
        return len(self.domains_by_name)

    def site_for_domain(self, domain: str, port: str = "80") -> Optional[Dict[str, Any]]:
        row = self.domains_by_name.get(f"{domain.lower()}:{port}")
        if not row:
            return None
        return self.sites_by_id.get(str(row.get("pid", "")))

    def add_site(self, site: SitePlan, php: str) -> Dict[str, Any]:
        args = self.public.dict_obj()
        args.webname = json.dumps(
            {"domain": site.target, "domainlist": [site.alias], "count": 0},
            ensure_ascii=False,
        )
        args.path = str(site.root)
        args.type_id = 0
        args.type = "PHP"
        args.version = php
        args.port = "80"
        args.ps = ""
        args.ftp = False
        args.sql = False
        args.codeing = "utf8"
        args.datauser = ""
        args.datapassword = ""
        with contextlib.redirect_stdout(sys.stderr):
            result = self.panel.AddSite(args, multiple=1)
        if not isinstance(result, dict):
            raise RuntimeError(f"AddSite 返回类型异常: {type(result).__name__}")
        if result.get("siteStatus") is True:
            site_id = str(result.get("siteId", ""))
            self.sites_by_id[site_id] = {
                "id": site_id,
                "name": site.target,
                "path": str(site.root),
                "status": "1",
            }
            self.sites_by_name[site.target.lower()] = self.sites_by_id[site_id]
            self.sites_by_path[str(site.root).rstrip("/")] = self.sites_by_id[site_id]
            for domain in (site.target, site.alias):
                self.domains_by_name[f"{domain.lower()}:80"] = {
                    "pid": site_id,
                    "name": domain,
                    "port": "80",
                }
            return result
        message = result.get("msg") or result.get("message") or repr(result)
        raise RuntimeError(sanitize_field(message))


def collect_result_counts(results_dir: Path, targets: Sequence[str]) -> Dict[str, int]:
    counts = {"success": 0, "repaired": 0, "skipped": 0, "failed": 0}
    for target in targets:
        row_path = results_dir / f"{target}.tsv"
        if not row_path.is_file():
            continue
        try:
            first = row_path.read_text(encoding="utf-8").splitlines()[0]
        except (OSError, IndexError):
            continue
        parts = first.split("\t")
        if len(parts) >= 5 and parts[4] in counts:
            counts[parts[4]] += 1
    return counts


def write_result_row(
    results_dir: Path,
    site: SitePlan,
    status: str,
    site_id: str,
    php: str,
    note: str,
    log_file: str,
) -> Path:
    row = "\t".join(
        [
            site.source,
            site.target,
            site.user,
            site.layer,
            status,
            site_id,
            php,
            str(site.root),
            sanitize_field(note),
            log_file,
        ]
    )
    path = results_dir / f"{site.target}.tsv"
    atomic_write_text(path, row + "\n")
    return path


def update_results_snapshot(
    results_file: Path, results_dir: Path, sites: Sequence[SitePlan]
) -> None:
    lines = [RESULT_HEADER]
    for site in sites:
        row_file = results_dir / f"{site.target}.tsv"
        if row_file.is_file():
            try:
                content = row_file.read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if content:
                lines.append(content.splitlines()[0])
    atomic_write_text(results_file, "\n".join(lines) + "\n")


@contextlib.contextmanager
def single_writer_lock(state_dir: Path, run_id: str, logger: Logger) -> Iterator[None]:
    state_dir.mkdir(parents=True, exist_ok=True)
    lock_path = state_dir / ".baota_site_create.lock"
    handle = open(lock_path, "a+", encoding="utf-8")
    try:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError(f"状态目录已有活动创建进程（锁文件: {lock_path}）") from exc
        handle.seek(0)
        handle.truncate()
        handle.write(f"run_id={run_id}\npid={os.getpid()}\nstarted_at={timestamp()}\n")
        handle.flush()
        logger.info(f"已获取状态目录单写者锁: {lock_path}")
        yield
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


class Heartbeat:
    def __init__(self, interval: int, logger: Logger) -> None:
        self.interval = max(1, interval)
        self.logger = logger
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._current: Optional[Tuple[int, int, str, float]] = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=self.interval + 1)

    def set_task(self, index: int, total: int, target: str) -> None:
        with self._lock:
            self._current = (index, total, target, time.time())

    def clear_task(self) -> None:
        with self._lock:
            self._current = None

    def _run(self) -> None:
        while not self._stop.is_set():
            if self._stop.wait(min(1.0, float(self.interval))):
                break
            with self._lock:
                current = self._current
            if not current:
                continue
            index, total, target, started = current
            elapsed = int(time.time() - started)
            if elapsed > 0 and elapsed % self.interval == 0:
                self.logger.info(
                    f"[心跳] [任务 {index}/{total}] 处理中: target={target} elapsed={elapsed}s"
                )


class SiteClassifier:
    def __init__(
        self,
        backend: PanelBackend,
        state_dir: Path,
        rewrite_template: Path,
        open_basedir_extra: str,
        logger: Logger,
    ) -> None:
        self.backend = backend
        self.state_dir = state_dir
        self.rewrite_template = rewrite_template
        self.open_basedir_extra = open_basedir_extra
        self.logger = logger
        self.template_bytes = rewrite_template.read_bytes()

    def _vhost_issues(self, site: SitePlan, site_id: str) -> List[str]:
        issues: List[str] = []
        vhost = DEFAULT_NGINX_CONF_DIR / f"{site.target}.conf"
        if not vhost.is_file():
            issues.append("vhost_missing")
            return issues
        try:
            text = vhost.read_text(encoding="utf-8", errors="replace")
        except OSError:
            issues.append("vhost_unreadable")
            return issues
        root_pattern = re.compile(r"\broot\s+" + re.escape(str(site.root)) + r"\s*;")
        if not root_pattern.search(text):
            issues.append("vhost_root_mismatch")
        server_name_match = re.search(r"\bserver_name\s+([^;]+);", text)
        if not server_name_match:
            issues.append("vhost_server_name_missing")
        else:
            names = set(server_name_match.group(1).split())
            for expected in (site.target, site.alias):
                if expected not in names:
                    issues.append(f"vhost_alias_missing:{expected}")
        domain_row = self.backend.domains_by_name.get(f"{site.target}:80")
        if not domain_row or str(domain_row.get("pid", "")) != site_id:
            issues.append("domain_main_not_bound")
        alias_row = self.backend.domains_by_name.get(f"{site.alias}:80")
        if not alias_row or str(alias_row.get("pid", "")) != site_id:
            issues.append("domain_www_not_bound")
        return issues

    def _rewrite_issues(self, site: SitePlan) -> List[str]:
        rewrite = DEFAULT_REWRITE_DIR / f"{site.target}.conf"
        if not rewrite.is_file():
            return ["rewrite_missing"]
        try:
            if rewrite.read_bytes() != self.template_bytes:
                return ["rewrite_mismatch"]
        except OSError:
            return ["rewrite_unreadable"]
        return []

    def _user_ini_issues(self, site: SitePlan) -> List[str]:
        ini = site.root / ".user.ini"
        if not ini.is_file():
            return ["user_ini_missing"]
        try:
            text = ini.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ["user_ini_unreadable"]
        match = re.search(r"^open_basedir=(.*)$", text, re.M)
        if not match:
            return ["user_ini_open_basedir_missing"]
        entries = [item.strip() for item in match.group(1).split(":") if item.strip()]
        norm = {item.rstrip("/") for item in entries}
        issues: List[str] = []
        if str(site.root).rstrip("/") not in norm:
            issues.append("user_ini_root_missing")
        if self.open_basedir_extra and self.open_basedir_extra.rstrip("/") not in norm:
            issues.append("user_ini_extra_missing")
        return issues

    def classify(self, site: SitePlan, php: str) -> Classification:
        issues: List[str] = []
        if not site.root.is_dir():
            issues.append("site_root_missing")
        if not (site.root / "wp-config.php").is_file():
            issues.append("wp_config_missing")
        if issues:
            return Classification(
                site=site,
                action="conflict",
                report_status="conflict",
                issues=tuple(issues),
                note=";".join(issues),
            )

        state_name, state_fields, _ = read_state_marker(self.state_dir, site.target)
        if state_fields:
            if (
                state_fields.get("target", site.target) != site.target
                or state_fields.get("path", str(site.root)) != str(site.root)
                or state_fields.get("php", php) != php
            ):
                issues.append("state_marker_mismatch")
                return Classification(
                    site=site,
                    action="conflict",
                    report_status="conflict",
                    note=";".join(issues),
                )

        site_row = self.backend.sites_by_name.get(site.target.lower())
        path_row = self.backend.sites_by_path.get(str(site.root).rstrip("/"))
        domain_site = self.backend.site_for_domain(site.target)
        alias_site = self.backend.site_for_domain(site.alias)

        if site_row is None:
            if path_row is not None:
                return Classification(
                    site=site,
                    action="conflict",
                    report_status="conflict",
                    note=f"path_bound_other_site:{path_row.get('name', '')}",
                )
            if domain_site is not None or alias_site is not None:
                conflict_site = domain_site or alias_site or {}
                return Classification(
                    site=site,
                    action="conflict",
                    report_status="conflict",
                    note=f"domain_bound_other_site:{conflict_site.get('name', '')}",
                )
            vhost = DEFAULT_NGINX_CONF_DIR / f"{site.target}.conf"
            if vhost.exists():
                return Classification(
                    site=site,
                    action="conflict",
                    report_status="conflict",
                    note="orphan_vhost_exists",
                )
            return Classification(
                site=site,
                action="create",
                report_status="missing",
                note=f"state={state_name or 'none'}",
            )

        site_id = str(site_row.get("id", ""))
        if str(site_row.get("path", "")).rstrip("/") != str(site.root).rstrip("/"):
            return Classification(
                site=site,
                action="conflict",
                report_status="conflict",
                site_id=site_id,
                note=f"panel_path_mismatch:{site_row.get('path', '')}",
            )

        vhost_issues = self._vhost_issues(site, site_id)
        rewrite_issues = self._rewrite_issues(site)
        user_ini_issues = self._user_ini_issues(site)
        all_issues = [*vhost_issues, *rewrite_issues, *user_ini_issues]
        if not all_issues:
            return Classification(
                site=site,
                action="skip",
                report_status="ok",
                site_id=site_id,
                note="existing_ok",
            )
        blocking = [item for item in all_issues if item.startswith("vhost_") or item.startswith("domain_")]
        if blocking:
            return Classification(
                site=site,
                action="conflict",
                report_status="conflict",
                site_id=site_id,
                issues=tuple(all_issues),
                note=";".join(all_issues),
            )
        return Classification(
            site=site,
            action="repair",
            report_status="incomplete",
            site_id=site_id,
            issues=tuple(all_issues),
            note=";".join(all_issues),
        )

    def verify_issues(self, site: SitePlan) -> List[str]:
        """只校验面板站点与后置文件，不读取状态标记或动作分类。"""
        self.backend.reload_maps()
        site_row = self.backend.sites_by_name.get(site.target.lower())
        if site_row is None:
            return ["panel_site_missing"]
        site_id = str(site_row.get("id", ""))
        if str(site_row.get("path", "")).rstrip("/") != str(site.root).rstrip("/"):
            return ["panel_path_mismatch"]
        issues = self._vhost_issues(site, site_id)
        issues.extend(self._rewrite_issues(site))
        issues.extend(self._user_ini_issues(site))
        return issues


class SiteCreator:
    def __init__(
        self,
        backend: PanelBackend,
        classifier: SiteClassifier,
        rewrite_template: Path,
        open_basedir_extra: str,
        logger: Logger,
    ) -> None:
        self.backend = backend
        self.classifier = classifier
        self.rewrite_template = rewrite_template
        self.open_basedir_extra = open_basedir_extra
        self.logger = logger

    def restore_rewrite(self, site: SitePlan) -> None:
        data = self.rewrite_template.read_bytes()
        atomic_write_bytes(DEFAULT_REWRITE_DIR / f"{site.target}.conf", data, 0o644)

    def fix_user_ini(self, site: SitePlan) -> None:
        ini = site.root / ".user.ini"
        with contextlib.suppress(OSError):
            subprocess.run(
                ["chattr", "-i", str(ini)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        existing_lines: List[str] = []
        if ini.is_file():
            try:
                existing_lines = ini.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                existing_lines = []
        entries = [str(site.root).rstrip("/") + "/", "/tmp/"]
        if self.open_basedir_extra:
            entries.append(self.open_basedir_extra.rstrip("/"))
        open_line = "open_basedir=" + ":".join(entries)
        new_lines: List[str] = []
        replaced = False
        for line in existing_lines:
            if line.startswith("open_basedir="):
                if not replaced:
                    new_lines.append(open_line)
                    replaced = True
                continue
            if line.strip():
                new_lines.append(line)
        if not replaced:
            new_lines.insert(0, open_line)
        content = "\n".join(new_lines) + "\n"
        atomic_write_text(ini, content, 0o644)
        with contextlib.suppress(OSError):
            os.chown(ini, 0, 0)
        with contextlib.suppress(OSError):
            subprocess.run(
                ["chattr", "+i", str(ini)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )

    def verify(self, site: SitePlan) -> List[str]:
        return self.classifier.verify_issues(site)


def format_eta(rate_per_minute: float, remaining: int) -> str:
    if rate_per_minute <= 0 or remaining <= 0:
        return "未知"
    seconds = int((remaining / rate_per_minute) * 60 + 0.5)
    return "~" + format_duration(seconds)


def read_current_marker_fields(state_dir: Path, site: SitePlan) -> str:
    state, fields, _ = read_state_marker(state_dir, site.target)
    if not state:
        return ""
    return f"state={state}"


def write_log(
    log_dir: Path,
    site: SitePlan,
    lines: Sequence[str],
) -> Path:
    log_file = log_dir / f"{site.target}.log"
    log_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_text(log_file, "\n".join(lines) + "\n", 0o644)
    return log_file


def handle_signal(signum: int, _frame: Any) -> None:
    global STOP_SIGNAL
    if STOP_SIGNAL == 0:
        STOP_SIGNAL = signum


STOP_SIGNAL = 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "按 deploy_recovery_sites.sh 生成的计划 TSV，在本机通过宝塔面板内部 panelSite 批量创建站点。\n"
            "创建时绑定 <target> 与 www.<target>，使用自定义根目录 <wwwroot>/<user>/<target>/wordpress，\n"
            "FTP=0、数据库=0，PHP 版本显式指定；每站创建后立即恢复 rewrite 与补齐 .user.ini。"
        ),
        epilog=(
            "前置条件:\n"
            "  - 仅可在本机宝塔 Linux 环境通过 /usr/bin/btpython 运行\n"
            "  - 计划文件由 deploy_recovery_sites.sh 生成，含 source_domain/target_domain/user/layer\n"
            "  - 目标站点根目录与 wp-config.php 已部署；rewrite 模板存在\n"
            "  - 以 root 执行；状态目录单写者锁；不创建 FTP/数据库，不删除 WordPress 数据\n\n"
            "示例:\n"
            "  # 只读预览单站/全量批处理格式\n"
            "  btpython /path/to/create_baota_sites.py --plan /path/to/plan.tsv --dry-run\n\n"
            "  # 单站冒烟创建\n"
            "  btpython /path/to/create_baota_sites.py --plan /path/to/plan.tsv --only target.example.com\n\n"
            "  # 续跑全量（已完成的站点自动跳过）\n"
            "  btpython /path/to/create_baota_sites.py --plan /path/to/plan.tsv\n\n"
            "  # 只读对账\n"
            "  btpython /path/to/create_baota_sites.py --plan /path/to/plan.tsv --report\n"
        ),
    )
    parser.add_argument("--plan", required=True, help="部署计划 TSV 文件")
    parser.add_argument("--php", default=DEFAULT_PHP, help=f"站点 PHP 版本（默认: {DEFAULT_PHP}）")
    parser.add_argument(
        "--wwwroot",
        default=str(DEFAULT_WWWROOT),
        help=f"站点文件根目录（默认: {DEFAULT_WWWROOT}）",
    )
    parser.add_argument(
        "--state-dir",
        help="持久状态目录（默认: <计划文件目录>/baota_site_create_status）",
    )
    parser.add_argument(
        "--log-dir",
        help="日志与逐项结果目录（默认: <计划文件目录>/baota_site_create_logs_<时间戳>）",
    )
    parser.add_argument(
        "--results",
        help="最终结果 TSV 路径（默认: <日志目录>/results.tsv）",
    )
    parser.add_argument(
        "--only",
        help="只处理指定目标/源域名，逗号分隔（用于单站冒烟或定向补建）",
    )
    parser.add_argument(
        "--dry-run",
        "-n",
        action="store_true",
        help="只读预检并输出待创建站点的宝塔批量格式行到 stdout，不写站点或状态",
    )
    parser.add_argument(
        "--report",
        action="store_true",
        help="只读对账，输出每站状态 TSV 到 stdout 与汇总到 stderr",
    )
    parser.add_argument("--quiet", action="store_true", help="仅错误/警告与最终汇总")
    parser.add_argument("--verbose", action="store_true", help="输出详细调试信息")
    parser.add_argument(
        "--progress-interval",
        type=int,
        default=30,
        help="周期进度汇总间隔秒数（默认: 30）",
    )
    parser.add_argument(
        "--heartbeat-interval",
        type=int,
        default=30,
        help="单站处理心跳间隔秒数（默认: 30）",
    )
    parser.add_argument(
        "--rewrite-template",
        default=str(DEFAULT_REWRITE_TEMPLATE),
        help=f"伪静态模板文件（默认: {DEFAULT_REWRITE_TEMPLATE}）",
    )
    parser.add_argument(
        "--open-basedir-extra",
        default=DEFAULT_OPEN_BASEDIR_EXTRA,
        help=f"追加到 .user.ini open_basedir 的共享目录（默认: {DEFAULT_OPEN_BASEDIR_EXTRA}）",
    )
    return parser


def validate_common(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    if args.quiet and args.verbose:
        parser.error("--quiet 与 --verbose 不能同时使用")
    if args.dry_run and args.report:
        parser.error("--dry-run 与 --report 不能同时使用")
    if args.progress_interval < 1 or args.progress_interval > 3600:
        parser.error("--progress-interval 必须在 1-3600 之间")
    if args.heartbeat_interval < 1 or args.heartbeat_interval > 3600:
        parser.error("--heartbeat-interval 必须在 1-3600 之间")
    if not re.match(r"^[0-9]{2}$", args.php):
        parser.error(f"--php 必须为两位版本号（如 85）: {args.php}")
    php_bin = Path("/www/server/php") / args.php / "bin" / "php"
    if not php_bin.is_file():
        parser.error(f"PHP 版本 {args.php} 未安装（缺少 {php_bin}）")
    enable_conf = Path("/www/server/nginx/conf") / f"enable-php-{args.php}.conf"
    if not enable_conf.is_file():
        parser.error(f"PHP 版本 {args.php} 缺少 nginx 配置: {enable_conf}")

    plan_path = Path(args.plan)
    if not plan_path.is_file() or not os.access(plan_path, os.R_OK):
        parser.error(f"计划文件不存在或不可读: {plan_path}")
    wwwroot = Path(args.wwwroot)
    if not args.dry_run and not args.report and not wwwroot.is_dir():
        parser.error(f"站点根目录不存在: {wwwroot}")
    rewrite_template = Path(args.rewrite_template)
    if not rewrite_template.is_file() or not os.access(rewrite_template, os.R_OK):
        parser.error(f"rewrite 模板不存在或不可读: {rewrite_template}")
    if not args.dry_run and not args.report:
        if os.geteuid() != 0:
            parser.error("创建模式需要 root 权限")
        if not DEFAULT_REWRITE_DIR.is_dir():
            parser.error(f"rewrite 目录不存在: {DEFAULT_REWRITE_DIR}")
        if not DEFAULT_NGINX_CONF_DIR.is_dir():
            parser.error(f"nginx vhost 目录不存在: {DEFAULT_NGINX_CONF_DIR}")


def main(argv: Optional[Sequence[str]] = None) -> int:
    global STOP_SIGNAL
    if argv is None:
        argv = sys.argv[1:]
    parser = build_parser()
    args = parser.parse_args(argv)
    validate_common(args, parser)
    logger = Logger(quiet=args.quiet, verbose=args.verbose)
    plan_path = Path(args.plan)
    wwwroot = Path(args.wwwroot)
    rewrite_template = Path(args.rewrite_template)
    state_dir = (
        Path(args.state_dir)
        if args.state_dir
        else plan_path.parent / "baota_site_create_status"
    )
    timestamp_text = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_dir = (
        Path(args.log_dir)
        if args.log_dir
        else plan_path.parent / f"baota_site_create_logs_{timestamp_text}"
    )
    results_file = Path(args.results) if args.results else log_dir / "results.tsv"
    results_dir = log_dir / "results.d"

    try:
        all_sites = load_plan(plan_path, wwwroot)
        sites = select_sites(all_sites, args.only or "")
    except (OSError, ValueError) as exc:
        logger.fatal(str(exc), 2)

    try:
        backend = PanelBackend()
    except RuntimeError as exc:
        logger.fatal(str(exc), 2)

    classifier = SiteClassifier(
        backend=backend,
        state_dir=state_dir,
        rewrite_template=rewrite_template,
        open_basedir_extra=args.open_basedir_extra,
        logger=logger,
    )

    if args.report:
        stdout = sys.stdout
        print(RESULT_HEADER, file=stdout)
        counts = {"ok": 0, "missing": 0, "incomplete": 0, "conflict": 0}
        for site in sites:
            item = classifier.classify(site, args.php)
            if item.report_status in counts:
                counts[item.report_status] += 1
            note = item.note
            print(
                "\t".join(
                    [
                        site.source,
                        site.target,
                        site.user,
                        site.layer,
                        item.report_status,
                        item.site_id,
                        args.php,
                        str(site.root),
                        sanitize_field(note),
                        "",
                    ]
                ),
                file=stdout,
            )
        print(
            f"[{timestamp()}] [对账] 计划={len(sites)} ok={counts['ok']} "
            f"missing={counts['missing']} incomplete={counts['incomplete']} "
            f"conflict={counts['conflict']}",
            file=sys.stderr,
        )
        print(f"[{timestamp()}] [对账] 计划文件: {plan_path}", file=sys.stderr)
        print(f"[{timestamp()}] [对账] 状态目录: {state_dir}", file=sys.stderr)
        return 0

    if args.dry_run:
        for site in sites:
            item = classifier.classify(site, args.php)
            if item.action == "create":
                print(f"{site.batch_domains}|{site.root}|0|0|{args.php}")
        counts = {action: 0 for action in ("create", "repair", "skip", "conflict")}
        conflicts: List[Classification] = []
        for site in sites:
            item = classifier.classify(site, args.php)
            counts[item.action] = counts.get(item.action, 0) + 1
            if item.conflict:
                conflicts.append(item)
        logger.notice(
            f"[预检] 计划={len(sites)} 待创建={counts.get('create', 0)} "
            f"待修复={counts.get('repair', 0)} 已完成跳过={counts.get('skip', 0)} "
            f"冲突={counts.get('conflict', 0)} php={args.php}"
        )
        for item in conflicts:
            logger.warn(f"冲突站点: source={item.site.source} target={item.site.target} {item.note}")
        if conflicts:
            return 1
        return 0

    # 默认创建模式
    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)
    STOP_SIGNAL = 0
    run_id = f"{timestamp_text}-{os.getpid()}"
    try:
        with single_writer_lock(state_dir, run_id, logger):
            classifications = [classifier.classify(site, args.php) for site in sites]
            conflicts = [item for item in classifications if item.conflict]
            if conflicts:
                for item in conflicts:
                    logger.warn(
                        f"冲突站点: source={item.site.source} target={item.site.target} {item.note}"
                    )
                logger.notice(
                    f"[预检] 发现 {len(conflicts)} 个冲突站点，未执行创建；"
                    "请核对路径、域名绑定、vhost、状态标记或显式修复后重试"
                )
                return 1
            counts_actions = {
                "create": sum(1 for item in classifications if item.action == "create"),
                "repair": sum(1 for item in classifications if item.action == "repair"),
                "skip": sum(1 for item in classifications if item.action == "skip"),
            }
            log_dir.mkdir(parents=True, exist_ok=True)
            results_dir.mkdir(parents=True, exist_ok=True)
            logger.info(
                f"[启动] run_id={run_id} plan_total={len(all_sites)} selected={len(sites)} "
                f"pending_create={counts_actions['create']} pending_repair={counts_actions['repair']} "
                f"skipped={counts_actions['skip']} php={args.php} domains=main+www "
                f"concurrency=1 progress_interval={args.progress_interval}s "
                f"heartbeat_interval={args.heartbeat_interval}s"
            )
            logger.info(
                f"[启动] plan={plan_path} state_dir={state_dir} log_dir={log_dir} results={results_file}"
            )

            creator = SiteCreator(
                backend=backend,
                classifier=classifier,
                rewrite_template=rewrite_template,
                open_basedir_extra=args.open_basedir_extra,
                logger=logger,
            )
            heartbeat = Heartbeat(args.heartbeat_interval, logger)
            heartbeat.start()
            total = len(sites)
            started_wall = time.time()
            started_monotonic = time.monotonic()
            completed = 0
            created = 0
            repaired = 0
            skipped = 0
            failed = 0
            interrupted = False
            recent_completions: deque[float] = deque()
            last_summary = started_monotonic
            failed_items: List[Tuple[SitePlan, str]] = []

            for index, (site, item) in enumerate(zip(sites, classifications), start=1):
                if STOP_SIGNAL:
                    interrupted = True
                    break
                task_started = time.time()
                heartbeat.set_task(index, total, site.target)
                logger.info(
                    f"[任务 {index}/{total}] 开始处理: target={site.target} action={item.action} "
                    f"source={site.source} path={site.root}{(' note=' + item.note) if item.note else ''}"
                )
                status = "failed"
                site_id = item.site_id
                note = ""
                log_file_path = ""
                log_lines = [
                    f"[{timestamp()}] run_id={run_id} task={index}/{total} "
                    f"source={site.source} target={site.target} action={item.action} path={site.root}",
                    f"[{timestamp()}] preflight_issues={item.note or 'none'}",
                ]
                try:
                    if item.action == "skip":
                        status = "skipped"
                        note = "existing_ok"
                        site_id = item.site_id
                    elif item.action == "repair":
                        creator.restore_rewrite(site)
                        creator.fix_user_ini(site)
                        verify_issues = creator.verify(site)
                        if verify_issues:
                            raise RuntimeError(";".join(verify_issues))
                        status = "repaired"
                        note = item.note or "rewrite_user_ini_repaired"
                        log_lines.append(f"[{timestamp()}] repair_done={note}")
                    else:
                        try:
                            result = backend.add_site(site, args.php)
                            logger.debug(f"AddSite 返回: {sanitize_field(result)}")
                            site_id = str(result.get("siteId", ""))
                            log_lines.append(f"[{timestamp()}] AddSite OK site_id={site_id}")
                        finally:
                            creator.restore_rewrite(site)
                            log_lines.append(f"[{timestamp()}] rewrite_restored={site.target}.conf")
                        creator.fix_user_ini(site)
                        log_lines.append(f"[{timestamp()}] user_ini_updated={site.root}/.user.ini")
                        verify_issues = creator.verify(site)
                        if verify_issues:
                            raise RuntimeError(";".join(verify_issues))
                        status = "success"
                        note = "created"
                        log_lines.append(f"[{timestamp()}] verify_ok")
                except Exception as exc:  # noqa: BLE001 - report panel/API errors per site
                    status = "failed"
                    note = sanitize_field(exc)
                    log_lines.append(f"[{timestamp()}] failure={note}")
                    if item.action == "create":
                        with contextlib.suppress(Exception):
                            creator.restore_rewrite(site)
                heartbeat.clear_task()
                elapsed = max(0.0, time.time() - task_started)
                log_file_path = str(log_dir / f"{site.target}.log")
                if status != "skipped":
                    try:
                        write_log(log_dir, site, log_lines)
                    except OSError as exc:
                        logger.warn(f"无法写入单站日志: target={site.target} err={exc}")
                else:
                    log_file_path = ""
                try:
                    write_result_row(
                        results_dir, site, status, site_id, args.php, note, log_file_path
                    )
                    if status == "failed":
                        write_state_marker(
                            state_dir,
                            site,
                            "failed",
                            args.php,
                            {
                                "site_id": site_id,
                                "note": note,
                                "log": log_file_path,
                                "result": str(results_dir / f"{site.target}.tsv"),
                            },
                        )
                    else:
                        write_state_marker(
                            state_dir,
                            site,
                            "done",
                            args.php,
                            {
                                "site_id": site_id,
                                "note": note,
                                "log": log_file_path,
                                "result": str(results_dir / f"{site.target}.tsv"),
                            },
                        )
                    update_results_snapshot(results_file, results_dir, sites)
                except OSError as exc:
                    logger.warn(f"写入结果或状态失败: target={site.target} err={exc}")
                    status = "failed"
                    note = sanitize_field(exc)
                completed += 1
                now = time.time()
                recent_completions.append(now)
                while recent_completions and now - recent_completions[0] > 300:
                    recent_completions.popleft()
                if status == "success":
                    created += 1
                elif status == "repaired":
                    repaired += 1
                elif status == "skipped":
                    skipped += 1
                else:
                    failed += 1
                    failed_items.append((site, note))
                if status == "failed":
                    logger.warn(
                        f"[任务 {index}/{total}] 处理失败: target={site.target} action={item.action} "
                        f"elapsed={int(elapsed)}s note={note} log={log_file_path}"
                    )
                else:
                    logger.info(
                        f"[任务 {index}/{total}] {status}: target={site.target} "
                        f"site_id={site_id or '-'} elapsed={int(elapsed)}s log={log_file_path or '-'}"
                    )
                now_mono = time.monotonic()
                if (
                    not args.quiet
                    and total > 0
                    and completed < total
                    and args.progress_interval > 0
                    and now_mono - last_summary >= args.progress_interval
                ):
                    rate = 0.0
                    if recent_completions:
                        span = max(1.0, time.time() - started_wall)
                        rate = len(recent_completions) * 60.0 / span
                    remaining = total - completed
                    logger.info(
                        f"[进度] 已完成 {completed}/{total} ({completed * 100.0 / total:.1f}%) "
                        f"新建={created} 修复={repaired} 跳过={skipped} 失败={failed} "
                        f"速率={rate:.2f}站/min eta={format_eta(rate, remaining)}"
                    )
                    last_summary = now_mono

            heartbeat.stop()
            if interrupted and not STOP_SIGNAL:
                interrupted = True
            update_results_snapshot(results_file, results_dir, sites)

            nginx_ok = True
            nginx_output = ""
            reload_status = "skipped"
            if not interrupted and (created > 0 or repaired > 0):
                nginx_bin = shutil.which("nginx") or "/www/server/nginx/sbin/nginx"
                rc, nginx_output = run_command([nginx_bin, "-t"], logger)
                if rc != 0:
                    nginx_ok = False
                    logger.warn(f"nginx -t 失败 rc={rc} output={nginx_output}")
                else:
                    logger.info(f"nginx -t 通过{(': ' + nginx_output) if args.verbose else ''}")
                    rc, reload_output = run_command([nginx_bin, "-s", "reload"], logger)
                    if rc != 0:
                        nginx_ok = False
                        reload_status = "failed"
                        logger.warn(f"nginx reload 失败 rc={rc} output={reload_output}")
                    else:
                        reload_status = "ok"
                        logger.info("nginx 重载完成")
            else:
                rc, nginx_output = run_command(
                    [shutil.which("nginx") or "/www/server/nginx/sbin/nginx", "-t"], logger
                )
                if rc != 0:
                    nginx_ok = False
                    logger.warn(f"nginx -t 失败 rc={rc} output={nginx_output}")

            total_elapsed = max(0.0, time.time() - started_wall)
            processed = created + repaired + skipped + failed
            avg_rate = (processed * 60.0 / total_elapsed) if total_elapsed > 0 else 0.0
            logger.notice(f"[汇总] 计划站点数: {len(all_sites)}，本次处理: {total}，未处理: {total - completed}")
            logger.notice(
                f"[汇总] 本次新建: {created}，修复: {repaired}，跳过已完成: {skipped}，失败: {failed}"
            )
            logger.notice(
                f"[汇总] 总耗时: {format_duration(total_elapsed)}，实际并发: 1，平均速率: {avg_rate:.2f}站/min"
            )
            logger.notice(f"[汇总] nginx -t: {'通过' if nginx_ok else '失败'}，reload: {reload_status}")
            logger.notice(
                f"[汇总] 面板当前站点数: {backend.site_count()}，域名绑定数: {backend.domain_count()}"
            )
            logger.notice(f"[汇总] 状态目录: {state_dir}")
            logger.notice(f"[汇总] 日志目录: {log_dir}，逐项结果: {results_dir}")
            logger.notice(f"[汇总] 最终结果: {results_file}")
            if failed_items:
                logger.notice("[汇总] 失败站点:")
                for site, note in failed_items:
                    logger.notice(f"  {site.source} -> {site.target} note={note}")
                rerun_cmd = (
                    f"btpython {Path(__file__).resolve()} --plan {plan_path} "
                    f"--php {args.php} --state-dir {state_dir}"
                )
                if args.only:
                    rerun_cmd += f" --only {args.only}"
                logger.notice(f"[汇总] 续跑命令: {rerun_cmd}")
            if interrupted or STOP_SIGNAL:
                return 128 + STOP_SIGNAL if STOP_SIGNAL else 130
            if failed > 0 or total - completed > 0 or not nginx_ok:
                return 1
            return 0
    except RuntimeError as exc:
        logger.fatal(str(exc), 1)
    except KeyboardInterrupt:
        logger.warn("收到中断信号")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
