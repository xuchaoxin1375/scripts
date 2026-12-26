"""服务器端宝塔新建网站阶段（``wp_site_stage.py bt-server``）。

本地读取统一建站主表并生成宝塔五列批量文件，上传到目标服务器后通过
``/usr/bin/btpython create_baota_sites.py --new-site`` 新建站点；不经过宝塔
HTTP API。创建前执行只读 SSH 预检，默认上传当前仓库的服务端脚本，
重跑同一张表时复用远端稳定运行目录中的状态目录与结果文件。
"""

from __future__ import annotations

import csv
import hashlib
import io
import posixpath
import re
import shlex
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from .. import remote
from ..errors import ConfigError, PreflightError, StageError
from ..logging_utils import StageLogger
from ..models import DomainRow, ServerInfo
from ..paths import REPO_ROOT
from ..php_version import format_php_version, normalize_php_version
from ..remote import SshTarget

REMOTE_SCRIPT_SOURCE = (
    REPO_ROOT / "wp/woocommerce/woo_df/sh/backup_sites/create_baota_sites.py"
)
BT_SERVER_RESULT_FIELDS: tuple[str, ...] = (
    "source_domain",
    "target_domain",
    "user",
    "layer",
    "bt_status",
    "site_id",
    "php",
    "path",
    "note",
    "log_file",
    "server",
)
@dataclass
class SiteResultRow:
    source_domain: str
    target_domain: str
    user: str
    layer: str
    bt_status: str
    site_id: str = ""
    php: str = ""
    path: str = ""
    note: str = ""
    log_file: str = ""
    server: str = ""

    def as_csv_dict(self) -> dict[str, str]:
        return {
            field: str(getattr(self, field)) for field in BT_SERVER_RESULT_FIELDS
        }


@dataclass
class PreparedSite:
    row: DomainRow
    target: str
    root: str
    php: str
    active: bool
    result: SiteResultRow


def filter_rows_by_only(
    rows: Sequence[DomainRow], only: str
) -> list[DomainRow]:
    text = str(only or "").strip()
    if not text:
        return list(rows)
    wanted = [item.strip().lower() for item in text.split(",") if item.strip()]
    if not wanted:
        raise ConfigError("--only 参数为空。")
    by_domain = {row.domain.lower(): row for row in rows}
    missing: list[str] = []
    selected: list[DomainRow] = []
    seen: set[str] = set()
    for item in wanted:
        row = by_domain.get(item)
        if row is None:
            missing.append(item)
            continue
        if row.domain.lower() in seen:
            continue
        seen.add(row.domain.lower())
        selected.append(row)
    if missing:
        raise ConfigError(f"--only 未在主表中找到域名：{'、'.join(missing)}")
    return selected


def _validate_sites_home(sites_home: str) -> str:
    text = str(sites_home or "").strip()
    if not text.startswith("/"):
        raise ConfigError(f"--sites-home 必须是绝对路径：{text or '<空>'}")
    return text.rstrip("/") or "/"


def build_prepared_sites(
    rows: Sequence[DomainRow],
    *,
    sites_home: str,
    team_mapping: Mapping[str, str],
    php: str,
) -> tuple[list[PreparedSite], list[str]]:
    base = _validate_sites_home(sites_home)
    prepared: list[PreparedSite] = []
    missing_users: list[str] = []
    unmapped_users: set[str] = set()
    for row in rows:
        user = row.user.strip()
        if not user:
            missing_users.append(row.domain)
            result = SiteResultRow(
                source_domain="",
                target_domain=row.domain,
                user=row.user,
                layer="",
                bt_status="skipped",
                note="missing_user",
                server=row.resolved_server,
            )
            prepared.append(
                PreparedSite(
                    row=row,
                    target=row.domain,
                    root="",
                    php="",
                    active=False,
                    result=result,
                )
            )
            continue
        if user not in team_mapping:
            unmapped_users.add(user)
        mapped = str(team_mapping.get(user, user)).strip() or user
        root = f"{base}/{mapped}/{row.domain}/wordpress"
        if any(char.isspace() for char in root):
            raise ConfigError(f"站点根目录不能包含空白字符：{root}")
        result = SiteResultRow(
            source_domain="",
            target_domain=row.domain,
            user=row.user,
            layer="",
            bt_status="pending",
            php=php,
            path=root,
            server=row.resolved_server,
        )
        prepared.append(
            PreparedSite(
                row=row,
                target=row.domain,
                root=root,
                php=php,
                active=True,
                result=result,
            )
        )
    warnings: list[str] = []
    if missing_users:
        warnings.append(
            f"{len(missing_users)} 个站点缺少人员列，已跳过宝塔建站："
            + "、".join(missing_users[:10])
            + (" 等" if len(missing_users) > 10 else "")
        )
    if unmapped_users:
        warnings.append(
            "以下人员在团队映射中不存在，已直接使用原值作为目录名："
            + "、".join(sorted(unmapped_users))
        )
    return prepared, warnings


