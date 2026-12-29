"""部署编排。

阶段顺序（与现有 PowerShell 流程对齐，并修正两处明显问题）：

1. 读取配置/域名表，按反代目标生成本地 routes.map；
2. 预检 SSH、宝塔、API 域名商配置；
3. 读取 CF 现有 zone（同时验证凭据）；
4. 后台上传/合并各独立反代的 routes.map；
5. 并发创建缺失 zone 并按行补齐 DNS；
6. 写 domains_nameservers.csv；
7. 并发执行 API 域名商 NS 更新、CF provision、宝塔建站；
8. 上传站点表并维护目标机 nginx vhost；
9. 轮询 CF 激活状态；
10. 写结果 CSV 与汇总。

PowerShell 版本在激活循环里只对未激活域名重复查询，且 `-WaitTimeBasic`
实际没有等待；Python 版本按总预算/轮询间隔显式等待，并输出每轮进度。
"""

from __future__ import annotations

import tempfile
import threading
import time
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any

from . import config as config_loader
from . import ledger as ledger_module
from . import report, tables
from .errors import ConfigError, DeployError, PreflightError
from .exit_codes import EXIT_ACTIVATION_TIMEOUT, EXIT_FAILED, EXIT_INTERRUPTED
from .logging_utils import StageLogger
from .models import DomainRow, ReverseTarget, ServerInfo, ZoneState
from .options import DeployOptions
from .paths import default_ledger_path
from .php_version import format_php_version
from .registrars import engine as registrar_engine
from .registrars.base import RegistrarConfigError
from .registrars.labels import registrar_display_name
from .registrars.options import specs_from_options
from .registrars.registry import build_providers, close_providers
from .remote import SshTarget, check_ssh, require_command
from .stages import activation, bt, cloudflare, nginx, routes


def split_activation_targets(
    states: list[ZoneState],
) -> tuple[list[ZoneState], list[ZoneState]]:
    """区分可等待激活的域名与因 NS 失败无需等待的域名。"""
    wait: list[ZoneState] = []
    skipped: list[ZoneState] = []
    for state in states:
        if state.zone_id and state.ns_action in {"error", "blocked"}:
            state.activation = f"skipped:ns-{state.ns_action}"
            skipped.append(state)
        else:
            wait.append(state)
    return wait, skipped


def reconcile_active_ns_states(states: list[ZoneState]) -> list[ZoneState]:
    """zone 已激活时把此前写入后回读未确认的 NS 视为已生效。

    Cloudflare zone 进入 ``active`` 说明注册商侧 NS 已指向分配的
    名称服务器，可补记 NS 成功并清除 ``unverified`` 错误，避免后续
    重跑仍显示未确认。
    """
    reconciled: list[ZoneState] = []
    for state in states:
        if (
            state.activation == "active"
            and state.ns_action == "unverified"
            and state.nameservers_ready
        ):
            state.ns_action = "updated"
            state.errors[:] = [
                item for item in state.errors if not item.startswith("ns:")
            ]
            reconciled.append(state)
    return reconciled


