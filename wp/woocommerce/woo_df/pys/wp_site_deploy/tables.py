"""域名表解析、routes.map 与结果文件输出。

表格格式与现有 PowerShell 流程保持一致：
- 支持文件路径或直接传入多行文本；
- 忽略空行与 ``#`` 注释；
- 第一列域名/URL，第二列人员，第三列模板，最后一列可带 IP；
- 同一域名只保留第一次出现的行。
"""

from __future__ import annotations

import csv
import ipaddress
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from .errors import ConfigError
from .models import DomainRow, ZoneState
from .registrars.labels import (
    manual_reason_text,
    registrar_display_name,
)

if TYPE_CHECKING:
    from .site_table import SiteTableConfig

CSV_COLUMNS = ("domain", "user", "template", "backend_ip", "notes")
CSV_REQUIRED_COLUMNS = ("domain",)

_IPV4_PATTERN = re.compile(
    r"(?<![0-9A-Fa-f:.])((?:25[0-5]|2[0-4]\d|[01]?\d\d?)"
    r"(?:\.(?:25[0-5]|2[0-4]\d|[01]?\d\d?)){3})(?![0-9.])"
)
_PAREN_PATTERN = re.compile(r"\(([^()]*)\)")
_SPLIT_PATTERN = re.compile(r"[\s,;]+")
_HOST_PART_PATTERN = re.compile(r"^[a-z0-9][a-z0-9.-]*$", re.IGNORECASE)
_LABEL_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def normalize_domain(value: object) -> str:
    """把 URL/域名统一成部署使用的根域名。

    与现有 PowerShell ``Get-MainDomain`` 一致：去掉协议、路径、``www.``、
    ``*.``，并取最后两段。这样 ``https://www.example.com/path`` 与
    ``example.com`` 会归并到同一行。
    """
    text = str(value or "").strip()
    if not text:
        return ""
    if "://" in text:
        try:
            text = urlsplit(text).hostname or ""
        except ValueError:
            return ""
    else:
        text = _SPLIT_PATTERN.split(text, maxsplit=1)[0]
        text = text.split("/", 1)[0]

    text = text.strip().strip(".").lower()
    text = text.removeprefix("*.").removeprefix("www.")
    if not _HOST_PART_PATTERN.fullmatch(text):
        return ""
    parts = [part for part in text.split(".") if part]
    if len(parts) < 2:
        return ""
    # 保留现有行为：取最后两段，避免把子域名当作独立 zone。
    return ".".join(parts[-2:])


def normalize_domain_full(value: object) -> str:
    """把 URL/域名归一化为完整主机名（CSV 输入使用）。

    去掉协议、路径、端口、末尾点、``www.`` 与 ``*.`` 前缀，保留完整后缀，
    例如 ``https://www.example.co.uk/path`` 会得到 ``example.co.uk``，不会
    像旧 ``normalize_domain`` 那样截断为最后两段。非法域名返回空字符串。
    """
    text = str(value or "").strip()
    if not text:
        return ""
    if "://" in text:
        try:
            host = urlsplit(text).hostname or ""
        except ValueError:
            return ""
    else:
        text = _SPLIT_PATTERN.split(text, maxsplit=1)[0]
        text = text.split("/", 1)[0]
        if "@" in text:
            text = text.rsplit("@", 1)[1]
        if text.count(":") == 1:
            text = text.split(":", 1)[0]
        host = text

    host = host.strip().strip(".").lower()
    host = host.removeprefix("*.").removeprefix("www.")
    if not host or len(host) > 253:
        return ""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return ""
    labels = host.split(".")
    if len(labels) < 2 or any(
        not _LABEL_PATTERN.fullmatch(label) for label in labels
    ):
        return ""
    return host


