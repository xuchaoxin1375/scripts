from __future__ import annotations

import json
import logging
import shutil
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from wp_site_deploy import defaults, tables
from wp_site_deploy.errors import ConfigError, StageError
from wp_site_deploy.local import build as build_module
from wp_site_deploy.local import cli as local_cli
from wp_site_deploy.local.config import LocalSettings
from wp_site_deploy.local.mysql import MySQLClient, sql_quote
from wp_site_deploy.local.package import package_site
from wp_site_deploy.local.robots import (
    rewrite_robots_content,
    update_robots_file,
)
from wp_site_deploy.local.runtime import CommandRunner, SystemRuntime
from wp_site_deploy.logging_utils import StageLogger

LOGGER = StageLogger(logging.getLogger("test_local"), "test")


def _settings(tmp_path: Path, **overrides) -> LocalSettings:
    templates = tmp_path / "templates"
    sql_dir = templates / "base_sqls"
    sites = tmp_path / "sites"
    csv_dir = tmp_path / "data_output"
    output_dir = tmp_path / "output"
    nginx_home = tmp_path / "nginx"
    conf_dir = nginx_home / "conf"
    vhosts = conf_dir / "vhosts"
    for path in (templates, sql_dir, sites, csv_dir, output_dir, nginx_home, conf_dir, vhosts):
        path.mkdir(parents=True, exist_ok=True)
    config_template = tmp_path / "nginx_template.conf"
    config_template.write_text("events {}\nhttp {}\n", encoding="utf-8")
    vhost_template = tmp_path / "nginx_vhost_template.conf"
    vhost_template.write_text(
        'server {\n    listen 80;\n    server_name domain.com;\n'
        '    root "C:/sites/domain.com";\n'
        "    fastcgi_pass 127.0.0.1:CgiPort;\n}\n",
        encoding="utf-8",
    )
    htaccess_template = tmp_path / "nginx.htaccess"
    htaccess_template.write_text("location / { try_files $uri $uri/ /index.php?$args; }\n", encoding="utf-8")
    robots_template = tmp_path / "robots.txt"
    robots_template.write_text("User-agent: *\nDisallow: /wp-admin/\n", encoding="utf-8")
    hosts = tmp_path / "hosts"
    hosts.write_text("127.0.0.1 localhost\n", encoding="utf-8")
    mysql_bin = tmp_path / "mysql.exe"
    mysqldump_bin = tmp_path / "mysqldump.exe"
    nginx_exe = nginx_home / "nginx.exe"
    for binary in (mysql_bin, mysqldump_bin, nginx_exe):
        binary.write_bytes(b"")
    data = {
        "desktop": tmp_path,
        "templates_dir": templates,
        "sites_dir": sites,
        "sql_dir": sql_dir,
        "csv_dir": csv_dir,
        "output_dir": output_dir,
        "nginx_home": nginx_home,
        "nginx_conf_dir": conf_dir,
        "nginx_vhosts_dir": vhosts,
        "nginx_conf": conf_dir / "nginx.conf",
        "nginx_exe": str(nginx_exe),
        "nginx_config_template": config_template,
        "nginx_vhost_template": vhost_template,
        "nginx_htaccess_template": htaccess_template,
        "robots_template": robots_template,
        "cgi_port": 9002,
        "xp_cgi_path": None,
        "php_cgi_path": None,
        "db_host": "localhost",
        "db_port": 3306,
        "db_user": "root",
        "db_key": "test-db-value",
        "mysql_bin": str(mysql_bin),
        "mysqldump_bin": str(mysqldump_bin),
        "hosts_file": hosts,
        "site_image_dir_relative": "wp-content/uploads/2026",
    }
    data.update(overrides)
    return LocalSettings(**data)


