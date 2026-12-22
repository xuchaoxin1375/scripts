"""本地 MySQL 操作（通过 mysql / mysqldump 命令行，不依赖 PowerShell）。"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from ..errors import StageError
from ..logging_utils import StageLogger
from .config import LocalSettings
from .runtime import CommandRunner


def sql_quote(value: object) -> str:
    """转义 MySQL 字符串字面量。"""
    text = str(value)
    text = text.replace("\\", "\\\\").replace("'", "''")
    return f"'{text}'"


def quote_identifier(value: str) -> str:
    return "`" + str(value).replace("`", "``") + "`"


class MySQLClient:
    def __init__(self, settings: LocalSettings, runner: CommandRunner, logger: StageLogger):
        self.settings = settings
        self.runner = runner
        self.logger = logger

    @property
    def _env(self) -> dict[str, str]:
        if self.settings.db_key:
            return {"MYSQL_PWD": self.settings.db_key}
        return {}

    def _base_args(self, binary: str) -> list[object]:
        return [
            binary,
            "-h",
            self.settings.db_host,
            "-P",
            str(self.settings.db_port),
            "-u",
            self.settings.db_user,
            "--default-character-set=utf8mb4",
        ]

    def run_sql(
        self,
        sql: str,
        *,
        database: str = "",
        capture: bool = True,
        check: bool = True,
    ):
        args: list[object] = [*self._base_args(self.settings.mysql_bin)]
        if database:
            args.append(database)
        return self.runner.run(
            args,
            check=check,
            capture=capture,
            env=self._env,
            input_text=sql,
            log_label=f"mysql {database or '(default)'}",
        )

    def check_connection(self) -> None:
        result = self.run_sql("SELECT 1;", capture=True, check=False)
        if result.returncode != 0:
            detail = (result.stderr or b"").decode("utf-8", errors="replace").strip()
            raise StageError(
                f"无法连接 MySQL（{self.settings.db_host}:{self.settings.db_port}，"
                f"用户 {self.settings.db_user}）：{detail or '请检查服务与密码'}"
            )

    def database_exists(self, name: str) -> bool:
        result = self.run_sql(
            f"SHOW DATABASES LIKE {sql_quote(name)};",
            check=True,
        )
        output = (result.stdout or b"").decode("utf-8", errors="replace")
        return name.lower() in output.lower()

    def ensure_database(
        self,
        name: str,
        *,
        charset: str = "utf8mb4",
        collate: str = "utf8mb4_general_ci",
    ) -> bool:
        """数据库不存在时创建；返回是否新建。"""
        if self.database_exists(name):
            return False
        self.logger.info("创建数据库：%s", name)
        self.run_sql(
            f"CREATE DATABASE {quote_identifier(name)} "
            f"CHARACTER SET {charset} COLLATE {collate};"
        )
        return True

    def import_sql_file(self, sql_file: str | Path, database: str) -> None:
        source = Path(sql_file).expanduser()
        if not source.is_file():
            raise StageError(f"SQL 文件不存在：{source}")
        self.ensure_database(database)
        self.logger.info("导入数据库文件：%s -> %s", source, database)
        args: list[object] = [*self._base_args(self.settings.mysql_bin), database]
        self.runner.run(
            args,
            input_file=source,
            env=self._env,
            log_label=f"mysql import {database} < {source.name}",
        )

    def drop_database(self, name: str) -> None:
        self.logger.info("删除数据库：%s", name)
        self.run_sql(f"DROP DATABASE IF EXISTS {quote_identifier(name)};")

    def update_site_url(
        self,
        *,
        old_domain: str,
        new_domain: str,
        database: str,
        protocol: str = "http",
        start3w: bool = False,
    ) -> None:
        old = str(old_domain or "").strip()
        old = re.sub(r"^https?://", "", old, flags=re.IGNORECASE).strip("/")
        if old.lower().startswith("www."):
            old = old[4:]
        new = str(new_domain or "").strip()
        new = re.sub(r"^https?://", "", new, flags=re.IGNORECASE).strip("/")
        if new.lower().startswith("www."):
            new = new[4:]
        prefix = f"{protocol}://www." if start3w else f"{protocol}://"
        new_url = prefix + new

        statements: list[str] = []
        for scheme in ("http", "https"):
            old_url = f"{scheme}://{old}"
            statements.append(
                "UPDATE wp_options SET option_value = REPLACE("
                f"option_value, {sql_quote(old_url)}, {sql_quote(new_url)}) "
                "WHERE option_name IN ('home', 'siteurl');"
            )
        sql = "\n".join(statements) + "\n"
        self.run_sql(sql, database=database)

    def update_site_title(self, *, title: str, database: str) -> None:
        sql = (
            "UPDATE wp_options SET option_value = "
            f"{sql_quote(title)} WHERE option_name = 'blogname';\n"
        )
        self.run_sql(sql, database=database)

    def export_database(self, database: str, output_path: str | Path) -> Path:
        target = Path(output_path).expanduser()
        if target.parent and str(target.parent) not in ("", "."):
            target.parent.mkdir(parents=True, exist_ok=True)
        args: list[object] = [
            self.settings.mysqldump_bin,
            "-h",
            self.settings.db_host,
            "-P",
            str(self.settings.db_port),
            "-u",
            self.settings.db_user,
            "--default-character-set=utf8mb4",
            database,
        ]
        self.logger.info("导出数据库：%s -> %s", database, target)
        result = self.runner.run(
            args,
            check=False,
            capture=True,
            stdout_path=target,
            env=self._env,
            log_label=f"mysqldump {database} > {target.name}",
        )
        if result.returncode != 0:
            detail = (result.stderr or b"").decode("utf-8", errors="replace").strip()
            raise StageError(f"导出数据库失败：{database}（{detail or result.returncode}）")
        if not target.exists():
            raise StageError(f"导出数据库后未生成文件：{target}")
        return target


def mysql_available(binary: str) -> bool:
    return bool(shutil.which(binary) or Path(binary).is_file())