def _normalize_backend_ip(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    candidate = text.strip("[]")
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError as exc:
        raise ConfigError(f"backend_ip 不是合法 IP：{text}") from exc


def parse_domain_csv(source: str | Path) -> tuple[list[DomainRow], list[str]]:
    """解析带表头的结构化 CSV 建站清单。

    允许的列：``domain``、``user``、``template``、``backend_ip``、``notes``；
    仅 ``domain`` 必填。校验失败时抛出 ``ConfigError``，不静默跳过异常行。
    """
    path = Path(str(source)).expanduser()
    if not path.exists() or not path.is_file():
        raise ConfigError(f"域名表不存在：{path}")

    rows: list[DomainRow] = []
    errors: list[str] = []
    seen: dict[str, int] = {}
    header: list[str] | None = None

    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle, strict=True)
            for raw_row in reader:
                line_no = reader.line_num
                if not any(str(cell).strip() for cell in raw_row):
                    continue
                if header is None:
                    header = [str(cell).strip().lower() for cell in raw_row]
                    if not header or any(not name for name in header):
                        raise ConfigError(f"{path} 第 {line_no} 行表头存在空列名。")
                    duplicates = [
                        name
                        for name, count in Counter(header).items()
                        if count > 1
                    ]
                    if duplicates:
                        raise ConfigError(
                            f"{path} 第 {line_no} 行表头存在重复列："
                            f"{'、'.join(duplicates)}"
                        )
                    unknown = [name for name in header if name not in CSV_COLUMNS]
                    if unknown:
                        raise ConfigError(
                            f"{path} 第 {line_no} 行包含未知列：{'、'.join(unknown)}；"
                            f"允许的列：{'、'.join(CSV_COLUMNS)}"
                        )
                    missing = [
                        name for name in CSV_REQUIRED_COLUMNS if name not in header
                    ]
                    if missing:
                        raise ConfigError(
                            f"{path} 第 {line_no} 行缺少必需列："
                            f"{'、'.join(missing)}"
                        )
                    continue

                if len(raw_row) > len(header):
                    errors.append(
                        f"第 {line_no} 行字段数({len(raw_row)})多于表头列数"
                        f"({len(header)})，请检查逗号或引号"
                    )
                    continue
                values = {
                    header[index]: (
                        str(raw_row[index]).strip()
                        if index < len(raw_row)
                        else ""
                    )
                    for index in range(len(header))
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

                ip_text = values.get("backend_ip", "")
                try:
                    backend_ip = _normalize_backend_ip(ip_text)
                except ConfigError as exc:
                    errors.append(f"第 {line_no} 行 {exc}")
                    continue

                rows.append(
                    DomainRow(
                        domain=domain,
                        user=values.get("user", ""),
                        template=values.get("template", ""),
                        ip=backend_ip,
                        raw=",".join(str(cell).strip() for cell in raw_row),
                    )
                )
    except OSError as exc:
        raise ConfigError(f"读取域名表失败：{path}（{exc}）") from exc
    except csv.Error as exc:
        raise ConfigError(f"解析 CSV 失败（{path}）：{exc}") from exc

    if header is None:
        raise ConfigError(f"CSV 文件为空或缺少表头：{path}")
    if errors:
        detail = "\n".join(f"- {item}" for item in errors[:20])
        more = f"\n- 其余 {len(errors) - 20} 项略" if len(errors) > 20 else ""
        raise ConfigError(f"CSV 域名表校验失败（{path}）：\n{detail}{more}")
    if not rows:
        raise ConfigError(f"未从 {path} 解析到任何域名，请检查表格内容。")
    return rows, []


def extract_ip(value: object) -> str:
    """从表格最后一列提取 IP，兼容 ``1.2.3.4``、``4(1.2.3.4)``、``A(1.2.3.4)``。"""
    text = str(value or "").strip()
    if not text:
        return ""

    def _valid(candidate: str) -> str:
        candidate = candidate.strip().strip("[]")
        try:
            return str(ipaddress.ip_address(candidate))
        except ValueError:
            return ""

    direct = _valid(text)
    if direct:
        return direct

    for match in _PAREN_PATTERN.finditer(text):
        found = _valid(match.group(1))
        if found:
            return found

    match = _IPV4_PATTERN.search(text)
    if match:
        found = _valid(match.group(1))
        if found:
            return found
    return ""


def read_table_text(source: str | Path) -> tuple[str, str]:
    """返回 (文本, 来源说明)；路径不存在且内容不含换行时按错误处理。"""
    text = str(source)
    candidate = Path(text).expanduser()
    if candidate.exists() and candidate.is_file():
        try:
            return candidate.read_text(encoding="utf-8-sig"), str(candidate)
        except OSError as exc:
            raise ConfigError(f"读取域名表失败：{candidate}（{exc}）") from exc
    if "\n" in text or "\r" in text:
        return text, "内联文本"
    raise ConfigError(f"域名表不存在：{candidate}")


def parse_domain_table(
    source: str | Path,
    *,
    table_config: str | Path | SiteTableConfig | None = None,
    require_unified: bool = False,
) -> tuple[list[DomainRow], list[str]]:
    """解析域名表；返回去重后的行与警告列表。

    ``require_unified=True`` 时只接受统一中文主表；新工作流入口使用该模式，
    旧英文 CSV 与无表头 ``table.conf`` 会直接报错。默认模式保留旧格式解析
    供历史辅助函数与离线测试使用。
    """
    # 注：表头别名、分隔符与逐行校验实现位于 site_table.py。
    candidate = Path(str(source)).expanduser()
    if candidate.exists() and candidate.is_file():
        from .site_table import parse_site_table_file

        parsed = parse_site_table_file(candidate, config=table_config)
        if parsed is not None:
            return parsed
        if require_unified:
            raise ConfigError(
                f"不支持的旧格式建站表：{candidate}；新工作流仅支持统一中文表头主表"
                "（CSV/TSV，参考 table.csv 表头）。"
            )
    elif require_unified:
        raise ConfigError(f"域名表不存在：{candidate}")
    if candidate.suffix.lower() == ".csv":
        return parse_domain_csv(candidate)

    text, origin = read_table_text(source)
    rows: list[DomainRow] = []
    warnings: list[str] = []
    seen: set[str] = set()

    for line_number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [part for part in _SPLIT_PATTERN.split(line) if part]
        if not parts:
            continue
        domain = normalize_domain(parts[0])
        if not domain:
            warnings.append(f"{origin} 第 {line_number} 行未解析到有效域名：{line}")
            continue
        if domain in seen:
            warnings.append(f"{origin} 第 {line_number} 行域名重复，已跳过：{domain}")
            continue
        seen.add(domain)
        user = parts[1] if len(parts) > 1 else ""
        template = parts[2] if len(parts) > 2 else ""
        ip = extract_ip(parts[-1])
        rows.append(
            DomainRow(
                domain=domain,
                user=user,
                template=template,
                ip=ip,
                raw=line,
            )
        )

    if not rows:
        raise ConfigError(f"未从 {origin} 解析到任何域名，请检查表格内容。")
    return rows, warnings


def build_routes_map_lines(
    rows: Sequence[DomainRow],
    *,
    reverse_ip: str,
    scheme: str,
    reverse_mode: str,
) -> tuple[list[str], int, int]:
    """生成 routes.map 行。

    Returns:
        (行列表, 回退到反代 IP 的行数, 无可用 IP 的行数)
    """
    if reverse_mode not in {"base", "tenants"}:
        raise ConfigError(f"不支持的 reverse_mode：{reverse_mode}")
    if scheme == "auto":
        prefix = "http://" if reverse_mode == "base" else ""
    elif scheme in {"http", "https"}:
        prefix = f"{scheme}://"
    elif scheme == "":
        prefix = ""
    else:
        raise ConfigError(f"不支持的 scheme：{scheme}")

    lines: list[str] = []
    fallback_count = 0
    missing_count = 0
    for row in rows:
        target_ip = row.ip or reverse_ip
        if row.ip:
            pass
        elif reverse_ip:
            fallback_count += 1
        else:
            missing_count += 1
            continue
        lines.append(f".{row.domain} {prefix}{target_ip};")
    return lines, fallback_count, missing_count


def write_text_lf(path: str | Path, lines: Iterable[str]) -> Path:
    """以 UTF-8、LF 行尾写文本，避免 remote nginx 读取到 CRLF。"""
    output = Path(path).expanduser()
    if output.parent and str(output.parent) not in ("", "."):
        output.parent.mkdir(parents=True, exist_ok=True)
    content = "\n".join(lines)
    if content and not content.endswith("\n"):
        content += "\n"
    output.write_text(content, encoding="utf-8", newline="\n")
    return output


def write_legacy_site_table(
    path: str | Path,
    rows: Sequence[DomainRow],
) -> Path:
    """生成目标机 ``maintain_nginx_vhosts.py`` 可读取的兼容站点表。

    远端脚本按每行第一个 token 解析域名，不支持 CSV 表头；因此上传前统一
    由已解析的域名行生成每行一个根域名的文本文件。
    """
    return write_text_lf(path, [row.domain for row in rows])


def read_nameservers_csv(
    source: str | Path,
) -> tuple[list[ZoneState], list[str]]:
    """读取 ``domain,nameserver1,nameserver2`` 表（兼容结果 CSV 的额外列）。

    返回 ``(states, warnings)``；缺少必需列、重复/非法域名、字段数多于表头时
    抛出 ``ConfigError``。NS 不完整的行会输出警告并跳过。
    """
    path = Path(str(source)).expanduser()
    if not path.exists() or not path.is_file():
        raise ConfigError(f"NS 表不存在：{path}")

    required = ("domain", "nameserver1", "nameserver2")
    states: list[ZoneState] = []
    warnings: list[str] = []
    errors: list[str] = []
    seen: dict[str, int] = {}
    header: list[str] | None = None

    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle, strict=True)
            for raw_row in reader:
                line_no = reader.line_num
                if not any(str(cell).strip() for cell in raw_row):
                    continue
                if header is None:
                    header = [str(cell).strip().lower() for cell in raw_row]
                    if not header or any(not name for name in header):
                        raise ConfigError(f"{path} 第 {line_no} 行表头存在空列名。")
                    missing = [name for name in required if name not in header]
                    if missing:
                        raise ConfigError(
                            f"{path} 第 {line_no} 行缺少必需列："
                            f"{'、'.join(missing)}；需要 {','.join(required)}"
                        )
                    continue

                if len(raw_row) > len(header):
                    errors.append(
                        f"第 {line_no} 行字段数({len(raw_row)})多于表头列数"
                        f"({len(header)})，请检查逗号或引号"
                    )
                    continue
                values = {
                    header[index]: (
                        str(raw_row[index]).strip()
                        if index < len(raw_row)
                        else ""
                    )
                    for index in range(len(header))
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
                ns1 = values.get("nameserver1", "").lower().rstrip(".")
                ns2 = values.get("nameserver2", "").lower().rstrip(".")
                if not ns1 or not ns2:
                    warnings.append(
                        f"{path} 第 {line_no} 行 NS 不完整，已跳过：{domain}"
                    )
                    continue
                states.append(
                    ZoneState(
                        domain=domain,
                        user=values.get("user", ""),
                        nameservers=(ns1, ns2),
                        registrar_hint=values.get("registrar", "").strip().lower(),
                    )
                )
    except OSError as exc:
        raise ConfigError(f"读取 NS 表失败：{path}（{exc}）") from exc
    except csv.Error as exc:
        raise ConfigError(f"解析 NS 表失败（{path}）：{exc}") from exc

    if header is None:
        raise ConfigError(f"NS 表为空或缺少表头：{path}")
    if errors:
        detail = "\n".join(f"- {item}" for item in errors[:20])
        more = f"\n- 其余 {len(errors) - 20} 项略" if len(errors) > 20 else ""
        raise ConfigError(f"NS 表校验失败（{path}）：\n{detail}{more}")
    if not states:
        raise ConfigError(f"未从 {path} 读取到任何完整 NS 记录，请检查表格内容。")
    return states, warnings


def write_nameservers_csv(
    path: str | Path,
    states: Sequence[ZoneState],
) -> tuple[int, list[str]]:
    """写 ``domain,nameserver1,nameserver2``；只写两条 NS 都完整的域名。"""
    output = Path(path).expanduser()
    if output.parent and str(output.parent) not in ("", "."):
        output.parent.mkdir(parents=True, exist_ok=True)
    complete = [state for state in states if state.nameservers_ready]
    with output.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["domain", "nameserver1", "nameserver2"],
            lineterminator="\n",
        )
        writer.writeheader()
        for state in complete:
            writer.writerow(
                {
                    "domain": state.domain,
                    "nameserver1": state.nameservers[0],
                    "nameserver2": state.nameservers[1],
                }
            )
    missing = [state.domain for state in states if not state.nameservers_ready]
    return len(complete), missing


