"""部署选项（由 CLI 构造，pipeline 只消费）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .php_version import DEFAULT_PHP_VERSION


@dataclass
class DeployOptions:
    server_name: str
    cf_account: str
    table: Path
    ns_table: Path
    routes_map: Path
    server_config: Path
    offset: int = 0
    limit: int = 0
    cf_config: Path | None = None
    cf_defaults: Path | None = None
    spaceship_config: Path | None = None
    registrar_configs: dict[str, str] = field(default_factory=dict)
    registrar_accounts: dict[str, str] = field(default_factory=dict)
    registrar_proxies: dict[str, str] = field(default_factory=dict)
    team_json: Path | None = None
    sites_home: str = "/www/wwwroot"
    remote_site_table: str = "/www/site_table.conf"
    php_version: str = DEFAULT_PHP_VERSION
    scheme: str = "auto"
    reverse_mode: str = "tenants"
    admin_id: str = ""
    reverse_nginx_conf_dir: str = ""
    record_type: str = "auto"
    proxied: bool = True
    ttl: int = 1
    include_wildcard: bool = False
    ssl_mode: str = ""
    forward_email: str = ""
    forward_email_fallback: str = ""
    default_email_prefixes: str = ""
    security: bool | None = None
    optimize: bool | None = None
    workers: int = 5
    cf_workers: int = 5
    ss_workers: int = 5
    bt_workers: int = 5
    bt_interval: float = 0.5
    activation_workers: int = 5
    cf_rate_interval: float = 0.5
    retry_gap: float = 30.0
    max_retries: int = 20
    wait_basic: float = 0.0
    progress_interval: float = 2.0
    wait_log_interval: float = 10.0
    trigger_check: bool = False
    local_debug: bool = False
    no_preflight: bool = False
    no_wait: bool = False
    force_nginx: bool = False
    one_by_one: bool = False
    skip_routes: bool = False
    skip_cf: bool = False
    skip_ns: bool = False
    allow_dnssec_risk: bool = False
    skip_provision: bool = False
    skip_bt: bool = False
    skip_nginx: bool = False
    skip_activation: bool = False
    verbose: bool = False
    quiet: bool = False
    log_file: str = ""
    result_csv: Path | None = None
    deploy_ledger: bool = True
    ledger_path: Path | None = None
    force_stages: set[str] = field(default_factory=set)
    metadata: dict[str, str] = field(default_factory=dict)
    table_config: Path | None = None
