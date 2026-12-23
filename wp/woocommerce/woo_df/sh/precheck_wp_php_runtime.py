"""precheck_wp_php_runtime.py - 检查 WordPress 站点的 PHP 运行时配置与加载风险。

只读扫描 ``<root>/*/*/wordpress/wp-config.php`` 布局的站点，汇总：
- nginx vhost 引用的 PHP 版本（``enable-php-<版本>.conf`` 对应 ``/www/server/php/<版本>``）；
- ``php.ini``、PHP-FPM pool（``php_admin_value``/``php_value``）与站点 ``.user.ini`` 中
  的 ``memory_limit``、``max_execution_time``、上传限制，以及 ``wp-config.php`` 的
  ``WP_MEMORY_LIMIT``/``WP_MAX_MEMORY_LIMIT``；
- 站点错误日志最近的 ``Allowed memory size ... exhausted`` 与
  ``Maximum execution time ... exceeded`` 致命错误（区分当前配置修改前后）；
- 已启用的 WooCommerce、Elementor、Yoast 等重插件。

脚本只读，不修改 PHP 配置或数据库。默认把低内存、当前配置修改后仍出现致命错误等情况标为
``fail``，历史错误或接近阈值标为 ``warn``，其余为 ``ok``；存在 ``fail`` 或配置扫描异常时
退出码为 1，只有 ``warn`` 时为 0。

用法:
    python3 precheck_wp_php_runtime.py --site ukhomepartsclub.com
    python3 precheck_wp_php_runtime.py --user zy --report /tmp/php_runtime.tsv
    python3 precheck_wp_php_runtime.py --min-memory-mb 256 --log-window-hours 48
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_ROOT = Path("/www/wwwroot")
DEFAULT_VHOST_DIR = Path("/www/server/panel/vhost/nginx")
DEFAULT_PHP_ROOT = Path("/www/server/php")
DEFAULT_LOG_DIR = Path("/www/wwwlogs")
DEFAULT_MIN_MEMORY_MB = 256
DEFAULT_CRITICAL_MEMORY_MB = 128
DEFAULT_LOG_WINDOW_HOURS = 24
DEFAULT_LOG_TAIL_BYTES = 2_000_000

DOMAIN_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?$")
SIZE_RE = re.compile(r"^([+-]?\d+)\s*([KMGTP]?)B?$", re.IGNORECASE)
VHOST_PHP_RE = re.compile(r"enable-php-(?:cgi-)?([0-9]+)\.conf")
LOG_TIMESTAMP_RE = re.compile(r"^(\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2})")
WP_MEMORY_CONST_RE = re.compile(
    r"define\s*\(\s*['\"](WP_MEMORY_LIMIT|WP_MAX_MEMORY_LIMIT)['\"]\s*,"
    r"\s*['\"]([^'\"]+)['\"]\s*\)"
)
HEAVY_PLUGINS = (
    ("woocommerce", "wp-content/plugins/woocommerce/woocommerce.php"),
    ("elementor", "wp-content/plugins/elementor/elementor.php"),
    ("elementor-pro", "wp-content/plugins/elementor-pro/elementor-pro.php"),
    ("yoast", "wp-content/plugins/wordpress-seo/wp-seo.php"),
)


def log(message: str) -> None:
    print(message, file=sys.stderr)


@dataclass
class SiteInfo:
    root: Path
    user: str
    domain: str


@dataclass
class LogSummary:
    mem_fatals: int = 0
    mem_fatals_since_config: int = 0
    last_mem_fatal: str = ""
    exec_fatals: int = 0
    exec_fatals_since_config: int = 0
    last_exec_fatal: str = ""


@dataclass
class SiteCheck:
    site: SiteInfo
    php_version: str = ""
    memory_source: str = ""
    base_memory_limit: str = ""
    effective_memory_limit: str = ""
    effective_memory_source: str = ""
    wp_memory_limit: str = ""
    wp_max_memory_limit: str = ""
    max_execution_time: str = ""
    post_max_size: str = ""
    upload_max_filesize: str = ""
    stack: list[str] = field(default_factory=list)
    config_mtime: str = ""
    log: LogSummary = field(default_factory=LogSummary)
    risk: str = "ok"
    detail: str = ""


def parse_size_bytes(value: str) -> int | None:
    """把 PHP 的 128M/1G/-1 等写法转换为字节数；-1 表示无限制。"""
    raw = (value or "").strip().strip("\"'")
    if not raw:
        return None
    if raw == "-1":
        return -1
    match = SIZE_RE.fullmatch(raw)
    if not match:
        return None
    number = int(match.group(1))
    unit = match.group(2).upper()
    multiplier = {
        "": 1,
        "K": 1024,
        "M": 1024**2,
        "G": 1024**3,
        "T": 1024**4,
        "P": 1024**5,
    }[unit]
    return number * multiplier


def format_bytes(value: int | None) -> str:
    """以 PHP 常用单位格式化字节数，便于阅读报告。"""
    if value is None:
        return ""
    if value == -1:
        return "unlimited"
    if value < 0:
        return str(value)
    for factor, suffix in (
        (1024**4, "T"),
        (1024**3, "G"),
        (1024**2, "M"),
        (1024, "K"),
    ):
        if value >= factor and value % factor == 0:
            return f"{value // factor}{suffix}"
    for factor, suffix in (
        (1024**3, "G"),
        (1024**2, "M"),
        (1024, "K"),
    ):
        if value >= factor:
            return f"{value / factor:.1f}{suffix}"
    return str(value)


def parse_ini_values(text: str) -> dict[str, str]:
    """解析 php.ini、.user.ini 或 php-fpm.conf 中的 key=value。"""
    values: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith((";", "#", "[")):
            continue
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().lower()
        value = value.strip()
        if not key:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        else:
            value = re.split(r"\s+;", value, 1)[0].strip()
        values[key] = value
    return values


def strip_php_comments(text: str) -> str:
    """移除 PHP 源码中的块注释与行注释，避免误读注释里的 define。"""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    lines: list[str] = []
    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith(("//", "#")):
            continue
        lines.append(line)
    return "\n".join(lines)


def parse_wp_memory_constants(config_path: Path) -> tuple[str, str]:
    """读取 wp-config.php 中的 WP_MEMORY_LIMIT 与 WP_MAX_MEMORY_LIMIT。"""
    if not config_path.is_file():
        return "", ""
    try:
        text = config_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return "", ""
    found: dict[str, str] = {}
    for match in WP_MEMORY_CONST_RE.finditer(strip_php_comments(text)):
        found[match.group(1)] = match.group(2).strip()
    return found.get("WP_MEMORY_LIMIT", ""), found.get("WP_MAX_MEMORY_LIMIT", "")


def parse_vhost_php_version(vhost_path: Path) -> str:
    """从 nginx vhost 配置中提取 enable-php-<版本>.conf 的版本号。"""
    if not vhost_path.is_file():
        return ""
    try:
        text = vhost_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""
    match = VHOST_PHP_RE.search(text)
    return match.group(1) if match else ""


def infer_php_version(
    domain: str, vhost_dir: Path, php_root: Path
) -> str:
    version = parse_vhost_php_version(vhost_dir / f"{domain}.conf")
    if version:
        return version
    try:
        candidates = sorted(p.name for p in php_root.iterdir() if p.is_dir())
    except OSError:
        candidates = []
    if len(candidates) == 1:
        return candidates[0]
    return ""


def parse_fpm_pool_values(php_dir: Path) -> dict[str, str]:
    """读取 PHP-FPM 全局与 pool 配置文件中的 php_admin_value/php_value。"""
    if not php_dir.is_dir():
        return {}
    etc_dir = php_dir / "etc"
    files: list[Path] = []
    main_conf = etc_dir / "php-fpm.conf"
    if main_conf.is_file():
        files.append(main_conf)
    pool_dir = etc_dir / "php-fpm.d"
    if pool_dir.is_dir():
        files.extend(
            sorted(
                p
                for p in pool_dir.glob("*.conf")
                if p.is_file() and p.name != "www.conf.default"
            )
        )
    values: dict[str, str] = {}
    for path in files:
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        values.update(parse_ini_values(text))
    return values


def resolve_setting(
    name: str,
    php_ini: dict[str, str],
    pool: dict[str, str],
    user_ini: dict[str, str],
) -> tuple[str, str, bool]:
    """按 PHP-FPM 优先级解析配置，返回 (值, 来源, 是否为不可覆盖的 admin 值)。"""
    admin_key = f"php_admin_value[{name}]"
    if pool.get(admin_key):
        return pool[admin_key], "php_admin_value", True
    if user_ini.get(name):
        return user_ini[name], ".user.ini", False
    pool_key = f"php_value[{name}]"
    if pool.get(pool_key):
        return pool[pool_key], "php-fpm pool", False
    if php_ini.get(name):
        return php_ini[name], "php.ini", False
    return "", "", False


def resolve_effective_memory(
    base_value: str,
    base_source: str,
    fixed_by_pool: bool,
    wp_memory_limit: str,
) -> tuple[str, str]:
    """估算前台请求实际可用的 memory_limit。

    PHP-FPM 的 php_admin_value 不可被 ini_set 覆盖；否则 WordPress 在前台只会把
    memory_limit 抬高到 WP_MEMORY_LIMIT，不会降低已更高的 PHP 限制。
    """
    base_bytes = parse_size_bytes(base_value)
    if base_bytes is None:
        if wp_memory_limit:
            wp_bytes = parse_size_bytes(wp_memory_limit)
            if wp_bytes is not None:
                return format_bytes(wp_bytes), "WP_MEMORY_LIMIT"
        return base_value, base_source
    if base_bytes == -1:
        return "unlimited", base_source
    effective = base_bytes
    source = base_source or "php.ini"
    if not fixed_by_pool and wp_memory_limit:
        wp_bytes = parse_size_bytes(wp_memory_limit)
        if wp_bytes is not None and wp_bytes != -1 and wp_bytes > effective:
            effective = wp_bytes
            source = "WP_MEMORY_LIMIT"
    return format_bytes(effective), source


def parse_error_log(
    log_path: Path,
    since: dt.datetime,
    config_mtime: dt.datetime,
    tail_bytes: int,
) -> LogSummary:
    """统计最近时间窗内的内存耗尽/执行超时致命错误。"""
    summary = LogSummary()
    if not log_path.is_file():
        return summary
    try:
        with log_path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            if size > tail_bytes:
                handle.seek(size - tail_bytes)
                data = handle.read()
                newline = data.find(b"\n")
                if newline != -1:
                    data = data[newline + 1 :]
            else:
                handle.seek(0)
                data = handle.read()
    except OSError:
        return summary
    text = data.decode("utf-8", errors="replace")
    for line in text.splitlines():
        match = LOG_TIMESTAMP_RE.match(line)
        if not match:
            continue
        try:
            timestamp = dt.datetime.strptime(match.group(1), "%Y/%m/%d %H:%M:%S")
        except ValueError:
            continue
        if timestamp < since:
            continue
        if "Allowed memory size" in line and "exhausted" in line:
            summary.mem_fatals += 1
            summary.last_mem_fatal = timestamp.strftime("%Y-%m-%d %H:%M:%S")
            if timestamp >= config_mtime:
                summary.mem_fatals_since_config += 1
        if "Maximum execution time of" in line and "exceeded" in line:
            summary.exec_fatals += 1
            summary.last_exec_fatal = timestamp.strftime("%Y-%m-%d %H:%M:%S")
            if timestamp >= config_mtime:
                summary.exec_fatals_since_config += 1
    return summary


def detect_heavy_stack(site_root: Path) -> list[str]:
    stack: list[str] = []
    for name, relative in HEAVY_PLUGINS:
        if (site_root / relative).is_file():
            stack.append(name)
    return stack


def evaluate_risk(
    check: SiteCheck,
    min_memory_mb: int,
    critical_memory_mb: int,
) -> tuple[str, str]:
    """根据有效内存、重插件、执行时间和日志证据给出风险等级与说明。"""
    notes: list[str] = []
    min_bytes = min_memory_mb * 1024**2
    critical_bytes = critical_memory_mb * 1024**2
    effective = parse_size_bytes(check.effective_memory_limit)
    heavy = bool(
        set(check.stack) & {"woocommerce", "elementor", "elementor-pro", "yoast"}
    )
    summary = check.log
    risk = "ok"

    if effective is None:
        risk = "warn"
        notes.append("未找到 PHP 配置或 memory_limit 无法解析")
    else:
        low_memory = effective != -1 and effective < min_bytes
        critical_memory = effective != -1 and effective <= critical_bytes
        if low_memory:
            notes.append(
                f"effective memory_limit={check.effective_memory_limit} "
                f"< 建议 {min_memory_mb}M"
            )
        if critical_memory:
            risk = "fail"
        elif low_memory and heavy:
            risk = "fail"
            notes.append("已启用重插件 " + ",".join(check.stack))
        elif low_memory:
            risk = "warn"

    if summary.mem_fatals_since_config:
        risk = "fail"
        notes.append(
            f"配置修改后仍有内存耗尽致命错误 {summary.mem_fatals_since_config} 次"
            f"（最后 {summary.last_mem_fatal}）"
        )
    elif summary.mem_fatals:
        if risk == "ok":
            risk = "warn"
        notes.append(
            f"时间窗内历史内存耗尽 {summary.mem_fatals} 次"
            f"（最后 {summary.last_mem_fatal}，早于当前配置）"
        )

    if summary.exec_fatals_since_config:
        risk = "fail"
        notes.append(
            f"配置修改后仍有执行超时致命错误 {summary.exec_fatals_since_config} 次"
            f"（最后 {summary.last_exec_fatal}）"
        )
    elif summary.exec_fatals:
        if risk == "ok":
            risk = "warn"
        notes.append(
            f"时间窗内历史执行超时 {summary.exec_fatals} 次"
            f"（最后 {summary.last_exec_fatal}，早于当前配置）"
        )

    try:
        execution = int(check.max_execution_time)
    except (TypeError, ValueError):
        execution = 0
    if 0 < execution < 60:
        if risk == "ok":
            risk = "warn"
        notes.append(f"max_execution_time={execution}s < 60s")

    return risk, "; ".join(notes)


def discover_sites(root: Path) -> list[SiteInfo]:
    sites: list[SiteInfo] = []
    if not root.is_dir():
        return sites
    for config_path in sorted(root.glob("*/*/wordpress/wp-config.php")):
        site_root = config_path.parent
        domain = site_root.parent.name
        if not DOMAIN_RE.fullmatch(domain):
            continue
        user = site_root.parent.parent.name
        sites.append(SiteInfo(root=site_root, user=user, domain=domain))
    return sites


def load_site_file(path: Path | None) -> set[str]:
    domains: set[str] = set()
    if path is None:
        return domains
    if not path.is_file():
        raise ValueError(f"站点清单不存在: {path}")
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if not DOMAIN_RE.fullmatch(line):
            raise ValueError(f"站点清单第 {lineno} 行域名无效: {line!r}")
        domains.add(line.lower())
    return domains


def inspect_site(
    site: SiteInfo,
    *,
    vhost_dir: Path,
    php_root: Path,
    log_dir: Path,
    log_window_hours: float,
    log_tail_bytes: int,
    now: dt.datetime,
    min_memory_mb: int,
    critical_memory_mb: int,
) -> SiteCheck:
    check = SiteCheck(site=site)
    version = infer_php_version(site.domain, vhost_dir, php_root)
    check.php_version = version
    php_ini: dict[str, str] = {}
    pool: dict[str, str] = {}
    config_files: list[Path] = []
    if version:
        php_dir = php_root / version
        ini_path = php_dir / "etc" / "php.ini"
        if ini_path.is_file():
            config_files.append(ini_path)
            php_ini = parse_ini_values(
                ini_path.read_text(encoding="utf-8", errors="ignore")
            )
        fpm_conf = php_dir / "etc" / "php-fpm.conf"
        if fpm_conf.is_file():
            config_files.append(fpm_conf)
        pool_dir = php_dir / "etc" / "php-fpm.d"
        if pool_dir.is_dir():
            config_files.extend(
                sorted(
                    p
                    for p in pool_dir.glob("*.conf")
                    if p.is_file() and p.name != "www.conf.default"
                )
            )
        pool = parse_fpm_pool_values(php_dir)

    user_ini_path = site.root / ".user.ini"
    user_ini: dict[str, str] = {}
    if user_ini_path.is_file():
        config_files.append(user_ini_path)
        user_ini = parse_ini_values(
            user_ini_path.read_text(encoding="utf-8", errors="ignore")
        )
    wp_config = site.root / "wp-config.php"
    if wp_config.is_file():
        config_files.append(wp_config)
    check.wp_memory_limit, check.wp_max_memory_limit = parse_wp_memory_constants(
        wp_config
    )

    base_value, base_source, fixed = resolve_setting(
        "memory_limit", php_ini, pool, user_ini
    )
    check.base_memory_limit = base_value
    check.memory_source = base_source
    (
        check.effective_memory_limit,
        check.effective_memory_source,
    ) = resolve_effective_memory(
        base_value, base_source, fixed, check.wp_memory_limit
    )
    check.max_execution_time, _, _ = resolve_setting(
        "max_execution_time", php_ini, pool, user_ini
    )
    check.post_max_size, _, _ = resolve_setting(
        "post_max_size", php_ini, pool, user_ini
    )
    check.upload_max_filesize, _, _ = resolve_setting(
        "upload_max_filesize", php_ini, pool, user_ini
    )
    check.stack = detect_heavy_stack(site.root)

    config_mtime_ts = 0.0
    for path in config_files:
        try:
            config_mtime_ts = max(config_mtime_ts, path.stat().st_mtime)
        except OSError:
            continue
    config_mtime = dt.datetime.fromtimestamp(
        config_mtime_ts if config_mtime_ts else now.timestamp()
    )
    check.config_mtime = config_mtime.strftime("%Y-%m-%d %H:%M:%S")
    since = now - dt.timedelta(hours=log_window_hours)
    check.log = parse_error_log(
        log_dir / f"{site.domain}.error.log",
        since=since,
        config_mtime=config_mtime,
        tail_bytes=log_tail_bytes,
    )
    check.risk, check.detail = evaluate_risk(
        check, min_memory_mb=min_memory_mb, critical_memory_mb=critical_memory_mb
    )
    return check


def write_report_row(writer: csv.DictWriter, check: SiteCheck) -> None:
    writer.writerow(
        {
            "user": check.site.user,
            "domain": check.site.domain,
            "php_version": check.php_version,
            "memory_source": check.memory_source,
            "base_memory_limit": check.base_memory_limit,
            "effective_memory_limit": check.effective_memory_limit,
            "effective_memory_source": check.effective_memory_source,
            "wp_memory_limit": check.wp_memory_limit,
            "wp_max_memory_limit": check.wp_max_memory_limit,
            "max_execution_time": check.max_execution_time,
            "post_max_size": check.post_max_size,
            "upload_max_filesize": check.upload_max_filesize,
            "stack": ",".join(check.stack),
            "config_mtime": check.config_mtime,
            "mem_fatals_window": check.log.mem_fatals,
            "mem_fatals_since_config": check.log.mem_fatals_since_config,
            "last_mem_fatal": check.log.last_mem_fatal,
            "exec_fatals_window": check.log.exec_fatals,
            "exec_fatals_since_config": check.log.exec_fatals_since_config,
            "last_exec_fatal": check.log.last_exec_fatal,
            "risk": check.risk,
            "detail": check.detail,
        }
    )


REPORT_FIELDS = [
    "user",
    "domain",
    "php_version",
    "memory_source",
    "base_memory_limit",
    "effective_memory_limit",
    "effective_memory_source",
    "wp_memory_limit",
    "wp_max_memory_limit",
    "max_execution_time",
    "post_max_size",
    "upload_max_filesize",
    "stack",
    "config_mtime",
    "mem_fatals_window",
    "mem_fatals_since_config",
    "last_mem_fatal",
    "exec_fatals_window",
    "exec_fatals_since_config",
    "last_exec_fatal",
    "risk",
    "detail",
]


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "只读预检 WordPress 站点 PHP 运行时配置，定位 memory_limit 过低、"
            "执行超时与重插件/错误日志风险。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例:\n"
            "  python3 precheck_wp_php_runtime.py --site ukhomepartsclub.com\n"
            "  python3 precheck_wp_php_runtime.py --root /www/wwwroot --report /tmp/php_runtime.tsv\n"
            "  python3 precheck_wp_php_runtime.py --user zy --log-window-hours 48\n"
        ),
    )
    parser.add_argument("--root", default=str(DEFAULT_ROOT), help="站点根目录（默认: /www/wwwroot）")
    parser.add_argument("--vhost-dir", default=str(DEFAULT_VHOST_DIR), help="nginx 站点配置目录（默认: /www/server/panel/vhost/nginx）")
    parser.add_argument("--php-root", default=str(DEFAULT_PHP_ROOT), help="PHP 版本安装根目录（默认: /www/server/php）")
    parser.add_argument("--log-dir", default=str(DEFAULT_LOG_DIR), help="站点错误日志目录（默认: /www/wwwlogs）")
    parser.add_argument("--site", action="append", default=[], help="只检查指定域名，可重复")
    parser.add_argument("--site-file", help="站点域名清单文件，每行一个域名")
    parser.add_argument("--user", action="append", default=[], help="只检查指定用户目录下的站点，可重复")
    parser.add_argument("--report", help="输出 TSV 报告路径")
    parser.add_argument("--min-memory-mb", type=int, default=DEFAULT_MIN_MEMORY_MB, help=f"建议最低 memory_limit（MB，默认: {DEFAULT_MIN_MEMORY_MB}）")
    parser.add_argument("--critical-memory-mb", type=int, default=DEFAULT_CRITICAL_MEMORY_MB, help=f"危险 memory_limit 阈值（MB，默认: {DEFAULT_CRITICAL_MEMORY_MB}）")
    parser.add_argument("--log-window-hours", type=float, default=DEFAULT_LOG_WINDOW_HOURS, help=f"错误日志回溯小时数（默认: {DEFAULT_LOG_WINDOW_HOURS}）")
    parser.add_argument("--log-tail-bytes", type=int, default=DEFAULT_LOG_TAIL_BYTES, help=f"每个错误日志最多读取末尾字节数（默认: {DEFAULT_LOG_TAIL_BYTES}）")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.min_memory_mb <= 0 or args.critical_memory_mb <= 0:
        log("错误: 内存阈值必须大于 0")
        return 2
    if args.critical_memory_mb > args.min_memory_mb:
        log("错误: --critical-memory-mb 不能大于 --min-memory-mb")
        return 2
    if args.log_window_hours <= 0 or args.log_tail_bytes <= 0:
        log("错误: --log-window-hours 和 --log-tail-bytes 必须大于 0")
        return 2

    root = Path(args.root)
    if not root.is_dir():
        log(f"错误: 站点根目录不存在: {root}")
        return 2
    try:
        site_file_domains = (
            load_site_file(Path(args.site_file)) if args.site_file else set()
        )
    except ValueError as exc:
        log(f"错误: {exc}")
        return 2

    sites = discover_sites(root)
    if not sites:
        log(f"未在 {root} 找到布局为 */*/wordpress 的站点")
        return 1
    site_filter = {s.lower() for s in args.site} | site_file_domains
    user_filter = set(args.user)
    selected = [
        site
        for site in sites
        if not (site_filter or user_filter)
        or site.domain.lower() in site_filter
        or site.user in user_filter
    ]
    missing = sorted(
        site_filter - {site.domain.lower() for site in sites}
    )
    if missing:
        log(f"警告: 以下指定站点未找到: {', '.join(missing)}")

    report_file = None
    writer = None
    if args.report:
        report_path = Path(args.report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_file = report_path.open("w", encoding="utf-8", newline="")
        writer = csv.DictWriter(
            report_file,
            fieldnames=REPORT_FIELDS,
            delimiter="\t",
            lineterminator="\n",
        )
        writer.writeheader()

    counts: Counter[str] = Counter()
    now = dt.datetime.now()
    try:
        for index, site in enumerate(selected, 1):
            check = inspect_site(
                site,
                vhost_dir=Path(args.vhost_dir),
                php_root=Path(args.php_root),
                log_dir=Path(args.log_dir),
                log_window_hours=args.log_window_hours,
                log_tail_bytes=args.log_tail_bytes,
                now=now,
                min_memory_mb=args.min_memory_mb,
                critical_memory_mb=args.critical_memory_mb,
            )
            counts["scanned"] += 1
            counts[check.risk] += 1
            if writer:
                write_report_row(writer, check)
                if report_file:
                    report_file.flush()
            if check.risk != "ok" or bool(site_filter or user_filter):
                prefix = f"[{index}/{len(selected)}] {site.user}/{site.domain}"
                log(
                    f"{prefix} {check.risk}: {check.detail or 'ok'}"
                    + (
                        f" effective={check.effective_memory_limit}"
                        if check.effective_memory_limit
                        else ""
                    )
                )
    finally:
        if report_file:
            report_file.close()

    print(
        f"完成: 扫描 {counts['scanned']}，fail {counts['fail']}，"
        f"warn {counts['warn']}，ok {counts['ok']}，error {counts['error']}"
    )
    if args.report:
        log(f"报告: {args.report}")
    return 1 if (counts["fail"] or counts["error"]) else 0


if __name__ == "__main__":
    sys.exit(main())
