"""统一中文建站表的表头别名、分隔符识别与逐行校验。

主表允许 Tab 或逗号分隔、UTF-8（可带 BOM）或 GB18030 编码；表头先做
空白与换行归一化，再通过内置别名与可选 JSON 配置映射到固定逻辑列。
"""

from __future__ import annotations

import csv
import io
import ipaddress
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .errors import ConfigError
from .models import DomainRow
from .paths import deploy_configs_dir
from .tables import normalize_domain_full

CANONICAL_COLUMNS = (
    "domain",
    "registrar",
    "cf_account",
    "user",
    "template",
    "title",
    "remove_mall",
    "server",
    "reverse_server",
)
CANONICAL_DISPLAY = {
    "domain": "域名",
    "registrar": "注册商",
    "cf_account": "CF账号",
    "user": "数据采集员",
    "template": "模板",
    "title": "网站标题",
    "remove_mall": "限制品类等级",
    "server": "服务器",
    "reverse_server": "反代服务器",
}
# 旧英文建站 CSV 与旧 --provision CSV 的列名；仅用于识别旧表并给出明确拒绝信息。
LEGACY_ENGLISH_COLUMNS = frozenset(
    {
        "domain",
        "user",
        "template",
        "backend_ip",
        "notes",
        "ip",
        "forward",
        "security",
        "ssl",
        "note",
    }
)
_PROVIDER_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_-]*$")
_SERVER_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


def normalize_header(value: object) -> str:
    """用于匹配的归一化表头 key：去掉 BOM 与全部空白并小写化。"""
    text = str(value or "").replace("\ufeff", "")
    return re.sub(r"\s+", "", text).strip().lower()


def display_header(value: object) -> str:
    """用于报错的表头展示文本：保留可读的单行空格形式。"""
    text = str(value or "").replace("\ufeff", "")
    return re.sub(r"\s+", " ", text).strip()


def normalize_registrar_alias(value: object) -> str:
    text = str(value or "").replace("\ufeff", "")
    return re.sub(r"\s+", "", text).strip().lower()


def _build_column_aliases() -> dict[str, str]:
    raw_aliases: dict[str, tuple[str, ...]] = {
        "domain": ("域名", "domain", "站点域名", "主域名"),
        "registrar": ("注册商", "registrar", "域名商"),
        "cf_account": (
            "CF账号",
            "cf账号",
            "Cloudflare账号",
            "CF账户",
            "cf_account",
            "cfaccount",
        ),
        "user": (
            "数据采集员",
            "数据采集人员",
            "采集员",
            "人员",
            "归属人员",
            "用户名",
            "用户",
            "user",
        ),
        "template": ("模板", "模板名", "模板代号", "template"),
        "title": ("网站标题", "站点标题", "标题", "title", "site_title", "sitetitle"),
        "remove_mall": (
            "限制品类等级",
            "mallpay/xpaid品类限制移除插件2",
            "mallpay/xpaid品类限制移除",
            "限制品类",
            "插件移除",
            "remove_mall",
            "removemall",
        ),
        "server": (
            "服务器",
            "服务器IP",
            "服务器地址",
            "server",
            "server_ip",
            "serverip",
            "backend_ip",
            "backendip",
            "ip",
        ),
        "reverse_server": (
            "反代服务器",
            "反向代理服务器",
            "反代",
            "reverse_server",
            "reverse-server",
            "reverseserver",
            "reverseproxy",
        ),
    }
    aliases: dict[str, str] = {}
    for canonical, names in raw_aliases.items():
        for name in names:
            aliases[normalize_header(name)] = canonical
    return aliases


