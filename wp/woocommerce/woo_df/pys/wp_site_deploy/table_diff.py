"""对比最新主表与已部署表，生成剩余待部署表与分批表。

本模块只读输入表并写出新的部署表，不修改任何输入文件，不访问网络。
表头缺失等结构问题在开始差异计算前立即报错；服务器与反代服务器空值只会在
显式提供 ``--fill-server`` / ``--fill-reverse-ip`` 时填充，否则保留空值并提示。
"""

from __future__ import annotations

import csv
import io
import os
import re
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

from . import site_table
from .errors import ConfigError
from .models import DomainRow
from .registrars.registry import available_providers
from .tables import normalize_domain_full

_ACCOUNT_HEADER_ALIASES = {
    site_table.normalize_header(name)
    for name in (
        "注册商账号参考",
        "注册商账号",
        "账号参考",
        "注册商账号(参考)",
        "registrar_account",
        "registrar_account_ref",
        "account_ref",
    )
}


@dataclass
class RawRow:
    domain: str
    values: dict[str, str]
    account_ref: str = ""


@dataclass
class RemainingPlan:
    master_rows: int = 0
    deployed_rows: int = 0
    matched_rows: int = 0
    remaining_rows: int = 0
    filled_server: int = 0
    blank_server: int = 0
    filled_reverse: int = 0
    blank_reverse: int = 0
    blank_cf_account: int = 0
    cf_counts: Counter[str] = field(default_factory=Counter)
    group_counts: OrderedDict[tuple[str, str], int] = field(
        default_factory=OrderedDict
    )
    registrar_counts: Counter[str] = field(default_factory=Counter)
    files: list[Path] = field(default_factory=list)
    remaining_path: Path | None = None
    warnings: list[str] = field(default_factory=list)


def _raw_records(
    path: Path,
    config: site_table.SiteTableConfig,
) -> tuple[list[RawRow], list[str]]:
    text, warnings = site_table.read_table_text_file(path)
    detection = site_table.detect_table_format(path, text, config)
    if detection.mode != "unified":
        raise ConfigError(
            f"不支持的旧格式建站表：{path}；仅支持统一建站主表"
            "（CSV/TSV，默认英文表头并兼容中文别名）"
        )
    delimiter = detection.delimiter
    records: list[RawRow] = []
    header: list[str] | None = None
    mapped: dict[str, int] = {}
    account_index: int | None = None
    errors: list[str] = []
    try:
        reader = csv.reader(io.StringIO(text), delimiter=delimiter, strict=True)
        for raw_row in reader:
            line_no = reader.line_num
            if not any(str(cell).strip() for cell in raw_row):
                continue
            if header is None:
                header = [str(cell) for cell in raw_row]
                for index, raw_name in enumerate(header):
                    canonical = config.resolve_column(raw_name)
                    if canonical is not None:
                        mapped[canonical] = index
                    elif (
                        account_index is None
                        and site_table.normalize_header(raw_name)
                        in _ACCOUNT_HEADER_ALIASES
                    ):
                        account_index = index
                if "domain" not in mapped:
                    displays = [
                        site_table.display_header(cell) or "(空列名)"
                        for cell in header
                    ]
                    raise ConfigError(
                        f"{path} 第 {line_no} 行缺少必需列：domain(域名)；"
                        f"当前表头：{'、'.join(displays)}；"
                        f"默认使用英文表头（{', '.join(site_table.CANONICAL_COLUMNS)}），"
                        "兼容中文别名"
                    )
                continue
            values: dict[str, str] = {}
            for canonical, index in mapped.items():
                values[canonical] = (
                    str(raw_row[index]).strip() if index < len(raw_row) else ""
                )
            domain_raw = values.get("domain", "")
            domain = normalize_domain_full(domain_raw)
            if not domain:
                if domain_raw or any(values.values()):
                    errors.append(
                        f"第 {line_no} 行 domain 无法解析为有效域名：{domain_raw}"
                    )
                continue
            account_ref = ""
            if account_index is not None and account_index < len(raw_row):
                account_ref = str(raw_row[account_index]).strip()
            records.append(RawRow(domain=domain, values=values, account_ref=account_ref))
    except csv.Error as exc:
        raise ConfigError(f"解析 CSV 失败（{path}）：{exc}") from exc
    if header is None:
        raise ConfigError(f"文件为空或缺少表头：{path}")
    if errors:
        detail = "\n".join(f"- {item}" for item in errors[:20])
        more = f"\n- 其余 {len(errors) - 20} 项略" if len(errors) > 20 else ""
        raise ConfigError(f"建站表校验失败（{path}）：\n{detail}{more}")
    return records, warnings


