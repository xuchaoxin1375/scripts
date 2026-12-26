"""统一建站表解析、routes.map 与结果文件输出。

输入只接受统一建站主表（CSV/TSV，默认英文表头并兼容中文别名，列顺序与多余列
不影响读取）；旧无表头 table.conf 直接报错拒绝。旧格式检测仅用于给出明确错误
信息，不提供无表头旧格式解析。
"""

from __future__ import annotations

import csv
import io
import ipaddress
import re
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
from .text_codec import TextDecodeError, decode_text_bytes, encoding_warning

if TYPE_CHECKING:
    from .site_table import SiteTableConfig

_LABEL_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def normalize_domain_full(value: object) -> str:
    """把 URL/域名归一化为完整主机名。

    去掉协议、路径、端口、末尾点、``www.`` 与 ``*.`` 前缀，保留完整后缀，
    例如 ``https://www.example.co.uk/path`` 会得到 ``example.co.uk``。
    非法域名返回空字符串。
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
        text = text.split(",", 1)[0].split(";", 1)[0]
        text = text.split(None, 1)[0]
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
    if len(labels) < 2 or any(not _LABEL_PATTERN.fullmatch(label) for label in labels):
        return ""
    return host


def parse_domain_table(
    source: str | Path,
    *,
    table_config: str | Path | SiteTableConfig | None = None,
) -> tuple[list[DomainRow], list[str]]:
    """解析统一建站主表；返回去重后的行与警告列表。

    主表默认使用英文表头并兼容中文别名（CSV/TSV）；列顺序与多余列不影响读取，
    未识别列与空表头列会给出警告；旧无表头 table.conf 会直接抛出 ConfigError。
    """
    # 注：表头别名、分隔符与逐行校验实现位于 site_table.py。
    candidate = Path(str(source)).expanduser()
    if not candidate.exists() or not candidate.is_file():
        raise ConfigError(f"域名表不存在：{candidate}")
    from .site_table import parse_site_table_file

    return parse_site_table_file(candidate, config=table_config)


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

    支持 UTF-8（可带 BOM）、UTF-16/UTF-32（带 BOM）与 GB18030（兼容
    GB2312/GBK）编码；非 UTF-8 回退时给出警告。返回 ``(states, warnings)``；
    缺少必需列、重复/非法域名、字段数多于表头时抛出 ``ConfigError``。
    NS 不完整的行会输出警告并跳过。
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
        decoded = decode_text_bytes(path.read_bytes())
    except OSError as exc:
        raise ConfigError(f"读取 NS 表失败：{path}（{exc}）") from exc
    except TextDecodeError as exc:
        raise ConfigError(f"NS 表编码无法识别：{path}；{exc}") from exc
    warning = encoding_warning(
        path, decoded, hint="建议在 Excel 中另存为 CSV UTF-8"
    )
    if warning:
        warnings.append(warning)

    try:
        reader = csv.reader(io.StringIO(decoded.text), strict=True)
        for raw_row in reader:
            line_no = reader.line_num
            if not any(str(cell).strip() for cell in raw_row):
                continue
            if header is None:
                header = [str(cell).strip().lower() for cell in raw_row]
                if not any(header):
                    raise ConfigError(f"{path} 第 {line_no} 行表头为空。")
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
                    str(raw_row[index]).strip() if index < len(raw_row) else ""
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
    *,
    merge_existing: bool = True,
) -> tuple[int, list[str]]:
    """写 ``domain,nameserver1,nameserver2``；只写两条 NS 都完整的域名。

    默认合并已有 NS 表：同域名行用本次状态更新，其它域名行保留，便于分批
    部署时不丢失之前批次的 NS 记录。``merge_existing=False`` 时仅覆盖写入
    本次状态。无法读取的已有文件按不存在处理并覆盖写入。
    """
    output = Path(path).expanduser()
    if output.parent and str(output.parent) not in ("", "."):
        output.parent.mkdir(parents=True, exist_ok=True)
    merged: dict[str, tuple[str, str, str]] = {}
    if merge_existing and output.exists():
        try:
            existing_states, _ = read_nameservers_csv(output)
        except Exception:  # noqa: BLE001 - 已有文件不可读时按新建输出覆盖
            existing_states = []
        for existing in existing_states:
            key = existing.domain.strip().lower()
            if key and existing.nameservers_ready:
                merged[key] = (
                    existing.domain.strip(),
                    existing.nameservers[0],
                    existing.nameservers[1],
                )
    complete = [state for state in states if state.nameservers_ready]
    for state in complete:
        key = state.domain.strip().lower()
        if key:
            merged[key] = (
                state.domain.strip(),
                state.nameservers[0],
                state.nameservers[1],
            )
    with output.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["domain", "nameserver1", "nameserver2"],
            lineterminator="\n",
        )
        writer.writeheader()
        for domain, ns1, ns2 in merged.values():
            writer.writerow(
                {
                    "domain": domain,
                    "nameserver1": ns1,
                    "nameserver2": ns2,
                }
            )
    missing = [state.domain for state in states if not state.nameservers_ready]
    return len(merged), missing


RESULT_FIELDS = [
    "domain",
    "user",
    "registrar",
    "cf_account",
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
    "provision_email_mode",
    "provision_email_prefixes",
    "provision_ssl",
    "provision_security",
    "provision_error",
    "bt_status",
    "activation",
    "errors",
    "ledger_skipped",
    "server",
]

MANUAL_NS_FIELDS = [
    "domain",
    "nameserver1",
    "nameserver2",
    "registrar",
    "registrar_name",
    "cf_account",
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
                    "cf_account": state.cf_account,
                    "user": state.user,
                    "ns_manual_reason": reason,
                    "ns_manual_reason_text": manual_reason_text(reason),
                    "next_step": MANUAL_NS_NEXT_STEP,
                }
            )
    return output, len(manual)