DEFAULT_COLUMN_ALIASES = _build_column_aliases()
DEFAULT_REGISTRAR_ALIASES = {
    normalize_registrar_alias("飞船"): "spaceship",
    "spaceship": "spaceship",
    "ultahost": "ultahost",
    "hostinger": "hostinger",
    "namesilo": "namesilo",
    "openprovider": "openprovider",
    # 尚未接入 API 适配器的常见注册商：允许进入主表并按 manual 待办处理，
    # 不代表已接入 API；新增适配器时沿用这些标识即可自动升级为 API 处理。
    normalize_registrar_alias("西部数码"): "westcn",
    "west.cn": "westcn",
    "westcn": "westcn",
    "wix": "wix",
    "truehost": "truehost",
    "godaddy": "godaddy",
    "namecheap": "namecheap",
    normalize_registrar_alias("阿里云"): "aliyun",
    "aliyun": "aliyun",
    normalize_registrar_alias("腾讯云"): "tencentcloud",
    "tencentcloud": "tencentcloud",
}


@dataclass(frozen=True)
class SiteTableConfig:
    """表头与注册商别名配置；默认值始终存在，配置文件可覆盖或补充。"""

    column_aliases: dict[str, str] = field(
        default_factory=lambda: dict(DEFAULT_COLUMN_ALIASES)
    )
    registrar_aliases: dict[str, str] = field(
        default_factory=lambda: dict(DEFAULT_REGISTRAR_ALIASES)
    )

    def resolve_column(self, header: object) -> str | None:
        return self.column_aliases.get(normalize_header(header))

    def resolve_registrar(self, value: object) -> str | None:
        return self.registrar_aliases.get(normalize_registrar_alias(value))


@dataclass(frozen=True)
class TableDetection:
    mode: str  # unified | legacy_english_csv | legacy_text
    delimiter: str = ""
    header: tuple[str, ...] = ()


def default_table_config_path() -> Path:
    return deploy_configs_dir() / "site_table.json"


def resolve_table_config_path(explicit: str | Path | None) -> Path | None:
    """显式路径必须存在；未显式指定时仅自动发现已存在的默认配置。"""
    if explicit not in (None, ""):
        path = Path(str(explicit)).expanduser()
        if not path.exists() or not path.is_file():
            raise ConfigError(f"建站表别名配置不存在：{path}")
        return path
    candidate = default_table_config_path()
    return candidate if candidate.exists() and candidate.is_file() else None


def load_site_table_config(
    explicit: str | Path | SiteTableConfig | None = None,
) -> SiteTableConfig:
    if isinstance(explicit, SiteTableConfig):
        return explicit
    path = resolve_table_config_path(explicit)
    column_aliases = dict(DEFAULT_COLUMN_ALIASES)
    registrar_aliases = dict(DEFAULT_REGISTRAR_ALIASES)
    if path is None:
        return SiteTableConfig(column_aliases, registrar_aliases)

    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"读取建站表别名配置失败：{path}（{exc}）") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"建站表别名配置顶层必须是对象：{path}")
    unknown_top = [key for key in data if key not in {"columns", "registrars"}]
    if unknown_top:
        raise ConfigError(
            f"建站表别名配置包含未知字段：{'、'.join(map(str, unknown_top))}；"
            "允许 columns、registrars"
        )

    columns = data.get("columns", {})
    if not isinstance(columns, dict):
        raise ConfigError(f"建站表别名配置 columns 必须是对象：{path}")
    for raw_name, canonical in columns.items():
        key = normalize_header(raw_name)
        target = str(canonical or "").strip()
        if not key:
            raise ConfigError(f"建站表别名配置 columns 存在空表头：{path}")
        if target not in CANONICAL_COLUMNS:
            raise ConfigError(
                f"建站表别名配置 columns[{raw_name!r}] 的字段 {target!r} 不合法；"
                f"允许：{'、'.join(CANONICAL_COLUMNS)}"
            )
        column_aliases[key] = target

    registrars = data.get("registrars", {})
    if not isinstance(registrars, dict):
        raise ConfigError(f"建站表别名配置 registrars 必须是对象：{path}")
    for raw_name, provider in registrars.items():
        key = normalize_registrar_alias(raw_name)
        target = str(provider or "").strip().lower()
        if not key:
            raise ConfigError(f"建站表别名配置 registrars 存在空别名：{path}")
        if not _PROVIDER_NAME_PATTERN.fullmatch(target):
            raise ConfigError(
                f"建站表别名配置 registrars[{raw_name!r}] 的域名商标识 {provider!r} 不合法"
            )
        registrar_aliases[key] = target
    return SiteTableConfig(column_aliases, registrar_aliases)