def _deployed_domains(
    path: Path,
    config: site_table.SiteTableConfig,
    warnings: list[str],
) -> set[str]:
    records, read_warnings = _raw_records(path, config)
    warnings.extend(read_warnings)
    domains: set[str] = set()
    duplicates: list[str] = []
    for record in records:
        if record.domain in domains and record.domain not in duplicates:
            duplicates.append(record.domain)
        domains.add(record.domain)
    if duplicates:
        raise ConfigError(
            f"已部署表 {path} 存在重复域名：{'、'.join(duplicates[:10])}"
            + (" 等" if len(duplicates) > 10 else "")
        )
    return domains


def _parse_manual_accounts(
    values: list[str] | None,
    config: site_table.SiteTableConfig,
) -> set[tuple[str, str]]:
    result: set[tuple[str, str]] = set()
    for raw in values or []:
        text = str(raw or "").strip()
        if ":" not in text:
            raise ConfigError(
                f"--manual-account 需要 REGISTRAR:ACCOUNT 形式：{text!r}"
            )
        registrar_raw, account = text.split(":", 1)
        registrar = config.resolve_registrar(registrar_raw.strip()) or (
            registrar_raw.strip().lower()
        )
        account_key = account.strip().casefold()
        if not registrar or not account_key:
            raise ConfigError(
                f"--manual-account 需要 REGISTRAR:ACCOUNT 形式：{text!r}"
            )
        result.add((registrar, account_key))
    return result


def _normalize_fill_value(
    value: str | None,
    *,
    label: str,
) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    normalized, _kind = site_table._normalize_server_value(text, label=label)
    return normalized


