"""定向修复 WordPress 迁移后 Yoast SEO 索引中的旧域名。

默认只读预览；传入 --apply 并显式选择站点后才会修改数据库。

修复内容：
- 更新 wp_yoast_indexable 的 permalink、canonical、twitter_image、open_graph_image、
  open_graph_image_meta 中已识别的旧域名（http/https、带/不带 www 与 JSON 转义形式）；
- 按 LENGTH(permalink):MD5(permalink) 重算 permalink_hash，不重建整张索引表；
- 同步更新 wp_yoast_seo_links.url 中的旧域名。

不处理 Sitemap（Sitemap 在请求时通过 get_permalink()/home_url() 跟随当前主域名）；
也不重建标题、描述、链接计数等其它 SEO 派生数据，需要整体刷新时再使用 wp yoast index --reindex。
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import gzip
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

try:
    import pymysql
except ImportError:  # pragma: no cover - 在 main 中给出明确提示
    pymysql = None

from repair_wp_elementor_migration import (
    DB_ERROR_TYPES,
    TABLE_PREFIX_RE,
    SiteInfo,
    discover_sites,
    is_valid_domain_name,
    load_domain_map,
    load_site_file,
    log,
)

URL_COLUMNS = (
    "permalink",
    "canonical",
    "twitter_image",
    "open_graph_image",
    "open_graph_image_meta",
)
REPLACE_COLUMNS = (*URL_COLUMNS, "url")
URL_SUFFIXES = ("/", "?", "#", '"', ")", "]", ",")


def normalize_host(host: str) -> str:
    """规范化主机名：小写、去端口、去掉常见 www. 前缀。"""
    value = host.strip().lower()
    if "://" in value:
        value = value.split("://", 1)[1]
    value = value.split("/", 1)[0].split(":", 1)[0]
    if value.startswith("www."):
        value = value[4:]
    return value


def derive_old_domains(
    current_domain: str,
    explicit_old_domains: list[str],
    detected_hosts: list[str],
) -> list[str]:
    """合并显式映射与索引中检测到的旧主机，去掉当前域名与无效值。"""
    current = normalize_host(current_domain)
    result: list[str] = []
    for raw in [*explicit_old_domains, *detected_hosts]:
        host = normalize_host(raw)
        if not host or host == current or "." not in host:
            continue
        if not is_valid_domain_name(host):
            continue
        if host not in result:
            result.append(host)
    return result


def build_replace_expression(
    column: str,
    old_domain: str,
    new_domain: str,
    token: str = "1",
) -> str:
    """生成 SQL 表达式：按 URL 边界替换旧域名的普通与 JSON 转义形式。"""
    if column not in REPLACE_COLUMNS:
        raise ValueError(f"不支持的 Yoast URL 列: {column!r}")
    if not is_valid_domain_name(old_domain) or not is_valid_domain_name(new_domain):
        raise ValueError(f"域名无效: old={old_domain!r} new={new_domain!r}")

    new_host = f"www.{new_domain}"
    new_url = f"https://{new_host}"
    plain_placeholder = f"__YOAST_MIGRATION_URL_{token}__"
    escaped_placeholder = f"__YOAST_MIGRATION_ESCAPED_URL_{token}__"
    expression = f"`{column}`"

    for scheme in ("http", "https"):
        for host in (old_domain, f"www.{old_domain}"):
            variant = f"{scheme}://{host}"
            for suffix in URL_SUFFIXES:
                escaped_suffix = suffix.replace("'", "''")
                expression = (
                    f"REPLACE({expression}, '{variant}{escaped_suffix}', "
                    f"'{plain_placeholder}{escaped_suffix}')"
                )
            expression = (
                f"REPLACE({expression}, CONCAT('{variant}', CHAR(92)), "
                f"CONCAT('{plain_placeholder}', CHAR(92)))"
            )

    for scheme in ("http", "https"):
        for host in (old_domain, f"www.{old_domain}"):
            escaped_old = (
                f"CONCAT('{scheme}:', CHAR(92), '/', CHAR(92), '/', '{host}')"
            )
            expression = (
                f"REPLACE({expression}, CONCAT({escaped_old}, CHAR(92)), "
                f"CONCAT('{escaped_placeholder}', CHAR(92)))"
            )
            for suffix in ('"', "/", "?", "#"):
                expression = (
                    f"REPLACE({expression}, CONCAT({escaped_old}, '{suffix}'), "
                    f"CONCAT('{escaped_placeholder}', '{suffix}'))"
                )

    # 处理 open_graph_image_meta.path 等路径中的裸旧域名（含 / 与 Windows 反斜杠前缀）。
    for host in (old_domain, f"www.{old_domain}"):
        expression = (
            f"REPLACE({expression}, '/{host}/', '/{new_domain}/')"
        )
    expression = (
        f"REPLACE({expression}, '{old_domain}/', '{new_domain}/')"
    )

    expression = f"REPLACE({expression}, '{plain_placeholder}', '{new_url}')"
    escaped_new = f"CONCAT('https:', CHAR(92), '/', CHAR(92), '/', '{new_host}')"
    expression = (
        f"REPLACE({expression}, '{escaped_placeholder}', {escaped_new})"
    )
    return expression


def build_indexable_update_sql(
    db_name: str,
    table_prefix: str,
    columns: list[str],
    old_domain: str,
    new_domain: str,
    token: str = "1",
) -> tuple[str, list[str]]:
    if not TABLE_PREFIX_RE.fullmatch(table_prefix):
        raise ValueError(f"表前缀无效: {table_prefix!r}")
    if not columns:
        raise ValueError("没有可更新的 URL 列")
    db = db_name.replace("`", "``")
    set_parts = [
        f"`{column}` = {build_replace_expression(column, old_domain, new_domain, token)}"
        for column in columns
    ]
    where_parts = [f"`{column}` LIKE %s" for column in columns]
    sql = (
        f"UPDATE `{db}`.`{table_prefix}yoast_indexable`\n"
        f"SET {', '.join(set_parts)}\n"
        f"WHERE {' OR '.join(where_parts)}"
    )
    params = [f"%{old_domain}%"] * len(columns)
    return sql, params


def build_seo_links_update_sql(
    db_name: str,
    table_prefix: str,
    old_domain: str,
    new_domain: str,
    token: str = "1",
) -> tuple[str, list[str]]:
    if not TABLE_PREFIX_RE.fullmatch(table_prefix):
        raise ValueError(f"表前缀无效: {table_prefix!r}")
    db = db_name.replace("`", "``")
    expression = build_replace_expression("url", old_domain, new_domain, token)
    sql = (
        f"UPDATE `{db}`.`{table_prefix}yoast_seo_links`\n"
        f"SET `url` = {expression}\n"
        "WHERE `url` LIKE %s"
    )
    return sql, [f"%{old_domain}%"]


def build_permalink_hash_update_sql(
    db_name: str, table_prefix: str
) -> str:
    if not TABLE_PREFIX_RE.fullmatch(table_prefix):
        raise ValueError(f"表前缀无效: {table_prefix!r}")
    db = db_name.replace("`", "``")
    expression = "CONCAT(LENGTH(`permalink`), ':', MD5(`permalink`))"
    return (
        f"UPDATE `{db}`.`{table_prefix}yoast_indexable`\n"
        f"SET `permalink_hash` = {expression}\n"
        "WHERE `permalink` IS NOT NULL AND `permalink` <> ''\n"
        f"  AND (`permalink_hash` IS NULL OR `permalink_hash` <> {expression})"
    )


@dataclass
class YoastStatus:
    site: SiteInfo
    total_indexables: int = 0
    permalink_hosts: dict[str, int] = field(default_factory=dict)
    old_domains: list[str] = field(default_factory=list)
    url_columns: list[str] = field(default_factory=list)
    yoast_tables: list[str] = field(default_factory=list)
    affected_indexables: int = 0
    affected_seo_links: int = 0
    has_links_url: bool = False
    has_hash: bool = False
    hash_mismatches_before: int = 0
    hash_mismatches_after: int = 0
    updated_indexables: int = 0
    updated_seo_links: int = 0
    updated_hashes: int = 0
    remaining_refs: int = 0
    needs_repair: bool = False
    status: str = "dry-run"
    detail: str = ""
    backup_dir: str = ""


class YoastMySQLClient:
    def __init__(self, host: str, port: int, user: str, password: str) -> None:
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
            read_timeout=300,
            write_timeout=300,
        )

    def close(self) -> None:
        self.conn.close()

    def _table_columns(self, db_name: str, table_name: str) -> list[str]:
        cur = self.conn.cursor()
        cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = %s",
            (db_name, table_name),
        )
        return [str(row[0]) for row in cur.fetchall()]

    def _table_exists(self, db_name: str, table_name: str) -> bool:
        cur = self.conn.cursor()
        cur.execute(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = %s AND table_name = %s",
            (db_name, table_name),
        )
        return int(cur.fetchone()[0]) > 0

    def _count_refs(
        self,
        db_name: str,
        table_prefix: str,
        columns: list[str],
        old_domains: list[str],
    ) -> int:
        if not columns or not old_domains:
            return 0
        db = db_name.replace("`", "``")
        conditions: list[str] = []
        params: list[str] = []
        for domain in old_domains:
            for column in columns:
                conditions.append(f"`{column}` LIKE %s")
                params.append(f"%{domain}%")
        cur = self.conn.cursor()
        cur.execute(
            f"SELECT COUNT(*) FROM `{db}`.`{table_prefix}yoast_indexable` "
            f"WHERE {' OR '.join(conditions)}",
            params,
        )
        return int(cur.fetchone()[0])

    def _count_link_refs(
        self,
        db_name: str,
        table_prefix: str,
        old_domains: list[str],
        has_links_table: bool,
    ) -> int:
        if not has_links_table or not old_domains:
            return 0
        db = db_name.replace("`", "``")
        conditions = " OR ".join("`url` LIKE %s" for _ in old_domains)
        cur = self.conn.cursor()
        cur.execute(
            f"SELECT COUNT(*) FROM `{db}`.`{table_prefix}yoast_seo_links` "
            f"WHERE {conditions}",
            [f"%{domain}%" for domain in old_domains],
        )
        return int(cur.fetchone()[0])

    def _hash_mismatch_count(self, db_name: str, table_prefix: str) -> int:
        db = db_name.replace("`", "``")
        cur = self.conn.cursor()
        cur.execute(
            f"SELECT COUNT(*) FROM `{db}`.`{table_prefix}yoast_indexable` "
            "WHERE `permalink` IS NOT NULL AND `permalink` <> '' "
            "AND (`permalink_hash` IS NULL OR `permalink_hash` <> "
            "CONCAT(LENGTH(`permalink`), ':', MD5(`permalink`)))"
        )
        return int(cur.fetchone()[0])

    def inspect_site(
        self, site: SiteInfo, explicit_old_domains: list[str]
    ) -> YoastStatus:
        status = YoastStatus(site=site)
        db = site.db_name.replace("`", "``")
        prefix = site.table_prefix
        indexable_table = f"{prefix}yoast_indexable"
        if not self._table_exists(site.db_name, indexable_table):
            status.detail = "未找到 Yoast indexable 表，跳过"
            status.status = "no_yoast"
            return status

        cur = self.conn.cursor()
        cur.execute(
            f"SHOW TABLES FROM `{db}` LIKE %s", (f"{prefix}yoast\\_%",)
        )
        status.yoast_tables = [str(row[0]) for row in cur.fetchall()]

        indexable_columns = self._table_columns(site.db_name, indexable_table)
        status.url_columns = [
            column for column in URL_COLUMNS if column in indexable_columns
        ]
        has_hash = "permalink_hash" in indexable_columns
        has_links_table = self._table_exists(
            site.db_name, f"{prefix}yoast_seo_links"
        )
        has_links_url = (
            has_links_table
            and "url"
            in self._table_columns(site.db_name, f"{prefix}yoast_seo_links")
        )

        cur.execute(f"SELECT COUNT(*) FROM `{db}`.`{indexable_table}`")
        status.total_indexables = int(cur.fetchone()[0])

        cur.execute(
            "SELECT LOWER(SUBSTRING_INDEX(SUBSTRING_INDEX(`permalink`, '://', -1), '/', 1)) AS host, "
            "COUNT(*) FROM `" + db + "`.`" + indexable_table + "` "
            "WHERE `permalink` IS NOT NULL AND `permalink` <> '' "
            "AND `permalink` LIKE '%://%' "
            "GROUP BY host ORDER BY COUNT(*) DESC"
        )
        raw_hosts = [
            (str(row[0] or ""), int(row[1])) for row in cur.fetchall()
        ]
        status.permalink_hosts = {host: count for host, count in raw_hosts if host}
        detected = [
            normalize_host(host)
            for host, _count in raw_hosts
            if normalize_host(host) != normalize_host(site.domain)
        ]
        status.old_domains = derive_old_domains(
            site.domain, explicit_old_domains, detected
        )
        status.affected_indexables = self._count_refs(
            site.db_name, prefix, status.url_columns, status.old_domains
        )
        status.affected_seo_links = (
            self._count_link_refs(
                site.db_name, prefix, status.old_domains, has_links_url
            )
            if has_links_url
            else 0
        )
        status.hash_mismatches_before = (
            self._hash_mismatch_count(site.db_name, prefix) if has_hash else 0
        )
        status.needs_repair = bool(status.old_domains) and (
            status.affected_indexables > 0
            or status.affected_seo_links > 0
            or status.hash_mismatches_before > 0
        )
        status.has_links_url = has_links_url
        status.has_hash = has_hash
        return status

    def apply_repair(self, status: YoastStatus) -> None:
        site = status.site
        db = site.db_name.replace("`", "``")
        prefix = site.table_prefix
        cur = self.conn.cursor()
        self.conn.rollback()
        try:
            for index, old_domain in enumerate(status.old_domains, 1):
                if status.url_columns:
                    sql, params = build_indexable_update_sql(
                        site.db_name,
                        prefix,
                        status.url_columns,
                        old_domain,
                        site.domain,
                        token=str(index),
                    )
                    cur.execute(sql, params)
                if status.affected_seo_links and status.has_links_url:
                    sql, params = build_seo_links_update_sql(
                        site.db_name,
                        prefix,
                        old_domain,
                        site.domain,
                        token=str(index),
                    )
                    cur.execute(sql, params)

            if status.url_columns and "permalink" in status.url_columns and status.has_hash:
                cur.execute(build_permalink_hash_update_sql(site.db_name, prefix))
                status.updated_hashes = max(cur.rowcount, 0)

            status.remaining_refs = self._count_refs(
                site.db_name, prefix, status.url_columns, status.old_domains
            )
            remaining_links = (
                self._count_link_refs(
                    site.db_name, prefix, status.old_domains, True
                )
                if status.affected_seo_links and status.has_links_url
                else 0
            )
            status.hash_mismatches_after = (
                self._hash_mismatch_count(site.db_name, prefix)
                if status.url_columns and status.has_hash
                else 0
            )
            if status.remaining_refs or remaining_links or status.hash_mismatches_after:
                raise RuntimeError(
                    "更新后仍有残留: "
                    f"indexables={status.remaining_refs}, "
                    f"seo_links={remaining_links}, "
                    f"hash_mismatch={status.hash_mismatches_after}"
                )
            status.updated_indexables = status.affected_indexables
            status.updated_seo_links = status.affected_seo_links
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise


def run_mysqldump_tables(
    db_name: str,
    tables: list[str],
    host: str,
    port: int,
    user: str,
    password: str,
    output_path: Path,
) -> None:
    if not tables:
        raise RuntimeError("没有可备份的 Yoast 表")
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
        "--skip-triggers",
        "--default-character-set=utf8mb4",
        db_name,
        *tables,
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
    status: YoastStatus,
    backup_root: Path,
    host: str,
    port: int,
    user: str,
    password: str,
) -> Path:
    target = backup_root / status.site.user / status.site.domain
    target.mkdir(parents=True, exist_ok=True)
    backup_file = target / "yoast_tables_before.sql.gz"
    run_mysqldump_tables(
        status.site.db_name,
        status.yoast_tables,
        host,
        port,
        user,
        password,
        backup_file,
    )
    meta = {
        "time": dt.datetime.now().isoformat(timespec="seconds"),
        "site_root": str(status.site.root),
        "db_name": status.site.db_name,
        "table_prefix": status.site.table_prefix,
        "old_domains": status.old_domains,
        "permalink_hosts": status.permalink_hosts,
        "affected_indexables": status.affected_indexables,
        "affected_seo_links": status.affected_seo_links,
        "hash_mismatches_before": status.hash_mismatches_before,
    }
    (target / "site_status.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return target


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "定向修复 WordPress 迁移后 Yoast SEO 索引中的旧域名；"
            "默认只预览，指定 --apply 才写入，且 --apply 需要显式站点选择或 --all。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例:\n"
            "  python3 repair_wp_yoast_migration.py --root /www/wwwroot\n"
            "  python3 repair_wp_yoast_migration.py --site old.example.com\n"
            "  python3 repair_wp_yoast_migration.py --site old.example.com --apply\n"
            "  python3 repair_wp_yoast_migration.py --site-file sites.txt --apply --report result.tsv\n"
            "  python3 repair_wp_yoast_migration.py --all --apply --backup-dir /www/backup/yoast_repair\n"
        ),
    )
    parser.add_argument("--root", default="/www/wwwroot", help="站点根目录（默认: /www/wwwroot）")
    parser.add_argument("--site", action="append", default=[], help="只处理指定域名，可重复")
    parser.add_argument("--site-file", help="站点域名清单文件，每行一个域名")
    parser.add_argument("--user", action="append", default=[], help="只处理指定用户目录，可重复")
    parser.add_argument(
        "--domain-map",
        help="旧域名映射文件，每行: <当前域名> <旧域名> [更多旧域名...]（补充自动检测）",
    )
    parser.add_argument("--all", action="store_true", help="配合 --apply 时允许处理扫描到的全部站点")
    parser.add_argument("--apply", action="store_true", help="执行修复；不加时只读预览")
    parser.add_argument(
        "--backup-dir",
        help="--apply 时的备份根目录（默认: /www/backup/yoast_repair_<时间> 或临时目录）",
    )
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


REPORT_FIELDS = [
    "user",
    "domain",
    "db_name",
    "table_prefix",
    "total_indexables",
    "permalink_hosts",
    "old_domains",
    "affected_indexables",
    "affected_seo_links",
    "hash_mismatches_before",
    "updated_indexables",
    "updated_seo_links",
    "updated_hashes",
    "remaining_refs",
    "hash_mismatches_after",
    "status",
    "detail",
    "backup_dir",
]


def status_row(status: YoastStatus) -> dict[str, str]:
    return {
        "user": status.site.user,
        "domain": status.site.domain,
        "db_name": status.site.db_name,
        "table_prefix": status.site.table_prefix,
        "total_indexables": str(status.total_indexables),
        "permalink_hosts": json.dumps(
            status.permalink_hosts, ensure_ascii=False, sort_keys=True
        ),
        "old_domains": ",".join(status.old_domains),
        "affected_indexables": str(status.affected_indexables),
        "affected_seo_links": str(status.affected_seo_links),
        "hash_mismatches_before": str(status.hash_mismatches_before),
        "updated_indexables": str(status.updated_indexables),
        "updated_seo_links": str(status.updated_seo_links),
        "updated_hashes": str(status.updated_hashes),
        "remaining_refs": str(status.remaining_refs),
        "hash_mismatches_after": str(status.hash_mismatches_after),
        "status": status.status,
        "detail": status.detail,
        "backup_dir": status.backup_dir,
    }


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
    if args.apply and not (site_filter or user_filter or site_file_domains or args.all):
        log("错误: --apply 需要至少一个 --site、--site-file、--user 或显式 --all")
        return 2
    if args.apply and args.all and (site_filter or user_filter or site_file_domains):
        log("错误: --all 不能与站点或用户筛选同时使用")
        return 2

    sites = discover_sites(root)
    if not sites:
        log(f"未在 {root} 找到布局为 */*/wordpress 的站点")
        return 1
    selected = [
        site
        for site in sites
        if not (site_filter or user_filter or site_file_domains)
        or site.domain.lower() in (site_filter | site_file_domains)
        or site.user in user_filter
    ]
    missing = sorted(
        (site_filter | site_file_domains) - {site.domain.lower() for site in sites}
    )
    if missing:
        log(f"警告: 以下指定站点未找到: {', '.join(missing)}")

    timestamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    if args.backup_dir:
        backup_root = Path(args.backup_dir)
    elif Path("/www/backup").is_dir():
        backup_root = Path("/www/backup") / f"yoast_repair_{timestamp}"
    else:
        backup_root = Path(tempfile.gettempdir()) / f"wp_yoast_repair_{timestamp}"

    report_file = None
    report_writer = None
    if args.report:
        report_path = Path(args.report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_file = report_path.open("w", encoding="utf-8", newline="")
        report_writer = csv.DictWriter(
            report_file,
            fieldnames=REPORT_FIELDS,
            delimiter="\t",
            lineterminator="\n",
        )
        report_writer.writeheader()

    try:
        client = YoastMySQLClient(
            args.mysql_host, args.mysql_port, args.mysql_user, args.mysql_password
        )
    except DB_ERROR_TYPES as exc:
        log(f"错误: 无法连接 MySQL: {exc}")
        if report_file:
            report_file.close()
        return 1

    counts: Counter[str] = Counter()
    failures: list[str] = []
    try:
        for index, site in enumerate(selected, 1):
            explicit = domain_map.get(site.domain.lower(), [])
            try:
                status = client.inspect_site(site, explicit)
            except DB_ERROR_TYPES as exc:
                counts["failed"] += 1
                log(f"[{index}/{len(selected)}] {site.user}/{site.domain} 检查失败: {exc}")
                failures.append(f"{site.user}/{site.domain}: {exc}")
                continue

            counts["scanned"] += 1
            prefix = f"[{index}/{len(selected)}] {site.user}/{site.domain}"
            if status.needs_repair:
                counts["needs_repair"] += 1
                log(
                    f"{prefix} 检测到问题: total_indexables={status.total_indexables}, "
                    f"old_domains={status.old_domains}, "
                    f"affected_indexables={status.affected_indexables}, "
                    f"affected_seo_links={status.affected_seo_links}, "
                    f"hash_mismatches={status.hash_mismatches_before}, "
                    f"permalink_hosts={status.permalink_hosts}"
                )
            else:
                counts["no_issue"] += 1
                if status.detail:
                    log(f"{prefix} {status.detail}")

            if not args.apply:
                status.status = "needs_repair" if status.needs_repair else "ok"
                if report_writer:
                    report_writer.writerow(status_row(status))
                continue

            if not status.needs_repair:
                status.status = "skipped_no_issue"
                log(f"{prefix} 无需修复，跳过")
                if report_writer:
                    report_writer.writerow(status_row(status))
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
                client.apply_repair(status)
                status.status = "repaired"
                counts["repaired"] += 1
                log(
                    f"{prefix} 已修复: updated_indexables={status.updated_indexables}, "
                    f"updated_seo_links={status.updated_seo_links}, "
                    f"updated_hashes={status.updated_hashes}, backup={status.backup_dir}"
                )
            except DB_ERROR_TYPES as exc:
                status.status = "failed"
                status.detail = str(exc)[:500]
                counts["failed"] += 1
                failures.append(f"{site.user}/{site.domain}: {exc}")
                log(f"{prefix} 修复失败: {exc}")
            if report_writer:
                report_writer.writerow(status_row(status))
                if report_file:
                    report_file.flush()
    finally:
        client.close()
        if report_file:
            report_file.close()

    summary = (
        f"完成: 扫描 {counts['scanned']}，发现需修复 {counts['needs_repair']}，"
        f"无需修复 {counts['no_issue']}，"
        + (f"已修复 {counts['repaired']}，" if args.apply else "")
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
