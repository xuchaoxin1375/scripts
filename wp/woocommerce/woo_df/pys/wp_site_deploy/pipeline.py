"""部署编排。

阶段顺序（与现有 PowerShell 流程对齐，并修正两处明显问题）：

1. 读取配置/域名表，生成本地 routes.map；
2. 预检 SSH、宝塔、API 域名商配置；
3. 读取 CF 现有 zone（同时验证凭据）；
4. 后台上传/合并 routes.map；
5. 并发创建缺失 zone 并补齐 DNS；
6. 写 domains_nameservers.csv；
7. 并发执行 API 域名商 NS 更新、CF provision、宝塔建站；
8. 上传站点表并维护目标机 nginx vhost；
9. 轮询 CF 激活状态；
10. 写结果 CSV 与汇总。

PowerShell 版本在激活循环里只对未激活域名重复查询，且 `-WaitTimeBasic`
实际没有等待；Python 版本按总预算/轮询间隔显式等待，并输出每轮进度。
"""

from __future__ import annotations

import ipaddress
import tempfile
import threading
import time
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any

from . import config as config_loader
from . import report, tables
from .errors import ConfigError, DeployError, PreflightError
from .exit_codes import EXIT_ACTIVATION_TIMEOUT, EXIT_FAILED, EXIT_INTERRUPTED
from .logging_utils import StageLogger
from .models import DomainRow, ServerInfo, VpsInfo, ZoneState
from .options import DeployOptions
from .registrars import engine as registrar_engine
from .registrars.base import RegistrarConfigError
from .registrars.labels import registrar_display_name
from .registrars.options import specs_from_options
from .registrars.registry import build_providers, close_providers
from .remote import SshTarget, check_ssh, require_command
from .stages import activation, bt, cloudflare, nginx, routes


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
        self.vps: VpsInfo | None = None
        self.team_mapping: dict[str, str] = {}
        self.server_config: dict[str, Any] = {}
        self.cf_context: cloudflare.CloudflareContext | None = None
        self.bt_client: Any = None
        self.registrar_providers: list[Any] | None = None
        self.local_map: Path | None = None
        self.ns_count = 0
        self.routes_thread: threading.Thread | None = None
        self.result_csv: Path | None = None
        self.manual_ns_csv: Path | None = None
        self.reported = False

    # ------------------------------------------------------------------ 入口
    def run(self) -> int:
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

    def _run(self) -> int:
        self.main.info("Deploy-WpSitesOnline Python 开始")
        self._load_local()
        self._prepare_local_map()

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
        self.server_config = config_loader.load_json(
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
        self.vps = config_loader.find_vps_for_ip(
            self.server_config, self.server.reverse_ip
        )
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
        self.team_mapping = config_loader.load_team_mapping(self.options.team_json)
        self.main.info(
            "服务器=%s，部署 IP=%s，反代 IP=%s",
            self.server.name,
            self.server.ip,
            self.server.reverse_ip,
        )
        if self.vps is None:
            if self.options.skip_routes:
                self.main.info(
                    "IP %s 未匹配独立反代 vps.vps_set；已按 --skip-routes "
                    "跳过 routes.map，按该服务器直接作为后端处理",
                    self.server.reverse_ip,
                )
            else:
                self.main.warning(
                    "反代 IP %s 未出现在 vps.vps_set 中；若该服务器直接作为后端"
                    "（无独立反代），请加 --skip-routes 跳过 routes.map；"
                    "否则请确认 server_config.json 或使用 --reverse-nginx-conf-dir。",
                    self.server.reverse_ip,
                )
        else:
            self.main.info(
                "反代 VPS=%s，nginx.prefix=%s",
                self.vps.name,
                self.vps.nginx_prefix or "(空)",
            )

    def _prepare_local_map(self) -> None:
        routes_config = self._routes_config(skip_upload=True)
        self.local_map = routes.write_local_map(
            rows=self.rows,
            reverse_ip=self._reverse_ip(),
            config=routes_config,
            logger=StageLogger(self.logger, "ROUTES"),
        )

    def _print_plan(self) -> None:
        self.main.info("========== [LocalDebug] 本地计划 ==========")
        self.main.info("代理/反代 IP：%s", self._reverse_ip())
        self.main.info("本地 routes.map：%s", self.local_map)
        if self.options.skip_routes:
            self.main.info(
                "远端 routes.map：已按 --skip-routes 跳过（目标服务器直接作为后端）"
            )
        else:
            try:
                remote_map = routes.remote_routes_path(
                    reverse_mode=self.options.reverse_mode,
                    nginx_prefix=(
                        self.options.reverse_nginx_conf_dir
                        or (self.vps.nginx_prefix if self.vps else "")
                    ),
                    admin_id=self.options.admin_id,
                )
                self.main.info("远端 routes.map：%s", remote_map)
            except ConfigError as exc:
                self.main.warning("远端 routes.map 路径未解析：%s", exc)
        self.main.info(
            "CF 账号默认=%s，配置=%s",
            self.options.cf_account,
            self.options.cf_config or "(未指定)",
        )
        cf_account_counts = Counter(
            row.cf_account or "(默认)" for row in self.rows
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
            "DNS 记录名=%s；宝塔间隔=%.2fs；批量进度=%.1fs；等待心跳=%.1fs",
            self.options.ssl_mode or "(取配置)",
            self.options.forward_email or "(取配置)",
            self.options.security,
            self.options.optimize,
            "@,www,*" if self.options.include_wildcard else "@,www",
            self.options.bt_interval,
            self.options.progress_interval,
            self.options.wait_log_interval,
        )
        preview = tables.build_routes_map_lines(
            self.rows,
            reverse_ip=self._reverse_ip(),
            scheme=self.options.scheme,
            reverse_mode=self.options.reverse_mode,
        )[0][:5]
        for line in preview:
            self.main.info("  routes.map: %s", line)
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
        if (
            self.options.reverse_mode == "tenants"
            and not self.options.admin_id
            and not self.options.skip_routes
        ):
            raise ConfigError(
                "reverse_mode=tenants 需要管理员 ID；请设置 SERVER_ADMIN_ID "
                "或用 --admin-id 指定。"
            )
        if not self.options.skip_routes:
            prefix = self.options.reverse_nginx_conf_dir or (
                self.vps.nginx_prefix if self.vps else ""
            )
            if not prefix:
                raise ConfigError(
                    "未找到反代服务器的 nginx.prefix；请检查 server_config.json 的 "
                    "vps.vps_set，或用 --reverse-nginx-conf-dir 指定。"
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
        reverse = self._reverse_ip()
        try:
            address = ipaddress.ip_address(reverse)
        except ValueError as exc:
            raise ConfigError(
                f"反代 IP 不是合法 IP：{reverse}；请检查 server_config.json 的 ip_reverse。"
            ) from exc
        requested = self.options.record_type.upper()
        if requested == "A" and address.version == 6:
            raise ConfigError("--record-type A 不能用于 IPv6 反代 IP。")
        if requested == "AAAA" and address.version == 4:
            raise ConfigError("--record-type AAAA 不能用于 IPv4 反代 IP。")

    def _preflight(self) -> None:
        need_routes = not self.options.skip_routes
        need_nginx = not self.options.skip_nginx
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
                reverse_target = self._routes_ssh_target()
                self.main.info("SSH 预检（反代）：%s", reverse_target.label)
                check_ssh(reverse_target, StageLogger(self.logger, "PREFLIGHT"))

        # 宝塔和 API 域名商客户端只做只读连接/配置检查，尽量在写入前暴露配置问题。
        if not self.options.skip_bt and self.server is not None:
            bt_config = bt.BtConfig(
                server=self.server,
                sites_home=self.options.sites_home,
                workers=self.options.bt_workers,
                interval=self.options.bt_interval,
                progress_interval=self.options.progress_interval,
                team_mapping=self.team_mapping,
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
        if not self.options.skip_ns:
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

    # --------------------------------------------------------------- CF 阶段
    def _run_cloudflare(self) -> None:
        if self.options.skip_cf:
            self.main.warning("已按 --skip-cf 跳过 Cloudflare 阶段")
            self.states = [
                ZoneState(
                    domain=row.domain,
                    user=row.user,
                    registrar_hint=row.registrar,
                    cf_account=row.cf_account,
                )
                for row in self.rows
            ]
            return

        assert self.options.cf_config is not None
        cf_config = cloudflare.provision_config_from_options(self.options)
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
                    cf_account=row.cf_account,
                )
                for row in self.rows
            ]
            return

        self.states = self.cf_context.states
        # 认证通过后再开始 routes 上传，避免凭据错误时先改反代配置。
        self._start_routes_thread()
        try:
            cloudflare.apply(
                self.cf_context,
                reverse_ip=self._reverse_ip(),
                config=cf_config,
                logger=cf_logger,
            )
        except Exception as exc:  # noqa: BLE001
            self._record_stage_error("CF", exc)
            cf_logger.error("zone/DNS 阶段失败：%s", exc)

    def _start_routes_thread(self) -> None:
        if self.options.skip_routes:
            self.main.warning("已按 --skip-routes 跳过 routes.map 远端更新")
            return
        routes_config = self._routes_config(skip_upload=False)

        def _worker() -> None:
            try:
                assert self.local_map is not None
                routes.push_map(
                    map_path=self.local_map,
                    reverse_ip=self._reverse_ip(),
                    vps=self.vps,
                    config=routes_config,
                    logger=StageLogger(self.logger, "ROUTES"),
                )
            except Exception as exc:  # noqa: BLE001 - 路由更新失败不阻断后续阶段
                self._record_stage_error("ROUTES", exc)
                self.logger.error("[ROUTES] 更新失败：%s", exc)

        self.routes_thread = threading.Thread(
            target=_worker,
            name="routes-map",
            daemon=True,
        )
        self.routes_thread.start()
        self.main.info("routes.map 上传/合并已在后台启动")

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
            if not self.options.skip_ns and self.cf_context is not None:
                providers = self.registrar_providers
                if providers is None:
                    try:
                        providers = self._build_registrar_providers()
                        self.registrar_providers = providers
                    except Exception as exc:  # noqa: BLE001
                        self._record_stage_error("NS", exc)
                        providers = None
                if providers is not None:
                    tasks["NS"] = pool.submit(
                        registrar_engine.update_nameservers,
                        providers=providers,
                        states=self.states,
                        workers=self.options.ss_workers,
                        progress_interval=self.options.progress_interval,
                        allow_dnssec_risk=self.options.allow_dnssec_risk,
                        logger=StageLogger(self.logger, "NS"),
                    )
                    task_started["NS"] = time.monotonic()
            elif not self.options.skip_ns:
                self.main.warning("没有 CF zone 上下文，跳过 NS 更新")

            if (
                not self.options.skip_provision
                and self.cf_context is not None
                and self.options.cf_config is not None
            ):
                cf_config = cloudflare.provision_config_from_options(self.options)
                tasks["PROVISION"] = pool.submit(
                    cloudflare.provision_with_updater,
                    updater=self.cf_context.updater,
                    states=self.states,
                    config=cf_config,
                    reverse_ip=self._reverse_ip(),
                    logger=StageLogger(self.logger, "PROVISION"),
                    updaters=self.cf_context.updaters,
                )
                task_started["PROVISION"] = time.monotonic()

            if not self.options.skip_bt and self.server is not None:
                bt_config = bt.BtConfig(
                    server=self.server,
                    sites_home=self.options.sites_home,
                    workers=self.options.bt_workers,
                    interval=self.options.bt_interval,
                    progress_interval=self.options.progress_interval,
                    team_mapping=self.team_mapping,
                )
                if self.bt_client is None:
                    try:
                        self.bt_client = bt.make_client(bt_config)
                    except Exception as exc:  # noqa: BLE001
                        self._record_stage_error("BT", exc)
                if self.bt_client is not None:
                    tasks["BT"] = pool.submit(
                        bt.create_sites,
                        client=self.bt_client,
                        states=self.states,
                        config=bt_config,
                        logger=StageLogger(self.logger, "BT"),
                    )
                    task_started["BT"] = time.monotonic()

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
        try:
            ok = activation.wait_for_activation(
                updater=self.cf_context.updater,
                states=self.states,
                config=activation_config,
                logger=StageLogger(self.logger, "ACTIVATE"),
                stop_event=self.stop_event,
                updaters=self.cf_context.updaters,
            )
            self.activation_timeout = not ok
        except KeyboardInterrupt:
            self.stop_event.set()
            raise
        except Exception as exc:  # noqa: BLE001
            self._record_stage_error("ACTIVATE", exc)
            self.logger.error("[ACTIVATE] 等待失败：%s", exc)
            self.activation_timeout = True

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
    def _record_stage_error(self, stage: str, exc: BaseException) -> None:
        message = str(exc).strip() or exc.__class__.__name__
        existing = self.stage_errors.get(stage, "")
        self.stage_errors[stage] = (
            f"{existing}；{message}"
            if existing and message not in existing
            else message
        )
        self.logger.error("[%s] %s", stage, message)

    def _reverse_ip(self) -> str:
        if self.server is None:
            raise PreflightError("服务器尚未解析")
        return self.server.reverse_ip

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

    def _routes_ssh_target(self) -> SshTarget:
        user = self.vps.ssh_user if self.vps else "root"
        port = self.vps.ssh_port if self.vps else 22
        return SshTarget(host=self._reverse_ip(), user=user, port=port)