def _write_table(path: Path, header: list[str], rows: list[list[str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with temp.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle, delimiter="\t", lineterminator="\n")
            writer.writerow(header)
            writer.writerows(rows)
        os.replace(temp, path)
    finally:
        if temp.exists():
            try:
                temp.unlink()
            except OSError:
                pass


def _safe_name_part(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", value or "").strip("_")
    return cleaned or "noaccount"


def build_remaining_plan(
    *,
    table: str | Path,
    deployed: str | Path,
    output_dir: str | Path,
    table_config: str | Path | None = None,
    cf_account: str = "",
    fill_server: str = "",
    fill_reverse_ip: str = "",
    batch_size: int = 0,
    manual_accounts: list[str] | None = None,
    force: bool = False,
) -> RemainingPlan:
    """校验主表与已部署表，计算剩余行并按 CF 账号/可自动改 NS 生成批次表。"""
    config = site_table.load_site_table_config(table_config)
    master_path = Path(str(table)).expanduser()
    deployed_path = Path(str(deployed)).expanduser()
    plan = RemainingPlan()
    if batch_size < 0:
        raise ConfigError("--batch-size 不能小于 0")

    # 第一步即解析主表：缺少域名列等结构问题会在这里立即报错。
    rows, parser_warnings = site_table.parse_site_table_file(
        master_path, config=config
    )
    plan.warnings.extend(parser_warnings)
    raw_records, raw_warnings = _raw_records(master_path, config)
    plan.warnings.extend(raw_warnings)
    raw_by_domain = {record.domain: record for record in raw_records}

    deployed_domains = _deployed_domains(deployed_path, config, plan.warnings)
    plan.master_rows = len(rows)
    plan.deployed_rows = len(deployed_domains)

    manual_pairs = _parse_manual_accounts(manual_accounts, config)
    fill_server_norm = _normalize_fill_value(fill_server, label="--fill-server")
    fill_reverse_norm = _normalize_fill_value(
        fill_reverse_ip, label="--fill-reverse-ip"
    )
    cf_account_clean = str(cf_account or "").strip()
    api_providers = set(available_providers())
    if not api_providers:
        plan.warnings.append("未发现已注册的 API 域名商适配器，全部剩余行按手动改 NS 处理")

    remaining: list[tuple[DomainRow, RawRow]] = []
    for row in rows:
        if row.domain in deployed_domains:
            plan.matched_rows += 1
            continue
        raw = raw_by_domain.get(
            row.domain, RawRow(domain=row.domain, values={})
        )
        remaining.append((row, raw))

    master_domains = {row.domain for row in rows}
    missing_in_master = sorted(deployed_domains - master_domains)
    if missing_in_master:
        preview = "、".join(missing_in_master[:10])
        suffix = (
            f" 等 {len(missing_in_master)} 个"
            if len(missing_in_master) > 10
            else ""
        )
        plan.warnings.append(
            f"已部署表中有 {len(missing_in_master)} 个域名未出现在最新主表：{preview}{suffix}"
        )

    plan.remaining_rows = len(remaining)
    if not remaining:
        return plan

    output_root = Path(str(output_dir)).expanduser()
    headers = [
        site_table.CANONICAL_DISPLAY[field_name]
        for field_name in site_table.CANONICAL_COLUMNS
    ]
    group_rows: OrderedDict[str, dict[str, list[list[str]]]] = OrderedDict()
    output_rows: list[list[str]] = []
    for row, raw in remaining:
        account_ref = raw.account_ref
        server = row.server
        if not server:
            if fill_server_norm:
                server = fill_server_norm
                plan.filled_server += 1
            else:
                plan.blank_server += 1
        reverse = row.reverse_server
        if not reverse:
            if fill_reverse_norm:
                reverse = fill_reverse_norm
                plan.filled_reverse += 1
            else:
                plan.blank_reverse += 1
        cf_value = cf_account_clean or row.cf_account
        if not cf_value:
            plan.blank_cf_account += 1
        manual = row.registrar not in api_providers or (
            row.registrar,
            account_ref.casefold(),
        ) in manual_pairs
        title = raw.values.get("title", "")
        if "title" not in raw.values and row.title and row.title != row.domain:
            title = row.title
        remove_raw = raw.values.get("remove_mall", "")
        if "remove_mall" not in raw.values:
            remove_raw = "1" if row.remove_mall else "0"
        line = [
            row.domain,
            row.registrar,
            cf_value,
            row.user,
            row.template,
            title,
            remove_raw,
            server,
            reverse,
        ]
        output_rows.append(line)
        cf_key = cf_value or "(空白)"
        category = "manual" if manual else "auto"
        plan.cf_counts[cf_key] += 1
        plan.group_counts[(cf_key, category)] = (
            plan.group_counts.get((cf_key, category), 0) + 1
        )
        plan.registrar_counts[row.registrar or "(空)"] += 1
        bucket = group_rows.setdefault(cf_key, {"auto": [], "manual": []})
        bucket[category].append(line)

    planned: list[tuple[Path, list[list[str]]]] = []
    stem = master_path.stem
    remaining_path = output_root / f"{stem}-remaining.conf"
    planned.append((remaining_path, output_rows))
    if batch_size > 0:
        for cf_key in sorted(group_rows, key=lambda key: (key == "(空白)", key)):
            cf_part = _safe_name_part("" if cf_key == "(空白)" else cf_key)
            for category in ("auto", "manual"):
                category_rows = group_rows[cf_key][category]
                for index in range(0, len(category_rows), batch_size):
                    chunk = category_rows[index : index + batch_size]
                    batch_no = index // batch_size + 1
                    path = (
                        output_root
                        / f"{stem}-{cf_part}-{category}-{batch_no:02d}.conf"
                    )
                    planned.append((path, chunk))
    existing = [path for path, _rows in planned if path.exists()]
    if existing and not force:
        preview = "、".join(str(path) for path in existing[:10])
        raise ConfigError(
            f"输出文件已存在（{preview}{' 等' if len(existing) > 10 else ''}）；"
            "确认覆盖请加 --force"
        )
    for path, rows_out in planned:
        _write_table(path, headers, rows_out)
    plan.files = [path for path, _rows in planned]
    plan.remaining_path = remaining_path
    return plan


def format_plan_summary(plan: RemainingPlan) -> list[str]:
    """生成供 CLI 输出使用的摘要行。"""
    lines = [
        f"主表行数：{plan.master_rows}",
        f"已部署表行数：{plan.deployed_rows}（在最新主表中命中 {plan.matched_rows}）",
        f"剩余待部署：{plan.remaining_rows}",
    ]
    if plan.remaining_rows:
        cf_text = "，".join(
            f"{account}={count}" for account, count in sorted(plan.cf_counts.items())
        )
        lines.append(f"CF账号：{cf_text}")
        group_parts: list[str] = []
        cf_keys = sorted(
            {account for account, _category in plan.group_counts},
            key=lambda key: (key == "(空白)", key),
        )
        for account in cf_keys:
            auto_n = plan.group_counts.get((account, "auto"), 0)
            manual_n = plan.group_counts.get((account, "manual"), 0)
            group_parts.append(
                f"{account}(自动改NS={auto_n}，手动/账号未覆盖={manual_n})"
            )
        lines.append("分组：" + "；".join(group_parts))
        registrar_text = "，".join(
            f"{name}={count}"
            for name, count in sorted(plan.registrar_counts.items())
        )
        lines.append(f"注册商：{registrar_text}")
        lines.append(
            f"填充服务器：{plan.filled_server} 行；仍为空：{plan.blank_server} 行"
        )
        lines.append(
            f"填充反代服务器：{plan.filled_reverse} 行；仍为空：{plan.blank_reverse} 行"
        )
        if plan.blank_cf_account:
            lines.append(f"未设置 CF账号 的剩余行：{plan.blank_cf_account}")
        if plan.remaining_path is not None:
            lines.append(f"剩余表：{plan.remaining_path}")
        batch_files = [
            path for path in plan.files if path != plan.remaining_path
        ]
        if batch_files:
            lines.append(f"批次表（{len(batch_files)} 个）：")
            lines.extend(f"- {path}" for path in batch_files)
    return lines