def render_batch_file(prepared: Sequence[PreparedSite]) -> str:
    lines = [
        f"{item.target},www.{item.target}|{item.root}|0|0|{item.php}"
        for item in prepared
        if item.active
    ]
    return "\n".join(lines) + ("\n" if lines else "")


def resolve_remote_run_dir(table_path: Path, explicit: str = "") -> str:
    raw = str(explicit or "").strip()
    if raw:
        if not raw.startswith("/"):
            raise ConfigError(f"--remote-run-dir 必须是绝对路径：{raw}")
        return raw.rstrip("/") or "/"
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", table_path.stem).strip("-._") or "sites"
    digest = hashlib.sha1(
        str(table_path.expanduser().resolve()).encode("utf-8")
    ).hexdigest()[:8]
    return f"/www/bt_server/{stem[:40]}-{digest}"


def _resolve_local_script(remote_script: str) -> Path | None:
    if str(remote_script or "").strip():
        return None
    if not REMOTE_SCRIPT_SOURCE.is_file():
        raise ConfigError(f"服务端建站脚本不存在：{REMOTE_SCRIPT_SOURCE}")
    return REMOTE_SCRIPT_SOURCE


def preflight_remote(
    target: SshTarget,
    logger: StageLogger,
    *,
    require_root: bool,
    timeout: float = 60.0,
) -> list[str]:
    remote.check_ssh(target, logger)
    lines = [
        "set -eu",
        (
            "if [ ! -x /usr/bin/btpython ]; then "
            "echo 'btpython missing: /usr/bin/btpython' >&2; exit 20; fi"
        ),
        (
            "if [ ! -d /www/server/panel/class ]; then "
            "echo 'panel class dir missing: /www/server/panel/class' >&2; exit 21; fi"
        ),
    ]
    if require_root:
        lines.append(
            "if [ \"$(id -u)\" != \"0\" ]; then "
            "echo 'root required for site creation' >&2; exit 22; fi"
        )
    lines.extend(
        [
            "for d in /www/server/php/[0-9][0-9]; do",
            "  [ -d \"$d\" ] || continue",
            "  v=${d##*/}",
            "  [ \"$v\" = \"00\" ] && continue",
            (
                "  if [ -x \"$d/bin/php\" ] && "
                "[ -f \"/www/server/nginx/conf/enable-php-$v.conf\" ]; then"
            ),
            "    printf 'php=%s\\n' \"$v\"",
            "  fi",
            "done",
        ]
    )
    try:
        result = remote.run_ssh_script(
            target, "\n".join(lines), logger, timeout=timeout
        )
    except StageError as exc:
        raise PreflightError(f"远端建站环境预检失败：{exc}") from exc
    versions: list[str] = []
    for line in result.stdout:
        match = re.fullmatch(r"php=(\d{2})", line.strip())
        if match and match.group(1) != "00":
            versions.append(match.group(1))
    return sorted(set(versions), key=int)


def resolve_remote_php(
    installed: Sequence[str], preferred: str, logger: StageLogger
) -> str:
    try:
        preferred_code = normalize_php_version(preferred)
    except ValueError as exc:
        raise ConfigError(f"PHP 版本配置无效：{exc}") from exc
    versions = sorted(
        {
            item
            for item in installed
            if re.fullmatch(r"\d{2}", item) and item != "00"
        },
        key=int,
    )
    available_text = (
        "、".join(format_php_version(item) for item in versions)
        if versions
        else "无"
    )
    if preferred_code in versions:
        logger.info(
            "宝塔使用 PHP %s（服务器可用：%s）",
            format_php_version(preferred_code),
            available_text,
        )
        return preferred_code
    if not versions:
        raise PreflightError(
            "目标服务器没有可用 PHP 版本（需要 /www/server/php/<版本>/bin/php "
            "与 /www/server/nginx/conf/enable-php-<版本>.conf）"
        )
    chosen = max(versions, key=int)
    logger.warning(
        "服务器未安装 PHP %s，回退使用已安装的最高版本 PHP %s（可用：%s）",
        format_php_version(preferred_code),
        format_php_version(chosen),
        available_text,
    )
    return chosen


def _normalize_remote_exit(code: int) -> int:
    if code == 0:
        return 0
    if code in (130, 143):
        return 130
    return 1


