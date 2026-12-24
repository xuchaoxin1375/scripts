"""本地建站、预检与清理逻辑。"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from ..errors import ConfigError, StageError
from ..logging_utils import StageLogger
from ..models import DomainRow
from ..text_codec import TextDecodeError, decode_text_bytes
from .config import LocalSettings
from .mysql import MySQLClient, mysql_available
from .robots import update_robots_file
from .runtime import SystemRuntime

ALL_STEPS = (
    "copy",
    "plugins",
    "config",
    "robots",
    "web",
    "scripts",
    "db",
    "hosts",
    "reload",
)
_STEP_ALIASES = {
    "copy": "copy",
    "plugins": "plugins",
    "plugin": "plugins",
    "config": "config",
    "wp-config": "config",
    "robots": "robots",
    "web": "web",
    "nginx": "web",
    "scripts": "scripts",
    "script": "scripts",
    "db": "db",
    "database": "db",
    "hosts": "hosts",
    "reload": "reload",
}
_WP_DEFINE = (
    "define\\s*\\(\\s*(['\"]){name}\\1\\s*,\\s*(['\"])(?:.*?)\\2\\s*\\)\\s*;"
)


@dataclass
class BuildOutcome:
    results: list[dict[str, object]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    script_path: Path | None = None


@dataclass
class CleanOutcome:
    results: list[dict[str, object]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def parse_steps(
    only: str | list[str] | None = None,
    skip: str | list[str] | None = None,
) -> tuple[str, ...]:
    def _split(value: str | list[str] | None) -> list[str]:
        if value is None:
            return []
        items = value if isinstance(value, list) else str(value).split(",")
        return [str(item).strip().lower() for item in items if str(item).strip()]

    only_items = _split(only)
    skip_items = _split(skip)
    selected = list(ALL_STEPS) if not only_items else []
    for item in only_items:
        canonical = _STEP_ALIASES.get(item)
        if not canonical:
            raise ConfigError(
                f"未知建站步骤：{item}；可用：{'、'.join(ALL_STEPS)}"
            )
        if canonical not in selected:
            selected.append(canonical)
    for item in skip_items:
        canonical = _STEP_ALIASES.get(item)
        if not canonical:
            raise ConfigError(
                f"未知建站步骤：{item}；可用：{'、'.join(ALL_STEPS)}"
            )
        if canonical in selected:
            selected.remove(canonical)
    return tuple(step for step in ALL_STEPS if step in selected)


def _php_escape(value: object) -> str:
    return str(value).replace("\\", "\\\\").replace("'", "\\'")


def _read_build_text(path: Path, *, label: str = "文件") -> str:
    try:
        return decode_text_bytes(path.read_bytes()).text
    except OSError as exc:
        raise ConfigError(f"读取{label}失败：{path}（{exc}）") from exc
    except TextDecodeError as exc:
        raise ConfigError(f"{label}编码无法识别：{path}；{exc}") from exc


def update_wp_config_file(path: str | Path, domain: str, db_key: str) -> bool:
    """更新 wp-config.php 的 DB_NAME/DB_PASSWORD；返回是否有修改。"""
    target = Path(path).expanduser()
    raw = target.read_bytes()
    had_bom = raw.startswith(b"\xef\xbb\xbf")
    try:
        text = decode_text_bytes(raw).text
    except TextDecodeError as exc:
        raise ConfigError(f"wp-config 编码无法识别：{target}；{exc}") from exc
    changed = False
    for name, value in (("DB_NAME", domain), ("DB_PASSWORD", db_key)):
        pattern = re.compile(_WP_DEFINE.format(name=name), re.IGNORECASE)
        replacement = f"define( '{name}', '{_php_escape(value)}' );"
        text, count = pattern.subn(lambda _match, value=replacement: value, text)
        changed = changed or bool(count)
    if changed:
        encoded = text.encode("utf-8")
        if had_bom:
            encoded = b"\xef\xbb\xbf" + encoded
        target.write_bytes(encoded)
    return changed


def render_vhost(template: str, domain: str, cgi_port: int) -> str:
    if "CgiPort" in template and not cgi_port:
        raise ConfigError("nginx vhost 模板包含 CgiPort，但未配置 CgiPort。")
    return template.replace("domain.com", domain).replace("CgiPort", str(cgi_port))


def _script_snippet(
    *,
    order: int,
    domain: str,
    destination: Path,
    csv_dir: Path,
    image_dir: Path,
    pys_dir: Path,
    output_dir: Path,
    archive_mode: str,
) -> str:
    def posix(path: Path) -> str:
        return path.as_posix()

    return (
        f"# =========[({order})  http://{domain}/login  ]:"
        f"[ cd {posix(destination)} ]=>[图片目录: {posix(image_dir)} ]==========\n"
        f'python "{posix(pys_dir / "image_downloader.py")}" '
        f'--output-dir "{posix(image_dir)}" --dir-input "{posix(csv_dir)}" -w 5\n'
        f'python "{posix(pys_dir / "woo_uploader_db.py")}" --update-slugs '
        f'--csv-path "{posix(csv_dir)}" --img-dir "{posix(image_dir)}" '
        f'--db-name "{domain}" --max-workers 2\n'
        f'python "{posix(pys_dir / "wp_site_local.py")}" package '
        f'--site-dir "{posix(destination)}" --output-dir "{posix(output_dir)}" '
        f"--mode {archive_mode}\n\n"
    )


def _append_script_snippet(
    script_path: Path,
    *,
    domain: str,
    snippet: str,
    logger: StageLogger,
) -> bool:
    text = (
        _read_build_text(script_path, label="配套脚本")
        if script_path.is_file()
        else ""
    )
    pattern = re.compile(
        rf"(?<![\w.-]){re.escape(domain)}(?![\w.-])", re.IGNORECASE
    )
    if text and pattern.search(text):
        logger.warning("配套脚本中已包含域名，跳过追加：%s", domain)
        return False
    if text and not text.endswith("\n"):
        text += "\n"
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_bytes((text + snippet).encode("utf-8"))
    return True


def _validate_build_steps(steps: tuple[str, ...]) -> None:
    if not steps:
        raise ConfigError("未选择任何建站步骤。")


def _validate_build_inputs(
    settings: LocalSettings,
    rows: list[DomainRow],
    steps: tuple[str, ...],
    logger: StageLogger,
) -> None:
    problems: list[str] = []
    needs_templates = bool(
        set(steps) & {"copy", "plugins", "config", "robots", "web", "scripts", "db"}
    )
    if needs_templates and not settings.templates_dir.is_dir():
        problems.append(f"模板目录不存在：{settings.templates_dir}")
    if "db" in steps and not settings.sql_dir.is_dir():
        problems.append(f"SQL 目录不存在：{settings.sql_dir}")
    if needs_templates and settings.templates_dir.is_dir():
        for row in rows:
            if not row.template:
                problems.append(f"域名 {row.domain} 缺少模板字段。")
                continue
            template_dir = settings.templates_dir / row.template
            if not template_dir.is_dir():
                problems.append(
                    f"域名 {row.domain} 的模板目录不存在：{template_dir}"
                )
            if "db" in steps:
                sql_file = settings.sql_dir / f"{row.template}.sql"
                if not sql_file.is_file():
                    problems.append(
                        f"域名 {row.domain} 的模板 SQL 不存在：{sql_file}"
                    )
    if "web" in steps:
        if not settings.nginx_vhosts_dir or not settings.nginx_vhosts_dir.is_dir():
            problems.append(
                f"nginx vhosts 目录不存在：{settings.nginx_vhosts_dir or '(未配置)'}"
            )
        if not settings.nginx_vhost_template.is_file():
            problems.append(
                f"nginx vhost 模板不存在：{settings.nginx_vhost_template}"
            )
        if not settings.nginx_htaccess_template.is_file():
            problems.append(
                f"nginx.htaccess 模板不存在：{settings.nginx_htaccess_template}"
            )
        template_text = (
            _read_build_text(settings.nginx_vhost_template, label="nginx vhost 模板")
            if settings.nginx_vhost_template.is_file()
            else ""
        )
        if "CgiPort" in template_text and not settings.cgi_port:
            problems.append("nginx vhost 模板需要 CgiPort，但未配置 CgiPort。")
    if "reload" in steps or "web" in steps:
        if not settings.nginx_conf_dir or not settings.nginx_conf_dir.is_dir():
            problems.append(
                f"nginx 配置目录不存在：{settings.nginx_conf_dir or '(未配置)'}"
            )
        if not settings.nginx_config_template.is_file():
            problems.append(
                f"nginx 主配置模板不存在：{settings.nginx_config_template}"
            )
    if problems:
        raise ConfigError("；".join(problems))
    if not settings.robots_template.is_file():
        logger.warning(
            "robots 模板不存在：%s（缺失时仅写三条 Sitemap）",
            settings.robots_template,
        )


def preflight_local(
    settings: LocalSettings,
    db: MySQLClient,
    runtime: SystemRuntime,
    rows: list[DomainRow],
    logger: StageLogger,
    *,
    check_mysql: bool = True,
) -> list[str]:
    problems: list[str] = []
    if not settings.templates_dir.is_dir():
        problems.append(f"模板目录不存在：{settings.templates_dir}")
    if not settings.sql_dir.is_dir():
        problems.append(f"SQL 目录不存在：{settings.sql_dir}")
    if settings.templates_dir.is_dir():
        for row in rows:
            if not row.template:
                problems.append(f"域名 {row.domain} 缺少模板字段。")
                continue
            if not (settings.templates_dir / row.template).is_dir():
                problems.append(
                    f"域名 {row.domain} 的模板目录不存在："
                    f"{settings.templates_dir / row.template}"
                )
            sql_file = settings.sql_dir / f"{row.template}.sql"
            if not sql_file.is_file():
                problems.append(f"域名 {row.domain} 的模板 SQL 不存在：{sql_file}")
    for label, path in (
        ("nginx vhosts 目录", settings.nginx_vhosts_dir),
        ("nginx 配置目录", settings.nginx_conf_dir),
    ):
        if not path or not path.is_dir():
            problems.append(f"{label}不存在：{path or '(未配置)'}")
    for label, path in (
        ("nginx 主配置模板", settings.nginx_config_template),
        ("nginx vhost 模板", settings.nginx_vhost_template),
        ("nginx.htaccess 模板", settings.nginx_htaccess_template),
    ):
        if not path.is_file():
            problems.append(f"{label}不存在：{path}")
    nginx_binary = settings.nginx_exe
    if not (Path(nginx_binary).is_file() or shutil.which(nginx_binary)):
        problems.append(f"找不到 nginx 可执行文件：{nginx_binary}")
    if not mysql_available(settings.mysql_bin):
        problems.append(f"找不到 mysql 可执行文件：{settings.mysql_bin}")
    if not mysql_available(settings.mysqldump_bin):
        problems.append(f"找不到 mysqldump 可执行文件：{settings.mysqldump_bin}")
    if settings.cgi_port:
        running_cgi = runtime.process_running("xp.cn_cgi")
        if (
            settings.xp_cgi_path
            and not Path(settings.xp_cgi_path).is_file()
            and not running_cgi
        ):
            problems.append(f"xp.cn_cgi 可执行文件不存在：{settings.xp_cgi_path}")
        if (
            settings.php_cgi_path
            and not Path(settings.php_cgi_path).is_file()
            and not running_cgi
        ):
            problems.append(f"php-cgi 可执行文件不存在：{settings.php_cgi_path}")
    if check_mysql:
        try:
            db.check_connection()
        except StageError as exc:
            problems.append(str(exc))
    for name in ("nginx", "mysqld"):
        if not runtime.process_running(name):
            logger.warning("未检测到 %s 进程；build 阶段会尝试启动。", name)
    return problems


def _prepare_build_services(
    settings: LocalSettings,
    runtime: SystemRuntime,
    steps: tuple[str, ...],
    logger: StageLogger,
) -> None:
    if "web" in steps or "reload" in steps:
        if not settings.nginx_conf_dir or not settings.nginx_conf_dir.is_dir():
            raise ConfigError(
                f"nginx 配置目录不存在：{settings.nginx_conf_dir or '(未配置)'}"
            )
        if not settings.nginx_config_template.is_file():
            raise ConfigError(
                f"nginx 主配置模板不存在：{settings.nginx_config_template}"
            )
        target = settings.nginx_conf_dir / "nginx.conf"
        shutil.copyfile(settings.nginx_config_template, target)
        logger.info("已应用 nginx 主配置模板：%s", target)
        runtime.ensure_nginx(settings)
    if "db" in steps and not runtime.start_mysql_service():
        raise StageError(
            "MySQL 服务未运行且自动启动失败；请先启动本地 MySQL 服务后重试。"
        )
    if "web" in steps and settings.cgi_port:
        runtime.ensure_xp_cgi(settings)


def _do_copy_step(
    settings: LocalSettings,
    runtime: SystemRuntime,
    logger: StageLogger,
    template: str,
    destination: Path,
) -> None:
    if destination.exists():
        logger.warning("目标站点目录已存在，将删除重建：%s", destination)
        shutil.rmtree(destination)
    settings.sites_dir.mkdir(parents=True, exist_ok=True)
    runtime.copy_tree(settings.templates_dir / template, destination)
    logger.info("已复制模板：%s -> %s", template, destination)


def _do_plugins_step(destination: Path, logger: StageLogger) -> None:
    for plugin in ("mallpay", "xpaid_pay"):
        plugin_dir = destination / "wp-content" / "plugins" / plugin
        if plugin_dir.exists():
            if plugin_dir.is_dir():
                shutil.rmtree(plugin_dir)
            else:
                plugin_dir.unlink()
            logger.info("已移除插件：%s", plugin)


def _do_config_step(
    settings: LocalSettings,
    wp_config: Path,
    domain: str,
    logger: StageLogger,
) -> None:
    if not update_wp_config_file(wp_config, domain, settings.db_key):
        logger.warning(
            "wp-config.php 中未找到 DB_NAME/DB_PASSWORD 定义：%s", wp_config
        )
    else:
        logger.info("已更新 wp-config.php：%s", wp_config)


def _do_robots_step(
    settings: LocalSettings, destination: Path, domain: str
) -> None:
    update_robots_file(
        destination / "robots.txt",
        domain,
        template_path=settings.robots_template,
    )


def _do_web_step(
    settings: LocalSettings,
    destination: Path,
    domain: str,
    logger: StageLogger,
) -> None:
    assert settings.nginx_vhosts_dir is not None
    shutil.copyfile(
        settings.nginx_htaccess_template,
        destination / "nginx.htaccess",
    )
    template_text = _read_build_text(
        settings.nginx_vhost_template, label="nginx vhost 模板"
    )
    content = render_vhost(template_text, domain, settings.cgi_port)
    vhost = settings.nginx_vhosts_dir / f"{domain}_80.conf"
    vhost.write_bytes(content.encode("utf-8"))
    logger.info("已写入 nginx 配置：%s", vhost)


def _do_scripts_step(
    settings: LocalSettings,
    logger: StageLogger,
    script_path: Path,
    order: int,
    domain: str,
    destination: Path,
    script_format: str,
) -> None:
    site_csv_dir = settings.csv_dir / domain
    site_csv_dir.mkdir(parents=True, exist_ok=True)
    if script_format == "none":
        return
    image_dir = destination / settings.site_image_dir_relative
    snippet = _script_snippet(
        order=order,
        domain=domain,
        destination=destination,
        csv_dir=site_csv_dir,
        image_dir=image_dir,
        pys_dir=Path(__file__).resolve().parents[2],
        output_dir=settings.output_dir,
        archive_mode=settings.archive_mode,
    )
    _append_script_snippet(
        script_path,
        domain=domain,
        snippet=snippet,
        logger=logger,
    )


def _do_db_step(
    settings: LocalSettings,
    db: MySQLClient,
    template: str,
    domain: str,
    title: str,
    logger: StageLogger,
) -> None:
    sql_file = settings.sql_dir / f"{template}.sql"
    db.import_sql_file(sql_file, domain)
    db.update_site_url(
        old_domain=template,
        new_domain=domain,
        database=domain,
        protocol="http",
    )
    db.update_site_title(title=title, database=domain)
    logger.info("数据库初始化完成：%s", domain)


def build_local(
    settings: LocalSettings,
    rows: list[DomainRow],
    db: MySQLClient,
    runtime: SystemRuntime,
    logger: StageLogger,
    *,
    steps: tuple[str, ...] = ALL_STEPS,
    dry_run: bool = False,
    force: bool = False,
    script_format: str = "txt",
) -> BuildOutcome:
    steps = tuple(step for step in ALL_STEPS if step in set(steps))
    _validate_build_steps(steps)
    _validate_build_inputs(settings, rows, steps, logger)
    outcome = BuildOutcome()
    if script_format not in {"txt", "none"}:
        raise ConfigError(f"不支持的配套脚本格式：{script_format}（可用 txt、none）")
    script_path = settings.sites_dir / f"scripts_{datetime.now():%Y%m%d}.txt"
    outcome.script_path = (
        script_path if script_format == "txt" and "scripts" in steps else None
    )

    if not dry_run:
        _prepare_build_services(settings, runtime, steps, logger)

    row_steps = tuple(step for step in steps if step != "reload")
    for index, row in enumerate(rows, 1):
        domain = row.domain
        template = row.template
        title = row.title or domain
        destination = settings.sites_dir / domain
        result: dict[str, object] = {
            "domain": domain,
            "template": template,
            "title": title,
            "status": "dry-run" if dry_run else "running",
            "steps": "",
            "errors": "",
        }
        done_steps: list[str] = []
        errors: list[str] = []

        if dry_run:
            logger.info(
                "[dry-run] 域名 %s（模板 %s，标题 %s）：步骤=%s",
                domain,
                template,
                title,
                "、".join(row_steps),
            )
            if "copy" in row_steps:
                logger.info(
                    "[dry-run] 复制模板 %s -> %s",
                    settings.templates_dir / template,
                    destination,
                )
            if "plugins" in row_steps and row.remove_mall:
                logger.info("[dry-run] 删除插件 mallpay、xpaid_pay")
            if "config" in row_steps:
                logger.info("[dry-run] 更新 wp-config.php 的 DB_NAME/DB_PASSWORD")
            if "robots" in row_steps:
                logger.info("[dry-run] 重写 robots.txt Sitemap")
            if "web" in row_steps:
                logger.info(
                    "[dry-run] 写入 nginx.htaccess 与 vhost：%s",
                    (settings.nginx_vhosts_dir or Path("")) / f"{domain}_80.conf",
                )
            if "scripts" in row_steps and script_format == "txt":
                logger.info("[dry-run] 生成配套命令：%s", script_path)
            if "db" in row_steps:
                logger.info(
                    "[dry-run] 导入 SQL %s 并更新数据库 %s 的 URL/标题",
                    settings.sql_dir / f"{template}.sql",
                    domain,
                )
            if "hosts" in row_steps:
                logger.info("[dry-run] 写入 hosts：%s", settings.hosts_file)
            result["steps"] = ";".join(row_steps)
            outcome.results.append(result)
            continue

        wp_config = destination / "wp-config.php"
        wp_config_ok = wp_config.is_file() if "copy" not in row_steps else False
        wp_config_reported = False
        config_steps = ("config", "robots", "web", "scripts")

        for step in row_steps:
            if step in config_steps and not wp_config_ok:
                if not wp_config_reported:
                    wp_config_reported = True
                    message = "wp-config.php 不存在，跳过配置/robots/web/脚本步骤"
                    errors.append(message)
                    logger.error("域名 %s：%s", domain, message)
                continue
            if step == "plugins" and not row.remove_mall:
                done_steps.append(step)
                continue
            try:
                if step == "copy":
                    _do_copy_step(settings, runtime, logger, template, destination)
                    wp_config_ok = wp_config.is_file()
                    if (
                        not wp_config_ok
                        and any(item in row_steps for item in config_steps)
                        and not wp_config_reported
                    ):
                        wp_config_reported = True
                        message = "wp-config.php 不存在，跳过配置/robots/web/脚本步骤"
                        errors.append(message)
                        logger.error("域名 %s：%s", domain, message)
                elif step == "plugins":
                    _do_plugins_step(destination, logger)
                elif step == "config":
                    _do_config_step(settings, wp_config, domain, logger)
                elif step == "robots":
                    _do_robots_step(settings, destination, domain)
                elif step == "web":
                    _do_web_step(settings, destination, domain, logger)
                elif step == "scripts":
                    _do_scripts_step(
                        settings,
                        logger,
                        script_path,
                        index,
                        domain,
                        destination,
                        script_format,
                    )
                elif step == "db":
                    _do_db_step(settings, db, template, domain, title, logger)
                elif step == "hosts":
                    runtime.add_host_domain(settings.hosts_file, domain)
                done_steps.append(step)
            except Exception as exc:  # noqa: BLE001 - 记录到单行结果后继续
                message = f"{step}: {exc}"
                errors.append(message)
                logger.error("域名 %s 步骤 %s 失败：%s", domain, step, exc)
                if step == "copy":
                    break

        result["status"] = "failed" if errors else "success"
        result["steps"] = ";".join(done_steps)
        result["errors"] = "; ".join(errors)
        outcome.results.append(result)
        if errors:
            outcome.errors.extend(f"{domain}: {message}" for message in errors)

    if "reload" in steps:
        if dry_run:
            logger.info("[dry-run] 重载 nginx")
        else:
            try:
                runtime.reload_nginx(settings, force=force)
                for result in outcome.results:
                    if result["status"] == "success":
                        steps_text = str(result["steps"] or "")
                        result["steps"] = (
                            f"{steps_text};reload" if steps_text else "reload"
                        )
            except Exception as exc:  # noqa: BLE001
                logger.error("nginx 重载失败：%s", exc)
                outcome.errors.append(f"reload: {exc}")
                for result in outcome.results:
                    if result["status"] == "success":
                        result["status"] = "failed"
                        existing = str(result["errors"] or "")
                        result["errors"] = (
                            f"{existing}; reload: {exc}"
                            if existing
                            else f"reload: {exc}"
                        )
    return outcome


def clean_local(
    settings: LocalSettings,
    rows: list[DomainRow],
    db: MySQLClient,
    runtime: SystemRuntime,
    logger: StageLogger,
    *,
    execute: bool = False,
) -> CleanOutcome:
    outcome = CleanOutcome()
    domains = [row.domain for row in rows]
    if not execute:
        logger.warning("未指定 --execute：仅预览清理计划，不删除任何文件或数据库。")
    for row in rows:
        domain = row.domain
        site_dir = settings.sites_dir / domain
        actions: list[str] = []
        errors: list[str] = []
        existed = site_dir.exists()
        result: dict[str, object] = {
            "domain": domain,
            "status": "dry-run" if not execute else "running",
            "site_dir": str(site_dir),
            "actions": "",
            "errors": "",
        }
        if not execute:
            actions.append("would-remove-site" if existed else "site-missing")
            actions.append("would-drop-db")
            result["status"] = "dry-run"
            result["actions"] = ";".join(actions)
            outcome.results.append(result)
            logger.info(
                "[dry-run] 域名 %s：%s，并删除数据库 %s，清理 vhost 与 hosts",
                domain,
                "删除站点目录" if existed else "站点目录不存在",
                domain,
            )
            continue
        try:
            if existed:
                shutil.rmtree(site_dir)
                logger.info("已删除站点目录：%s", site_dir)
                actions.append("removed-site")
            else:
                logger.info("站点目录不存在，跳过删除：%s", site_dir)
                actions.append("site-missing")
            if not site_dir.exists():
                db.drop_database(domain)
                actions.append("dropped-db")
            else:
                actions.append("site-still-exists")
                errors.append(f"站点目录仍然存在，保留数据库：{site_dir}")
        except Exception as exc:  # noqa: BLE001
            logger.error("清理域名 %s 失败：%s", domain, exc)
            errors.append(str(exc))
        result["status"] = "failed" if errors else "success"
        result["actions"] = ";".join(actions)
        result["errors"] = "; ".join(errors)
        outcome.results.append(result)
        if errors:
            outcome.errors.extend(f"{domain}: {message}" for message in errors)

    if settings.nginx_vhosts_dir:
        if execute:
            removed = runtime.cleanup_invalid_vhosts(settings.nginx_vhosts_dir)
            if removed:
                logger.info("已清理无效 vhost %d 个。", len(removed))
        else:
            for item, root in runtime.find_invalid_vhosts(settings.nginx_vhosts_dir):
                logger.info(
                    "[dry-run] 将移除无效 vhost：%s（root=%s）", item, root
                )
    if execute:
        removed_lines = runtime.remove_host_domains(settings.hosts_file, domains)
        if removed_lines:
            logger.info("已从 hosts 移除 %d 行。", len(removed_lines))
    else:
        for line in runtime.find_hosts_lines(settings.hosts_file, domains):
            logger.info("[dry-run] 将从 hosts 移除：%s", line)
    return outcome
