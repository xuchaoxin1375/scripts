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
from collections.abc import Iterable, Sequence
from pathlib import Path
from urllib.parse import urlsplit

from .errors import ConfigError
from .models import DomainRow, ZoneState

_IPV4_PATTERN = re.compile(
    r"(?<![0-9A-Fa-f:.])((?:25[0-5]|2[0-4]\d|[01]?\d\d?)"
    r"(?:\.(?:25[0-5]|2[0-4]\d|[01]?\d\d?)){3})(?![0-9.])"
)
_PAREN_PATTERN = re.compile(r"\(([^()]*)\)")
_SPLIT_PATTERN = re.compile(r"[\s,;]+")
_HOST_PART_PATTERN = re.compile(r"^[a-z0-9][a-z0-9.-]*$", re.IGNORECASE)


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


def parse_domain_table(source: str | Path) -> tuple[list[DomainRow], list[str]]:
    """解析域名表；返回去重后的行与警告列表。"""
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
    "zone_id",
    "zone_action",
    "zone_status",
    "nameserver1",
    "nameserver2",
    "dns_status",
    "ns_action",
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