def read_table_text_file(path: Path) -> tuple[str, list[str]]:
    """读取文件文本；UTF-8 优先，失败时回退 GB18030 并提示。"""
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise ConfigError(f"读取域名表失败：{path}（{exc}）") from exc
    try:
        return data.decode("utf-8-sig"), []
    except UnicodeDecodeError:
        try:
            text = data.decode("gb18030")
        except UnicodeDecodeError as exc:
            raise ConfigError(
                f"域名表编码无法识别：{path}；请另存为 UTF-8 CSV"
            ) from exc
        return text, [
            f"{path} 不是 UTF-8 编码，已按 GB18030 解码；建议在 Excel 中另存为 CSV UTF-8"
        ]


def _first_csv_row(text: str, delimiter: str) -> list[str]:
    reader = csv.reader(io.StringIO(text), delimiter=delimiter, strict=True)
    for raw_row in reader:
        if any(str(cell).strip() for cell in raw_row):
            return [str(cell) for cell in raw_row]
    return []


def _mapped_count(header: list[str], config: SiteTableConfig) -> int:
    return sum(1 for cell in header if config.resolve_column(cell) is not None)


def detect_table_format(
    path: Path,
    text: str,
    config: SiteTableConfig,
) -> TableDetection:
    """根据首个有效记录识别统一主表或旧格式表（旧格式供严格入口拒绝）。"""
    suffix = path.suffix.lower()
    if suffix == ".csv":
        try:
            comma_header = _first_csv_row(text, ",")
        except csv.Error:
            comma_header = []
        if comma_header and all(
            display_header(cell).lower() in LEGACY_ENGLISH_COLUMNS
            for cell in comma_header
        ):
            return TableDetection(mode="legacy_english_csv")

    candidates: list[tuple[int, str, list[str]]] = []
    for delimiter in ("\t", ","):
        try:
            header = _first_csv_row(text, delimiter)
        except csv.Error:
            continue
        if len(header) < 2:
            continue
        mapped = _mapped_count(header, config)
        if mapped >= 1:
            candidates.append((mapped, delimiter, header))
    if candidates:
        candidates.sort(
            key=lambda item: (item[0], 1 if item[1] == "\t" else 0), reverse=True
        )
        best = candidates[0]
        if len(candidates) > 1 and candidates[1][0] == best[0]:
            # 两种分隔符得分相同且都能映射出列时，优先首个物理行实际含有的分隔符。
            first_line = next((line for line in text.splitlines() if line.strip()), "")
            chosen = "\t" if "\t" in first_line else ","
            for score, delimiter, header in candidates:
                if delimiter == chosen:
                    return TableDetection(
                        mode="unified", delimiter=delimiter, header=tuple(header)
                    )
        return TableDetection(mode="unified", delimiter=best[1], header=tuple(best[2]))

    if suffix == ".csv":
        return TableDetection(mode="unified", delimiter=",")
    return TableDetection(mode="legacy_text")


