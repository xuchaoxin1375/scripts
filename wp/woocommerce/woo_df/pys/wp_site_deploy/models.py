"""部署流程中的数据结构。

这些对象只保存运行时状态，不包含凭据；结果 CSV 也基于它们生成。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field


@dataclass
class DomainRow:
    """统一建站表中的一行。

    默认英文表头字段为 ``domain``、``registrar``、``cf_account``、``user``、
    ``template``、``title``、``remove_mall``、``server`` 与 ``reverse_server``
    （兼容中文表头别名）。

    ``ip`` 保存线上部署使用的后端目标 IP（服务器列解析后的值），
    ``resolved_server`` 保存该行所属服务器在 ``server_config.json`` 中的规范名称，
    ``reverse_ip`` 保存该行 Cloudflare 入口目标 IP（反代服务器列解析后的值），
    ``raw`` 保留主表原始行文本；``has_server_column`` 与
    ``has_reverse_server_column`` 标记主表是否包含对应列。
    """

    domain: str
    user: str = ""
    template: str = ""
    ip: str = ""
    raw: str = ""
    registrar: str = ""
    registrar_account: str = ""
    email_prefixes: str = ""
    email_prefixes_explicit: bool = False
    title: str = ""
    remove_mall: bool = False
    server: str = ""
    resolved_server: str = ""
    has_server_column: bool = False
    cf_account: str = ""
    reverse_server: str = ""
    reverse_ip: str = ""
    has_reverse_server_column: bool = False


@dataclass
class ServerInfo:
    name: str
    ip: str
    reverse_ip: str
    ssh_user: str = "root"
    ssh_port: int = 22
    bt_panel: str = ""
    bt_key: str = ""


@dataclass
class ServerGroup:
    """按服务器聚合的主表行；组顺序按服务器在主表中首次出现的顺序。"""

    server: ServerInfo
    rows: list[DomainRow] = field(default_factory=list)


@dataclass
class VpsInfo:
    name: str
    ips: list[str]
    ssh_user: str = "root"
    ssh_port: int = 22
    nginx_prefix: str = ""


@dataclass
class ReverseTarget:
    """解析后的 Cloudflare 入口目标；同一目标 IP 的行聚合为一组。

    ``is_direct`` 为真表示基础方案（反代服务器就是后端服务器自身）：
    Cloudflare DNS 直接指向后端 IP，不生成、不上传 routes.map。
    """

    ip: str
    vps: VpsInfo | None = None
    rows: list[DomainRow] = field(default_factory=list)
    is_direct: bool = False


@dataclass
class ZoneState:
    """单个域名的跨阶段状态。"""

    domain: str
    user: str = ""
    server: str = ""
    zone_id: str = ""
    zone_action: str = "skipped"
    zone_status: str = ""
    nameservers: tuple[str, str] = ("", "")
    dns_status: str = "skipped"
    ns_action: str = "skipped"
    ns_provider: str = ""
    ns_manual_reason: str = ""
    dnssec_action: str = "skipped"
    dnssec_provider: str = ""
    dnssec_status: str = ""
    bt_status: str = "skipped"
    activation: str = "skipped"
    provision: dict[str, str] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    registrar_hint: str = ""
    registrar_account: str = ""
    email_prefixes: str = ""
    email_prefixes_explicit: bool = False
    cf_account: str = ""
    ledger_skipped: list[str] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @property
    def nameservers_ready(self) -> bool:
        return bool(self.nameservers[0] and self.nameservers[1])

    def mark_ledger_skipped(self, stage: str) -> None:
        """标记该阶段由部署记录跳过（结果 CSV 的 ledger_skipped 列）。"""
        if stage and stage not in self.ledger_skipped:
            self.ledger_skipped.append(stage)

    def is_ledger_skipped(self, stage: str) -> bool:
        return stage in self.ledger_skipped

    def add_error(self, message: str) -> None:
        """线程安全地追加一条去重错误。"""
        text = str(message).strip()
        if not text:
            return
        with self._lock:
            if text not in self.errors:
                self.errors.append(text)

    def error_text(self) -> str:
        with self._lock:
            return "; ".join(self.errors)

    def as_csv(self) -> dict[str, str]:
        provision = self.provision
        return {
            "domain": self.domain,
            "user": self.user,
            "registrar": self.registrar_hint,
            "cf_account": self.cf_account,
            "zone_id": self.zone_id,
            "zone_action": self.zone_action,
            "zone_status": self.zone_status,
            "nameserver1": self.nameservers[0],
            "nameserver2": self.nameservers[1],
            "dns_status": self.dns_status,
            "ns_action": self.ns_action,
            "ns_provider": self.ns_provider,
            "ns_manual_reason": self.ns_manual_reason,
            "dnssec_action": self.dnssec_action,
            "dnssec_provider": self.dnssec_provider,
            "dnssec_status": self.dnssec_status,
            "provision_activation": provision.get("activation", ""),
            "provision_dns": provision.get("record_status", ""),
            "provision_email": provision.get("email_status", ""),
            "provision_email_mode": provision.get("email_mode", ""),
            "provision_email_prefixes": provision.get("email_prefixes", ""),
            "provision_ssl": provision.get("ssl_status", ""),
            "provision_security": provision.get("security_status", ""),
            "provision_error": provision.get("error", ""),
            "bt_status": self.bt_status,
            "activation": self.activation,
            "errors": self.error_text(),
            "ledger_skipped": ";".join(self.ledger_skipped),
            "server": self.server,
        }