RESULT_FIELDS = [
    "domain",
    "user",
    "registrar",
    "zone_id",
    "zone_action",
    "zone_status",
    "nameserver1",
    "nameserver2",
    "dns_status",
    "ns_action",
    "ns_provider",
    "ns_manual_reason",
    "dnssec_action",
    "dnssec_provider",
    "dnssec_status",
    "provision_activation",
    "provision_dns",
    "provision_email",
    "provision_ssl",
    "provision_security",
    "provision_error",
    "bt_status",
    "activation",
    "errors",
]

MANUAL_NS_FIELDS = [
    "domain",
    "nameserver1",
    "nameserver2",
    "registrar",
    "registrar_name",
    "user",
    "ns_manual_reason",
    "ns_manual_reason_text",
    "next_step",
]
MANUAL_NS_NEXT_STEP = (
    "到注册商控制台把 NS 改为本行 nameserver1/nameserver2，移除旧 NS；"
    "传播并核对后运行 activation --trigger-check，激活后补配邮箱转发"
)


def manual_ns_todo_path(result_csv: str | Path) -> Path:
    """手动 NS 待办文件与结果 CSV 同目录，按结果文件名派生。"""
    result = Path(result_csv).expanduser()
    return result.with_name(f"{result.stem}-manual-ns.csv")


