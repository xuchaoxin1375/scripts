"""站点打包：导出数据库并按模式压缩站点目录与 SQL 文件。"""

from __future__ import annotations

import os
import tarfile
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

from ..errors import StageError
from ..logging_utils import StageLogger
from .config import LocalSettings
from .mysql import MySQLClient
from .runtime import CommandRunner

_EXTENSIONS = {
    "zip": "zip",
    "7z": "7z",
    "tar": "tar",
    "lz4": "lz4",
    "zstd": "zst",
}
MIN_SQL_BYTES = 1024 * 1024


@dataclass
class PackageResult:
    domain: str
    site_archive: Path
    sql_archive: Path
    sql_size: int = 0
    dry_run: bool = False


def _add_directory_to_tar(tar: tarfile.TarFile, source: Path, arcname: str) -> None:
    tar.add(str(source), arcname=arcname, recursive=True)


def _tar_site(source: Path, output: Path, arcname: str) -> None:
    with tarfile.open(output, "w") as archive:
        _add_directory_to_tar(archive, source, arcname)


def _tar_file(source: Path, output: Path, arcname: str) -> None:
    with tarfile.open(output, "w") as archive:
        archive.add(str(source), arcname=arcname)


def _zip_site(source: Path, output: Path, arcname: str) -> None:
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.write(source, arcname=arcname)
        for root, dirs, files in os.walk(source):
            root_path = Path(root)
            rel = root_path.relative_to(source)
            base = Path(arcname) / rel
            for directory in dirs:
                directory_path = root_path / directory
                if not any(directory_path.iterdir()):
                    archive.writestr((base / directory).as_posix() + "/", "")
            for filename in files:
                path = root_path / filename
                archive.write(path, arcname=(base / filename).as_posix())


def _zip_file(source: Path, output: Path, arcname: str) -> None:
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.write(source, arcname=arcname)


def _compress_with_tool(
    runner: CommandRunner,
    tool: str,
    args: list[object],
) -> None:
    runner.run([tool, *args], log_label=f"{tool} {' '.join(str(a) for a in args)}")


def _archive_site(
    runner: CommandRunner,
    mode: str,
    source: Path,
    output_dir: Path,
    domain: str,
    *,
    threads: int,
    level: int,
) -> Path:
    ext = _EXTENSIONS[mode]
    output = output_dir / f"{domain}.{ext}"
    if mode == "zip":
        _zip_site(source, output, domain)
    elif mode == "tar":
        _tar_site(source, output, domain)
    elif mode == "7z":
        runner.run(
            ["7z", "a", "-t7z", f"-mmt{threads}", "-y", str(output), source.name],
            cwd=source.parent,
            log_label=f"7z {output.name}",
        )
    elif mode == "zstd":
        with tempfile.TemporaryDirectory(prefix="wp-pack-") as tmp:
            tar_path = Path(tmp) / f"{domain}.tar"
            _tar_site(source, tar_path, domain)
            _compress_with_tool(
                runner,
                "zstd",
                [
                    f"-T{threads}",
                    "--auto-threads=logical",
                    "--ultra",
                    "-f",
                    f"-{level}",
                    str(tar_path),
                    "-o",
                    str(output),
                ],
            )
    elif mode == "lz4":
        with tempfile.TemporaryDirectory(prefix="wp-pack-") as tmp:
            tar_path = Path(tmp) / f"{domain}.tar"
            _tar_site(source, tar_path, domain)
            _compress_with_tool(
                runner,
                "lz4",
                [f"-T{threads}", str(tar_path), str(output)],
            )
    else:  # pragma: no cover - config 已校验
        raise StageError(f"不支持的打包模式：{mode}")
    if not output.is_file():
        raise StageError(f"打包后未生成站点压缩包：{output}")
    return output