def _quote(value: str) -> str:
    return shlex.quote(value)


def _remote_command(
    *,
    script_path: str,
    batch_path: str,
    wwwroot: str,
    state_dir: str,
    results_path: str,
    dry_run: bool,
    report: bool,
) -> str:
    parts = [
        "/usr/bin/btpython",
        _quote(script_path),
        "--batch-file",
        _quote(batch_path),
        "--new-site",
    ]
    if dry_run:
        parts.append("--dry-run")
    elif report:
        parts.append("--report")
    else:
        parts.extend(
            ["--state-dir", _quote(state_dir), "--results", _quote(results_path)]
        )
    if dry_run or report:
        parts.extend(["--state-dir", _quote(state_dir)])
    parts.extend(["--wwwroot", _quote(wwwroot)])
    return " ".join(parts)


def _create_remote_temp_dir(target: SshTarget, logger: StageLogger) -> str:
    try:
        result = remote.run_ssh_command(
            target, "mktemp -d /tmp/bt-server-stage.XXXXXX", logger, timeout=60.0
        )
    except StageError as exc:
        raise PreflightError(f"无法创建远端临时目录：{exc}") from exc
    lines = [line.strip() for line in result.stdout if line.strip()]
    if len(lines) != 1 or not lines[0].startswith("/tmp/"):
        raise PreflightError(
            f"无法创建远端临时目录：{result.output_text or '无有效输出'}"
        )
    return lines[0]


def _cleanup_remote_dir(
    target: SshTarget, remote_dir: str, logger: StageLogger
) -> None:
    if not remote_dir:
        return
    try:
        remote.run_ssh_command(
            target,
            f"rm -rf -- {_quote(remote_dir)}",
            logger,
            timeout=60.0,
        )
    except Exception as exc:  # noqa: BLE001 - 清理失败不覆盖主流程结果
        logger.warning("清理远端临时目录失败：%s（%s）", remote_dir, exc)


def _write_batch_file(path: Path, prepared: Sequence[PreparedSite]) -> None:
    path.write_text(
        render_batch_file(prepared), encoding="utf-8", newline="\n"
    )


def parse_remote_tsv(text: str, *, label: str) -> list[dict[str, str]]:
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return []
    reader = csv.reader(io.StringIO("\n".join(lines)), delimiter="\t")
    try:
        rows = list(reader)
    except csv.Error as exc:
        raise StageError(f"解析{label}失败：{exc}") from exc
    header = [cell.strip() for cell in rows[0]]
    if "target_domain" not in header or "status" not in header:
        raise StageError(f"{label}缺少表头或格式不符：{lines[0]}")
    records: list[dict[str, str]] = []
    for row in rows[1:]:
        if not any(cell.strip() for cell in row):
            continue
        record = {
            name: (row[index].strip() if index < len(row) else "")
            for index, name in enumerate(header)
        }
        records.append(record)
    return records


def apply_actual_rows(
    prepared: Sequence[PreparedSite], remote_text: str, remote_code: int
) -> None:
    records = parse_remote_tsv(remote_text, label="远端结果文件") if remote_text else []
    by_target = {
        str(record.get("target_domain", "")).lower(): record
        for record in records
        if record.get("target_domain")
    }
    for item in prepared:
        if not item.active:
            continue
        record = by_target.get(item.target.lower())
        result = item.result
        if record is None:
            result.bt_status = "error"
            result.note = (
                "remote_result_missing"
                + (f";remote_exit={remote_code}" if remote_code else "")
            )
            continue
        remote_status = record.get("status", "").strip().lower()
        result.site_id = record.get("site_id", "")
        result.php = record.get("php", "") or item.php
        item.php = result.php
        result.path = record.get("path", "") or item.root
        remote_note = record.get("note", "")
        result.log_file = record.get("log_file", "")
        if remote_status == "success":
            result.bt_status = "created"
            result.note = remote_note
        elif remote_status == "repaired":
            result.bt_status = "exists"
            result.note = f"repaired;{remote_note}" if remote_note else "repaired"
        elif remote_status == "skipped":
            result.bt_status = "exists"
            result.note = f"skipped;{remote_note}" if remote_note else "skipped"
        elif remote_status == "failed":
            result.bt_status = "error"
            result.note = remote_note
        else:
            result.bt_status = "error"
            result.note = (
                f"unknown_remote_status={remote_status or '<空>'}"
                + (f";{remote_note}" if remote_note else "")
            )


