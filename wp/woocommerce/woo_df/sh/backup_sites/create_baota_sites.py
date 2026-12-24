# -*- coding: utf-8 -*-
"""按部署计划或宝塔批量格式在本机创建宝塔面板站点（本地 btpython 调用 panelSite）。

用法:
    /usr/bin/btpython create_baota_sites.py --plan <plan.tsv> [选项]
    /usr/bin/btpython create_baota_sites.py --batch-file <sites.txt> [选项]

工作模式:
    默认创建       迁移模式：要求站点目录与 wp-config.php 已部署；单写者锁定状态目录
                   -> 逐站预检 -> 调用 panelSite.AddSite(multiple=1) 创建站点并立即恢复
                   迁移 rewrite、补齐 .user.ini；全部结束后 nginx -t 并重载一次
    --new-site     普通新建网站模式：不要求站点目录或 wp-config.php 存在；创建后写入
                   WordPress 伪静态并保留已有 .user.ini 条目，空站保持宝塔默认
    --dry-run      只读预检与批处理预览：stdout 输出待创建站点的宝塔批量格式行，不修改站点/状态
    --report       只读对账：stdout 输出每站状态 TSV，stderr 输出汇总；不修改任何状态或文件

输入格式:
    --plan          deploy_recovery_sites.sh 生成的计划 TSV（source_domain/target_domain/user/layer）
    --batch-file    宝塔批量文本，每行: 域名|根目录|FTP|数据库|PHP版本；域名可逗号分隔多个，
                    首个为主域，其余为附加域名；FTP/数据库仅支持 0；仅支持 80 端口；
                    PHP 使用每行第 5 列的已安装两位版本；根目录 0/1 按宝塔语义解析为
                    <wwwroot>/<首个域名>，否则需为绝对路径（默认迁移模式还需包含 wp-config.php）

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
DEFAULT_WP_REWRITE_CONTENT = r"""
location /
{
	 try_files $uri $uri/ /index.php?$args;
}

rewrite /wp-admin$ $scheme://$host$uri/ permanent;