def _prepare_template(settings: LocalSettings, template_name: str = "1.de") -> None:
    template = settings.templates_dir / template_name
    (template / "wp-content" / "plugins" / "mallpay").mkdir(parents=True)
    (template / "wp-content" / "plugins" / "xpaid_pay").mkdir(parents=True)
    (template / "wp-content" / "plugins" / "shop").mkdir(parents=True)
    (template / "wp-content" / "plugins" / "shop" / "shop.php").write_text("<?php\n", encoding="utf-8")
    (template / "wp-config.php").write_text(
        "<?php\n"
        "define( 'DB_NAME', 'old_db' );\n"
        "define( 'DB_USER', 'root' );\n"
        "define( 'DB_PASSWORD', 'old_password' );\n"
        "define( 'DB_HOST', 'localhost' );\n",
        encoding="utf-8",
    )
    (template / "robots.txt").write_text(
        "User-agent: *\nDisallow: /wp-admin/\nSitemap: http://old/sitemap.xml\n",
        encoding="utf-8",
    )
    (template / "index.php").write_text("<?php echo 'ok';\n", encoding="utf-8")
    (settings.sql_dir / f"{template_name}.sql").write_text(
        "CREATE TABLE IF NOT EXISTS wp_options (option_name varchar(64), option_value text);\n",
        encoding="utf-8",
    )