def _validate_header(
    path: Path,
    line_no: int,
    header: list[str],
    config: SiteTableConfig,
) -> dict[str, int]:
    displays = [display_header(cell) for cell in header]
    if any(not name for name in displays):
        raise ConfigError(f"{path} 第 {line_no} 行表头存在空列名。")
    mapped: dict[str, int] = {}
    duplicate_raw: dict[str, int] = {}
    for index, raw in enumerate(header):
        key = normalize_header(raw)
        if key in duplicate_raw:
            raise ConfigError(
                f"{path} 第 {line_no} 行表头存在重复列：{displays[index]}"
            )
        duplicate_raw[key] = index
        canonical = config.resolve_column(raw)
        if canonical is None:
            continue
        if canonical in mapped:
            raise ConfigError(
                f"{path} 第 {line_no} 行表头存在重复语义列："
                f"{displays[mapped[canonical]]} 与 {displays[index]} "
                f"都对应 {CANONICAL_DISPLAY[canonical]}"
            )
        mapped[canonical] = index

    unknown = [
        displays[index]
        for index, raw in enumerate(header)
        if config.resolve_column(raw) is None
    ]
    if unknown:
        allowed = "、".join(
            f"{CANONICAL_DISPLAY[field]}({field})" for field in CANONICAL_COLUMNS
        )
        raise ConfigError(
            f"{path} 第 {line_no} 行包含未知列：{'、'.join(unknown)}；"
            f"允许的列：{allowed}；也可在 site_table.json 的 columns 中配置别名"
        )
    if "domain" not in mapped:
        raise ConfigError(f"{path} 第 {line_no} 行缺少必需列：域名(domain)")
    return mapped


def _normalize_server_value(value: str, *, label: str = "服务器") -> tuple[str, str]:
    """返回 (规范化值, 是否为 IP)；非 IP 时要求是合理服务器名称。"""
    text = str(value or "").strip()
    if not text:
        return "", ""
    candidate = text.strip("[]")
    try:
        return str(ipaddress.ip_address(candidate)), "ip"
    except ValueError:
        pass
    if not _SERVER_NAME_PATTERN.fullmatch(text):
        raise ConfigError(f"{label}取值既不是合法 IP 也不是服务器名称：{text}")
    return text.lower(), "name"