class Deployment:
    def __init__(self, options: DeployOptions, logger: Any):
        self.options = options
        self.logger = logger
        self.main = StageLogger(logger, "MAIN")
        self.stop_event = threading.Event()
        self.started = time.monotonic()
        self.rows: list[DomainRow] = []
        self.states: list[ZoneState] = []
        self.stage_errors: dict[str, str] = {}
        self.activation_timeout = False
        self.server: ServerInfo | None = None
        self.reverse_targets: list[ReverseTarget] = []
        self.team_mapping: dict[str, str] = {}
        self.server_config: dict[str, Any] = {}
        self.cf_context: cloudflare.CloudflareContext | None = None
        self.bt_client: Any = None
        self.registrar_providers: list[Any] | None = None
        self.local_maps: list[routes.LocalRouteMap] = []
        self.ns_count = 0
        self.routes_thread: threading.Thread | None = None
        self.result_csv: Path | None = None
        self.manual_ns_csv: Path | None = None
        self.reported = False
        self.ledger: ledger_module.DeployLedger | None = None
        self.cf_config_obj: cloudflare.CloudflareConfig | None = None
        self.provision_settings: cloudflare.ProvisionSettings | None = None
        self.cf_account_names: dict[str, str] = {}
        self.cf_accounts: dict[str, dict[str, Any]] = {}
        self.cf_prefilled: dict[str, ZoneState] = {}
        self.prefill_provision_evidence: dict[str, dict[str, Any]] = {}
        self.prefill_activation_evidence: dict[str, dict[str, Any]] = {}
        self.ns_skip_evidence: dict[str, dict[str, Any]] = {}
        self.bt_skip_evidence: dict[str, dict[str, Any]] = {}
        self.routes_skip_keys: set[str] = set()
        self.routes_params_map: dict[str, dict[str, Any]] = {}
        self.nginx_skip = False
        self.nginx_key = ""
        self.nginx_params: dict[str, Any] = {}
        self.ledger_skip_counts: Counter[str] = Counter()
        self.rows_by_domain: dict[str, DomainRow] = {}

    # ------------------------------------------------------------------ 入口
    def run(self) -> int:
        try:
            try:
                return self._run()
            except KeyboardInterrupt:
                self.stop_event.set()
                self.main.warning("收到 Ctrl+C，已停止；已完成的远端写入保留")
                self._finish_report()
                return EXIT_INTERRUPTED
            except DeployError as exc:
                self.main.error("%s", exc)
                self._finish_report()
                return EXIT_FAILED
            except Exception as exc:  # noqa: BLE001 - CLI 顶层统一兜底
                self.main.exception("部署失败：%s", exc)
                self._finish_report()
                return EXIT_FAILED
        finally:
            if self.ledger is not None:
                self.ledger.flush()

    def _run(self) -> int:
        self.main.info("Deploy-WpSitesOnline Python 开始")
        self._load_local()
        self._prepare_local_map()
        self._init_ledger()
        self._plan_ledger_skips()

        if self.options.local_debug:
            self._print_plan()
            return 0

        self._validate_full_run()
        self._preflight()
        self._run_cloudflare()
        if not self.options.skip_cf and self.cf_context is None:
            self.main.error("Cloudflare 准备阶段失败，中止后续写入阶段")
            self._finish_report()
            return 1
        self._write_ns_table()
        self._run_parallel_stages()
        self._join_routes()
        self._run_nginx()
        self._run_activation()
        self._backfill_email()
        self._finish_report()
        return self._exit_code()

    # -------------------------------------------------------------- 本地准备
    def _load_local(self) -> None:
        self.server_config = config_loader.load_server_config(
            self.options.server_config, label="服务器配置文件"
        )
        parsed_rows, warnings = tables.parse_domain_table(
            self.options.table,
            table_config=self.options.table_config,
        )
        for message in warnings:
            self.main.warning(message)
        self.server = config_loader.resolve_site_server(
            parsed_rows, self.server_config, self.options.server_name
        )
        self.options.server_name = self.server.name
        offset = max(0, int(self.options.offset))
        limit = max(0, int(self.options.limit))
        if offset or limit:
            selected = parsed_rows[offset:]
            if limit:
                selected = selected[:limit]
            if not selected:
                raise ConfigError(
                    f"--offset={offset}、--limit={limit} 未选中任何域名"
                    f"（共解析 {len(parsed_rows)} 个）。"
                )
            self.rows = selected
            self.main.info(
                "域名表=%s，解析=%d，offset=%d，limit=%d，本次处理=%d",
                self.options.table,
                len(parsed_rows),
                offset,
                limit,
                len(self.rows),
            )
        else:
            self.rows = parsed_rows
            self.main.info("域名表=%s，目标域名=%d", self.options.table, len(self.rows))
        self.reverse_targets = config_loader.resolve_reverse_targets(
            self.rows, self.server, self.server_config
        )
        self.rows_by_domain = {row.domain: row for row in self.rows}
        self.team_mapping = config_loader.load_team_mapping(self.options.team_json)
        self.main.info(
            "服务器=%s，部署 IP=%s，默认反代 IP=%s",
            self.server.name,
            self.server.ip,
            self.server.reverse_ip,
        )
        self.main.info(
            "反代目标：%s",
            config_loader.format_reverse_targets(self.reverse_targets),
        )
        for target in self.reverse_targets:
            if target.is_direct:
                continue
            if target.vps is None:
                if self.options.skip_routes:
                    self.main.info(
                        "反代 IP %s 未匹配独立反代 vps.vps_set；已按 --skip-routes "
                        "跳过 routes.map",
                        target.ip,
                    )
                else:
                    self.main.warning(
                        "反代 IP %s 未出现在 vps.vps_set 中；若该批应直连后端，"
                        "请在 reverse_server（反代服务器）列填写与 server（服务器）相同的取值，"
                        "或将服务器 ip_reverse 设为自身 IP；若需独立反代请配置 "
                        "vps.vps_set，或用 --reverse-nginx-conf-dir 指定。",
                        target.ip,
                    )
            else:
                self.main.info(
                    "反代 VPS=%s（IP=%s），nginx.prefix=%s",
                    target.vps.name,
                    target.ip,
                    target.vps.nginx_prefix or "(空)",
                )

    def _prepare_local_map(self) -> None:
        routes_config = self._routes_config(skip_upload=True)
        self.local_maps = routes.write_local_maps(
            targets=self.reverse_targets,
            config=routes_config,
            logger=StageLogger(self.logger, "ROUTES"),
        )

    def _print_plan(self) -> None:
        self.main.info("========== [LocalDebug] 本地计划 ==========")
        self.main.info(
            "反代模式：%s",
            config_loader.format_reverse_targets(self.reverse_targets),
        )
        if not self.local_maps:
            self.main.info("本地 routes.map：无需生成（全部域名为基础方案）")
        for local_map in self.local_maps:
            self.main.info(
                "本地 routes.map：%s（反代 %s，%d 行）",
                local_map.path,
                routes.target_label(local_map.target),
                len(local_map.lines),
            )
        if self.options.skip_routes:
            self.main.info("远端 routes.map：已按 --skip-routes 跳过")
        elif not self.local_maps:
            self.main.info("远端 routes.map：无需更新（全部域名为基础方案）")
        else:
            routes_config = self._routes_config(skip_upload=False)
            for local_map in self.local_maps:
                try:
                    remote_map = routes.resolve_remote_map_path(
                        target=local_map.target, config=routes_config
                    )
                    self.main.info(
                        "远端 routes.map（反代 %s）：%s",
                        routes.target_label(local_map.target),
                        remote_map,
                    )
                except ConfigError as exc:
                    self.main.warning(
                        "远端 routes.map 路径未解析（反代 %s）：%s",
                        routes.target_label(local_map.target),
                        exc,
                    )
        self.main.info(
            "CF 账号默认=%s，配置=%s",
            self.options.cf_account or "(未设置，按主表 CF账号 列)",
            self.options.cf_config or "(未指定)",
        )
        cf_account_counts = Counter(
            row.cf_account or "(未指定)" for row in self.rows
        )
        if any(row.cf_account for row in self.rows):
            self.main.info(
                "主表 CF账号 分配：%s",
                "、".join(
                    f"{name}={count}"
                    for name, count in sorted(cf_account_counts.items())
                ),
            )
        registrar_configs = dict(self.options.registrar_configs)
        if self.options.spaceship_config is not None:
            registrar_configs.setdefault(
                "spaceship", str(self.options.spaceship_config)
            )
        self.main.info(
            "API 域名商配置：%s",
            "；".join(f"{name}={path}" for name, path in registrar_configs.items())
            or "(无；NS 将全部按手动处理)",
        )
        self.main.info(
            "并发：全局=%d，CF=%d，NS=%d，宝塔=%d，激活=%d",
            self.options.workers,
            self.options.cf_workers,
            self.options.ss_workers,
            self.options.bt_workers,
            self.options.activation_workers,
        )
        self.main.info(
            "跳过：routes=%s cf=%s ns=%s provision=%s bt=%s nginx=%s activation=%s",
            self.options.skip_routes,
            self.options.skip_cf,
            self.options.skip_ns,
            self.options.skip_provision,
            self.options.skip_bt,
            self.options.skip_nginx,
            self.options.skip_activation,
        )
        self.main.info(
            "CF provision 显式参数：ssl_mode=%s，forward_email=%s，security=%s，optimize=%s；"
            "DNS 记录名=%s；宝塔 PHP=%s；宝塔间隔=%.2fs；批量进度=%.1fs；等待心跳=%.1fs",
            self.options.ssl_mode or "(取配置)",
            self.options.forward_email
            or (
                self.options.forward_email_fallback
                or "按账号注册邮箱/账号配置"
            ),
            self.options.security,
            self.options.optimize,
            "@,www,*" if self.options.include_wildcard else "@,www",
            format_php_version(self.options.php_version),
            self.options.bt_interval,
            self.options.progress_interval,
            self.options.wait_log_interval,
        )
        if self.ledger is None:
            self.main.info("部署记录：已禁用")
        else:
            self.main.info("部署记录：%s", self.ledger.path)
            self.main.info("部署记录本地预判跳过：%s", self._ledger_skip_text())
        for local_map in self.local_maps:
            for line in local_map.lines[:5]:
                self.main.info(
                    "  routes.map[%s]: %s",
                    routes.target_label(local_map.target),
                    line,
                )
        self.main.info("==========================================")

    def _validate_full_run(self) -> None:
        if self.options.skip_cf:
            if not self.options.skip_ns:
                self.main.warning("skip-cf 已生效，自动跳过 API 域名商 NS 更新")
                self.options.skip_ns = True
            if not self.options.skip_provision:
                self.main.warning("skip-cf 已生效，自动跳过 CF provision")
                self.options.skip_provision = True
            if not self.options.skip_activation:
                self.main.warning("skip-cf 已生效，自动跳过激活等待")
                self.options.skip_activation = True
        if not self.options.skip_cf and self.options.cf_config is None:
            raise ConfigError("执行 Cloudflare 阶段需要 --cf-config 或默认配置文件。")
        if not self.options.skip_routes and self._independent_targets():
            if self.options.reverse_mode == "tenants" and not self.options.admin_id:
                raise ConfigError(
                    "reverse_mode=tenants 需要管理员 ID；请设置 SERVER_ADMIN_ID "
                    "或用 --admin-id 指定。"
                )
            routes.validate_route_targets(
                targets=self.reverse_targets,
                config=self._routes_config(skip_upload=False),
            )
        self._validate_ip_and_record_type()
        if (
            self.options.skip_routes
            and self.options.skip_cf
            and self.options.skip_bt
            and self.options.skip_nginx
            and self.options.skip_activation
        ):
            raise ConfigError("所有阶段都被跳过，没有可执行的工作。")

    def _validate_ip_and_record_type(self) -> None:
        config_loader.validate_reverse_record_types(
            self.reverse_targets, self.options.record_type
        )

    def _preflight(self) -> None:
        pending_route_targets = [
            local_map.target
            for local_map in self.local_maps
            if f"routes:{local_map.target.ip}" not in self.routes_skip_keys
        ]
        need_routes = not self.options.skip_routes and bool(pending_route_targets)
        need_nginx = not self.options.skip_nginx and not self.nginx_skip
        if need_routes or need_nginx:
            require_command("ssh")
            require_command("scp")
        if self.options.no_preflight:
            self.main.warning("已按 --no-preflight 跳过 SSH 连通性预检")
        else:
            if need_nginx and self.server is not None:
                target = self._ssh_target(self.server)
                self.main.info("SSH 预检：%s", target.label)
                check_ssh(target, StageLogger(self.logger, "PREFLIGHT"))
            if need_routes:
                for target in pending_route_targets:
                    reverse_target = self._routes_ssh_target(target)
                    self.main.info(
                        "SSH 预检（反代 %s）：%s",
                        routes.target_label(target),
                        reverse_target.label,
                    )
                    check_ssh(
                        reverse_target, StageLogger(self.logger, "PREFLIGHT")
                    )

        # 宝塔和 API 域名商客户端只做只读连接/配置检查，尽量在写入前暴露配置问题。
        need_bt = (
            not self.options.skip_bt
            and self.server is not None
            and len(self.bt_skip_evidence) < len(self.rows)
        )
        if need_bt:
            assert self.server is not None
            bt_config = bt.BtConfig(
                server=self.server,
                sites_home=self.options.sites_home,
                workers=self.options.bt_workers,
                interval=self.options.bt_interval,
                progress_interval=self.options.progress_interval,
                team_mapping=self.team_mapping,
                php_version=self.options.php_version,
            )
            try:
                self.bt_client = bt.make_client(bt_config)
                check_connection = getattr(self.bt_client, "check_connection", None)
                if callable(check_connection):
                    check_connection()
            except Exception as exc:
                raise PreflightError(
                    f"宝塔预检失败（{self.server.name}）：{exc}"
                ) from exc
        need_ns = (
            not self.options.skip_ns
            and len(self.ns_skip_evidence) < len(self.rows)
        )
        if need_ns:
            try:
                self.registrar_providers = self._build_registrar_providers()
            except Exception as exc:
                raise PreflightError(f"域名商预检失败：{exc}") from exc
            if not self.registrar_providers:
                registrar_counts = ", ".join(
                    f"{registrar_display_name(name)}={count}"
                    for name, count in Counter(
                        row.registrar for row in self.rows if row.registrar
                    ).most_common()
                )
                table_hint = (
                    f"本表注册商：{registrar_counts}。" if registrar_counts else ""
                )
                raise ConfigError(
                    "执行 NS 更新需要可自动发现的 API 域名商配置（如 "
                    "domain_accounts 下的 hostiginer.csv/spaceship.csv/openprovider.csv/"
                    "namesilo.csv/ultahost.csv）或 --registrar-config；"
                    f"{table_hint}"
                    "若表中注册商均未接入 API 适配器，请加 --skip-ns 后重试，"
                    "或改用 wp_site_stage.py ns --ns-table ... --table ... "
                    "生成带手动原因与待办清单的 manual 结果。"
                )

    # ------------------------------------------------------------ 部署记录
    def _init_ledger(self) -> None:
        if not self.options.deploy_ledger:
            self.main.info("部署记录：已禁用（--no-deploy-ledger）")
            return
        path = self.options.ledger_path or default_ledger_path(self.options.table)
        self.ledger = ledger_module.DeployLedger(
            path,
            enabled=True,
            force_stages=self.options.force_stages,
            logger=StageLogger(self.logger, "LEDGER"),
        )
        self.main.info("部署记录：%s", path)
        if self.options.force_stages:
            self.main.info(
                "强制重跑阶段：%s",
                "、".join(sorted(self.options.force_stages)),
            )

    def _cf_params_for_row(
        self, row: DomainRow, cf_account: str | None = None
    ) -> dict[str, Any]:
        account = (
            cf_account
            or self.cf_account_names.get(row.domain)
            or row.cf_account
            or self.options.cf_account
        )
        return ledger_module.cf_params(
            cf_account=account,
            backend_ip=self.server.ip if self.server else row.ip,
            reverse_ip=row.reverse_ip or (
                self.server.reverse_ip if self.server else row.ip
            ),
            record_type=self.options.record_type,
            include_wildcard=self.options.include_wildcard,
            proxied=self.options.proxied,
            ttl=self.options.ttl,
        )

    def _load_cf_account_names(self) -> None:
        if self.options.skip_cf or self.options.cf_config is None:
            return
        try:
            cf_config = cloudflare.provision_config_from_options(self.options)
            self.cf_config_obj = cf_config
            self.provision_settings = cloudflare.resolve_provision_settings(cf_config)
            accounts = cloudflare.load_accounts(cf_config.config_path)
            plan = cloudflare.plan_row_accounts(
                self.rows, accounts, cf_config.account_selector
            )
            self.cf_account_names = {
                domain: cloudflare.account_display_name(account)
                for domain, account in plan.accounts_by_domain.items()
            }
            self.cf_accounts = {
                cloudflare.account_display_name(account): account
                for account in accounts
            }
        except ConfigError as exc:
            if self.options.local_debug:
                self.main.warning("部署记录预解析 CF 账号失败：%s", exc)
                self.cf_account_names = {}
            else:
                raise

    def _routes_identity(
        self, local_map: routes.LocalRouteMap
    ) -> tuple[str, dict[str, Any]] | None:
        routes_config = self._routes_config(skip_upload=False)
        try:
            remote_map = routes.resolve_remote_map_path(
                target=local_map.target, config=routes_config
            )
        except ConfigError:
            return None
        params = ledger_module.routes_params(
            target_ip=local_map.target.ip,
            lines=local_map.lines,
            scheme=self.options.scheme,
            reverse_mode=self.options.reverse_mode,
            admin_id=self.options.admin_id,
            remote_map=remote_map,
        )
        return f"routes:{local_map.target.ip}", params

    def _plan_ledger_skips(self) -> None:
        if self.ledger is None:
            return
        domains = [row.domain for row in self.rows]
        if self.ledger.has_any_entry(domains, "cf"):
            self._load_cf_account_names()

        if self.cf_account_names:
            for row in self.rows:
                params = self._cf_params_for_row(row)
                evidence = self.ledger.get_success(row.domain, "cf", params)
                if evidence is None or not ledger_module.cf_evidence_ok(
                    evidence, params
                ):
                    continue
                state = ZoneState(
                    domain=row.domain,
                    user=row.user,
                    registrar_hint=row.registrar,
                    registrar_account=row.registrar_account,
                    email_prefixes=row.email_prefixes,
                    email_prefixes_explicit=row.email_prefixes_explicit,
                    cf_account=self.cf_account_names[row.domain],
                )
                if ledger_module.hydrate_cf_state(state, evidence):
                    self.cf_prefilled[row.domain] = state
                    self.ledger_skip_counts["cf"] += 1

        for row in self.rows:
            prefilled = self.cf_prefilled.get(row.domain)
            if prefilled is None or not prefilled.zone_id:
                continue
            if (
                not self.options.skip_provision
                and self.provision_settings is not None
            ):
                prov_params = self._provision_params_for_state(prefilled)
                if prov_params is not None:
                    prov_evidence = self.ledger.get_success(
                        row.domain, "provision", prov_params
                    )
                    if (
                        prov_evidence is not None
                        and ledger_module.provision_evidence_ok(
                            prov_evidence, prov_params
                        )
                    ):
                        self.prefill_provision_evidence[row.domain] = prov_evidence
                        self.ledger_skip_counts["provision"] += 1
            if not self.options.skip_activation:
                activation_params = ledger_module.activation_params(
                    cf_account=prefilled.cf_account
                    or self.fallback_cf_account(row.domain),
                    zone_id=prefilled.zone_id,
                )
                act_evidence = self.ledger.get_success(
                    row.domain, "activation", activation_params
                )
                if (
                    act_evidence is not None
                    and ledger_module.activation_evidence_ok(act_evidence)
                ):
                    self.prefill_activation_evidence[row.domain] = act_evidence
                    self.ledger_skip_counts["activation"] += 1

        if not self.options.skip_ns:
            for row in self.rows:
                prefilled = self.cf_prefilled.get(row.domain)
                if prefilled is None or not prefilled.nameservers_ready:
                    continue
                params = ledger_module.ns_params(prefilled.nameservers)
                evidence = self.ledger.get_success(row.domain, "ns", params)
                if evidence is not None and ledger_module.ns_evidence_ok(evidence):
                    self.ns_skip_evidence[row.domain] = evidence
                    self.ledger_skip_counts["ns"] += 1

        if not self.options.skip_bt:
            for row in self.rows:
                params = ledger_module.bt_params(
                    server_name=self.server.name if self.server else "",
                    server_ip=self.server.ip if self.server else "",
                    sites_home=self.options.sites_home,
                    user=row.user,
                    team_mapping=self.team_mapping,
                )
                evidence = self.ledger.get_success(row.domain, "bt", params)
                if evidence is not None and ledger_module.bt_evidence_ok(evidence):
                    self.bt_skip_evidence[row.domain] = evidence
                    self.ledger_skip_counts["bt"] += 1

        if not self.options.skip_nginx and self.server is not None:
            self.nginx_key = (
                f"nginx:{self.server.name}:{self.options.remote_site_table}"
            )
            self.nginx_params = ledger_module.nginx_params(
                server_name=self.server.name,
                server_ip=self.server.ip,
                remote_site_table=self.options.remote_site_table,
                domains=[row.domain for row in self.rows],
            )
            if not self.options.force_nginx:
                evidence = self.ledger.batch_get_success(
                    self.nginx_key, self.nginx_params
                )
                if evidence is not None:
                    self.nginx_skip = True

        if not self.options.skip_routes:
            for local_map in self.local_maps:
                identity = self._routes_identity(local_map)
                if identity is None:
                    continue
                key, params = identity
                self.routes_params_map[key] = params
                evidence = self.ledger.batch_get_success(key, params)
                if evidence is not None:
                    self.routes_skip_keys.add(key)
                    self.ledger_skip_counts["routes"] += len(
                        local_map.target.rows
                    )

    def _ledger_skip_text(self) -> str:
        labels = {
            "cf": "cf(zone+DNS)",
            "ns": "ns",
            "provision": "provision(DNS/SSL/安全/邮箱)",
            "bt": "bt",
            "activation": "activation",
        }
        parts: list[str] = []
        for stage in ("cf", "ns", "provision", "bt", "activation"):
            count = self.ledger_skip_counts.get(stage, 0)
            if count:
                parts.append(f"{labels[stage]}={count}")
        if self.routes_skip_keys:
            parts.append(f"routes={self.ledger_skip_counts.get('routes', 0)}行")
        if self.nginx_skip:
            parts.append("nginx=整批")
        return "、".join(parts) or "无"

    def _account_config_for_name(
        self, account_name: str
    ) -> dict[str, Any] | None:
        name = str(account_name or "").strip()
        if not name:
            return None
        if self.cf_context is not None and name in self.cf_context.accounts:
            return self.cf_context.accounts[name]
        return self.cf_accounts.get(name)

    def _provision_params_for_state(
        self, state: ZoneState
    ) -> dict[str, Any] | None:
        row = self.rows_by_domain.get(state.domain)
        if row is None or self.provision_settings is None:
            return None
        settings = self.provision_settings
        account_name = (
            state.cf_account or row.cf_account or self.options.cf_account
        )
        account = self._account_config_for_name(account_name)
        return ledger_module.provision_params(
            cf_account=account_name,
            zone_id=state.zone_id,
            reverse_ip=row.reverse_ip or (
                self.server.reverse_ip if self.server else row.ip
            ),
            record_type=self.options.record_type,
            include_wildcard=self.options.include_wildcard,
            proxied=self.options.proxied,
            ttl=self.options.ttl,
            ssl_mode=settings.ssl_mode,
            forward_email=settings.forward_email_for(account),
            email_prefixes=settings.email_prefixes_for(
                row.email_prefixes, explicit=row.email_prefixes_explicit
            ),
            security=settings.security,
            optimize=settings.optimize,
        )

    def _apply_state_ledger_skips(self) -> None:
        if self.ledger is None:
            return
        states_by_domain = {state.domain: state for state in self.states}
        for state in self.states:
            evidence = self.ns_skip_evidence.get(state.domain)
            if evidence is not None:
                ledger_module.hydrate_ns_state(state, evidence)
            evidence = self.bt_skip_evidence.get(state.domain)
            if evidence is not None:
                ledger_module.hydrate_bt_state(state, evidence)
            if (
                not self.options.skip_provision
                and state.zone_id
                and self.provision_settings is not None
            ):
                prefilled_evidence = self.prefill_provision_evidence.get(
                    state.domain
                )
                if prefilled_evidence is not None:
                    ledger_module.hydrate_provision_state(
                        state, prefilled_evidence
                    )
                else:
                    params = self._provision_params_for_state(state)
                    if params is not None:
                        evidence = self.ledger.get_success(
                            state.domain, "provision", params
                        )
                        if (
                            evidence is not None
                            and ledger_module.provision_evidence_ok(
                                evidence, params
                            )
                        ):
                            if ledger_module.hydrate_provision_state(
                                state, evidence
                            ):
                                self.ledger_skip_counts["provision"] += 1
            if not self.options.skip_activation and state.zone_id:
                prefilled_evidence = self.prefill_activation_evidence.get(
                    state.domain
                )
                if prefilled_evidence is not None:
                    ledger_module.hydrate_activation_state(
                        state, prefilled_evidence
                    )
                else:
                    params = ledger_module.activation_params(
                        cf_account=state.cf_account
                        or self.fallback_cf_account(state.domain),
                        zone_id=state.zone_id,
                    )
                    evidence = self.ledger.get_success(
                        state.domain, "activation", params
                    )
                    if (
                        evidence is not None
                        and ledger_module.activation_evidence_ok(evidence)
                    ):
                        if ledger_module.hydrate_activation_state(state, evidence):
                            self.ledger_skip_counts["activation"] += 1
        for local_map in self.local_maps:
            key = f"routes:{local_map.target.ip}"
            if key not in self.routes_skip_keys:
                continue
            for row in local_map.target.rows:
                state = states_by_domain.get(row.domain)
                if state is not None:
                    state.mark_ledger_skipped("routes")
        if self.nginx_skip:
            for state in self.states:
                state.mark_ledger_skipped("nginx")
        self.main.info("部署记录跳过：%s", self._ledger_skip_text())

    def fallback_cf_account(self, domain: str) -> str:
        row = self.rows_by_domain.get(domain)
        return (
            self.cf_account_names.get(domain)
            or (row.cf_account if row else "")
            or self.options.cf_account
        )

    def _record_cf_success(self, state: ZoneState, ok: bool) -> None:
        if self.ledger is None or not ok:
            return
        row = self.rows_by_domain.get(state.domain)
        if row is None:
            return
        params = self._cf_params_for_row(
            row, state.cf_account or self.fallback_cf_account(state.domain)
        )
        evidence = ledger_module.cf_evidence_from_state(state)
        if ledger_module.cf_evidence_ok(evidence, params):
            self.ledger.record_success(state.domain, "cf", params, evidence)

    def _record_ns_success(self, state: ZoneState, ok: bool) -> None:
        if self.ledger is None or not state.nameservers_ready:
            return
        evidence = ledger_module.ns_evidence_from_state(state)
        if not ledger_module.ns_evidence_ok(evidence):
            return
        params = ledger_module.ns_params(state.nameservers)
        self.ledger.record_success(state.domain, "ns", params, evidence)

    def _record_provision_success(self, state: ZoneState, ok: bool) -> None:
        if self.ledger is None or not state.zone_id:
            return
        params = self._provision_params_for_state(state)
        if params is None:
            return
        evidence = ledger_module.provision_evidence_from_state(state)
        if ledger_module.provision_evidence_ok(evidence, params):
            self.ledger.record_success(
                state.domain, "provision", params, evidence
            )

    def _record_provision_after_backfill(
        self, state: ZoneState, ok: bool
    ) -> None:
        if ok:
            self._record_provision_success(state, True)

    def _record_bt_success(self, state: ZoneState, ok: bool) -> None:
        if self.ledger is None or not ok:
            return
        evidence = ledger_module.bt_evidence_from_state(state)
        if not ledger_module.bt_evidence_ok(evidence):
            return
        row = self.rows_by_domain.get(state.domain)
        if row is None:
            return
        params = ledger_module.bt_params(
            server_name=self.server.name if self.server else "",
            server_ip=self.server.ip if self.server else "",
            sites_home=self.options.sites_home,
            user=row.user,
            team_mapping=self.team_mapping,
        )
        self.ledger.record_success(state.domain, "bt", params, evidence)

    def _record_activation_success(self, state: ZoneState, ok: bool) -> None:
        if self.ledger is None or state.activation != "active" or not state.zone_id:
            return
        params = ledger_module.activation_params(
            cf_account=state.cf_account or self.fallback_cf_account(state.domain),
            zone_id=state.zone_id,
        )
        if not ledger_module.activation_evidence_ok(
            ledger_module.activation_evidence_from_state(state)
        ):
            return
        self.ledger.record_success(
            state.domain,
            "activation",
            params,
            ledger_module.activation_evidence_from_state(state),
        )

    # --------------------------------------------------------------- CF 阶段
    def _run_cloudflare(self) -> None:
        if self.options.skip_cf:
            self.main.warning("已按 --skip-cf 跳过 Cloudflare 阶段")
            self.states = [
                ZoneState(
                    domain=row.domain,
                    user=row.user,
                    registrar_hint=row.registrar,
                    registrar_account=row.registrar_account,
                    email_prefixes=row.email_prefixes,
                    email_prefixes_explicit=row.email_prefixes_explicit,
                    cf_account=row.cf_account,
                )
                for row in self.rows
            ]
            self._apply_state_ledger_skips()
            return

        assert self.options.cf_config is not None
        cf_config = (
            self.cf_config_obj
            or cloudflare.provision_config_from_options(self.options)
        )
        if self.cf_config_obj is None:
            self.cf_config_obj = cf_config
        if self.provision_settings is None:
            self.provision_settings = cloudflare.resolve_provision_settings(
                cf_config
            )
        cf_logger = StageLogger(self.logger, "CF")
        if not self.options.skip_provision:
            missing = cloudflare.missing_provision_settings(cf_config)
            if missing:
                cf_logger.warning(
                    "以下 CF provision 配置为空，相关步骤将跳过：%s。"
                    "可使用 --cf-defaults 指定默认参数 JSON，或在账号 CSV/Excel "
                    "同目录放置 cf_config.json，也可传入对应命令行参数。",
                    "、".join(missing),
                )
        try:
            if self.cf_prefilled:
                self.cf_context = cloudflare.prepare(
                    self.rows,
                    cf_config,
                    self.stop_event,
                    cf_logger,
                    prefilled=self.cf_prefilled,
                )
            else:
                self.cf_context = cloudflare.prepare(
                    self.rows, cf_config, self.stop_event, cf_logger
                )
        except Exception as exc:  # noqa: BLE001 - 凭据/网络失败直接中止后续写入
            self._record_stage_error("CF", exc)
            self.states = [
                ZoneState(
                    domain=row.domain,
                    user=row.user,
                    registrar_hint=row.registrar,
                    registrar_account=row.registrar_account,
                    email_prefixes=row.email_prefixes,
                    email_prefixes_explicit=row.email_prefixes_explicit,
                    cf_account=row.cf_account,
                )
                for row in self.rows
            ]
            return

        self.cf_accounts.update(self.cf_context.accounts)
        self.states = self.cf_context.states
        self._apply_state_ledger_skips()
        # 认证通过后再开始 routes 上传，避免凭据错误时先改反代配置。
        self._start_routes_thread()
        if self.ledger is not None:
            for state in self.states:
                if not state.is_ledger_skipped("cf"):
                    self.ledger.clear(state.domain, "cf")
        try:
            cloudflare.apply(
                self.cf_context,
                reverse_ips=self._reverse_ips(),
                config=cf_config,
                logger=cf_logger,
                on_done=self._record_cf_success,
            )
        except Exception as exc:  # noqa: BLE001
            self._record_stage_error("CF", exc)
            cf_logger.error("zone/DNS 阶段失败：%s", exc)

    def _start_routes_thread(self) -> None:
        if self.options.skip_routes:
            self.main.warning("已按 --skip-routes 跳过 routes.map 远端更新")
            return
        if not self.local_maps:
            self.main.info("全部域名为基础方案，无需上传 routes.map")
            return
        pending_maps = [
            local_map
            for local_map in self.local_maps
            if f"routes:{local_map.target.ip}" not in self.routes_skip_keys
        ]
        if not pending_maps:
            self.main.info("routes.map 全部由部署记录跳过，无需上传或 reload")
            return
        routes_config = self._routes_config(skip_upload=False)

        def _worker() -> None:
            for local_map in pending_maps:
                label = routes.target_label(local_map.target)
                key = f"routes:{local_map.target.ip}"
                params = self.routes_params_map.get(key)
                if params is None:
                    identity = self._routes_identity(local_map)
                    params = identity[1] if identity is not None else None
                if self.ledger is not None:
                    self.ledger.batch_clear(key)
                try:
                    routes.push_map(
                        map_path=local_map.path,
                        reverse_ip=local_map.target.ip,
                        vps=local_map.target.vps,
                        config=routes_config,
                        logger=StageLogger(self.logger, "ROUTES"),
                    )
                except Exception as exc:  # noqa: BLE001 - 单台反代失败不阻断其他阶段
                    self._record_stage_error("ROUTES", f"反代 {label}：{exc}")
                    continue
                if (
                    self.ledger is not None
                    and params is not None
                ):
                    self.ledger.batch_record_success(
                        key,
                        params,
                        {"target": label, "lines": len(local_map.lines)},
                    )

        self.routes_thread = threading.Thread(
            target=_worker,
            name="routes-map",
            daemon=True,
        )
        self.routes_thread.start()
        self.main.info(
            "routes.map 上传/合并已在后台启动（%d 台反代，部署记录跳过=%d）",
            len(pending_maps),
            len(self.local_maps) - len(pending_maps),
        )

    def _join_routes(self) -> None:
        if self.routes_thread is not None:
            self.routes_thread.join()
            self.main.info("routes.map 后台任务已结束")

    def _write_ns_table(self) -> None:
        if self.options.skip_cf:
            self.main.warning("已跳过 Cloudflare 阶段，保留现有 NS 表不覆盖")
            return
        try:
            count, missing = tables.write_nameservers_csv(
                self.options.ns_table, self.states
            )
            self.ns_count = count
            self.main.info("NS 表已写入：%s（%d 行）", self.options.ns_table, count)
            if missing:
                self.main.warning(
                    "%d 个域名缺少完整 NS，未写入 NS 表：%s",
                    len(missing),
                    "、".join(missing[:10]),
                )
        except OSError as exc:
            self._record_stage_error("NS_TABLE", exc)
            self.main.error("写 NS 表失败：%s", exc)

    # ----------------------------------------------------------- 并发执行阶段
    def _run_parallel_stages(self) -> None:
        tasks: dict[str, Future[Any]] = {}
        task_started: dict[str, float] = {}
        stage_logger = StageLogger(self.logger, "STAGES")
        with ThreadPoolExecutor(
            max_workers=3,
            thread_name_prefix="stage",
        ) as pool:
            ns_pending = [
                state
                for state in self.states
                if state.nameservers_ready and not state.is_ledger_skipped("ns")
            ]
            if not self.options.skip_ns and self.cf_context is not None and ns_pending:
                providers = self.registrar_providers
                if providers is None:
                    try:
                        providers = self._build_registrar_providers()
                        self.registrar_providers = providers
                    except Exception as exc:  # noqa: BLE001
                        self._record_stage_error("NS", exc)
                        providers = None
                if providers is not None:
                    if self.ledger is not None:
                        for state in ns_pending:
                            self.ledger.clear(state.domain, "ns")
                    tasks["NS"] = pool.submit(
                        registrar_engine.update_nameservers,
                        providers=providers,
                        states=self.states,
                        workers=self.options.ss_workers,
                        progress_interval=self.options.progress_interval,
                        allow_dnssec_risk=self.options.allow_dnssec_risk,
                        logger=StageLogger(self.logger, "NS"),
                        on_done=self._record_ns_success,
                    )
                    task_started["NS"] = time.monotonic()
            elif not self.options.skip_ns and self.cf_context is not None:
                self.main.info("部署记录跳过 NS 更新：全部域名")
            elif not self.options.skip_ns:
                self.main.warning("没有 CF zone 上下文，跳过 NS 更新")

            prov_pending = [
                state
                for state in self.states
                if state.zone_id and not state.is_ledger_skipped("provision")
            ]
            if (
                not self.options.skip_provision
                and self.cf_context is not None
                and self.options.cf_config is not None
                and prov_pending
            ):
                cf_config = (
                    self.cf_config_obj
                    or cloudflare.provision_config_from_options(self.options)
                )
                if self.ledger is not None:
                    for state in prov_pending:
                        self.ledger.clear(state.domain, "provision")
                tasks["PROVISION"] = pool.submit(
                    cloudflare.provision_with_updater,
                    updater=self.cf_context.updater,
                    states=self.states,
                    config=cf_config,
                    reverse_ips=self._reverse_ips(),
                    logger=StageLogger(self.logger, "PROVISION"),
                    updaters=self.cf_context.updaters,
                    accounts=self.cf_context.accounts,
                    on_done=self._record_provision_success,
                )
                task_started["PROVISION"] = time.monotonic()
            elif not self.options.skip_provision and not prov_pending:
                self.main.info("部署记录跳过 CF provision：全部域名")

            bt_pending = [
                state
                for state in self.states
                if state.user and not state.is_ledger_skipped("bt")
            ]
            if not self.options.skip_bt and self.server is not None and bt_pending:
                bt_config = bt.BtConfig(
                    server=self.server,
                    sites_home=self.options.sites_home,
                    workers=self.options.bt_workers,
                    interval=self.options.bt_interval,
                    progress_interval=self.options.progress_interval,
                    team_mapping=self.team_mapping,
                    php_version=self.options.php_version,
                )
                if self.bt_client is None:
                    try:
                        self.bt_client = bt.make_client(bt_config)
                    except Exception as exc:  # noqa: BLE001
                        self._record_stage_error("BT", exc)
                if self.bt_client is not None:
                    if self.ledger is not None:
                        for state in bt_pending:
                            self.ledger.clear(state.domain, "bt")
                    tasks["BT"] = pool.submit(
                        bt.create_sites,
                        client=self.bt_client,
                        states=self.states,
                        config=bt_config,
                        logger=StageLogger(self.logger, "BT"),
                        on_done=self._record_bt_success,
                    )
                    task_started["BT"] = time.monotonic()
            elif not self.options.skip_bt and not bt_pending:
                self.main.info("部署记录跳过宝塔建站：全部域名")

            if not tasks:
                stage_logger.warning("没有可执行的并行阶段")
                return

            stage_logger.info("并行阶段开始：%s", "、".join(tasks.keys()))
            for name, future in tasks.items():
                started = task_started.get(name, time.monotonic())
                try:
                    future.result()
                except KeyboardInterrupt:
                    self.stop_event.set()
                    raise
                except Exception as exc:  # noqa: BLE001 - 单阶段失败不阻断其他阶段
                    self._record_stage_error(name, exc)
                    stage_logger.error("%s 阶段失败：%s", name, exc)
                stage_logger.info(
                    "%s 阶段结束，耗时 %.1f 秒",
                    name,
                    time.monotonic() - started,
                )
            stage_logger.info("并行阶段结束")

    # --------------------------------------------------------------- 后续阶段
    def _run_nginx(self) -> None:
        if self.options.skip_nginx:
            self.main.warning("已按 --skip-nginx 跳过 nginx vhost 维护")
            return
        if self.server is None:
            return
        if self.nginx_skip:
            self.main.info(
                "部署记录跳过 nginx vhost 维护：%s", self.nginx_key
            )
            return
        if self.ledger is not None and self.nginx_key:
            self.ledger.batch_clear(self.nginx_key)
        nginx_config = nginx.NginxConfig(
            server=self.server,
            remote_site_table=self.options.remote_site_table,
            force=self.options.force_nginx,
        )
        try:
            with tempfile.TemporaryDirectory(
                prefix="wp_site_deploy_nginx_"
            ) as temp_dir:
                site_table = tables.write_legacy_site_table(
                    Path(temp_dir) / "site_table.conf",
                    self.rows,
                )
                nginx.update_nginx_vhosts(
                    local_table=site_table,
                    config=nginx_config,
                    logger=StageLogger(self.logger, "NGINX"),
                )
            if (
                self.ledger is not None
                and self.nginx_key
                and self.nginx_params
            ):
                self.ledger.batch_record_success(
                    self.nginx_key,
                    self.nginx_params,
                    {
                        "server": self.server.name,
                        "domains": len(self.rows),
                    },
                )
        except KeyboardInterrupt:
            self.stop_event.set()
            raise
        except Exception as exc:  # noqa: BLE001 - 继续等待激活，最后统一报错
            self._record_stage_error("NGINX", exc)
            self.logger.error("[NGINX] 失败：%s", exc)

    def _run_activation(self) -> None:
        if self.options.skip_activation or self.options.no_wait:
            self.main.warning("已跳过激活等待")
            return
        if self.cf_context is None:
            self.main.warning("没有 CF 上下文，跳过激活等待")
            return
        activation_config = activation.ActivationConfig(
            retry_gap=self.options.retry_gap,
            max_retries=self.options.max_retries,
            wait_basic=self.options.wait_basic,
            wait_log_interval=self.options.wait_log_interval,
            trigger_check=self.options.trigger_check,
            workers=self.options.activation_workers,
        )
        if self.ledger is not None:
            for state in self.states:
                if state.zone_id and not state.is_ledger_skipped("activation"):
                    self.ledger.clear(state.domain, "activation")
        self._reconcile_active_ns()
        activation_states, skipped_ns = split_activation_targets(self.states)
        if skipped_ns:
            self.main.warning(
                "[ACTIVATE] 跳过 %d 个域名的激活等待：NS 状态为 error/blocked，"
                "无法自动激活；修复 NS 后重跑 activation --trigger-check",
                len(skipped_ns),
            )
        actionable = [
            state
            for state in activation_states
            if state.zone_id and not state.is_ledger_skipped("activation")
        ]
        if skipped_ns and not actionable:
            self.main.warning("[ACTIVATE] 没有可等待激活的域名，跳过激活轮询")
            self.logger.info(
                "[ACTIVATE] 全部待等待域名 NS 状态为 error/blocked，跳过轮询"
            )
            return
        try:
            ok = activation.wait_for_activation(
                updater=self.cf_context.updater,
                states=activation_states,
                config=activation_config,
                logger=StageLogger(self.logger, "ACTIVATE"),
                stop_event=self.stop_event,
                updaters=self.cf_context.updaters,
                on_done=self._record_activation_success,
            )
            self.activation_timeout = not ok
            self._reconcile_active_ns()
        except KeyboardInterrupt:
            self.stop_event.set()
            raise
        except Exception as exc:  # noqa: BLE001
            self._record_stage_error("ACTIVATE", exc)
            self.logger.error("[ACTIVATE] 等待失败：%s", exc)
            self.activation_timeout = True

    def _reconcile_active_ns(self) -> None:
        reconciled = reconcile_active_ns_states(self.states)
        if not reconciled:
            return
        for state in reconciled:
            self._record_ns_success(state, True)
            self.main.info(
                "[ACTIVATE] %s zone 已激活，NS 未确认状态按生效处理并补记部署记录",
                state.domain,
            )

    def _backfill_email(self) -> None:
        if self.options.skip_provision or self.options.skip_cf:
            return
        if self.cf_context is None or self.options.cf_config is None:
            return
        cf_config = cloudflare.provision_config_from_options(self.options)
        try:
            cloudflare.backfill_deferred_email(
                updater=self.cf_context.updater,
                states=self.states,
                config=cf_config,
                logger=StageLogger(self.logger, "PROVISION"),
                updaters=self.cf_context.updaters,
                accounts=self.cf_context.accounts,
                on_done=self._record_provision_after_backfill,
            )
        except KeyboardInterrupt:
            self.stop_event.set()
            raise
        except Exception as exc:  # noqa: BLE001
            self._record_stage_error("PROVISION_EMAIL", exc)
            self.logger.error("[PROVISION] 邮箱补配失败：%s", exc)

    # ------------------------------------------------------------------ 汇总
    def _build_registrar_providers(self) -> list[Any]:
        specs = specs_from_options(
            registrar_configs=self.options.registrar_configs,
            registrar_accounts=self.options.registrar_accounts,
            spaceship_config=self.options.spaceship_config,
            spaceship_account=self.options.metadata.get("ss_account", ""),
        )
        warnings: list[str] = []
        try:
            providers = build_providers(
                specs,
                skip_invalid_defaults=True,
                warnings=warnings,
                proxies=self.options.registrar_proxies,
            )
        except RegistrarConfigError as exc:
            raise ConfigError(str(exc)) from exc
        for message in warnings:
            self.main.warning(message)
        return providers

    def _finish_report(self) -> None:
        if self.reported:
            return
        self.reported = True
        if self.ledger is not None:
            self.ledger.flush()
            self.main.info(
                "部署记录：%s（本次跳过：%s）",
                self.ledger.path,
                self._ledger_skip_text(),
            )
        if self.options.result_csv is not None:
            try:
                output = report.write_report(
                    states=self.states,
                    result_csv=self.options.result_csv,
                    logger=StageLogger(self.logger, "REPORT"),
                )
                self.result_csv = output.result_csv
                self.manual_ns_csv = output.manual_ns_csv
            except DeployError as exc:
                self._record_stage_error("REPORT", exc)
        report.print_summary(
            states=self.states,
            stage_errors=self.stage_errors,
            activation_timeout=self.activation_timeout,
            ns_table=(
                self.options.ns_table
                if self.options.skip_cf is False and self.cf_context is not None
                else None
            ),
            result_csv=self.result_csv,
            logger=StageLogger(self.logger, "SUMMARY"),
            elapsed=time.monotonic() - self.started,
            manual_ns_csv=self.manual_ns_csv,
            cf_account=self.options.cf_account,
            cf_config=self.options.cf_config,
            table_path=self.options.table,
        )
        if self.registrar_providers:
            close_providers(self.registrar_providers)
            self.registrar_providers = None

    def _exit_code(self) -> int:
        has_errors = any(state.errors for state in self.states) or bool(
            self.stage_errors
        )
        if has_errors:
            return EXIT_FAILED
        if self.activation_timeout:
            return EXIT_ACTIVATION_TIMEOUT
        return 0

    # -------------------------------------------------------------- 小工具
    def _record_stage_error(self, stage: str, exc: BaseException | str) -> None:
        fallback = (
            exc.__class__.__name__ if isinstance(exc, BaseException) else "未知错误"
        )
        message = str(exc).strip() or fallback
        existing = self.stage_errors.get(stage, "")
        self.stage_errors[stage] = (
            f"{existing}；{message}"
            if existing and message not in existing
            else message
        )
        self.logger.error("[%s] %s", stage, message)

    def _reverse_ips(self) -> dict[str, str]:
        if self.server is None:
            raise PreflightError("服务器尚未解析")
        return {row.domain: row.reverse_ip for row in self.rows}

    def _independent_targets(self) -> list[ReverseTarget]:
        return [target for target in self.reverse_targets if not target.is_direct]

    def _routes_config(self, *, skip_upload: bool) -> routes.RoutesConfig:
        return routes.RoutesConfig(
            map_path=self.options.routes_map,
            scheme=self.options.scheme,
            reverse_mode=self.options.reverse_mode,
            admin_id=self.options.admin_id,
            reverse_nginx_conf_dir=self.options.reverse_nginx_conf_dir,
            skip_upload=skip_upload,
        )

    def _ssh_target(self, server: ServerInfo) -> SshTarget:
        return SshTarget(host=server.ip, user=server.ssh_user, port=server.ssh_port)

    def _routes_ssh_target(self, target: ReverseTarget) -> SshTarget:
        user = target.vps.ssh_user if target.vps else "root"
        port = target.vps.ssh_port if target.vps else 22
        return SshTarget(host=target.ip, user=user, port=port)
