"""本地建站配置解析。

优先级（高到低）：
1. 命令行显式参数；
2. 环境变量（兼容原有 PowerShell 会话变量对应的环境变量）；
3. ``deploy_defaults.json`` 的 ``local`` 节；
4. 内置默认值。

密码不写入配置或命令行：从环境变量 ``MySqlKey_LOCAL``（兼容 ``DF_MysqlKey``）读取。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from .. import defaults
from ..errors import ConfigError
from ..paths import REPO_ROOT, desktop_dir


def _env(*names: str) -> str:
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


def _arg(args: Any, name: str) -> Any:
    value = getattr(args, name, None)
    if value in (None, ""):
        return None
    return value


def _first(value: Any, env_names: tuple[str, ...], profile_value: Any, default: Any) -> Any:
    if value not in (None, ""):
        return value
    env_value = _env(*env_names)
    if env_value:
        return env_value
    if profile_value not in (None, ""):
        return profile_value
    return default


@dataclass
class LocalSettings:
    desktop: Path
    templates_dir: Path
    sites_dir: Path
    sql_dir: Path
    csv_dir: Path
    output_dir: Path
    nginx_home: Path | None
    nginx_conf_dir: Path | None
    nginx_vhosts_dir: Path | None
    nginx_conf: Path | None
    nginx_exe: str
    nginx_config_template: Path
    nginx_vhost_template: Path
    nginx_htaccess_template: Path
    robots_template: Path
    cgi_port: int
    xp_cgi_path: Path | None
    php_cgi_path: Path | None
    db_host: str
    db_port: int
    db_user: str
    db_key: str
    mysql_bin: str
    mysqldump_bin: str
    hosts_file: Path
    site_image_dir_relative: str
    archive_mode: str = "zstd"
    archive_threads: int = 16
    archive_compression_level: int = 3

    def as_summary(self) -> dict[str, str]:
        return {
            "templates_dir": str(self.templates_dir),
            "sites_dir": str(self.sites_dir),
            "sql_dir": str(self.sql_dir),
            "csv_dir": str(self.csv_dir),
            "output_dir": str(self.output_dir),
            "nginx_home": str(self.nginx_home or ""),
            "nginx_conf": str(self.nginx_conf or ""),
            "nginx_vhosts_dir": str(self.nginx_vhosts_dir or ""),
            "cgi_port": str(self.cgi_port or ""),
            "db_host": self.db_host,
            "db_port": str(self.db_port),
            "db_user": self.db_user,
            "db_key": "(已设置)" if self.db_key else "(未设置)",
            "mysql_bin": self.mysql_bin,
            "mysqldump_bin": self.mysqldump_bin,
            "hosts_file": str(self.hosts_file),
        }


def default_hosts_file() -> Path:
    if os.name == "nt":
        root = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
        return Path(root) / "System32" / "drivers" / "etc" / "hosts"
    return Path("/etc/hosts")


def _default_templates_dir() -> Path:
    candidate = Path("C:/sites/wp_sites") if os.name == "nt" else Path.home() / "sites" / "wp_sites"
    return candidate


def resolve_local_settings(
    args: Any,
    profile: defaults.DeployDefaults | None = None,
) -> LocalSettings:
    local: dict[str, Any] = dict(getattr(profile, "local", {}) or {})
    desktop = desktop_dir()

    def path_value(
        arg_name: str,
        env_names: tuple[str, ...],
        profile_key: str,
        default: Path | str | None,
    ) -> Path | None:
        raw = _first(_arg(args, arg_name), env_names, local.get(profile_key), default)
        if raw in (None, ""):
            return None
        return Path(str(raw)).expanduser()

    templates_dir = path_value(
        "templates_dir",
        ("WP_TEMPLATES_DIR", "WP_SITES_DIR", "wp_sites"),
        "templates_dir",
        _default_templates_dir(),
    )
    assert templates_dir is not None
    sites_dir = path_value(
        "sites_dir",
        ("MY_WP_SITES_DIR", "my_wp_sites"),
        "sites_dir",
        desktop / "my_wp_sites",
    )
    assert sites_dir is not None
    sql_dir = path_value(
        "sql_dir",
        ("WP_BASE_SQLS_DIR", "base_sqls"),
        "sql_dir",
        templates_dir / "base_sqls",
    )
    assert sql_dir is not None
    csv_dir = path_value(
        "csv_dir",
        ("DATA_OUTPUT_DIR", "data_output"),
        "csv_dir",
        desktop / "data_output",
    )
    assert csv_dir is not None
    output_dir = path_value(
        "output_dir",
        ("WP_PACK_OUTPUT_DIR",),
        "output_dir",
        desktop,
    )
    assert output_dir is not None

    nginx_home = path_value(
        "nginx_home", ("NGINX_HOME", "nginx_home"), "nginx_home", None
    )
    nginx_conf_dir = path_value(
        "nginx_conf_dir",
        ("nginx_conf_dir",),
        "nginx_conf_dir",
        (nginx_home / "conf") if nginx_home else None,
    )
    nginx_vhosts_dir = path_value(
        "nginx_vhosts_dir",
        ("nginx_vhosts_dir",),
        "nginx_vhosts_dir",
        (nginx_conf_dir / "vhosts") if nginx_conf_dir else None,
    )
    nginx_conf = path_value(
        "nginx_conf",
        ("nginx_conf",),
        "nginx_conf",
        (nginx_conf_dir / "nginx.conf") if nginx_conf_dir else None,
    )
    nginx_config_template = path_value(
        "nginx_config_template",
        ("WP_NGINX_CONFIG_TEMPLATE",),
        "nginx_config_template",
        REPO_ROOT / "Config" / "nginx_template.conf",
    )
    nginx_vhost_template = path_value(
        "nginx_vhost_template",
        ("WP_NGINX_VHOST_TEMPLATE",),
        "nginx_vhost_template",
        REPO_ROOT / "Config" / "nginx_vhost_template.conf",
    )
    nginx_htaccess_template = path_value(
        "nginx_htaccess_template",
        ("WP_NGINX_HTACCESS_TEMPLATE",),
        "nginx_htaccess_template",
        REPO_ROOT / "Config" / "nginx.htaccess",
    )
    robots_template = path_value(
        "robots_template",
        ("WP_ROBOTS_TEMPLATE",),
        "robots_template",
        REPO_ROOT / "wp" / "woocommerce" / "woo_df" / "sh" / "robots.txt",
    )
    assert nginx_config_template and nginx_vhost_template and nginx_htaccess_template
    assert robots_template

    nginx_exe_raw = _first(
        _arg(args, "nginx_exe"),
        ("NGINX_EXE",),
        local.get("nginx_exe"),
        "",
    )
    if nginx_exe_raw:
        nginx_exe = str(nginx_exe_raw)
    elif nginx_home:
        candidate = nginx_home / ("nginx.exe" if os.name == "nt" else "nginx")
        if candidate.exists():
            nginx_exe = str(candidate)
        else:
            nginx_exe = "nginx"
    else:
        nginx_exe = "nginx"

    cgi_port_raw = _first(
        _arg(args, "cgi_port"),
        ("CgiPort",),
        local.get("cgi_port"),
        0,
    )
    try:
        cgi_port = int(str(cgi_port_raw).strip()) if str(cgi_port_raw).strip() else 0
    except ValueError as exc:
        raise ConfigError(f"无效的 CgiPort：{cgi_port_raw!r}") from exc
    if cgi_port < 0 or cgi_port > 65535:
        raise ConfigError(f"无效的 CgiPort：{cgi_port_raw!r}")

    phpstudy_home = _env("PHPSTUDY_HOME", "phpstudy_home")
    php_home = _env("php_home", "PHP_HOME")
    xp_cgi_path = path_value(
        "xp_cgi_path",
        ("XP_CGI_PATH",),
        "xp_cgi_path",
        (Path(phpstudy_home) / "COM" / "xp.cn_cgi.exe") if phpstudy_home else None,
    )
    php_cgi_path = path_value(
        "php_cgi_path",
        ("PHP_CGI_PATH",),
        "php_cgi_path",
        (Path(php_home) / "php-cgi.exe") if php_home else None,
    )

    db_host = str(
        _first(
            _arg(args, "mysql_host"),
            ("WP_MYSQL_HOST",),
            local.get("db_host"),
            "localhost",
        )
    )
    db_port_raw = _first(
        _arg(args, "mysql_port"),
        ("WP_MYSQL_PORT",),
        local.get("db_port"),
        3306,
    )
    try:
        db_port = int(str(db_port_raw).strip())
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"无效的 MySQL 端口：{db_port_raw!r}") from exc
    if db_port < 1 or db_port > 65535:
        raise ConfigError(f"无效的 MySQL 端口：{db_port_raw!r}")
    db_user = str(
        _first(
            _arg(args, "mysql_user"),
            ("WP_MYSQL_USER",),
            local.get("db_user"),
            "root",
        )
    )
    db_key = _env("MySqlKey_LOCAL", "DF_MysqlKey")
    mysql_bin = str(
        _first(
            _arg(args, "mysql_bin"),
            ("WP_MYSQL_BIN",),
            local.get("mysql_bin"),
            "mysql",
        )
    )
    mysqldump_bin = str(
        _first(
            _arg(args, "mysqldump_bin"),
            ("WP_MYSQLDUMP_BIN",),
            local.get("mysqldump_bin"),
            "mysqldump",
        )
    )
    hosts_file = path_value(
        "hosts_file",
        ("WP_HOSTS_FILE",),
        "hosts_file",
        default_hosts_file(),
    )
    assert hosts_file is not None

    site_image_default = f"wp-content/uploads/{datetime.now().year}"
    site_image_relative = str(
        _first(
            _arg(args, "site_image_relative"),
            ("WP_SITE_IMAGE_RELATIVE",),
            local.get("site_image_dir_relative"),
            site_image_default,
        )
    )

    archive_mode = str(
        _first(
            _arg(args, "mode"),
            ("WP_ARCHIVE_MODE",),
            local.get("archive_mode"),
            "zstd",
        )
    ).lower()
    if archive_mode not in {"zip", "7z", "tar", "lz4", "zstd"}:
        raise ConfigError(f"不支持的打包模式：{archive_mode}")
    threads_raw = _first(
        _arg(args, "threads"),
        ("WP_ARCHIVE_THREADS",),
        local.get("threads"),
        16,
    )
    level_raw = _first(
        _arg(args, "compression_level"),
        ("WP_ARCHIVE_LEVEL",),
        local.get("compression_level"),
        3,
    )
    try:
        threads = int(str(threads_raw))
        compression_level = int(str(level_raw))
    except (TypeError, ValueError) as exc:
        raise ConfigError("打包线程数与压缩级别必须是整数。") from exc
    if threads < 1 or threads > 128:
        raise ConfigError("打包线程数必须在 1..128 之间。")
    if compression_level < 1 or compression_level > 22:
        raise ConfigError("压缩级别必须在 1..22 之间。")

    return LocalSettings(
        desktop=desktop,
        templates_dir=templates_dir,
        sites_dir=sites_dir,
        sql_dir=sql_dir,
        csv_dir=csv_dir,
        output_dir=output_dir,
        nginx_home=nginx_home,
        nginx_conf_dir=nginx_conf_dir,
        nginx_vhosts_dir=nginx_vhosts_dir,
        nginx_conf=nginx_conf,
        nginx_exe=nginx_exe,
        nginx_config_template=nginx_config_template,
        nginx_vhost_template=nginx_vhost_template,
        nginx_htaccess_template=nginx_htaccess_template,
        robots_template=robots_template,
        cgi_port=cgi_port,
        xp_cgi_path=xp_cgi_path,
        php_cgi_path=php_cgi_path,
        db_host=db_host,
        db_port=db_port,
        db_user=db_user,
        db_key=db_key,
        mysql_bin=mysql_bin,
        mysqldump_bin=mysqldump_bin,
        hosts_file=hosts_file,
        site_image_dir_relative=site_image_relative,
        archive_mode=archive_mode,
        archive_threads=threads,
        archive_compression_level=compression_level,
    )