def _parse_unified_text(
    path: Path,
    text: str,
    delimiter: str,
    config: SiteTableConfig,
    warnings: list[str],
) -> tuple[list[DomainRow], list[str]]:
    rows: list[DomainRow] = []
    errors: list[str] = []
    seen: dict[str, int] = {}
    header: list[str] | None = None
    mapped: dict[str, int] = {}
    server_values: dict[str, tuple[int, str]] = {}

    try:
        reader = csv.reader(io.StringIO(text), delimiter=delimiter, strict=True)
        for raw_row in reader:
            line_no = reader.line_num
            if not any(str(cell).strip() for cell in raw_row):
                continue
            if header is None:
                header = [str(cell) for cell in raw_row]
                mapped = _validate_header(path, line_no, header, config)
                continue
            if len(raw_row) > len(header):
                errors.append(
                    f"第 {line_no} 行字段数({len(raw_row)})多于表头列数"
                    f"({len(header)})，请检查分隔符或引号"
                )
                continue
            values = {
                field: (str(raw_row[index]).strip() if index < len(raw_row) else "")
                for field, index in mapped.items()
            }
            raw_domain = values.get("domain", "")
            if not raw_domain:
                errors.append(f"第 {line_no} 行 domain 为空")
                continue
            domain = normalize_domain_full(raw_domain)
            if not domain:
                errors.append(
                    f"第 {line_no} 行 domain 无法解析为有效域名：{raw_domain}"
                )
                continue
            if domain in seen:
                errors.append(
                    f"第 {line_no} 行 domain 重复：{domain}"
                    f"（首次出现在第 {seen[domain]} 行）"
                )
                continue
            seen[domain] = line_no

            registrar = ""
            registrar_raw = values.get("registrar", "")
            if registrar_raw:
                registrar = config.resolve_registrar(registrar_raw) or ""
                if not registrar:
                    aliases = "、".join(sorted(config.registrar_aliases))
                    errors.append(
                        f"第 {line_no} 行注册商无法识别：{registrar_raw}；"
                        f"可用别名：{aliases}；未接入 API 的域名商可在 "
                        "site_table.json 的 registrars 中映射为自定义标识"
                        '（如 "我的注册商": "westcn"），程序会按 manual 待办处理'
                    )
                    continue

            remove_raw = values.get("remove_mall", "")
            if remove_raw in ("", "0"):
                remove_mall = False
            elif remove_raw == "1":
                remove_mall = True
            else:
                errors.append(
                    f"第 {line_no} 行限制品类等级只能是 1、0 或空白：{remove_raw}"
                )
                continue

            title = values.get("title", "") or domain
            server_raw = values.get("server", "")
            try:
                server_value, server_kind = _normalize_server_value(server_raw)
            except ConfigError as exc:
                errors.append(f"第 {line_no} 行 {exc}")
                continue
            if server_value and server_value not in server_values:
                if server_values:
                    first_value, (first_line, first_domain) = next(
                        iter(server_values.items())
                    )
                    errors.append(
                        f"服务器列存在多个取值：第 {first_line} 行 "
                        f"{first_domain}={first_value}，第 {line_no} 行 "
                        f"{domain}={server_value}；同一张表只能指向一个服务器，"
                        "请按服务器拆表"
                    )
                    break
                server_values[server_value] = (line_no, domain)

            reverse_raw = values.get("reverse_server", "")
            reverse_value = ""
            if reverse_raw:
                try:
                    reverse_value, _ = _normalize_server_value(
                        reverse_raw, label="反代服务器"
                    )
                except ConfigError as exc:
                    errors.append(f"第 {line_no} 行 {exc}")
                    continue

            rows.append(
                DomainRow(
                    domain=domain,
                    user=values.get("user", ""),
                    template=values.get("template", ""),
                    ip=server_value if server_kind == "ip" else "",
                    raw=delimiter.join(str(cell).strip() for cell in raw_row),
                    registrar=registrar,
                    title=title,
                    remove_mall=remove_mall,
                    server=server_value,
                    has_server_column="server" in mapped,
                    cf_account=values.get("cf_account", "").strip(),
                    reverse_server=reverse_value,
                    has_reverse_server_column="reverse_server" in mapped,
                )
            )
    except csv.Error as exc:
        raise ConfigError(f"解析 CSV 失败（{path}）：{exc}") from exc

    if header is None:
        raise ConfigError(f"CSV 文件为空或缺少表头：{path}")
    if errors:
        detail = "\n".join(f"- {item}" for item in errors[:20])
        more = f"\n- 其余 {len(errors) - 20} 项略" if len(errors) > 20 else ""
        raise ConfigError(f"统一建站表校验失败（{path}）：\n{detail}{more}")
    if not rows:
        raise ConfigError(f"未从 {path} 解析到任何域名，请检查表格内容。")
    return rows, warnings


def parse_site_table_file(
    path: Path,
    *,
    config: str | Path | SiteTableConfig | None = None,
) -> tuple[list[DomainRow], list[str]]:
    """解析统一中文主表；检测到旧格式时直接抛出 ConfigError。"""
    table_config = load_site_table_config(config)
    text, warnings = read_table_text_file(path)
    detection = detect_table_format(path, text, table_config)
    if detection.mode != "unified":
        raise ConfigError(
            f"不支持的旧格式建站表：{path}；仅支持统一中文表头主表"
            "（CSV/TSV，参考 sites_template.csv 表头）。"
        )
    return _parse_unified_text(path, text, detection.delimiter, table_config, warnings)


def export_rows(rows: list[DomainRow]) -> list[dict[str, Any]]:
    """导出给 PowerShell 或其他工具消费的规范化记录。"""
    records: list[dict[str, Any]] = []
    for row in rows:
        records.append(
            {
                "domain": row.domain,
                "registrar": row.registrar,
                "cf_account": row.cf_account,
                "user": row.user,
                "template": row.template,
                "title": row.title or row.domain,
                "remove_mall": row.remove_mall,
                "server": row.server or row.ip,
                "ip": row.ip or row.server,
                "reverse_server": row.reverse_server,
                "raw": row.raw,
            }
        )
    return records
