"""修复 WordPress 迁移后的 Elementor 旧域名引用、小工具选项与样式缓存。

默认只读预览；传入 --apply 并指定站点选择条件后才会修改数据库和删除 CSS 缓存。

修复内容：
- 将 wp_postmeta._elementor_data 以及 widget_block/widget_text/widget_custom_html/
  widget_media_image/widget_media_gallery 小工具选项中旧站点域名的 http/https、带 www
  及 JSON 转义 URL 替换为 https://www.<当前域名>；小工具选项通过 PHP unserialize/serialize
  保持序列化长度正确；
- 除同级旧站点目录和 --domain-map 外，自动把 .test/.local/.localhost/.invalid/.example
  保留测试域名视为旧域名，并忽略 www.w3.org 这类 XML 命名空间主机；
- 预览报告会列出生成 CSS 中残留的旧主机和其它主机，便于发现只存在于 CSS 的旧域名；
- 删除 _elementor_css、_elementor_element_cache、_elementor_page_assets 缓存元数据；
- 删除 wp-content/uploads/elementor/css/*.css，由首次访问或 --warm 请求触发 Elementor 重建。

依赖：python3、PyMySQL、mysqldump、php（仅处理序列化小工具选项时需要）；
--warm 仅使用 Python 标准库访问本机 nginx。
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import gzip
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

try:
    import pymysql
except ImportError:  # pragma: no cover - 在 main 中给出明确提示
    pymysql = None

DB_ERROR_TYPES = (RuntimeError, OSError, ValueError) + (
    (pymysql.MySQLError,) if pymysql is not None else ()
)

DOMAIN_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?$")
TABLE_PREFIX_RE = re.compile(r"^[A-Za-z0-9_]+$")
DB_NAME_RE = re.compile(r"define\s*\(\s*['\"]DB_NAME['\"]\s*,\s*['\"]([^'\"]+)['\"]\s*\)")
TABLE_PREFIX_SRC_RE = re.compile(r"\$table_prefix\s*=\s*['\"]([^'\"]+)['\"]")
URL_HOST_RE = re.compile(r"https?://([^/\"'\\\s<>]+)", re.IGNORECASE)
CSS_STATUS_RE = re.compile(r's:6:"status";s:\d+:"([^"]*)"')
CONDITION_RE = re.compile(r'i:(\d+);a:\d+:\{i:0;s:\d+:"([^"]+)"')
ELEMENTOR_CACHE_META_KEYS = (
    "_elementor_css",
    "_elementor_element_cache",
    "_elementor_page_assets",
)
WIDGET_OPTION_NAMES = (
    "widget_block",
    "widget_text",
    "widget_custom_html",
    "widget_media_image",
    "widget_media_gallery",
)
IGNORED_HOSTS = frozenset({"www.w3.org"})
AUTO_LEGACY_TLD_SUFFIXES = (
    ".test",
    ".local",
    ".localhost",
    ".invalid",
    ".example",
)
DEFAULT_WARM_UA = "GPTBot"


def log(message: str) -> None:
    print(message, file=sys.stderr)


def is_valid_domain_name(value: str) -> bool:
    return bool(value and DOMAIN_RE.fullmatch(value))


def build_elementor_update_sql(
    old_domain: str, new_domain: str, table_prefix: str = "wp_"
) -> str:
    """生成替换 _elementor_data 旧域名的 UPDATE SQL。"""
    if not is_valid_domain_name(old_domain) or not is_valid_domain_name(new_domain):
        raise ValueError(f"域名无效: old={old_domain!r} new={new_domain!r}")
    if not TABLE_PREFIX_RE.fullmatch(table_prefix):
        raise ValueError(f"表前缀无效: {table_prefix!r}")

    new_host = f"www.{new_domain}"
    new_url = f"https://{new_host}"
    plain_placeholder = "__ELEMENTOR_MIGRATION_URL__"
    escaped_placeholder = "__ELEMENTOR_MIGRATION_ESCAPED_URL__"
    expression = "meta_value"

    # 普通地址变体；附带 URL 边界字符，避免旧域名作为新域名前缀时被误替换。
    for scheme in ("http", "https"):
        for host in (old_domain, f"www.{old_domain}"):
            variant = f"{scheme}://{host}"
            for suffix in ("/", "?", "#", '"', ")", "]", "<"):
                expression = (
                    f"REPLACE({expression}, '{variant}{suffix}', "
                    f"'{plain_placeholder}{suffix}')"
                )
            expression = (
                f"REPLACE({expression}, CONCAT('{variant}', CHAR(92)), "
                f"CONCAT('{plain_placeholder}', CHAR(92)))"
            )
    # JSON 中斜杠被转义为 \\/ 的地址变体。
    for scheme in ("http", "https"):
        for host in (old_domain, f"www.{old_domain}"):
            escaped_old = (
                f"CONCAT('{scheme}:', CHAR(92), '/', CHAR(92), '/', '{host}')"
            )
            expression = (
                f"REPLACE({expression}, CONCAT({escaped_old}, CHAR(92)), "
                f"CONCAT('{escaped_placeholder}', CHAR(92)))"
            )
            for suffix in ('"', "/", "?", "#", "<"):
                expression = (
                    f"REPLACE({expression}, CONCAT({escaped_old}, '{suffix}'), "
                    f"CONCAT('{escaped_placeholder}', '{suffix}'))"
                )
    expression = f"REPLACE({expression}, '{plain_placeholder}', '{new_url}')"
    escaped_new = (
        f"CONCAT('https:', CHAR(92), '/', CHAR(92), '/', '{new_host}')"
    )
    expression = (
        f"REPLACE({expression}, '{escaped_placeholder}', {escaped_new})"
    )

    return "\n".join(
        [
            f"UPDATE {table_prefix}postmeta",
            f"SET meta_value = {expression}",
            "WHERE meta_key = '_elementor_data'",
            f"  AND meta_value LIKE '%{old_domain}%';",
        ]
    )


def build_elementor_cache_delete_sql(table_prefix: str = "wp_") -> str:
    if not TABLE_PREFIX_RE.fullmatch(table_prefix):
        raise ValueError(f"表前缀无效: {table_prefix!r}")
    keys = ", ".join(f"'{key}'" for key in ELEMENTOR_CACHE_META_KEYS)
    return (
        f"DELETE FROM {table_prefix}postmeta\n"
        f"WHERE meta_key IN ({keys});"
    )


def build_elementor_migration_sql(
    old_domain: str, new_domain: str, table_prefix: str = "wp_"
) -> str:
    return "\n".join(
        [
            build_elementor_update_sql(old_domain, new_domain, table_prefix),
            build_elementor_cache_delete_sql(table_prefix),
        ]
    )


def normalize_hosts(raw: str) -> Counter[str]:
    """提取 Elementor 数据中的 URL 主机名；兼容 JSON 转义斜杠。"""
    normalized = re.sub(r"\\+/", "/", raw or "")
    hosts: Counter[str] = Counter()
    for host in URL_HOST_RE.findall(normalized):
        host = host.lower().split(":")[0]
        if host:
            hosts[host] += 1
    return hosts


def host_from_url(url: str) -> str:
    url = url.strip()
    if not url:
        return ""
    match = re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://([^/]+)", url)
    if not match:
        return ""
    return match.group(1).lower().split(":")[0]


def is_auto_legacy_host(host: str) -> bool:
    """判断主机是否使用保留测试 TLD，可安全视为迁移前的旧域名。"""
    normalized = host.strip().lower()
    if not normalized or normalized.endswith(".") or normalized in IGNORED_HOSTS:
        return False
    return normalized.endswith(AUTO_LEGACY_TLD_SUFFIXES)


def classify_elementor_hosts(
    host_counts: Counter[str],
    canonical_hosts: set[str],
    old_domains: list[str],
) -> tuple[Counter[str], Counter[str], list[str]]:
    """把 Elementor 数据主机分为已知/自动旧域名与待映射其它主机。"""
    old_host_set: set[str] = set()
    for old in old_domains:
        lowered = old.lower()
        old_host_set.add(lowered)
        old_host_set.add(f"www.{lowered}")

    auto_old_domains: set[str] = set()
    for host in host_counts:
        if host.endswith("."):
            # URL 末尾的句号或 HTML 标点（如 http://wp.test.）不是迁移主机。
            continue
        if host in canonical_hosts or host in old_host_set or host in IGNORED_HOSTS:
            continue
        if is_auto_legacy_host(host):
            auto_old_domains.add(host.removeprefix("www."))
    sorted_auto = sorted(auto_old_domains)
    for domain in sorted_auto:
        old_host_set.add(domain)
        old_host_set.add(f"www.{domain}")

    old_hosts: Counter[str] = Counter()
    other_hosts: Counter[str] = Counter()
    for host, count in host_counts.items():
        if host in canonical_hosts or host.endswith("."):
            continue
        if host in old_host_set:
            old_hosts[host] += count
        elif host in IGNORED_HOSTS:
            continue
        else:
            other_hosts[host] += count
    return old_hosts, other_hosts, sorted_auto


def scan_generated_css_hosts(site_root: Path) -> Counter[str]:
    """统计可重建 Elementor CSS 文件中的 URL 主机出现次数。"""
    css_dir = site_root / "wp-content" / "uploads" / "elementor" / "css"
    hosts: Counter[str] = Counter()
    if not css_dir.is_dir():
        return hosts
    for path in sorted(css_dir.glob("*.css")):
        if not path.is_file() or path.is_symlink():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        hosts.update(normalize_hosts(text))
    return hosts


PHP_WIDGET_OPTION_FILTER = r"""
$payload = json_decode(stream_get_contents(STDIN), true);
if (!is_array($payload) || !isset($payload['serialized'], $payload['old_domains'], $payload['new_domain'])) {
    fwrite(STDERR, "invalid payload\n");
    exit(2);
}
$serialized = $payload['serialized'];
$data = @unserialize($serialized, ['allowed_classes' => false]);
if ($data === false && $serialized !== 'b:0;') {
    fwrite(STDERR, "unserialize failed\n");
    exit(3);
}
$domains = [];
foreach ((array) $payload['old_domains'] as $domain) {
    $domain = strtolower(trim((string) $domain, ". \t\n\r\0\x0B"));
    if ($domain === '') {
        continue;
    }
    if (strpos($domain, 'www.') === 0) {
        $domain = substr($domain, 4);
    }
    $domains[$domain] = true;
}
if (!$domains) {
    echo $serialized;
    exit(0);
}
$quoted = array_map(static function ($domain) {
    return preg_quote($domain, '~');
}, array_keys($domains));
$pattern = '~https?://(?:www\.)?(?:' . implode('|', $quoted) . ')(?![A-Za-z0-9-]|\.[A-Za-z0-9])~i';
$new_url = 'https://www.' . $payload['new_domain'];
$replace = static function (&$value) use (&$replace, $pattern, $new_url) {
    if (is_array($value)) {
        foreach ($value as &$item) {
            $replace($item);
        }
        unset($item);
    } elseif (is_string($value)) {
        $value = preg_replace_callback($pattern, static function () use ($new_url) {
            return $new_url;
        }, $value);
    }
};
$replace($data);
echo serialize($data);
"""


def replace_widget_option_urls(
    serialized: str,
    old_domains: list[str],
    new_domain: str,
    php_bin: str = "php",
) -> str:
    """反序列化 PHP 小工具选项，替换字符串中的旧域名 URL 后重新序列化。"""
    if not is_valid_domain_name(new_domain):
        raise ValueError(f"域名无效: {new_domain!r}")
    payload = json.dumps(
        {
            "serialized": serialized,
            "old_domains": old_domains,
            "new_domain": new_domain,
        }
    )
    try:
        proc = subprocess.run(
            [php_bin, "-d", "memory_limit=256M", "-r", PHP_WIDGET_OPTION_FILTER],
            input=payload.encode("utf-8"),
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"调用 PHP 处理小工具选项失败: {exc}") from exc
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"PHP 处理小工具选项失败(退出码 {proc.returncode}): {err[:500]}")
    return proc.stdout.decode("utf-8")


def cleanup_generated_css(site_root: Path) -> list[Path]:
    """删除 Elementor 生成的 CSS 缓存文件，保留目录和其他文件。"""
    css_dir = site_root / "wp-content" / "uploads" / "elementor" / "css"
    if not css_dir.is_dir():
        return []
    removed: list[Path] = []
    for path in sorted(css_dir.glob("*.css")):
        if path.is_file() and not path.is_symlink():
            path.unlink()
            removed.append(path)
    return removed


@dataclass
class SiteInfo:
    root: Path
    user: str
    domain: str
    db_name: str
    table_prefix: str


@dataclass
class SiteStatus:
    site: SiteInfo
    theme: str = ""
    home: str = ""
    front_id: str = ""
    kit_id: str = ""
    old_domains: list[str] = field(default_factory=list)
    old_hosts: dict[str, int] = field(default_factory=dict)
    other_hosts: dict[str, int] = field(default_factory=dict)
    css_old_hosts: dict[str, int] = field(default_factory=dict)
    css_other_hosts: dict[str, int] = field(default_factory=dict)
    widget_old_options: dict[str, dict[str, int]] = field(default_factory=dict)
    front_hosts: dict[str, int] = field(default_factory=dict)
    stale_css_meta_count: int = 0
    widget_options_updated: int = 0
    front_css_missing: bool = False
    kit_css_missing: bool = False
    global_template_missing: list[str] = field(default_factory=list)
    needs_repair: bool = False
    needs_mapping: bool = False
    status: str = "dry-run"
    detail: str = ""
    backup_dir: str = ""
    warm_http_status: str = ""
    regenerated_front_css: bool = False


def parse_wp_config(config_path: Path) -> tuple[str, str]:
    text = config_path.read_text(encoding="utf-8", errors="ignore")
    db_match = DB_NAME_RE.search(text)
    if not db_match:
        raise ValueError(f"无法解析 DB_NAME: {config_path}")
    prefix_match = TABLE_PREFIX_SRC_RE.search(text)
    prefix = prefix_match.group(1) if prefix_match else "wp_"
    if not TABLE_PREFIX_RE.fullmatch(prefix):
        raise ValueError(f"表前缀无效: {prefix!r}")
    return db_match.group(1), prefix


def discover_sites(root: Path) -> list[SiteInfo]:
    sites: list[SiteInfo] = []
    if not root.is_dir():
        return sites
    for config_path in sorted(root.glob("*/*/wordpress/wp-config.php")):
        site_root = config_path.parent
        try:
            db_name, prefix = parse_wp_config(config_path)
        except ValueError as exc:
            log(f"跳过站点配置异常 {site_root}: {exc}")
            continue
        user = site_root.parent.parent.name
        domain = site_root.parent.name
        if not is_valid_domain_name(domain):
            log(f"跳过域名无效的站点目录: {site_root}")
            continue
        sites.append(
            SiteInfo(
                root=site_root,
                user=user,
                domain=domain,
                db_name=db_name,
                table_prefix=prefix,
            )
        )
    return sites


def load_domain_map(path: Path | None) -> dict[str, list[str]]:
    mapping: dict[str, list[str]] = {}
    if path is None:
        return mapping
    if not path.is_file():
        raise ValueError(f"映射文件不存在: {path}")
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith(("#", ";")):
            continue
        columns = line.split()
        if len(columns) < 2:
            raise ValueError(f"映射文件第 {lineno} 行格式错误: {line!r}")
        target, *olds = columns
        if not is_valid_domain_name(target):
            raise ValueError(f"映射文件第 {lineno} 行当前域名无效: {target!r}")
        for old in olds:
            if not is_valid_domain_name(old):
                raise ValueError(f"映射文件第 {lineno} 行旧域名无效: {old!r}")
            mapping.setdefault(target.lower(), [])
            if old.lower() not in mapping[target.lower()]:
                mapping[target.lower()].append(old.lower())
    return mapping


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
        if not is_valid_domain_name(line):
            raise ValueError(f"站点清单第 {lineno} 行域名无效: {line!r}")
        domains.add(line.lower())
    return domains


def derive_old_domains(site: SiteInfo, explicit_map: dict[str, list[str]]) -> list[str]:
    domain = site.domain.lower()
    candidates: list[str] = []
    if domain in explicit_map:
        candidates.extend(explicit_map[domain])
    else:
        parent = site.root.parent
        try:
            children = sorted(parent.iterdir())
        except OSError:
            children = []
        for child in children:
            if child.name == "wordpress" or not child.is_dir():
                continue
            if is_valid_domain_name(child.name):
                candidates.append(child.name.lower())
    # 总是包含当前域名本身，用于把 http/non-www 旧地址规范化为 https://www.<当前域名>。
    candidates.append(domain)
    result: list[str] = []
    for item in candidates:
        if item not in result:
            result.append(item)
    return result


def is_global_template_condition(condition: str) -> bool:
    return condition.startswith("include/general") or "singular/page" in condition or "singular/front" in condition or condition == "include/singular"


class MySQLClient:
    def __init__(
        self,
        host: str,
        port: int,
        user: str,
        password: str,
    ) -> None:
        if pymysql is None:
            raise RuntimeError("缺少 PyMySQL，请先安装 requirements_linux.txt 中的依赖")
        self.host = host
        self.port = port
        self.user = user
        self.password = password
        self.conn = pymysql.connect(
            host=host,
            port=port,
            user=user,
            password=password,
            charset="utf8mb4",
            autocommit=False,
            connect_timeout=10,
            read_timeout=120,
            write_timeout=120,
        )

    def close(self) -> None:
        self.conn.close()

    def inspect_site(self, site: SiteInfo, old_domains: list[str]) -> SiteStatus:
        cur = self.conn.cursor()
        db = site.db_name.replace("`", "``")
        prefix = site.table_prefix
        status = SiteStatus(site=site, old_domains=old_domains)
        cur.execute(
            f"SELECT option_name, option_value FROM `{db}`.`{prefix}options` "
            "WHERE option_name IN "
            "('home','siteurl','template','page_on_front','elementor_active_kit',"
            "'elementor_pro_theme_builder_conditions')"
        )
        options = {str(k): str(v or "") for k, v in cur.fetchall()}
        status.theme = options.get("template", "")
        status.home = options.get("home", "")
        status.front_id = options.get("page_on_front", "")
        status.kit_id = options.get("elementor_active_kit", "")
        canonical_hosts = {
            h
            for h in (
                host_from_url(options.get("home", "")),
                host_from_url(options.get("siteurl", "")),
            )
            if h
        }
        canonical_hosts.discard("")
        css_dir = site.root / "wp-content" / "uploads" / "elementor" / "css"

        def css_state(post_id: str) -> tuple[str, bool]:
            cur.execute(
                f"SELECT meta_value FROM `{db}`.`{prefix}postmeta` "
                "WHERE post_id=%s AND meta_key='_elementor_css'",
                (int(post_id),),
            )
            row = cur.fetchone()
            if not row:
                return "", False
            value = row[0] or ""
            match = CSS_STATUS_RE.search(str(value))
            state = match.group(1) if match else ""
            return state, (css_dir / f"post-{post_id}.css").is_file()

        if status.front_id:
            state, exists = css_state(status.front_id)
            status.front_css_missing = state == "file" and not exists
        if status.kit_id:
            state, exists = css_state(status.kit_id)
            status.kit_css_missing = state == "file" and not exists

        conditions_text = options.get("elementor_pro_theme_builder_conditions", "")
        for match in CONDITION_RE.finditer(conditions_text):
            template_id, condition = match.group(1), match.group(2)
            if is_global_template_condition(condition):
                state, exists = css_state(template_id)
                if state == "file" and not exists:
                    status.global_template_missing.append(template_id)

        cur.execute(
            f"SELECT post_id, meta_value FROM `{db}`.`{prefix}postmeta` "
            "WHERE meta_key='_elementor_data' ORDER BY post_id"
        )
        post_hosts: list[tuple[str, Counter[str]]] = []
        all_hosts: Counter[str] = Counter()
        for post_id, value in cur.fetchall():
            hosts = normalize_hosts(str(value or ""))
            post_hosts.append((str(post_id), hosts))
            all_hosts.update(hosts)

        placeholders = ", ".join(["%s"] * len(WIDGET_OPTION_NAMES))
        cur.execute(
            f"SELECT option_name, option_value FROM `{db}`.`{prefix}options` "
            f"WHERE option_name IN ({placeholders})",
            WIDGET_OPTION_NAMES,
        )
        widget_rows: list[tuple[str, Counter[str]]] = []
        for option_name, value in cur.fetchall():
            hosts = normalize_hosts(str(value or ""))
            widget_rows.append((str(option_name), hosts))

        old_hosts, other_hosts, auto_old_domains = classify_elementor_hosts(
            all_hosts, canonical_hosts, old_domains
        )
        for domain in auto_old_domains:
            if domain not in status.old_domains:
                status.old_domains.append(domain)
        widget_all_hosts: Counter[str] = Counter()
        for _option_name, hosts in widget_rows:
            widget_all_hosts.update(hosts)
        _, _, widget_auto_old_domains = classify_elementor_hosts(
            widget_all_hosts, canonical_hosts, status.old_domains
        )
        for domain in widget_auto_old_domains:
            if domain not in status.old_domains:
                status.old_domains.append(domain)
        old_host_set: set[str] = set()
        for old in status.old_domains:
            old_host_set.add(old.lower())
            old_host_set.add(f"www.{old.lower()}")
        front_hosts: Counter[str] = Counter()
        if status.front_id:
            for post_id, hosts in post_hosts:
                if post_id != status.front_id:
                    continue
                for host, count in hosts.items():
                    if host in old_host_set and host not in canonical_hosts:
                        front_hosts[host] += count

        status.old_hosts = dict(old_hosts.most_common(20))
        status.other_hosts = dict(other_hosts.most_common(20))
        status.front_hosts = dict(front_hosts.most_common(20))

        css_old: Counter[str] = Counter()
        css_other: Counter[str] = Counter()
        canonical_bases = {host.removeprefix("www.") for host in canonical_hosts}
        for host, count in scan_generated_css_hosts(site.root).items():
            if host in IGNORED_HOSTS:
                continue
            base = host.removeprefix("www.")
            if host in canonical_hosts or base in canonical_bases:
                continue
            if host in old_host_set or base in old_host_set:
                css_old[host] += count
            else:
                css_other[host] += count
        status.css_old_hosts = dict(css_old.most_common(20))
        status.css_other_hosts = dict(css_other.most_common(20))

        widget_old: dict[str, dict[str, int]] = {}
        for option_name, hosts in widget_rows:
            matched = Counter()
            for host, count in hosts.items():
                base = host.removeprefix("www.")
                if host in canonical_hosts or base in canonical_bases:
                    continue
                if host in old_host_set or base in old_host_set:
                    matched[host] += count
            if matched:
                widget_old[option_name] = dict(matched.most_common(20))
        status.widget_old_options = widget_old

        cur.execute(
            f"SELECT post_id, meta_value FROM `{db}`.`{prefix}postmeta` "
            "WHERE meta_key='_elementor_css'"
        )
        stale = 0
        for post_id, value in cur.fetchall():
            match = CSS_STATUS_RE.search(str(value or ""))
            if (
                match
                and match.group(1) == "file"
                and not (css_dir / f"post-{post_id}.css").is_file()
            ):
                stale += 1
        status.stale_css_meta_count = stale
        status.needs_repair = bool(
            status.front_css_missing
            or status.kit_css_missing
            or status.global_template_missing
            or stale > 0
            or old_hosts
            or css_old
            or widget_old
        )
        status.needs_mapping = (
            bool(other_hosts) and not old_hosts and len(status.old_domains) <= 1
        )
        cur.close()
        return status

    def apply_repair(self, status: SiteStatus) -> int:
        cur = self.conn.cursor()
        db = status.site.db_name.replace("`", "``")
        prefix = status.site.table_prefix
        updated_rows = 0
        try:
            cur.execute(f"USE `{db}`")
            self.conn.commit()
            self.conn.begin()
            for old_domain in status.old_domains:
                cur.execute(
                    build_elementor_update_sql(old_domain, status.site.domain, prefix)
                )
                updated_rows += max(cur.rowcount, 0)
            if status.widget_old_options:
                updated_widgets = 0
                for option_name in status.widget_old_options:
                    if option_name not in WIDGET_OPTION_NAMES:
                        continue
                    cur.execute(
                        f"SELECT option_value FROM `{db}`.`{prefix}options` "
                        "WHERE option_name=%s FOR UPDATE",
                        (option_name,),
                    )
                    row = cur.fetchone()
                    if not row:
                        continue
                    new_value = replace_widget_option_urls(
                        str(row[0] or ""), status.old_domains, status.site.domain
                    )
                    cur.execute(
                        f"UPDATE `{db}`.`{prefix}options` SET option_value=%s "
                        "WHERE option_name=%s",
                        (new_value, option_name),
                    )
                    updated_widgets += max(cur.rowcount, 0)
                status.widget_options_updated = updated_widgets
            cur.execute(build_elementor_cache_delete_sql(prefix))
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise
        finally:
            cur.close()
        return updated_rows


def run_mysqldump(
    db_name: str,
    table_prefix: str,
    host: str,
    port: int,
    user: str,
    password: str,
    output_path: Path,
    *,
    table: str = "postmeta",
    where: str | None = None,
) -> None:
    where = where or (
        "meta_key IN ('_elementor_data','_elementor_css',"
        "'_elementor_element_cache','_elementor_page_assets')"
    )
    env = os.environ.copy()
    if password:
        env["MYSQL_PWD"] = password
    cmd = [
        "mysqldump",
        f"--host={host}",
        f"--port={port}",
        f"--user={user}",
        "--single-transaction",
        "--quick",
        "--skip-lock-tables",
        "--no-tablespaces",
        "--no-create-info",
        "--skip-triggers",
        "--skip-add-drop-table",
        "--replace",
        "--default-character-set=utf8mb4",
        f"--where={where}",
        db_name,
        f"{table_prefix}{table}",
    ]
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    assert proc.stdout is not None
    try:
        with gzip.open(output_path, "wb") as gz_file:
            shutil.copyfileobj(proc.stdout, gz_file)
        err_bytes = proc.stderr.read() if proc.stderr else b""
        returncode = proc.wait()
    except Exception:
        proc.kill()
        proc.wait()
        if output_path.exists():
            output_path.unlink()
        raise
    if returncode != 0:
        if output_path.exists():
            output_path.unlink()
        err = err_bytes.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"mysqldump 失败(退出码 {returncode}): {err[:500]}")


def backup_site_before_repair(
    status: SiteStatus,
    backup_root: Path,
    host: str,
    port: int,
    user: str,
    password: str,
) -> Path:
    site = status.site
    target = backup_root / site.user / site.domain
    target.mkdir(parents=True, exist_ok=True)
    run_mysqldump(
        site.db_name,
        site.table_prefix,
        host,
        port,
        user,
        password,
        target / "postmeta_elementor_before.sql.gz",
    )
    if status.widget_old_options:
        widget_where = "option_name IN (" + ",".join(
            f"'{name}'" for name in WIDGET_OPTION_NAMES
        ) + ")"
        run_mysqldump(
            site.db_name,
            site.table_prefix,
            host,
            port,
            user,
            password,
            target / "options_widgets_before.sql.gz",
            table="options",
            where=widget_where,
        )
    css_dir = site.root / "wp-content" / "uploads" / "elementor" / "css"
    if css_dir.is_dir():
        with tarfile.open(target / "elementor_css_before.tar.gz", "w:gz") as tar:
            tar.add(css_dir, arcname="elementor/css")
    meta = {
        "time": dt.datetime.now().isoformat(timespec="seconds"),
        "site_root": str(site.root),
        "db_name": site.db_name,
        "table_prefix": site.table_prefix,
        "theme": status.theme,
        "old_domains": status.old_domains,
        "old_hosts": status.old_hosts,
        "css_old_hosts": status.css_old_hosts,
        "css_other_hosts": status.css_other_hosts,
        "widget_old_options": status.widget_old_options,
        "front_css_missing": status.front_css_missing,
        "kit_css_missing": status.kit_css_missing,
        "global_template_missing": status.global_template_missing,
        "stale_css_meta_count": status.stale_css_meta_count,
    }
    (target / "site_status.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return target


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None


def warm_site(status: SiteStatus, timeout: int, user_agent: str) -> tuple[str, bool]:
    site = status.site
    host = host_from_url(status.home) or f"www.{site.domain}"
    req = urllib.request.Request(
        "http://127.0.0.1/",
        headers={"Host": host, "User-Agent": user_agent},
    )
    opener = urllib.request.build_opener(NoRedirectHandler())
    http_status = ""
    try:
        with opener.open(req, timeout=timeout) as resp:
            http_status = str(resp.status)
            resp.read(1024)
    except urllib.error.HTTPError as exc:
        http_status = str(exc.code)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        http_status = f"ERROR:{exc}"
    regenerated = False
    if status.front_id:
        css_file = (
            site.root
            / "wp-content"
            / "uploads"
            / "elementor"
            / "css"
            / f"post-{status.front_id}.css"
        )
        regenerated = css_file.is_file()
    return http_status, regenerated


def write_report_row(
    writer: csv.DictWriter, status: SiteStatus
) -> None:
    writer.writerow(
        {
            "user": status.site.user,
            "domain": status.site.domain,
            "theme": status.theme,
            "home": status.home,
            "front_id": status.front_id,
            "kit_id": status.kit_id,
            "old_domains": ",".join(status.old_domains),
            "old_hosts": json.dumps(status.old_hosts, ensure_ascii=False),
            "front_hosts": json.dumps(status.front_hosts, ensure_ascii=False),
            "other_hosts": json.dumps(status.other_hosts, ensure_ascii=False),
            "css_old_hosts": json.dumps(status.css_old_hosts, ensure_ascii=False),
            "css_other_hosts": json.dumps(status.css_other_hosts, ensure_ascii=False),
            "widget_old_options": json.dumps(status.widget_old_options, ensure_ascii=False),
            "stale_css_meta_count": status.stale_css_meta_count,
            "front_css_missing": status.front_css_missing,
            "kit_css_missing": status.kit_css_missing,
            "global_template_missing": ",".join(status.global_template_missing),
            "needs_repair": status.needs_repair,
            "needs_mapping": status.needs_mapping,
            "status": status.status,
            "detail": status.detail,
            "backup_dir": status.backup_dir,
            "warm_http_status": status.warm_http_status,
            "regenerated_front_css": status.regenerated_front_css,
        }
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "修复 WordPress 迁移后的 Elementor 旧域名引用、小工具选项与样式缓存；"
            "默认只预览，指定 --apply 才写入，且 --apply 需要显式站点选择或 --all。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例:\n"
            "  python3 repair_wp_elementor_migration.py --root /www/wwwroot\n"
            "  python3 repair_wp_elementor_migration.py --site old.example.com\n"
            "  python3 repair_wp_elementor_migration.py --site old.example.com --apply\n"
            "  python3 repair_wp_elementor_migration.py --site-file sites.txt --apply --warm\n"
            "  python3 repair_wp_elementor_migration.py --all --apply --backup-dir /www/backup/elementor_repair\n"
        ),
    )
    parser.add_argument("--root", default="/www/wwwroot", help="站点根目录（默认: /www/wwwroot）")
    parser.add_argument("--site", action="append", default=[], help="只处理指定域名，可重复")
    parser.add_argument("--site-file", help="站点域名清单文件，每行一个域名")
    parser.add_argument("--user", action="append", default=[], help="只处理指定用户目录，可重复")
    parser.add_argument("--domain-map", help="旧域名映射文件，每行: <当前域名> <旧域名> [更多旧域名...]")
    parser.add_argument("--all", action="store_true", help="配合 --apply 时允许处理扫描到的全部站点")
    parser.add_argument("--apply", action="store_true", help="执行修复；不加时只读预览")
    parser.add_argument(
        "--backup-dir",
        help="--apply 时的备份根目录（默认: /www/backup/elementor_repair_<时间> 或临时目录）",
    )
    parser.add_argument("--warm", action="store_true", help="修复后向本机 nginx 发送一次首页请求以触发 CSS 重建")
    parser.add_argument("--warm-timeout", type=int, default=30, help="预热请求超时秒数（默认: 30）")
    parser.add_argument("--warm-user-agent", default=DEFAULT_WARM_UA, help=f"预热请求 UA（默认: {DEFAULT_WARM_UA}）")
    parser.add_argument("--report", help="输出 TSV 报告路径")
    parser.add_argument("--mysql-host", default=os.environ.get("MYSQL_HOST", "localhost"))
    parser.add_argument("--mysql-port", type=int, default=int(os.environ.get("MYSQL_PORT", "3306")))
    parser.add_argument("--mysql-user", default=os.environ.get("MYSQL_USER", "root"))
    parser.add_argument(
        "--mysql-password",
        default=os.environ.get("MYSQL_PWD", ""),
        help="MySQL 密码，默认读取 MYSQL_PWD 环境变量",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    root = Path(args.root)
    if not root.is_dir():
        log(f"错误: 站点根目录不存在: {root}")
        return 2

    try:
        domain_map = load_domain_map(Path(args.domain_map)) if args.domain_map else {}
        site_file_domains = load_site_file(Path(args.site_file)) if args.site_file else set()
    except ValueError as exc:
        log(f"错误: {exc}")
        return 2

    site_filter = {s.lower() for s in args.site}
    user_filter = set(args.user)
    selected_file_sites = site_file_domains
    if args.apply and not (
        site_filter or user_filter or selected_file_sites or args.all
    ):
        log("错误: --apply 需要至少一个 --site、--site-file、--user 或显式 --all")
        return 2
    if args.apply and args.all and (site_filter or user_filter or selected_file_sites):
        log("错误: --all 不能与站点或用户筛选同时使用")
        return 2

    sites = discover_sites(root)
    if not sites:
        log(f"未在 {root} 找到布局为 */*/wordpress 的站点")
        return 1
    selected = [
        site
        for site in sites
        if not (site_filter or user_filter or selected_file_sites)
        or site.domain.lower() in (site_filter | selected_file_sites)
        or site.user in user_filter
    ]
    missing_requested = sorted(
        (site_filter | selected_file_sites) - {site.domain.lower() for site in sites}
    )
    if missing_requested:
        log(f"警告: 以下指定站点未找到: {', '.join(missing_requested)}")

    timestamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    if args.backup_dir:
        backup_root = Path(args.backup_dir)
    elif Path("/www/backup").is_dir():
        backup_root = Path("/www/backup") / f"elementor_repair_{timestamp}"
    else:
        backup_root = Path(tempfile.gettempdir()) / f"wp_elementor_repair_{timestamp}"

    if args.report:
        report_path = Path(args.report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_file = report_path.open("w", encoding="utf-8", newline="")
        fieldnames = [
            "user", "domain", "theme", "home", "front_id", "kit_id",
            "old_domains", "old_hosts", "front_hosts", "other_hosts",
            "css_old_hosts", "css_other_hosts", "widget_old_options",
            "stale_css_meta_count", "front_css_missing", "kit_css_missing",
            "global_template_missing", "needs_repair", "needs_mapping",
            "status", "detail", "backup_dir", "warm_http_status",
            "regenerated_front_css",
        ]
        report_writer = csv.DictWriter(
            report_file, fieldnames=fieldnames, delimiter="\t", lineterminator="\n"
        )
        report_writer.writeheader()
    else:
        report_file = None
        report_writer = None

    try:
        client = MySQLClient(
            args.mysql_host, args.mysql_port, args.mysql_user, args.mysql_password
        )
    except DB_ERROR_TYPES as exc:
        log(f"错误: 无法连接 MySQL: {exc}")
        if report_file:
            report_file.close()
        return 1

    counts = Counter()
    failures: list[str] = []
    repaired_sites: list[str] = []
    try:
        for index, site in enumerate(selected, 1):
            old_domains = derive_old_domains(site, domain_map)
            try:
                status = client.inspect_site(site, old_domains)
            except DB_ERROR_TYPES as exc:
                counts["failed"] += 1
                log(f"[{index}/{len(selected)}] {site.user}/{site.domain} 检查失败: {exc}")
                failures.append(f"{site.user}/{site.domain}: {exc}")
                continue
            counts["scanned"] += 1
            if status.needs_repair:
                counts["needs_repair"] += 1
            else:
                counts["no_issue"] += 1
            prefix = f"[{index}/{len(selected)}] {site.user}/{site.domain}"
            if status.needs_repair:
                other_preview = dict(list(status.other_hosts.items())[:5])
                log(
                    f"{prefix} 检测到问题: front_css_missing={status.front_css_missing} "
                    f"kit_css_missing={status.kit_css_missing} "
                    f"global_template_missing={status.global_template_missing} "
                    f"stale_css_meta={status.stale_css_meta_count} "
                    f"old_hosts={status.old_hosts} other_hosts={other_preview}"
                    + (f"(+{len(status.other_hosts) - 5} more)" if len(status.other_hosts) > 5 else "")
                    + (
                        f" css_old_hosts={status.css_old_hosts}"
                        if status.css_old_hosts
                        else ""
                    )
                    + (
                        f" css_other_hosts={status.css_other_hosts}"
                        if status.css_other_hosts
                        else ""
                    )
                    + (
                        f" widget_old_options={status.widget_old_options}"
                        if status.widget_old_options
                        else ""
                    )
                )
            if not args.apply:
                status.status = "needs_repair" if status.needs_repair else "ok"
                if report_writer:
                    write_report_row(report_writer, status)
                continue
            if not status.needs_repair:
                status.status = "skipped_no_issue"
                log(f"{prefix} 无需修复，跳过")
                if report_writer:
                    write_report_row(report_writer, status)
                continue
            try:
                status.backup_dir = str(
                    backup_site_before_repair(
                        status,
                        backup_root,
                        args.mysql_host,
                        args.mysql_port,
                        args.mysql_user,
                        args.mysql_password,
                    )
                )
                updated_rows = client.apply_repair(status)
                removed_css = cleanup_generated_css(site.root)
                if args.warm:
                    status.warm_http_status, status.regenerated_front_css = warm_site(
                        status, args.warm_timeout, args.warm_user_agent
                    )
                    if status.front_id and not status.regenerated_front_css:
                        status.detail = "预热后首页 CSS 未重建"
                status.status = "repaired"
                counts["repaired"] += 1
                repaired_sites.append(f"{site.user}/{site.domain}")
                log(
                    f"{prefix} 已修复: updated_rows={updated_rows}, "
                    f"updated_widgets={status.widget_options_updated}, "
                    f"removed_css={len(removed_css)}, backup={status.backup_dir}"
                    + (
                        f", warm={status.warm_http_status}, "
                        f"front_css_regenerated={status.regenerated_front_css}"
                        if args.warm
                        else ""
                    )
                )
            except DB_ERROR_TYPES as exc:
                status.status = "failed"
                status.detail = str(exc)[:500]
                counts["failed"] += 1
                failures.append(f"{site.user}/{site.domain}: {exc}")
                log(f"{prefix} 修复失败: {exc}")
            if report_writer:
                write_report_row(report_writer, status)
                if report_file:
                    report_file.flush()
    finally:
        client.close()
        if report_file:
            report_file.close()

    summary = (
        f"完成: 扫描 {counts['scanned']}，发现需修复 {counts['needs_repair']}，"
        f"无需修复 {counts['no_issue']}，"
        + (
            f"已修复 {counts['repaired']}，"
            if args.apply
            else ""
        )
        + f"失败 {counts['failed']}"
    )
    print(summary)
    if args.apply:
        print(f"备份根目录: {backup_root}")
    if failures:
        print("失败站点:")
        for item in failures:
            print(f"- {item}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
