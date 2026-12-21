"""部署流程中的数据结构。

这些对象只保存运行时状态，不包含凭据；结果 CSV 也基于它们生成。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field


@dataclass
class DomainRow:
    """域名表中的一行。

    旧 ``table.conf`` 约定（与现有 PowerShell 流程一致）：
    - 第一列：域名或 URL；
    - 第二列：申请人/人员；
    - 第三列：模板代号（线上部署不使用）；
    - 最后一列若包含 IP（如 ``4(192.0.2.10)``），用于 routes.map；
      否则 routes.map 回退到反代服务器 IP。

    CSV 输入使用带表头的列：``domain``、``user``、``template``、
    ``backend_ip``、``notes``；其中 ``backend_ip`` 对应 ``ip`` 字段。

    统一中文主表另外提供 ``registrar``、``title``、``remove_mall`` 与
    ``server``；``server`` 是服务器列原始值，``ip`` 保留反代后端目标。
    """

    domain: str
    user: str = ""
    template: str = ""
    ip: str = ""
    raw: str = ""
    registrar: str = ""
    title: str = ""
    remove_mall: bool = False
    server: str = ""
    unified: bool = False
    has_server_column: bool = False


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
class VpsInfo:
    name: str
    ips: list[str]
    ssh_user: str = "root"
    ssh_port: int = 22
    nginx_prefix: str = ""


@dataclass
class ZoneState:
    """单个域名的跨阶段状态。"""

    domain: str
    user: str = ""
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
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @property
    def nameservers_ready(self) -> bool:
        return bool(self.nameservers[0] and self.nameservers[1])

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
            "provision_ssl": provision.get("ssl_status", ""),
            "provision_security": provision.get("security_status", ""),
            "provision_error": provision.get("error", ""),
            "bt_status": self.bt_status,
            "activation": self.activation,
            "errors": self.error_text(),
        }