def _table(tmp_path: Path, rows: list[str] | None = None, *, header: str | None = None) -> Path:
    table = tmp_path / "table.csv"
    table.write_text(
        (header or "域名,数据采集员,模板,网站标题,限制品类等级,服务器\n")
        + "\n".join(
            rows
            or [
                "example.com,张三,1.de,Site One,1,192.0.2.20",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    return table


class FakeDB:
    def __init__(self, sql_bytes: bytes = b"-- sql\n") -> None:
        self.imported: list[tuple[Path, str]] = []
        self.urls: list[dict] = []
        self.titles: list[dict] = []
        self.dropped: list[str] = []
        self.checked = 0
        self.sql_bytes = sql_bytes

    def check_connection(self) -> None:
        self.checked += 1

    def import_sql_file(self, sql_file, database: str) -> None:
        self.imported.append((Path(sql_file), database))

    def update_site_url(self, **kwargs) -> None:
        self.urls.append(kwargs)

    def update_site_title(self, **kwargs) -> None:
        self.titles.append(kwargs)

    def drop_database(self, name: str) -> None:
        self.dropped.append(name)

    def export_database(self, database: str, output_path) -> Path:
        target = Path(output_path)
        target.write_bytes(self.sql_bytes)
        return target


class FakeRuntime(SystemRuntime):
    def __init__(self) -> None:
        super().__init__(CommandRunner(LOGGER))
        self.calls: list[str] = []

    def copy_tree(self, source, destination) -> None:
        self.calls.append("copy_tree")
        shutil.copytree(source, destination, dirs_exist_ok=True)

    def ensure_nginx(self, settings, *, force: bool = False) -> None:
        self.calls.append(f"ensure_nginx:{force}")

    def ensure_xp_cgi(self, settings) -> None:
        self.calls.append("ensure_xp_cgi")

    def start_mysql_service(self) -> bool:
        self.calls.append("start_mysql_service")
        return True

    def reload_nginx(self, settings, *, force: bool = False) -> None:
        self.calls.append(f"reload_nginx:{force}")

    def process_running(self, name: str) -> bool:
        return True


def test_rewrite_robots_content_preserves_rules_and_is_idempotent() -> None:
    original = (
        "User-agent: *\r\n"
        "Disallow: /wp-admin/\r\n"
        "sitemap: https://old.example/sitemap.xml\r\n"
        "Allow: /wp-content/uploads/\r\n\r\n\r\n"
    )
    expected = (
        "User-agent: *\n"
        "Disallow: /wp-admin/\n"
        "Allow: /wp-content/uploads/\n"
        "\n"
        "Sitemap: https://www.example.com/sitemap_index.xml\n"
        "Sitemap: https://www.example.com/sitemap_more.xml\n"
        "Sitemap: https://www.example.com/sitemap_new.xml\n"
    )
    assert rewrite_robots_content(original, "https://www.example.com/path") == expected
    assert rewrite_robots_content(expected, "example.com") == expected


def test_update_robots_file_uses_template_and_writes_utf8_lf(tmp_path: Path) -> None:
    template = tmp_path / "robots.txt"
    template.write_text("User-agent: *\nDisallow: /private/\n", encoding="utf-8")
    target = tmp_path / "site" / "robots.txt"
    target.parent.mkdir()
    update_robots_file(target, "Example.COM", template_path=template)
    raw = target.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert b"\r\n" not in raw
    text = raw.decode("utf-8")
    assert "Disallow: /private/" in text
    assert text.count("Sitemap: https://www.example.com/sitemap_") == 3


def test_update_robots_file_rejects_invalid_domain(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        update_robots_file(tmp_path / "robots.txt", "invalid_domain")


def test_update_wp_config_replaces_only_db_values(tmp_path: Path) -> None:
    config = tmp_path / "wp-config.php"
    config.write_bytes(
        b"\xef\xbb\xbf<?php\r\n"
        b"define( 'DB_NAME', 'old_db' );\r\n"
        b"define( 'DB_USER', 'root' );\r\n"
        b"define( 'DB_PASSWORD', 'old_password' );\r\n"
        b"define( 'DB_NAME', 'second' );\r\n"
    )
    assert build_module.update_wp_config_file(config, "example.com", "new'pass\\x") is True
    raw = config.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    assert b"\r\n" in raw
    text = raw.decode("utf-8-sig")
    assert text.count("define( 'DB_NAME', 'example.com' );") == 2
    assert "define( 'DB_USER', 'root' );" in text
    assert "define( 'DB_PASSWORD', 'new\\'pass\\\\x' );" in text or "new\\\\'pass" in text


def test_build_local_full_flow(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    _prepare_template(settings)
    table = _table(tmp_path)
    rows, warnings = tables.parse_domain_table(table)
    assert warnings == []
    fake_db = FakeDB()
    runtime = FakeRuntime()
    outcome = build_module.build_local(
        settings,
        rows,
        fake_db,
        runtime,
        LOGGER,
        steps=build_module.ALL_STEPS,
        script_format="txt",
    )
    assert outcome.errors == []
    assert outcome.results[0]["status"] == "success"
    destination = settings.sites_dir / "example.com"
    assert (destination / "index.php").is_file()
    assert not (destination / "wp-content" / "plugins" / "mallpay").exists()
    assert not (destination / "wp-content" / "plugins" / "xpaid_pay").exists()
    assert (destination / "wp-content" / "plugins" / "shop" / "shop.php").is_file()
    config_text = (destination / "wp-config.php").read_text(encoding="utf-8")
    assert "define( 'DB_NAME', 'example.com' );" in config_text
    assert "define( 'DB_PASSWORD', 'test-db-value' );" in config_text
    robots = (destination / "robots.txt").read_text(encoding="utf-8")
    assert "Sitemap: https://www.example.com/sitemap_index.xml" in robots
    assert "http://old/sitemap.xml" not in robots
    vhost = settings.nginx_vhosts_dir / "example.com_80.conf"
    assert vhost.is_file()
    vhost_text = vhost.read_text(encoding="utf-8")
    assert "server_name example.com;" in vhost_text
    assert "127.0.0.1:9002;" in vhost_text
    assert (destination / "nginx.htaccess").is_file()
    assert (settings.csv_dir / "example.com").is_dir()
    assert outcome.script_path and outcome.script_path.is_file()
    script_text = outcome.script_path.read_text(encoding="utf-8")
    assert "image_downloader.py" in script_text
    assert "wp_site_local.py" in script_text
    assert "--permissive" not in script_text
    assert fake_db.imported == [(settings.sql_dir / "1.de.sql", "example.com")]
    assert fake_db.urls == [
        {
            "old_domain": "1.de",
            "new_domain": "example.com",
            "database": "example.com",
            "protocol": "http",
        }
    ]
    assert fake_db.titles == [{"title": "Site One", "database": "example.com"}]
    hosts_text = settings.hosts_file.read_text(encoding="utf-8")
    assert "127.0.0.1  example.com" in hosts_text
    assert "ensure_nginx:False" in runtime.calls
    assert "reload_nginx:False" in runtime.calls
    assert "ensure_xp_cgi" in runtime.calls
    assert "start_mysql_service" in runtime.calls


def test_build_local_dry_run_does_not_write_or_call_services(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    _prepare_template(settings)
    rows, _ = tables.parse_domain_table(_table(tmp_path))
    fake_db = FakeDB()
    runtime = FakeRuntime()
    outcome = build_module.build_local(
        settings,
        rows,
        fake_db,
        runtime,
        LOGGER,
        dry_run=True,
    )
    assert outcome.errors == []
    assert outcome.results[0]["status"] == "dry-run"
    assert not (settings.sites_dir / "example.com").exists()
    assert fake_db.imported == []
    assert runtime.calls == []
    assert not (settings.nginx_vhosts_dir / "example.com_80.conf").exists()


def test_build_local_missing_wp_config_records_error_but_continues_db_and_hosts(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    template = settings.templates_dir / "1.de"
    template.mkdir(parents=True)
    (template / "index.php").write_text("<?php\n", encoding="utf-8")
    (settings.sql_dir / "1.de.sql").write_text("SELECT 1;\n", encoding="utf-8")
    rows, _ = tables.parse_domain_table(_table(tmp_path))
    fake_db = FakeDB()
    outcome = build_module.build_local(
        settings, rows, fake_db, FakeRuntime(), LOGGER, steps=build_module.ALL_STEPS
    )
    assert outcome.errors
    assert outcome.results[0]["status"] == "failed"
    assert "wp-config.php" in str(outcome.results[0]["errors"])
    assert fake_db.imported == [(settings.sql_dir / "1.de.sql", "example.com")]
    assert "127.0.0.1  example.com" in settings.hosts_file.read_text(encoding="utf-8")
    assert not (settings.nginx_vhosts_dir / "example.com_80.conf").exists()


def test_parse_steps_and_step_subset(tmp_path: Path) -> None:
    assert build_module.parse_steps("db,hosts", "hosts") == ("db",)
    with pytest.raises(ConfigError):
        build_module.parse_steps("unknown", "")
    settings = _settings(tmp_path)
    _prepare_template(settings)
    rows, _ = tables.parse_domain_table(_table(tmp_path))
    fake_db = FakeDB()
    runtime = FakeRuntime()
    outcome = build_module.build_local(
        settings,
        rows,
        fake_db,
        runtime,
        LOGGER,
        steps=("db",),
    )
    assert outcome.errors == []
    assert not (settings.sites_dir / "example.com").exists()
    assert runtime.calls == ["start_mysql_service"]
    assert len(fake_db.imported) == 1


def test_clean_local_preview_and_execute(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    site_dir = settings.sites_dir / "example.com"
    site_dir.mkdir(parents=True)
    (site_dir / "index.php").write_text("<?php\n", encoding="utf-8")
    settings.hosts_file.write_text(
        "127.0.0.1 localhost\n127.0.0.1  example.com\n", encoding="utf-8"
    )
    invalid_vhost = settings.nginx_vhosts_dir / "missing_80.conf"
    invalid_vhost.write_text(
        'server {\n    root "C:/does/not/exist";\n}\n', encoding="utf-8"
    )
    rows, _ = tables.parse_domain_table(_table(tmp_path))
    fake_db = FakeDB()
    runtime = SystemRuntime(CommandRunner(LOGGER))

    preview = build_module.clean_local(
        settings, rows, fake_db, runtime, LOGGER, execute=False
    )
    assert preview.results[0]["status"] == "dry-run"
    assert site_dir.exists()
    assert fake_db.dropped == []
    assert "example.com" in settings.hosts_file.read_text(encoding="utf-8")
    assert invalid_vhost.exists()

    executed = build_module.clean_local(
        settings, rows, fake_db, runtime, LOGGER, execute=True
    )
    assert executed.errors == []
    assert not site_dir.exists()
    assert fake_db.dropped == ["example.com"]
    hosts_after = settings.hosts_file.read_text(encoding="utf-8")
    assert "example.com" not in hosts_after
    assert "localhost" in hosts_after
    assert not invalid_vhost.exists()


def test_package_zip_and_size_check(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    site = settings.sites_dir / "example.com"
    (site / "wp-content").mkdir(parents=True)
    (site / "index.php").write_text("<?php\n", encoding="utf-8")
    (site / "wp-content" / "a.txt").write_text("a", encoding="utf-8")
    sql_large = b"-- " + b"x" * (1024 * 1024)
    runner = CommandRunner(LOGGER)
    result = package_site(
        settings,
        FakeDB(sql_large),
        runner,
        LOGGER,
        site_dir=site,
        mode="zip",
    )
    assert result.site_archive.is_file()
    assert result.sql_archive.is_file()
    assert result.sql_size >= 1024 * 1024
    assert not (settings.output_dir / "example.com.sql").exists()
    with zipfile.ZipFile(result.site_archive) as archive:
        names = archive.namelist()
        assert "example.com/index.php" in names
        assert "example.com/wp-content/a.txt" in names
    with zipfile.ZipFile(result.sql_archive) as archive:
        assert archive.namelist() == ["example.com.sql"]

    with pytest.raises(StageError):
        package_site(
            settings,
            FakeDB(b"-- small\n"),
            runner,
            LOGGER,
            site_dir=site,
            mode="tar",
            output_dir=settings.output_dir / "small",
        )


def test_package_zstd_uses_external_tool_and_dry_run(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    site = settings.sites_dir / "example.com"
    site.mkdir(parents=True)
    (site / "index.php").write_text("<?php\n", encoding="utf-8")

    class FakePackRunner:
        def __init__(self) -> None:
            self.calls: list[list[str]] = []

        def run(self, args, **kwargs):
            command = [str(item) for item in args]
            self.calls.append(command)
            if command[0] == "zstd":
                output = Path(command[command.index("-o") + 1])
                output.write_bytes(b"zstd-output")
            return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    fake_runner = FakePackRunner()
    sql_large = b"-- " + b"x" * (1024 * 1024)
    result = package_site(
        settings,
        FakeDB(sql_large),
        fake_runner,
        LOGGER,
        site_dir=site,
        mode="zstd",
    )
    assert result.site_archive.suffix == ".zst"
    assert result.sql_archive.name == "example.com.sql.zst"
    assert result.site_archive.read_bytes() == b"zstd-output"
    assert any(call[0] == "zstd" for call in fake_runner.calls)
    assert len([call for call in fake_runner.calls if call[0] == "zstd"]) == 2

    dry = package_site(
        settings,
        FakeDB(sql_large),
        fake_runner,
        LOGGER,
        site_dir=site,
        mode="zstd",
        output_dir=settings.output_dir / "dry",
        dry_run=True,
    )
    assert dry.dry_run is True
    assert not dry.site_archive.exists()


def test_local_config_section_and_env_precedence(tmp_path: Path, monkeypatch) -> None:
    configs = tmp_path / "deploy_configs"
    configs.mkdir()
    profile = configs / "deploy_defaults.json"
    profile.write_text(
        json.dumps(
            {
                "version": 1,
                "table": "table.csv",
                "local": {
                    "templates_dir": "templates",
                    "sites_dir": "my_sites",
                    "nginx_home": "nginx",
                    "cgi_port": 9003,
                    "archive_mode": "zip",
                    "threads": 4,
                    "compression_level": 5,
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    loaded = defaults.load_deploy_defaults(profile)
    assert loaded.local["templates_dir"] == str((configs / "templates").resolve())
    assert loaded.local["sites_dir"] == str((configs / "my_sites").resolve())
    assert loaded.local["archive_mode"] == "zip"
    assert loaded.local["cgi_port"] == 9003

    args = SimpleNamespace(
        templates_dir="",
        sites_dir="",
        sql_dir="",
        csv_dir="",
        output_dir="",
        nginx_home="",
        nginx_conf_dir="",
        nginx_vhosts_dir="",
        nginx_conf="",
        nginx_exe="",
        nginx_config_template="",
        nginx_vhost_template="",
        nginx_htaccess_template="",
        robots_template="",
        cgi_port=None,
        xp_cgi_path="",
        php_cgi_path="",
        mysql_host="",
        mysql_port=None,
        mysql_user="",
        mysql_bin="",
        mysqldump_bin="",
        hosts_file="",
        site_image_relative="",
        mode=None,
        threads=None,
        compression_level=None,
    )
    monkeypatch.setenv("WP_SITES_DIR", str(tmp_path / "env_templates"))
    monkeypatch.setenv("CgiPort", "9004")
    from wp_site_deploy.local.config import resolve_local_settings

    settings = resolve_local_settings(args, loaded)
    assert settings.templates_dir == tmp_path / "env_templates"
    assert settings.cgi_port == 9004
    assert settings.archive_mode == "zip"
    assert settings.archive_threads == 4


def test_local_cli_build_dry_run_and_clean_preview(tmp_path: Path, capsys) -> None:
    settings = _settings(tmp_path)
    _prepare_template(settings)
    table = _table(tmp_path)
    result_csv = tmp_path / "build-result.csv"
    common = [
        "--templates-dir",
        str(settings.templates_dir),
        "--sites-dir",
        str(settings.sites_dir),
        "--sql-dir",
        str(settings.sql_dir),
        "--csv-dir",
        str(settings.csv_dir),
        "--output-dir",
        str(settings.output_dir),
        "--nginx-home",
        str(settings.nginx_home),
        "--nginx-conf-dir",
        str(settings.nginx_conf_dir),
        "--nginx-vhosts-dir",
        str(settings.nginx_vhosts_dir),
        "--nginx-conf",
        str(settings.nginx_conf),
        "--nginx-exe",
        settings.nginx_exe,
        "--nginx-config-template",
        str(settings.nginx_config_template),
        "--nginx-vhost-template",
        str(settings.nginx_vhost_template),
        "--nginx-htaccess-template",
        str(settings.nginx_htaccess_template),
        "--robots-template",
        str(settings.robots_template),
        "--cgi-port",
        "9002",
        "--mysql-bin",
        settings.mysql_bin,
        "--mysqldump-bin",
        settings.mysqldump_bin,
        "--hosts-file",
        str(settings.hosts_file),
        "--site-image-relative",
        settings.site_image_dir_relative,
    ]
    code = local_cli.main(
        [
            "build",
            "--table",
            str(table),
            "--dry-run",
            "--result-csv",
            str(result_csv),
            *common,
        ]
    )
    assert code == 0
    assert result_csv.is_file()
    assert "dry-run" in result_csv.read_text(encoding="utf-8-sig")
    assert not (settings.sites_dir / "example.com").exists()

    site = settings.sites_dir / "example.com"
    site.mkdir(parents=True)
    code = local_cli.main(["clean", "--table", str(table), *common])
    assert code == 0
    assert site.exists()
    out = capsys.readouterr().out
    assert "dry-run" in out or "预览" in out


def test_local_cli_robots_and_db_utility_commands(tmp_path: Path, monkeypatch) -> None:
    template = tmp_path / "robots-template.txt"
    template.write_text("User-agent: *\nDisallow: /private/\n", encoding="utf-8")
    robots = tmp_path / "robots.txt"
    code = local_cli.main(
        [
            "robots",
            "--path",
            str(robots),
            "--domain",
            "https://www.Example.com/path",
            "--template-path",
            str(template),
        ]
    )
    assert code == 0
    text = robots.read_text(encoding="utf-8")
    assert "Disallow: /private/" in text
    assert "Sitemap: https://www.example.com/sitemap_index.xml" in text

    fake_db = FakeDB()
    settings = _settings(tmp_path)
    monkeypatch.setattr(
        local_cli,
        "_context",
        lambda args, logger, profile: (
            settings,
            CommandRunner(LOGGER),
            FakeRuntime(),
            fake_db,
        ),
    )
    assert (
        local_cli.main(
            [
                "db-url",
                "--old-domain",
                "old.example",
                "--new-domain",
                "new.example",
                "--database-name",
                "new_db",
                "--protocol",
                "https",
                "--start-www",
            ]
        )
        == 0
    )
    assert fake_db.urls == [
        {
            "old_domain": "old.example",
            "new_domain": "new.example",
            "database": "new_db",
            "protocol": "https",
            "start3w": True,
        }
    ]
    assert (
        local_cli.main(
            ["db-title", "--database-name", "new_db", "--title", "New Title"]
        )
        == 0
    )
    assert fake_db.titles == [{"title": "New Title", "database": "new_db"}]


def test_mysql_helpers_quote_and_sql_generation(tmp_path: Path) -> None:
    assert sql_quote("a'b\\c") == "'a''b\\\\c'"
    settings = _settings(tmp_path)
    client = MySQLClient(settings, CommandRunner(LOGGER), LOGGER)

    class CaptureRunner:
        def __init__(self) -> None:
            self.commands: list[dict] = []

        def run(self, args, **kwargs):
            self.commands.append({"args": [str(a) for a in args], **kwargs})
            return SimpleNamespace(returncode=0, stdout=b"ok", stderr=b"")

    capture = CaptureRunner()
    client = MySQLClient(settings, capture, LOGGER)
    client.update_site_url(
        old_domain="1.de",
        new_domain="https://www.example.com/",
        database="example.com",
        protocol="https",
        start3w=True,
    )
    call = capture.commands[-1]
    assert "example.com" in call["args"]
    assert "MYSQL_PWD" in call["env"]
    assert call["input_text"] is not None
    assert "https://1.de" in call["input_text"]
    assert "https://www.example.com" in call["input_text"]
    client.update_site_title(title="It's Site", database="example.com")
    assert "It''s Site" in capture.commands[-1]["input_text"]