def apply_report_rows(
    prepared: Sequence[PreparedSite], stdout_text: str
) -> None:
    records = parse_remote_tsv(stdout_text, label="远端对账输出")
    by_target = {
        str(record.get("target_domain", "")).lower(): record
        for record in records
        if record.get("target_domain")
    }
    for item in prepared:
        if not item.active:
            continue
        record = by_target.get(item.target.lower())
        result = item.result
        if record is None:
            result.bt_status = "error"
            result.note = "remote_report_missing"
            continue
        remote_status = record.get("status", "").strip().lower()
        result.site_id = record.get("site_id", "")
        result.php = record.get("php", "") or item.php
        item.php = result.php
        result.path = record.get("path", "") or item.root
        remote_note = record.get("note", "")
        result.log_file = record.get("log_file", "")
        result.note = (
            f"{remote_status};{remote_note}" if remote_note else remote_status
        )
        if remote_status == "ok":
            result.bt_status = "exists"
        elif remote_status == "missing":
            result.bt_status = "skipped"
        elif remote_status in {"incomplete", "conflict"}:
            result.bt_status = "error"
        else:
            result.bt_status = "error"


def write_result_csv(path: str | Path, prepared: Sequence[PreparedSite]) -> Path:
    output = Path(path).expanduser()
    if output.parent and str(output.parent) not in ("", "."):
        output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=list(BT_SERVER_RESULT_FIELDS),
            lineterminator="\n",
        )
        writer.writeheader()
        for item in prepared:
            writer.writerow(item.result.as_csv_dict())
    return output


def log_summary(
    prepared: Sequence[PreparedSite], logger: StageLogger, *, mode: str
) -> None:
    counts = {"created": 0, "exists": 0, "skipped": 0, "error": 0, "pending": 0}
    errors: list[tuple[str, str]] = []
    for item in prepared:
        status = item.result.bt_status
        counts[status] = counts.get(status, 0) + 1
        if status == "error":
            errors.append((item.target, item.result.note))
    logger.info(
        "汇总：模式=%s 总行数=%d created=%d exists=%d skipped=%d error=%d",
        mode,
        len(prepared),
        counts.get("created", 0),
        counts.get("exists", 0),
        counts.get("skipped", 0),
        counts.get("error", 0),
    )
    for target, note in errors[:10]:
        logger.warning("失败或需处理站点：%s note=%s", target, note)
    if len(errors) > 10:
        logger.warning("其余 %d 个失败或需处理站点见结果 CSV", len(errors) - 10)


def _run_ephemeral(
    *,
    prepared: Sequence[PreparedSite],
    target: SshTarget,
    table_path: Path,
    sites_home: str,
    remote_run_dir: str,
    remote_script: str,
    dry_run: bool,
    report: bool,
    result_csv: Path | None,
    timeout: float,
    logger: StageLogger,
) -> int:
    script_source = _resolve_local_script(remote_script)
    stable_run_dir = resolve_remote_run_dir(table_path, remote_run_dir)
    state_dir = posixpath.join(stable_run_dir, "state")
    with tempfile.TemporaryDirectory(prefix="wp_bt_server_") as temp_dir:
        local_batch = Path(temp_dir) / "sites.txt"
        _write_batch_file(local_batch, prepared)
        remote_temp = _create_remote_temp_dir(target, logger)
        try:
            remote_batch = posixpath.join(remote_temp, "sites.txt")
            remote.upload_file(target, local_batch, remote_batch, logger)
            if script_source is not None:
                remote_script_path = posixpath.join(
                    remote_temp, "create_baota_sites.py"
                )
                remote.upload_file(target, script_source, remote_script_path, logger)
            else:
                remote_script_path = str(remote_script).strip()
            command = _remote_command(
                script_path=remote_script_path,
                batch_path=remote_batch,
                wwwroot=sites_home,
                state_dir=state_dir,
                results_path="",
                dry_run=dry_run,
                report=report,
            )
            result = remote.run_ssh_script(
                target, command, logger, timeout=timeout, check=False
            )
            if dry_run:
                logger.info("远端只读预检完成：exit=%d", result.code)
                return _normalize_remote_exit(result.code)
            if result.code != 0:
                detail = result.output_text or f"退出码 {result.code}"
                raise StageError(f"远端只读对账失败：{detail}")
            if not result.stdout:
                raise StageError("远端只读对账未返回结果")
            stdout_text = "\n".join(result.stdout)
            apply_report_rows(prepared, stdout_text)
            if result_csv is not None:
                written = write_result_csv(result_csv, prepared)
                logger.info("结果 CSV：%s", written)
            log_summary(prepared, logger, mode="report")
            return 0
        finally:
            _cleanup_remote_dir(target, remote_temp, logger)


