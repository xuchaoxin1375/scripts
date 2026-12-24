"""本地建站阶段命令行入口（``wp_site_local.py``）。"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from .. import defaults, tables
from ..errors import ConfigError, DeployError
from ..exit_codes import EXIT_FAILED, EXIT_INTERRUPTED
from ..logging_utils import StageLogger, setup_logging
from ..models import DomainRow
from . import build as build_module
from .config import LocalSettings, resolve_local_settings
from .mysql import MySQLClient
from .package import package_site
from .results import write_local_csv
from .robots import update_robots_file
from .runtime import CommandRunner, SystemRuntime


def _add_logging_options(parser: argparse.ArgumentParser) -> None:
    verbosity = parser.add_mutually_exclusive_group()
    verbosity.add_argument("--verbose", action="store_true", help="输出 DEBUG 详细日志。")
    verbosity.add_argument("--quiet", action="store_true", help="只输出警告与错误。")
    parser.add_argument(
        "--log-file",
        default="",
        help="同时写 UTF-8 DEBUG 日志文件；建议放入 deploy_results/logs/ 等专门目录。",
    )


def _add_local_config_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--templates-dir", default="", help="本地模板站总目录；可用 WP_TEMPLATES_DIR 或 WP_SITES_DIR 环境变量覆盖。")
    parser.add_argument("--sites-dir", default="", help="本地站点目录（默认桌面 my_wp_sites）；可用 MY_WP_SITES_DIR 覆盖。")
    parser.add_argument("--sql-dir", default="", help="模板 SQL 目录（默认 <templates-dir>/base_sqls）；可用 WP_BASE_SQLS_DIR 覆盖。")
    parser.add_argument("--csv-dir", default="", help="导出 CSV 分配目录（默认桌面 data_output）。")
    parser.add_argument("--output-dir", default="", help="打包输出目录（默认桌面）；可用 WP_PACK_OUTPUT_DIR 覆盖。")
    parser.add_argument("--nginx-home", default="", help="nginx 安装目录；默认 NGINX_HOME/nginx_home。")
    parser.add_argument("--nginx-conf-dir", default="", help="nginx 配置目录；默认 <nginx-home>/conf。")
    parser.add_argument("--nginx-vhosts-dir", default="", help="nginx vhosts 目录；默认 <nginx-conf-dir>/vhosts。")
    parser.add_argument("--nginx-conf", default="", help="nginx 主配置文件路径；默认 <nginx-conf-dir>/nginx.conf。")
    parser.add_argument("--nginx-exe", default="", help="nginx 可执行文件；默认 <nginx-home>/nginx.exe 或 PATH 中 nginx。")
    parser.add_argument("--nginx-config-template", default="", help="nginx 主配置模板路径。")
    parser.add_argument("--nginx-vhost-template", default="", help="nginx vhost 模板路径。")
    parser.add_argument("--nginx-htaccess-template", default="", help="nginx.htaccess 模板路径。")
    parser.add_argument("--robots-template", default="", help="robots.txt 规则模板路径。")
    parser.add_argument("--cgi-port", type=int, default=None, help="php-cgi 端口；默认 CgiPort 环境变量。")
    parser.add_argument("--xp-cgi-path", default="", help="xp.cn_cgi 可执行文件路径；默认 PHPSTUDY_HOME/COM/xp.cn_cgi.exe。")
    parser.add_argument("--php-cgi-path", default="", help="php-cgi 可执行文件路径；默认 php_home/php-cgi.exe。")
    parser.add_argument("--mysql-host", default="", help="MySQL 主机，默认 localhost。")
    parser.add_argument("--mysql-port", type=int, default=None, help="MySQL 端口，默认 3306。")
    parser.add_argument("--mysql-user", default="", help="MySQL 用户名，默认 root。")
    parser.add_argument("--mysql-bin", default="", help="mysql 可执行文件，默认 PATH 中 mysql。")
    parser.add_argument("--mysqldump-bin", default="", help="mysqldump 可执行文件，默认 PATH 中 mysqldump。")
    parser.add_argument("--hosts-file", default="", help="hosts 文件路径；默认系统 hosts，可用 WP_HOSTS_FILE 覆盖。")
    parser.add_argument("--site-image-relative", default="", help="站点图片目录相对路径，默认 wp-content/uploads/<当年>。")
    parser.add_argument(
        "--table-config",
        default="",
        help=(
            "表头与域名商别名配置 JSON（columns/registrars）；未指定时读取部署默认参数 "
            "paths.table_config，再回退 deploy_configs/site_table.json（存在才加载）。"
        ),
    )


def _add_table_option(parser: argparse.ArgumentParser, *, required: bool = False) -> None:
    parser.add_argument(
        "--table",
        required=required,
        default="",
        help="统一建站主表路径（CSV/TSV，默认英文表头并兼容中文别名）；省略时读取部署默认参数 table 字段。",
    )


def _add_window_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--offset", type=int, default=0, help="跳过前 N 条记录；默认 0。")
    parser.add_argument("--limit", type=int, default=0, help="最多处理 N 条记录；0 为不限。")


def _add_result_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--result-csv", default="", help="结果 CSV 输出路径；省略时不写。")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wp_site_local",
        description=(
            "本地批量 WordPress 建站阶段：预检、建站/复制/配置/DB/nginx/hosts、清理与打包；"
            "不依赖 PowerShell，MySQL 密码从环境变量 MySqlKey_LOCAL 读取。"
        ),
        epilog=(
            "退出码：0=成功；1=存在失败项或参数/配置错误；130=用户中断。\n"
            "示例：\n"
            "  python wp_site_local.py preflight --table /path/to/table.csv\n"
            "  python wp_site_local.py build --table /path/to/table.csv\n"
            "  python wp_site_local.py build --table /path/to/table.csv --dry-run\n"
            "  python wp_site_local.py clean --table /path/to/table.csv --execute\n"
            "  python wp_site_local.py package --site-dir /path/to/site --mode zstd\n"
        ),
    )
    defaults.add_defaults_arguments(parser)
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    preflight = sub.add_parser(
        "preflight",
        help="只读检查本地建站环境、模板与 MySQL 连接",
        description="检查目录、模板/SQL、nginx 模板与二进制、MySQL 连接；不启动服务、不写入。",
    )
    _add_logging_options(preflight)
    _add_local_config_options(preflight)
    _add_table_option(preflight)
    preflight.add_argument(
        "--no-mysql-check",
        action="store_true",
        help="跳过 MySQL 连接检查（用于离线核查目录与模板）。",
    )
    preflight.set_defaults(handler=_cmd_preflight)

    build = sub.add_parser(
        "build",
        help="批量复制模板并完成配置、数据库、nginx/hosts 与配套脚本",
        description=(
            "按统一主表批量本地建站；可用 --steps/--skip-steps 只执行部分步骤，"
            "步骤：copy, plugins, config, robots, web, scripts, db, hosts, reload。"
        ),
    )
    _add_logging_options(build)
    _add_local_config_options(build)
    _add_table_option(build)
    _add_window_options(build)
    _add_result_option(build)
    build.add_argument("--dry-run", action="store_true", help="只输出计划，不写文件、不访问数据库、不启动/重载服务。")
    build.add_argument("--force", action="store_true", help="建站结束后强制重启 nginx（默认 reload）。")
    build.add_argument("--steps", default="", help="只执行指定步骤，逗号分隔；省略时执行全部步骤。")
    build.add_argument("--skip-steps", default="", help="跳过指定步骤，逗号分隔。")
    build.add_argument(
        "--script-format",
        choices=("txt", "none"),
        default="txt",
        help="配套命令文件格式：txt（默认）或 none（不生成）。",
    )
    build.set_defaults(handler=_cmd_build)

    clean = sub.add_parser(
        "clean",
        help="清理本地站点目录、数据库、无效 vhost 与 hosts 映射",
        description="默认只预览；显式加 --execute 才删除。",
    )
    _add_logging_options(clean)
    _add_local_config_options(clean)
    _add_table_option(clean, required=True)
    _add_window_options(clean)
    _add_result_option(clean)
    clean.add_argument("--execute", action="store_true", help="实际删除站点目录、数据库并清理 vhost/hosts；默认仅预览。")
    clean.set_defaults(handler=_cmd_clean)

    package = sub.add_parser(
        "package",
        help="导出数据库并压缩站点与 SQL 包",
        description=(
            "对单个或多个 --site-dir 打包，或通过 --table + --sites-dir 批量打包主表中站点；"
            "输出 <domain>.<ext> 与 <domain>.sql.<ext>。"
        ),
    )
    _add_logging_options(package)
    _add_local_config_options(package)
    _add_table_option(package)
    _add_window_options(package)
    _add_result_option(package)
    package.add_argument("--site-dir", action="append", default=[], help="站点根目录，可重复指定。")
    package.add_argument("--domain", default="", help="仅单站点：打包前将站点目录重命名为该域名。")
    package.add_argument("--database-name", default="", help="仅单站点：数据库名；默认取站点目录名。")
    package.add_argument("--mode", choices=("zip", "7z", "tar", "lz4", "zstd"), default=None, help="打包模式；默认读取配置或 zstd。")
    package.add_argument("--threads", type=int, default=None, help="压缩线程数；默认 16。")
    package.add_argument("--compression-level", type=int, default=None, help="zstd 压缩级别 1-22；默认 3。")
    package.add_argument("--permissive", action="store_true", help="跳过导出 SQL 小于 1MB 的异常检查。")
    package.add_argument("--dry-run", action="store_true", help="只输出打包计划，不导出数据库、不生成压缩包。")
    package.set_defaults(handler=_cmd_package)

    robots = sub.add_parser(
        "robots",
        help="按域名重写单个 robots.txt 的 Sitemap 行",
        description="等价于 Update-WpSitesRobots：移除已有 Sitemap 行并追加三条 Sitemap，保留其余规则。",
    )
    _add_logging_options(robots)
    robots.add_argument("--path", required=True, help="robots.txt 文件路径，所在目录必须存在。")
    robots.add_argument("--domain", required=True, help="站点域名，可带协议/路径/www 前缀。")
    robots.add_argument("--template-path", default="", help="文件不存在时使用的模板路径。")
    robots.set_defaults(handler=_cmd_robots)

    db_url = sub.add_parser(
        "db-url",
        help="更新 WordPress 数据库 wp_options 的 home/siteurl",
        description="等价于 Update-WpUrl：把 http(s)://旧域名替换为新站点地址。",
    )
    _add_logging_options(db_url)
    _add_local_config_options(db_url)
    db_url.add_argument("--old-domain", required=True, help="旧域名或模板代号。")
    db_url.add_argument("--new-domain", required=True, help="新域名或 URL。")
    db_url.add_argument("--database-name", default="", help="数据库名；默认等于 --new-domain。")
    db_url.add_argument("--protocol", default="https", help="新站点协议，默认 https。")
    db_url.add_argument("--start-www", action="store_true", help="新站点地址使用 www 前缀。")
    db_url.set_defaults(handler=_cmd_db_url)

    db_title = sub.add_parser(
        "db-title",
        help="更新 WordPress 数据库 wp_options 的 blogname",
        description="等价于 Update-WpTitle：写入站点标题。",
    )
    _add_logging_options(db_title)
    _add_local_config_options(db_title)
    db_title.add_argument("--database-name", required=True, help="目标数据库名。")
    db_title.add_argument("--title", required=True, help="新站点标题。")
    db_title.set_defaults(handler=_cmd_db_title)
    return parser


def _apply_window(rows: list[DomainRow], offset: int, limit: int) -> list[DomainRow]:
    if offset < 0:
        raise ConfigError("--offset 不能为负数。")
    if limit < 0:
        raise ConfigError("--limit 不能为负数。")
    selected = rows[offset:] if offset else rows
    return selected[:limit] if limit else selected


def _load_rows(args: argparse.Namespace, table: str) -> list[DomainRow]:
    rows, warnings = tables.parse_domain_table(
        table, table_config=args.table_config or None
    )
    for warning in warnings:
        print(f"WARNING: {warning}", file=sys.stderr)
    return _apply_window(rows, int(getattr(args, "offset", 0) or 0), int(getattr(args, "limit", 0) or 0))


def _resolve_table(args: argparse.Namespace, profile: defaults.DeployDefaults) -> str:
    table = str(getattr(args, "table", "") or "").strip()
    if not table:
        table = str(profile.scalar.get("table", "") or "").strip()
    if not table:
        raise ConfigError("请通过 --table 指定建站主表路径，或在部署默认参数中配置 table。")
    return table


def _context(args, logger, profile: defaults.DeployDefaults):
    settings: LocalSettings = resolve_local_settings(args, profile)
    runner = CommandRunner(StageLogger(logger, "local"))
    runtime = SystemRuntime(runner)
    db = MySQLClient(settings, runner, StageLogger(logger, "mysql"))
    return settings, runner, runtime, db


def _cmd_preflight(args, logger) -> int:
    profile = getattr(args, "_deploy_defaults", defaults.DeployDefaults())
    settings, _runner, runtime, db = _context(args, logger, profile)
    table = str(getattr(args, "table", "") or profile.scalar.get("table", "") or "").strip()
    rows: list[DomainRow] = []
    if table:
        rows = _load_rows(args, table)
    problems = build_module.preflight_local(
        settings,
        db,
        runtime,
        rows,
        StageLogger(logger, "preflight"),
        check_mysql=not bool(getattr(args, "no_mysql_check", False)),
    )
    if problems:
        for problem in problems:
            logger.error("预检失败：%s", problem)
        return EXIT_FAILED
    logger.info("本地建站预检通过。")
    return 0


def _write_outcome(args, logger, rows, fieldnames) -> None:
    path = str(getattr(args, "result_csv", "") or "").strip()
    if not path:
        return
    output = write_local_csv(path, rows, fieldnames=fieldnames)
    logger.info("结果 CSV：%s（%d 行）", output, len(rows))


def _cmd_build(args, logger) -> int:
    profile = getattr(args, "_deploy_defaults", defaults.DeployDefaults())
    table = _resolve_table(args, profile)
    rows = _load_rows(args, table)
    settings, _runner, runtime, db = _context(args, logger, profile)
    steps = build_module.parse_steps(args.steps, args.skip_steps)
    stage_logger = StageLogger(logger, "build")
    outcome = build_module.build_local(
        settings,
        rows,
        db,
        runtime,
        stage_logger,
        steps=steps,
        dry_run=bool(args.dry_run),
        force=bool(args.force),
        script_format=str(args.script_format),
    )
    _write_outcome(
        args,
        logger,
        outcome.results,
        ["domain", "template", "title", "status", "steps", "errors"],
    )
    failed = sum(1 for item in outcome.results if item.get("status") == "failed")
    logger.info(
        "本地建站完成：共 %d，成功 %d，失败 %d%s",
        len(outcome.results),
        len(outcome.results) - failed,
        failed,
        "（dry-run）" if args.dry_run else "",
    )
    for error in outcome.errors:
        logger.error("%s", error)
    return EXIT_FAILED if outcome.errors else 0


def _cmd_clean(args, logger) -> int:
    profile = getattr(args, "_deploy_defaults", defaults.DeployDefaults())
    table = _resolve_table(args, profile)
    rows = _load_rows(args, table)
    settings, _runner, runtime, db = _context(args, logger, profile)
    outcome = build_module.clean_local(
        settings,
        rows,
        db,
        runtime,
        StageLogger(logger, "clean"),
        execute=bool(args.execute),
    )
    _write_outcome(
        args,
        logger,
        outcome.results,
        ["domain", "status", "site_dir", "actions", "errors"],
    )
    failed = sum(1 for item in outcome.results if item.get("status") == "failed")
    logger.info(
        "本地清理完成：共 %d，成功 %d，失败 %d%s",
        len(outcome.results),
        len(outcome.results) - failed,
        failed,
        "（预览）" if not args.execute else "",
    )
    for error in outcome.errors:
        logger.error("%s", error)
    return EXIT_FAILED if outcome.errors else 0


def _cmd_robots(args, logger) -> int:
    path = update_robots_file(
        args.path,
        args.domain,
        template_path=args.template_path or None,
    )
    logger.info("已更新 robots.txt：%s", path)
    return 0


def _cmd_db_url(args, logger) -> int:
    profile = getattr(args, "_deploy_defaults", defaults.DeployDefaults())
    _settings, _runner, _runtime, db = _context(args, logger, profile)
    database = str(args.database_name or "").strip() or str(args.new_domain).strip()
    db.update_site_url(
        old_domain=str(args.old_domain),
        new_domain=str(args.new_domain),
        database=database,
        protocol=str(args.protocol),
        start3w=bool(args.start_www),
    )
    logger.info("已更新数据库站点地址：%s", database)
    return 0


def _cmd_db_title(args, logger) -> int:
    profile = getattr(args, "_deploy_defaults", defaults.DeployDefaults())
    _settings, _runner, _runtime, db = _context(args, logger, profile)
    db.update_site_title(title=str(args.title), database=str(args.database_name))
    logger.info("已更新数据库站点标题：%s", args.database_name)
    return 0


def _cmd_package(args, logger) -> int:
    profile = getattr(args, "_deploy_defaults", defaults.DeployDefaults())
    settings, runner, _runtime, db = _context(args, logger, profile)
    stage_logger = StageLogger(logger, "package")
    sites: list[tuple[Path, str, str]] = []
    table = str(getattr(args, "table", "") or "").strip()
    site_dirs = [str(item) for item in (args.site_dir or []) if str(item).strip()]
    if table and site_dirs:
        raise ConfigError("--table 与 --site-dir 不能同时使用。")
    if table:
        rows = _load_rows(args, table)
        sites = [
            (settings.sites_dir / row.domain, row.domain, row.domain) for row in rows
        ]
    elif site_dirs:
        if (args.domain or args.database_name) and len(site_dirs) != 1:
            raise ConfigError("--domain/--database-name 只能与单个 --site-dir 一起使用。")
        sites = [
            (Path(item).expanduser(), args.domain, args.database_name) for item in site_dirs
        ]
    else:
        raise ConfigError("请通过 --site-dir 指定站点目录，或通过 --table 批量打包。")

    results: list[dict[str, object]] = []
    errors: list[str] = []
    for site_dir, domain, database_name in sites:
        try:
            result = package_site(
                settings,
                db,
                runner,
                stage_logger,
                site_dir=site_dir,
                domain=domain,
                database_name=database_name,
                output_dir=settings.output_dir,
                mode=args.mode,
                threads=args.threads,
                compression_level=args.compression_level,
                permissive=bool(args.permissive),
                dry_run=bool(args.dry_run),
            )
            results.append(
                {
                    "domain": result.domain,
                    "status": "dry-run" if result.dry_run else "success",
                    "site_archive": str(result.site_archive),
                    "sql_archive": str(result.sql_archive),
                    "sql_size": result.sql_size,
                    "errors": "",
                }
            )
        except DeployError as exc:
            logger.error("打包失败 %s：%s", site_dir, exc)
            errors.append(f"{site_dir}: {exc}")
            results.append(
                {
                    "domain": domain or Path(site_dir).name,
                    "status": "failed",
                    "site_archive": "",
                    "sql_archive": "",
                    "sql_size": "",
                    "errors": str(exc),
                }
            )
    _write_outcome(
        args,
        logger,
        results,
        ["domain", "status", "site_archive", "sql_archive", "sql_size", "errors"],
    )
    failed = sum(1 for item in results if item.get("status") == "failed")
    logger.info(
        "打包完成：共 %d，成功 %d，失败 %d%s",
        len(results),
        len(results) - failed,
        failed,
        "（dry-run）" if args.dry_run else "",
    )
    return EXIT_FAILED if errors else 0


def main(argv: Sequence[str] | None = None) -> int:
    try:
        parser = build_parser()
        args, profile = defaults.parse_args_with_defaults(
            parser, argv, program="wp_site_local"
        )
    except ConfigError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_FAILED
    logger = setup_logging(
        verbose=bool(getattr(args, "verbose", False)),
        quiet=bool(getattr(args, "quiet", False)),
        log_file=str(getattr(args, "log_file", "") or ""),
    )
    if profile.loaded:
        logger.info("部署默认参数：%s", defaults.defaults_log_target(profile))
    defaults.log_profile_warnings(profile, logger)
    try:
        return int(args.handler(args, logger))
    except ConfigError as exc:
        logger.error("%s", exc)
        return EXIT_FAILED
    except DeployError as exc:
        logger.error("%s", exc)
        return EXIT_FAILED
    except KeyboardInterrupt:
        logger.warning("用户中断")
        return EXIT_INTERRUPTED
    except Exception:
        logger.exception("本地建站阶段执行失败")
        return EXIT_FAILED


if __name__ == "__main__":
    raise SystemExit(main())