"""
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
    aliases: Tuple[str, ...] = ()
    php: str = ""

    @property
    def all_domains(self) -> Tuple[str, ...]:
        return (self.target, *self.aliases)

    @property
    def batch_domains(self) -> str:
        return ",".join(self.all_domains)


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


def validate_php_version(php: str) -> None:
    if not re.match(r"^[0-9]{2}$", php):
        raise ValueError(f"PHP 版本必须为两位版本号（如 85）: {php or '<空>'}")
    php_bin = Path("/www/server/php") / php / "bin" / "php"
    if not php_bin.is_file():
        raise ValueError(f"PHP 版本 {php} 未安装（缺少 {php_bin}）")
    enable_conf = Path("/www/server/nginx/conf") / f"enable-php-{php}.conf"
    if not enable_conf.is_file():
        raise ValueError(f"PHP 版本 {php} 缺少 nginx 配置: {enable_conf}")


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
                aliases=(f"www.{target}",),
            )
        )
    if not sites:
        raise ValueError(f"计划文件没有站点: {plan_path}")
    return sites


def normalize_batch_root(raw: str, target: str, wwwroot: Path, number: int) -> Path:
    if raw in ("0", "1"):
        return wwwroot / target
    if any(char.isspace() for char in raw):
        raise ValueError(f"批量文件第 {number} 行根目录不能包含空白字符: {raw or '<空>'}")
    if not raw.startswith("/"):
        raise ValueError(f"批量文件第 {number} 行根目录必须为绝对路径: {raw}")
    normalized = re.sub(r"/{2,}", "/", raw)
    if len(normalized) > 1:
        normalized = normalized.rstrip("/")
    return Path(normalized)


def load_batch_file(batch_path: Path, wwwroot: Path) -> List[SitePlan]:
    text = batch_path.read_text(encoding="utf-8-sig")
    sites: List[SitePlan] = []
    seen_domains: set[str] = set()
    seen_roots: set[str] = set()
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        parts = [part.strip() for part in line.split("|")]
        if len(parts) != 5:
            raise ValueError(
                f"批量文件第 {number} 行应为 5 列"
                f"（域名|根目录|FTP|数据库|PHP版本）: 实际 {len(parts)} 列"
            )
        domains_raw, root_raw, ftp_raw, sql_raw, php_raw = parts
        if not domains_raw:
            raise ValueError(f"批量文件第 {number} 行缺少域名")
        domains = [item.strip().lower() for item in domains_raw.split(",")]
        if any(not item for item in domains):
            raise ValueError(f"批量文件第 {number} 行域名列表存在空项: {domains_raw}")
        for domain in domains:
            if ":" in domain:
                raise ValueError(
                    f"批量文件第 {number} 行仅支持 80 端口，不能带端口: {domain}"
                )
            if not DOMAIN_RE.match(domain):
                raise ValueError(f"批量文件第 {number} 行域名不合法: {domain}")
            if domain in seen_domains:
                raise ValueError(f"批量文件第 {number} 行域名重复: {domain}")
            seen_domains.add(domain)
        if ftp_raw != "0":
            if ftp_raw == "1":
                raise ValueError(f"批量文件第 {number} 行不支持创建 FTP（FTP 字段必须为 0）")
            raise ValueError(f"批量文件第 {number} 行 FTP 字段仅支持 0: {ftp_raw or '<空>'}")
        if sql_raw != "0":
            if sql_raw == "1":
                raise ValueError(f"批量文件第 {number} 行不支持创建数据库（数据库字段必须为 0）")
            raise ValueError(
                f"批量文件第 {number} 行数据库字段仅支持 0: {sql_raw or '<空>'}"
            )
        if not php_raw:
            raise ValueError(f"批量文件第 {number} 行缺少 PHP 版本")
        try:
            validate_php_version(php_raw)
        except ValueError as exc:
            raise ValueError(f"批量文件第 {number} 行 {exc}") from exc
        target = domains[0]
        root = normalize_batch_root(root_raw, target, wwwroot, number)
        root_key = str(root).rstrip("/") or "/"
        if root_key in seen_roots:
            raise ValueError(f"批量文件第 {number} 行根目录重复: {root}")
        seen_roots.add(root_key)
        sites.append(
            SitePlan(
                source="",
                target=target,
                user="",
                layer="",
                root=root,
                aliases=tuple(domains[1:]),
                php=php_raw,
            )
        )
    if not sites:
        raise ValueError(f"批量文件没有站点: {batch_path}")
    return sites


def site_php(site: SitePlan, default_php: str) -> str:
    return site.php or default_php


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
            {"domain": site.target, "domainlist": list(site.aliases), "count": 0},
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
            for domain in site.all_domains:
                self.domains_by_name[f"{domain}:80"] = {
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
        rewrite_template: Optional[Path],
        open_basedir_extra: str,
        logger: Logger,
        *,
        new_site: bool = False,
        rewrite_bytes: Optional[bytes] = None,
    ) -> None:
        self.backend = backend
        self.state_dir = state_dir
        self.rewrite_template = rewrite_template
        self.open_basedir_extra = open_basedir_extra
        self.logger = logger
        self.new_site = new_site
        if rewrite_bytes is not None:
            self.template_bytes = rewrite_bytes
        elif rewrite_template is not None:
            self.template_bytes = rewrite_template.read_bytes()
        else:
            self.template_bytes = DEFAULT_WP_REWRITE_CONTENT.encode("utf-8")

    def _vhost_issues(self, site: SitePlan, site_id: str, php: str) -> List[str]:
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
            for expected in site.all_domains:
                if expected not in names:
                    issues.append(f"vhost_alias_missing:{expected}")
        if not re.search(rf"include\s+enable-php-{re.escape(php)}\.conf\s*;", text):
            issues.append(f"vhost_php_mismatch:{php}")
        for domain in site.all_domains:
            domain_row = self.backend.domains_by_name.get(f"{domain}:80")
            if not domain_row or str(domain_row.get("pid", "")) != site_id:
                if domain == site.target:
                    issues.append("domain_main_not_bound")
                else:
                    issues.append(f"domain_alias_not_bound:{domain}")
        return issues

    def _rewrite_issues(self, site: SitePlan) -> List[str]:
        rewrite = DEFAULT_REWRITE_DIR / f"{site.target}.conf"
        if not rewrite.is_file():
            return ["rewrite_missing"]
        try:
            if self.new_site:
                if not rewrite.read_text(
                    encoding="utf-8", errors="replace"
                ).strip():
                    return ["rewrite_empty"]
                return []
            if rewrite.read_bytes() != self.template_bytes:
                return ["rewrite_mismatch"]
        except OSError:
            return ["rewrite_unreadable"]
        return []

    def _user_ini_issues(self, site: SitePlan) -> List[str]:
        if self.new_site:
            return []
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
        if not self.new_site:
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
                or state_fields.get("domains", site.batch_domains) != site.batch_domains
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
        bound_domains = [
            (domain, self.backend.site_for_domain(domain)) for domain in site.all_domains
        ]

        if site_row is None:
            if path_row is not None:
                return Classification(
                    site=site,
                    action="conflict",
                    report_status="conflict",
                    note=f"path_bound_other_site:{path_row.get('name', '')}",
                )
            conflict_domain = next(
                ((domain, row) for domain, row in bound_domains if row is not None), None
            )
            if conflict_domain is not None:
                domain, conflict_site = conflict_domain
                conflict_name = conflict_site.get("name", "") if conflict_site else ""
                return Classification(
                    site=site,
                    action="conflict",
                    report_status="conflict",
                    note=f"domain_bound_other_site:{domain}:{conflict_name}",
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

        vhost_issues = self._vhost_issues(site, site_id, php)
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

    def verify_issues(self, site: SitePlan, php: str) -> List[str]:
        """只校验面板站点与后置文件，不读取状态标记或动作分类。"""
        self.backend.reload_maps()
        site_row = self.backend.sites_by_name.get(site.target.lower())
        if site_row is None:
            return ["panel_site_missing"]
        site_id = str(site_row.get("id", ""))
        if str(site_row.get("path", "")).rstrip("/") != str(site.root).rstrip("/"):
            return ["panel_path_mismatch"]
        issues = self._vhost_issues(site, site_id, php)
        issues.extend(self._rewrite_issues(site))
        issues.extend(self._user_ini_issues(site))
        return issues


@dataclass(frozen=True)
class UserIniSnapshot:
    content: bytes
    mode: int
    uid: int
    gid: int
    immutable: bool


def path_is_immutable(path: Path) -> bool:
    try:
        proc = subprocess.run(
            ["lsattr", "-d", str(path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=False,
        )
    except OSError:
        return False
    if proc.returncode != 0:
        return False
    parts = proc.stdout.strip().split()
    return bool(parts) and "i" in parts[0]


def merge_user_ini_content(original: str, current: str) -> str:
    original_lines = original.splitlines()
    has_open_original = any(
        line.strip().startswith("open_basedir=") for line in original_lines
    )
    current_open = next(
        (
            line.strip()
            for line in current.splitlines()
            if line.strip().startswith("open_basedir=")
        ),
        "",
    )
    lines = list(original_lines)
    if not has_open_original and current_open:
        lines.insert(0, current_open)
    text = "\n".join(lines)
    if text and not text.endswith("\n"):
        text += "\n"
    return text


class SiteCreator:
    def __init__(
        self,
        backend: PanelBackend,
        classifier: SiteClassifier,
        rewrite_template: Optional[Path],
        open_basedir_extra: str,
        logger: Logger,
        *,
        new_site: bool = False,
        rewrite_bytes: Optional[bytes] = None,
    ) -> None:
        self.backend = backend
        self.classifier = classifier
        self.rewrite_template = rewrite_template
        self.open_basedir_extra = open_basedir_extra
        self.logger = logger
        self.new_site = new_site
        if rewrite_bytes is not None:
            self.rewrite_bytes = rewrite_bytes
        elif rewrite_template is not None:
            self.rewrite_bytes = rewrite_template.read_bytes()
        else:
            self.rewrite_bytes = DEFAULT_WP_REWRITE_CONTENT.encode("utf-8")

    def restore_rewrite(self, site: SitePlan) -> None:
        atomic_write_bytes(
            DEFAULT_REWRITE_DIR / f"{site.target}.conf",
            self.rewrite_bytes,
            0o644,
        )

    def snapshot_user_ini(self, site: SitePlan) -> Optional[UserIniSnapshot]:
        ini = site.root / ".user.ini"
        if not ini.is_file():
            return None
        try:
            stat = ini.stat()
            content = ini.read_bytes()
        except OSError:
            return None
        return UserIniSnapshot(
            content=content,
            mode=stat.st_mode & 0o7777 or 0o644,
            uid=stat.st_uid,
            gid=stat.st_gid,
            immutable=path_is_immutable(ini),
        )

    def restore_user_ini(
        self, site: SitePlan, snapshot: Optional[UserIniSnapshot]
    ) -> None:
        if snapshot is None:
            return
        ini = site.root / ".user.ini"
        with contextlib.suppress(OSError):
            subprocess.run(
                ["chattr", "-i", str(ini)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        current = ""
        if ini.is_file():
            try:
                current = ini.read_text(encoding="utf-8", errors="replace")
            except OSError:
                current = ""
        original = snapshot.content.decode("utf-8", errors="replace")
        merged = merge_user_ini_content(original, current)
        atomic_write_text(ini, merged, snapshot.mode)
        chown = getattr(os, "chown", None)
        if callable(chown):
            with contextlib.suppress(OSError):
                chown(ini, snapshot.uid, snapshot.gid)
        if snapshot.immutable:
            with contextlib.suppress(OSError):
                subprocess.run(
                    ["chattr", "+i", str(ini)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )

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

    def verify(self, site: SitePlan, php: str) -> List[str]:
        return self.classifier.verify_issues(site, php)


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
            "按 deploy_recovery_sites.sh 生成的计划 TSV 或宝塔批量文本，在本机通过宝塔面板内部\n"
            "panelSite 批量创建站点。计划模式固定绑定 <target> 与 www.<target>，根目录由部署布局推导；\n"
            "批量文件模式按每行指定主域、附加域名、根目录与 PHP 版本；两者均 FTP=0、数据库=0。\n"
            "默认迁移模式要求目标站点目录与 wp-config.php 已部署，每站创建后恢复 rewrite 模板与\n"
            "补齐 .user.ini 的 /www；--new-site 为普通新建网站模式，不要求站点已部署，创建后写入\n"
            "WordPress 伪静态并保留已有 .user.ini 条目。"
        ),
        epilog=(
            "前置条件:\n"
            "  - 仅可在本机宝塔 Linux 环境通过 /usr/bin/btpython 运行\n"
            "  - 输入使用 --plan（deploy_recovery_sites.sh 生成的计划 TSV）或 --batch-file\n"
            "    （宝塔批量格式，每行: 域名|根目录|FTP|数据库|PHP版本）二选一\n"
            "  - 迁移模式要求目标站点根目录与 wp-config.php 已部署、rewrite 模板存在；\n"
            "    --new-site 不要求站点目录存在，默认写入内置 WordPress 伪静态\n"
            "  - --batch-file 的 FTP/数据库字段仅支持 0；不支持带端口域名；PHP 版本取每行第 5 列\n"
            "  - 以 root 执行；状态目录单写者锁；不创建 FTP/数据库，不删除 WordPress 数据\n\n"
            "示例:\n"
            "  # 只读预览单站/全量批处理格式\n"
            "  btpython /path/to/create_baota_sites.py --plan /path/to/plan.tsv --dry-run\n"
            "  btpython /path/to/create_baota_sites.py --batch-file /path/to/sites.txt --dry-run\n\n"
            "  # 单站冒烟创建\n"
            "  btpython /path/to/create_baota_sites.py --plan /path/to/plan.tsv --only target.example.com\n"
            "  btpython /path/to/create_baota_sites.py --batch-file /path/to/sites.txt --new-site --only target.example.com\n\n"
            "  # 续跑全量（已完成的站点自动跳过）\n"
            "  btpython /path/to/create_baota_sites.py --plan /path/to/plan.tsv\n"
            "  btpython /path/to/create_baota_sites.py --batch-file /path/to/sites.txt --new-site\n\n"
            "  # 只读对账\n"
            "  btpython /path/to/create_baota_sites.py --plan /path/to/plan.tsv --report\n"
            "  btpython /path/to/create_baota_sites.py --batch-file /path/to/sites.txt --new-site --report\n"
        ),
    )
    input_group = parser.add_mutually_exclusive_group(required=True)
    input_group.add_argument("--plan", help="部署计划 TSV 文件（deploy_recovery_sites.sh 生成）")
    input_group.add_argument(
        "--batch-file",
        help="宝塔批量站点文本（每行: 域名|根目录|FTP|数据库|PHP版本；FTP/数据库仅支持 0）",
    )
    parser.add_argument(
        "--php",
        default=None,
        help=f"部署计划模式的 PHP 版本（默认: {DEFAULT_PHP}；--batch-file 使用每行第 5 列）",
    )
    parser.add_argument(
        "--wwwroot",
        default=str(DEFAULT_WWWROOT),
        help=f"站点文件根目录（默认: {DEFAULT_WWWROOT}）",
    )
    parser.add_argument(
        "--state-dir",
        help="持久状态目录（默认: <输入文件目录>/baota_site_create_status）",
    )
    parser.add_argument(
        "--log-dir",
        help="日志与逐项结果目录（默认: <输入文件目录>/baota_site_create_logs_<时间戳>）",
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
        "--new-site",
        action="store_true",
        help=(
            "普通新建网站模式：不要求站点目录或 wp-config.php 已存在，"
            "创建后写入 WordPress 伪静态；已有 .user.ini 时保留原条目，空站保持宝塔默认"
        ),
    )
    parser.add_argument(
        "--rewrite-template",
        default="",
        help=(
            "伪静态模板文件；迁移模式默认使用 "
            f"{DEFAULT_REWRITE_TEMPLATE}；--new-site 未指定时使用内置 WordPress 规则"
        ),
    )
    parser.add_argument(
        "--open-basedir-extra",
        default=DEFAULT_OPEN_BASEDIR_EXTRA,
        help=f"迁移模式追加到 .user.ini open_basedir 的共享目录（默认: {DEFAULT_OPEN_BASEDIR_EXTRA}）",
    )
    return parser


def resolve_rewrite_config(
    args: argparse.Namespace, parser: argparse.ArgumentParser
) -> Tuple[Optional[Path], Optional[bytes]]:
    explicit = str(args.rewrite_template or "").strip()
    if args.new_site:
        if explicit:
            path = Path(explicit)
            if not path.is_file() or not os.access(path, os.R_OK):
                parser.error(f"rewrite 模板不存在或不可读: {path}")
            return path, None
        return None, DEFAULT_WP_REWRITE_CONTENT.encode("utf-8")
    path = Path(explicit) if explicit else DEFAULT_REWRITE_TEMPLATE
    if not path.is_file() or not os.access(path, os.R_OK):
        parser.error(f"rewrite 模板不存在或不可读: {path}")
    return path, None


def validate_common(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    if args.quiet and args.verbose:
        parser.error("--quiet 与 --verbose 不能同时使用")
    if args.dry_run and args.report:
        parser.error("--dry-run 与 --report 不能同时使用")
    if args.progress_interval < 1 or args.progress_interval > 3600:
        parser.error("--progress-interval 必须在 1-3600 之间")
    if args.heartbeat_interval < 1 or args.heartbeat_interval > 3600:
        parser.error("--heartbeat-interval 必须在 1-3600 之间")
    if args.batch_file is not None and args.php is not None:
        parser.error("--php 仅用于 --plan 模式；--batch-file 的 PHP 版本取自每行第 5 列")
    if args.plan is not None:
        if args.php is None:
            args.php = DEFAULT_PHP
        try:
            validate_php_version(args.php)
        except ValueError as exc:
            parser.error(str(exc))

    input_path = Path(args.batch_file if args.batch_file is not None else args.plan)
    input_label = "批量文件" if args.batch_file is not None else "计划文件"
    if not input_path.is_file() or not os.access(input_path, os.R_OK):
        parser.error(f"{input_label}不存在或不可读: {input_path}")
    wwwroot = Path(args.wwwroot)
    if (
        not args.new_site
        and not args.dry_run
        and not args.report
        and not wwwroot.is_dir()
    ):
        parser.error(f"站点根目录不存在: {wwwroot}")
    rewrite_template, rewrite_bytes = resolve_rewrite_config(args, parser)
    args._rewrite_template_path = rewrite_template
    args._rewrite_bytes = rewrite_bytes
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
    input_path = Path(args.batch_file if args.batch_file is not None else args.plan)
    input_format = "baota" if args.batch_file is not None else "plan"
    default_php = args.php if args.php is not None else DEFAULT_PHP
    wwwroot = Path(args.wwwroot)
    rewrite_template = args._rewrite_template_path
    rewrite_bytes = args._rewrite_bytes
    state_dir = (
        Path(args.state_dir)
        if args.state_dir
        else input_path.parent / "baota_site_create_status"
    )
    timestamp_text = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_dir = (
        Path(args.log_dir)
        if args.log_dir
        else input_path.parent / f"baota_site_create_logs_{timestamp_text}"
    )
    results_file = Path(args.results) if args.results else log_dir / "results.tsv"
    results_dir = log_dir / "results.d"

    try:
        if args.batch_file is not None:
            all_sites = load_batch_file(input_path, wwwroot)
        else:
            all_sites = load_plan(input_path, wwwroot)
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
        new_site=args.new_site,
        rewrite_bytes=rewrite_bytes,
    )

    if args.report:
        stdout = sys.stdout
        print(RESULT_HEADER, file=stdout)
        counts = {"ok": 0, "missing": 0, "incomplete": 0, "conflict": 0}
        for site in sites:
            php = site_php(site, default_php)
            item = classifier.classify(site, php)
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
                        php,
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
        print(
            f"[{timestamp()}] [对账] 输入文件: {input_path} (format={input_format})",
            file=sys.stderr,
        )
        print(f"[{timestamp()}] [对账] 状态目录: {state_dir}", file=sys.stderr)
        return 0

    if args.dry_run:
        classifications = [
            (site, classifier.classify(site, site_php(site, default_php))) for site in sites
        ]
        for site, item in classifications:
            if item.action == "create":
                php = site_php(site, default_php)
                print(f"{site.batch_domains}|{site.root}|0|0|{php}")
        counts = {action: 0 for action in ("create", "repair", "skip", "conflict")}
        conflicts: List[Classification] = []
        for _site, item in classifications:
            counts[item.action] = counts.get(item.action, 0) + 1
            if item.conflict:
                conflicts.append(item)
        php_label = default_php if input_format == "plan" else "per-line"
        logger.notice(
            f"[预检] 计划={len(sites)} 待创建={counts.get('create', 0)} "
            f"待修复={counts.get('repair', 0)} 已完成跳过={counts.get('skip', 0)} "
            f"冲突={counts.get('conflict', 0)} php={php_label}"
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
            classifications = [
                (site, classifier.classify(site, site_php(site, default_php)))
                for site in sites
            ]
            conflicts = [item for _site, item in classifications if item.conflict]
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
                "create": sum(1 for _site, item in classifications if item.action == "create"),
                "repair": sum(1 for _site, item in classifications if item.action == "repair"),
                "skip": sum(1 for _site, item in classifications if item.action == "skip"),
            }
            log_dir.mkdir(parents=True, exist_ok=True)
            results_dir.mkdir(parents=True, exist_ok=True)
            php_label = default_php if input_format == "plan" else "per-line"
            domains_label = "main+www" if input_format == "plan" else "per-line"
            logger.info(
                f"[启动] run_id={run_id} format={input_format} "
                f"mode={'new-site' if args.new_site else 'migration'} "
                f"plan_total={len(all_sites)} "
                f"selected={len(sites)} pending_create={counts_actions['create']} "
                f"pending_repair={counts_actions['repair']} skipped={counts_actions['skip']} "
                f"php={php_label} domains={domains_label} concurrency=1 "
                f"progress_interval={args.progress_interval}s "
                f"heartbeat_interval={args.heartbeat_interval}s"
            )
            logger.info(
                f"[启动] input={input_path} format={input_format} state_dir={state_dir} "
                f"log_dir={log_dir} results={results_file}"
            )

            creator = SiteCreator(
                backend=backend,
                classifier=classifier,
                rewrite_template=rewrite_template,
                open_basedir_extra=args.open_basedir_extra,
                logger=logger,
                new_site=args.new_site,
                rewrite_bytes=rewrite_bytes,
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

            for index, (site, item) in enumerate(classifications, start=1):
                php = site_php(site, default_php)
                if STOP_SIGNAL:
                    interrupted = True
                    break
                task_started = time.time()
                heartbeat.set_task(index, total, site.target)
                logger.info(
                    f"[任务 {index}/{total}] 开始处理: target={site.target} action={item.action} "
                    f"source={site.source} path={site.root} php={php}"
                    f"{(' note=' + item.note) if item.note else ''}"
                )
                status = "failed"
                site_id = item.site_id
                note = ""
                log_file_path = ""
                user_ini_snapshot: Optional[UserIniSnapshot] = None
                log_lines = [
                    f"[{timestamp()}] run_id={run_id} task={index}/{total} "
                    f"source={site.source} target={site.target} action={item.action} "
                    f"path={site.root} php={php}",
                    f"[{timestamp()}] preflight_issues={item.note or 'none'}",
                ]
                try:
                    if item.action == "skip":
                        status = "skipped"
                        note = "existing_ok"
                        site_id = item.site_id
                    elif item.action == "repair":
                        creator.restore_rewrite(site)
                        if not args.new_site:
                            creator.fix_user_ini(site)
                        verify_issues = creator.verify(site, php)
                        if verify_issues:
                            raise RuntimeError(";".join(verify_issues))
                        status = "repaired"
                        note = item.note or "rewrite_user_ini_repaired"
                        log_lines.append(f"[{timestamp()}] repair_done={note}")
                    else:
                        if args.new_site:
                            user_ini_snapshot = creator.snapshot_user_ini(site)
                            log_lines.append(
                                f"[{timestamp()}] user_ini_snapshot="
                                f"{'present' if user_ini_snapshot else 'none'}"
                            )
                        try:
                            result = backend.add_site(site, php)
                            logger.debug(f"AddSite 返回: {sanitize_field(result)}")
                            site_id = str(result.get("siteId", ""))
                            log_lines.append(f"[{timestamp()}] AddSite OK site_id={site_id}")
                        finally:
                            creator.restore_rewrite(site)
                            log_lines.append(f"[{timestamp()}] rewrite_written={site.target}.conf")
                        if args.new_site:
                            creator.restore_user_ini(site, user_ini_snapshot)
                            log_lines.append(
                                f"[{timestamp()}] user_ini="
                                f"{'restored' if user_ini_snapshot else 'kept_default'}"
                            )
                        else:
                            creator.fix_user_ini(site)
                            log_lines.append(f"[{timestamp()}] user_ini_updated={site.root}/.user.ini")
                        verify_issues = creator.verify(site, php)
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
                        if args.new_site and user_ini_snapshot is not None:
                            with contextlib.suppress(Exception):
                                creator.restore_user_ini(site, user_ini_snapshot)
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
                        results_dir, site, status, site_id, php, note, log_file_path
                    )
                    if status == "failed":
                        write_state_marker(
                            state_dir,
                            site,
                            "failed",
                            php,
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
                            php,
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
            logger.notice(f"[汇总] 输入站点数: {len(all_sites)}，本次处理: {total}，未处理: {total - completed}")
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
                    logger.notice(f"  {site.source or '-'} -> {site.target} note={note}")
                if input_format == "baota":
                    rerun_cmd = (
                        f"btpython {Path(__file__).resolve()} --batch-file {input_path} "
                        f"--state-dir {state_dir}"
                    )
                else:
                    rerun_cmd = (
                        f"btpython {Path(__file__).resolve()} --plan {input_path} "
                        f"--php {default_php} --state-dir {state_dir}"
                    )
                if args.new_site:
                    rerun_cmd += " --new-site"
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