def _run_create(
    *,
    prepared: Sequence[PreparedSite],
    target: SshTarget,
    table_path: Path,
    sites_home: str,
    remote_run_dir: str,
    remote_script: str,
    result_csv: Path | None,
    timeout: float,
    logger: StageLogger,
) -> int:
    script_source = _resolve_local_script(remote_script)
    run_dir = resolve_remote_run_dir(table_path, remote_run_dir)
    state_dir = posixpath.join(run_dir, "state")
    results_path = posixpath.join(run_dir, "results.tsv")
    batch_path = posixpath.join(run_dir, "sites.txt")
    remote_script_path = (
        posixpath.join(run_dir, "create_baota_sites.py")
        if script_source is not None
        else str(remote_script).strip()
    )
    with tempfile.TemporaryDirectory(prefix="wp_bt_server_") as temp_dir:
        local_batch = Path(temp_dir) / "sites.txt"
        _write_batch_file(local_batch, prepared)
        remote.run_ssh_script(
            target,
            f"mkdir -p -- {_quote(run_dir)} {_quote(state_dir)}",
            logger,
            timeout=60.0,
        )
        if script_source is not None:
            remote.upload_file(
                target, script_source, remote_script_path, logger, timeout=timeout
            )
        remote.upload_file(target, local_batch, batch_path, logger, timeout=timeout)
        logger.info(
            "远端新建网站：服务器=%s，批次文件=%s，状态目录=%s",
            target.label,
            batch_path,
            state_dir,
        )
        command = _remote_command(
            script_path=remote_script_path,
            batch_path=batch_path,
            wwwroot=sites_home,
            state_dir=state_dir,
            results_path=results_path,
            dry_run=False,
            report=False,
        )
        result = remote.run_ssh_script(
            target, command, logger, timeout=timeout, check=False
        )
        local_results = Path(temp_dir) / "results.tsv"
        remote_text = ""
        try:
            remote.download_file(
                target, results_path, local_results, logger, timeout=60.0
            )
            remote_text = local_results.read_text(encoding="utf-8-sig")
        except (StageError, OSError) as exc:
            logger.warning("取回远端结果失败：%s", exc)
        apply_actual_rows(prepared, remote_text, result.code)
        if result_csv is not None:
            written = write_result_csv(result_csv, prepared)
            logger.info("结果 CSV：%s", written)
        log_summary(prepared, logger, mode="create")
        if result.code != 0:
            logger.warning("远端建站命令返回非零退出码：%d", result.code)
        return _normalize_remote_exit(result.code)


def execute_stage(
    *,
    prepared: Sequence[PreparedSite],
    server: ServerInfo,
    table_path: Path,
    php: str,
    sites_home: str,
    remote_run_dir: str = "",
    remote_script: str = "",
    dry_run: bool = False,
    report: bool = False,
    result_csv: Path | None = None,
    timeout: float = 3600.0,
    logger: StageLogger,
) -> int:
    active = [item for item in prepared if item.active]
    if not active:
        if result_csv is not None and not dry_run:
            written = write_result_csv(result_csv, prepared)
            logger.info("结果 CSV：%s", written)
        log_summary(
            prepared,
            logger,
            mode="report" if report else "dry-run" if dry_run else "create",
        )
        return 0
    target = SshTarget(host=server.ip, user=server.ssh_user, port=server.ssh_port)
    resolve_remote_run_dir(table_path, remote_run_dir)
    if dry_run or report:
        return _run_ephemeral(
            prepared=prepared,
            target=target,
            table_path=table_path,
            sites_home=sites_home,
            remote_run_dir=remote_run_dir,
            remote_script=remote_script,
            dry_run=dry_run,
            report=report,
            result_csv=result_csv,
            timeout=timeout,
            logger=logger,
        )
    return _run_create(
        prepared=prepared,
        target=target,
        table_path=table_path,
        sites_home=sites_home,
        remote_run_dir=remote_run_dir,
        remote_script=remote_script,
        result_csv=result_csv,
        timeout=timeout,
        logger=logger,
    )


__all__ = [
    "BT_SERVER_RESULT_FIELDS",
    "REMOTE_SCRIPT_SOURCE",
    "PreparedSite",
    "SiteResultRow",
    "apply_actual_rows",
    "apply_report_rows",
    "build_prepared_sites",
    "execute_stage",
    "filter_rows_by_only",
    "log_summary",
    "parse_remote_tsv",
    "preflight_remote",
    "render_batch_file",
    "resolve_remote_php",
    "resolve_remote_run_dir",
    "write_result_csv",
]