def write_result_csv(path: str | Path, states: Sequence[ZoneState]) -> Path:
    output = Path(path).expanduser()
    if output.parent and str(output.parent) not in ("", "."):
        output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=RESULT_FIELDS, lineterminator="\n")
        writer.writeheader()
        for state in states:
            writer.writerow(state.as_csv())
    return output


def write_manual_ns_todo(
    result_csv: str | Path,
    states: Sequence[ZoneState],
) -> tuple[Path, int]:
    """写出 ``ns_action=manual`` 的待办 CSV，返回路径与行数。"""
    output = manual_ns_todo_path(result_csv)
    manual = [state for state in states if state.ns_action == "manual"]
    with output.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(
            handle, fieldnames=MANUAL_NS_FIELDS, lineterminator="\n"
        )
        writer.writeheader()
        for state in manual:
            reason = state.ns_manual_reason
            writer.writerow(
                {
                    "domain": state.domain,
                    "nameserver1": state.nameservers[0],
                    "nameserver2": state.nameservers[1],
                    "registrar": state.registrar_hint,
                    "registrar_name": registrar_display_name(state.registrar_hint),
                    "user": state.user,
                    "ns_manual_reason": reason,
                    "ns_manual_reason_text": manual_reason_text(reason),
                    "next_step": MANUAL_NS_NEXT_STEP,
                }
            )
    return output, len(manual)