def _archive_sql(
    runner: CommandRunner,
    mode: str,
    sql_file: Path,
    output_dir: Path,
    domain: str,
    *,
    threads: int,
    level: int,
) -> Path:
    ext = _EXTENSIONS[mode]
    output = output_dir / f"{domain}.sql.{ext}"
    arcname = sql_file.name
    if mode == "zip":
        _zip_file(sql_file, output, arcname)
    elif mode == "tar":
        _tar_file(sql_file, output, arcname)
    elif mode == "7z":
        runner.run(
            ["7z", "a", "-t7z", f"-mmt{threads}", "-y", str(output), arcname],
            cwd=output_dir,
            log_label=f"7z {output.name}",
        )
    elif mode == "zstd":
        with tempfile.TemporaryDirectory(prefix="wp-pack-") as tmp:
            tar_path = Path(tmp) / f"{domain}.sql.tar"
            _tar_file(sql_file, tar_path, arcname)
            _compress_with_tool(
                runner,
                "zstd",
                [
                    f"-T{threads}",
                    "--auto-threads=logical",
                    "--ultra",
                    "-f",
                    f"-{level}",
                    str(tar_path),
                    "-o",
                    str(output),
                ],
            )
    elif mode == "lz4":
        with tempfile.TemporaryDirectory(prefix="wp-pack-") as tmp:
            tar_path = Path(tmp) / f"{domain}.sql.tar"
            _tar_file(sql_file, tar_path, arcname)
            _compress_with_tool(
                runner,
                "lz4",
                [f"-T{threads}", str(tar_path), str(output)],
            )
    else:  # pragma: no cover
        raise StageError(f"不支持的打包模式：{mode}")
    if not output.is_file():
        raise StageError(f"打包后未生成 SQL 压缩包：{output}")
    return output


def package_site(
    settings: LocalSettings,
    db: MySQLClient,
    runner: CommandRunner,
    logger: StageLogger,
    *,
    site_dir: str | Path,
    domain: str = "",
    database_name: str = "",
    output_dir: str | Path | None = None,
    mode: str | None = None,
    threads: int | None = None,
    compression_level: int | None = None,
    permissive: bool = False,
    dry_run: bool = False,
) -> PackageResult:
    source = Path(site_dir).expanduser()
    if domain:
        target = source.parent / domain
        if target.resolve() != source.resolve():
            if target.exists():
                raise StageError(f"目标站点目录已存在，拒绝覆盖重命名：{target}")
            logger.info("重命名站点目录：%s -> %s", source, target)
            if not dry_run:
                if not source.is_dir():
                    raise StageError(f"站点目录不存在：{source}")
                os.replace(source, target)
            source = target
    if not dry_run and not source.is_dir():
        raise StageError(f"站点目录不存在：{source}")
    if dry_run and not source.is_dir():
        logger.warning("站点目录当前不存在（dry-run 仅预览）：%s", source)

    site_domain = domain or source.name
    out_dir = Path(output_dir).expanduser() if output_dir else settings.output_dir
    out_mode = (mode or settings.archive_mode).lower()
    if out_mode not in _EXTENSIONS:
        raise StageError(f"不支持的打包模式：{out_mode}")
    out_threads = threads if threads is not None else settings.archive_threads
    out_level = (
        compression_level
        if compression_level is not None
        else settings.archive_compression_level
    )
    ext = _EXTENSIONS[out_mode]
    site_archive = out_dir / f"{site_domain}.{ext}"
    sql_archive = out_dir / f"{site_domain}.sql.{ext}"
    if dry_run:
        logger.info(
            "[dry-run] 将导出数据库 %s 并生成：%s、%s",
            database_name or site_domain,
            site_archive,
            sql_archive,
        )
        return PackageResult(
            site_domain, site_archive, sql_archive, dry_run=True
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    sql_file = out_dir / f"{site_domain}.sql"
    db_name = database_name or site_domain
    try:
        db.export_database(db_name, sql_file)
        sql_size = sql_file.stat().st_size if sql_file.exists() else 0
        if not permissive and sql_size < MIN_SQL_BYTES:
            raise StageError(
                f"数据库导出文件过小（{sql_size} 字节，小于 1MB）：{sql_file}；"
                "请检查数据库是否正常，或使用 --permissive 跳过该检查。"
            )
        site_pack = _archive_site(
            runner,
            out_mode,
            source,
            out_dir,
            site_domain,
            threads=out_threads,
            level=out_level,
        )
        sql_pack = _archive_sql(
            runner,
            out_mode,
            sql_file,
            out_dir,
            site_domain,
            threads=out_threads,
            level=out_level,
        )
        logger.info("站点包：%s", site_pack)
        logger.info("数据库包：%s", sql_pack)
        return PackageResult(site_domain, site_pack, sql_pack, sql_size)
    finally:
        if sql_file.exists():
            try:
                sql_file.unlink()
            except OSError:
                logger.warning("无法清理临时 SQL 文件：%s", sql_file)
