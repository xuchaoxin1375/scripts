"""Deploy-WpSitesOnline 的 Python 命令行入口。"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

from . import config, defaults
from . import ledger as ledger_module
from .errors import ConfigError, DeployError
from .exit_codes import EXIT_FAILED, EXIT_INTERRUPTED
from .logging_utils import setup_logging
from .options import DeployOptions
from .paths import (
    default_ledger_path,
    default_ns_table_path,
    default_result_csv,
    default_routes_map_path,
)
from .php_version import (
    DEFAULT_PHP_VERSION,
    format_php_version,
    normalize_php_version,
)
from .pipeline import Deployment
from .site_table import resolve_table_config_path


def _record_type(value: str) -> str:
    text = str(value).strip()
    if text.lower() == "auto":
        return "auto"
    upper = text.upper()
    if upper not in {"A", "AAAA"}:
        raise argparse.ArgumentTypeError("--record-type 只能是 auto、A 或 AAAA")
    return upper


def _scheme(value: str) -> str:
    text = str(value).strip().lower()
    if text in {"", "none"}:
        return ""
    if text not in {"auto", "http", "https"}:
        raise argparse.ArgumentTypeError(
            "--scheme 只能是 auto、http、https、none 或空值"
        )
    return text


def _php_version(value: str) -> str:
    try:
        return normalize_php_version(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"--php-version {exc}") from exc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="deploy_wpsitesonline",
        description=(
            "Deploy-WpSitesOnline 的 Python 主实现：把一批域名加入指定 Cloudflare 账号、"
            "写 NS 表、通过 API 域名商更新 NS（无 API 或账号未覆盖时标 manual、"
            "记录 ns_manual_reason 并生成手动待办 CSV）、在宝塔建空站、维护反代 routes.map 与 nginx，"
            "并等待 CF 激活。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "退出码：0=完成；1=存在失败项；3=激活等待超时；130=用户中断。\n"
            "日志与结果分流：进度写终端，结构化结果写 --result-csv；默认不打印任何密钥。\n"
            "存在 manual NS 待办时自动生成 <结果名>-manual-ns.csv；汇总会按原因与注册商分组，\n"
            "并给出后续 activation --trigger-check 与 cf-provision 命令。\n\n"
            "示例：\n"
            "  # 本地调试：只解析配置、生成 routes.map，不联网\n"
            "  python deploy_wpsitesonline.py --cf-account account2 "
            "--table /path/to/table.csv --local-debug\n\n"
            "  # 完整部署（服务器由主表服务器列推导，默认并发 5）\n"
            "  python deploy_wpsitesonline.py --cf-account account2 "
            "--table /path/to/table.csv\n\n"
            "  # 只做 CF zone/DNS + NS 表，不建站、不改 nginx\n"
            "  python deploy_wpsitesonline.py --server server2 --cf-account account2 "
            "--table /path/to/table.csv --skip-bt --skip-nginx\n\n"
            "  # 串行执行，便于小批量观察\n"
            "  python deploy_wpsitesonline.py --cf-account account2 "
            "--table /path/to/table.csv --one-by-one --limit 5\n\n"
            "  # 分批执行并降低进度输出频率\n"
            "  python deploy_wpsitesonline.py --cf-account account2 "
            "--table /path/to/table.csv --offset 5 --limit 5 --progress-interval 5\n\n"
            "  # 强制重跑指定阶段（其他已记录阶段仍按部署记录跳过）\n"
            "  python deploy_wpsitesonline.py --cf-account account2 "
            "--table /path/to/table.csv --force-stages provision,nginx\n\n"
            "  # 使用部署默认参数 JSON；命令行显式参数仍优先\n"
            "  python deploy_wpsitesonline.py --defaults /path/to/deploy_defaults.json\n"
        ),
    )
    defaults.add_defaults_arguments(parser)
    parser.add_argument(
        "--server",
        "--host",
        "--hostname",
        "--ip",
        dest="server",
        default="",
        help=(
            "服务器配置（servers.csv/server_config.json）中的服务器名称；可省略，由统一主表的服务器列推导，"
            "显式提供时必须与主表一致。"
        ),
    )
    parser.add_argument(
        "--cf-account",
        "--account",
        dest="cf_account",
        default="account1",
        help=(
            "Cloudflare 配置中的账号名/邮箱/序号；默认 account1。"
            "主表 cf_account（CF账号）列非空的行按表列账号执行，本参数仅作为表列为空的行的默认账号。"
        ),
    )
    parser.add_argument(
        "--table",
        "--from-table",
        dest="table",
        required=True,
        help=(
            "统一建站主表路径（CSV/TSV，默认英文表头并兼容中文别名，列顺序与多余列不影响读取）；"
            "未指定时可使用部署默认参数的 table 字段；"
            "支持可选 reverse_server/反代服务器 列按行指定入口目标（留空沿用服务器配置 ip_reverse）；"
            "旧无表头建站表会被拒绝。"
        ),
    )
    parser.add_argument(
        "--table-config",
        default="",
        help=(
            "表头与域名商别名配置 JSON（columns/registrars）；未指定时读取部署默认参数 "
            "paths.table_config，再回退 deploy_configs/site_table.json（存在才加载）。"
        ),
    )
    parser.add_argument(
        "--ns-table",
        "--to-table",
        dest="ns_table",
        default=str(default_ns_table_path()),
        help="CF 分配的 NS 结果 CSV；默认桌面 domains_nameservers.csv。",
    )
    parser.add_argument(
        "--routes-map",
        "--hostmap",
        dest="routes_map",
        default=str(default_routes_map_path()),
        help=(
            "本地 routes.map 路径；默认桌面 routes.map.conf。单反代目标沿用该路径；"
            "多个独立反代目标在同目录派生 <基名>.<反代IP>.conf；基础方案行不生成路由。"
        ),
    )
    parser.add_argument(
        "--server-config",
        default="",
        help="服务器配置文件路径（servers.csv 或旧版 server_config.json）；默认优先桌面 deploy_configs/servers.csv。",
    )
    parser.add_argument(
        "--cf-config",
        default="",
        help=(
            "Cloudflare 账号配置路径（CSV/Excel，或含 accounts 的旧版 JSON）；"
            "默认在 deploy_configs 中按 CSV、xlsx、xls、旧版 JSON 顺序查找。"
        ),
    )
    parser.add_argument(
        "--cf-defaults",
        default="",
        help=(
            "Cloudflare 默认参数 JSON 路径（顶层 ssl_mode、security_mode、"
            "default_forward_email；其中 default_forward_email 仅在账号无注册邮箱时兜底），"
            "与账号配置独立；省略时若账号配置为 CSV/Excel 则读取同目录 cf_config.json，"
            "旧版 JSON 账号配置则读取自身。"
        ),
    )
    parser.add_argument(
        "--spaceship-config",
        default="",
        help="Spaceship 配置路径；默认按 CSV 优先规则查找。",
    )
    parser.add_argument(
        "--ss-account",
        default="",
        help="Spaceship 账号名；默认使用配置中的 account。",
    )
    parser.add_argument(
        "--registrar-config",
        action="append",
        default=[],
        metavar="NAME=PATH",
        help=(
            "API 域名商配置，可重复；例如 --registrar-config hostinger=/path/hostiginer.csv。"
            "内置 spaceship、hostinger、namesilo、openprovider、ultahost；"
            "未指定时自动发现 domain_accounts 下同名配置。"
        ),
    )
    parser.add_argument(
        "--registrar-account",
        action="append",
        default=[],
        metavar="NAME=ACCOUNT",
        help="指定域名商使用的单个账号，可重复；不指定时多账号配置依次尝试全部账号。",
    )
    parser.add_argument(
        "--registrar-proxy",
        action="append",
        default=[],
        metavar="NAME=URL",
        help=(
            "指定域名商使用的显式代理，可重复；如 --registrar-proxy "
            "ultahost=http://127.0.0.1:7897。优先级：命令行 > 环境变量 > "
            "deploy_defaults.json。"
        ),
    )
    parser.add_argument(
        "--ultahost-proxy",
        default="",
        metavar="URL",
        help="等价于 --registrar-proxy ultahost=URL，供 Ultahost 常用代理快速覆盖。",
    )
    parser.add_argument(
        "--team-json",
        default="",
        help="人员到目录名的映射 JSON；默认尝试 C:/sites/wp_sites/SpiderTeam.json。",
    )
    parser.add_argument(
        "--offset",
        type=int,
        default=0,
        help="跳过解析后的前 N 个域名；默认 0，用于分批执行。",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="最多处理多少个域名；0 为不限，用于分批执行。",
    )
    parser.add_argument(
        "--sites-home",
        "--wwwroot",
        dest="sites_home",
        default="/www/wwwroot",
        help="宝塔站点总目录；默认 /www/wwwroot。",
    )
    parser.add_argument(
        "--remote-site-table",
        default="/www/site_table.conf",
        help="上传到目标服务器的站点表路径；默认 /www/site_table.conf。",
    )
    parser.add_argument(
        "--scheme",
        type=_scheme,
        default="auto",
        help="routes.map 的 proxy_pass 协议：auto/http/https/none；默认 auto。",
    )
    parser.add_argument(
        "--reverse-mode",
        choices=("base", "tenants"),
        default="tenants",
        help="反代模式：base 或 tenants；默认 tenants。",
    )
    parser.add_argument(
        "--admin-id",
        default=os.environ.get("SERVER_ADMIN_ID", ""),
        help="tenants 模式的管理员 ID；默认读 SERVER_ADMIN_ID。",
    )
    parser.add_argument(
        "--reverse-nginx-conf-dir",
        default="",
        help=(
            "独立反代 nginx 配置前缀；显式指定时统一覆盖所有独立反代目标，"
            "否则按各反代在 vps.vps_set 中的 nginx.prefix 读取。"
            "基础方案（反代=后端自身）不执行 routes，无需配置。"
        ),
    )
    parser.add_argument(
        "--record-type",
        type=_record_type,
        default="auto",
        help="DNS 记录类型：auto/A/AAAA；默认按每个域名的入口目标 IP 自动选择。",
    )
    proxied_group = parser.add_mutually_exclusive_group()
    proxied_group.add_argument(
        "--proxied",
        dest="proxied",
        action="store_true",
        default=True,
        help="DNS 记录开启 Cloudflare 代理（默认开启）。",
    )
    proxied_group.add_argument(
        "--no-proxied",
        dest="proxied",
        action="store_false",
        help="DNS 记录不开启 Cloudflare 代理（默认开启）。",
    )
    parser.add_argument(
        "--ttl",
        type=int,
        default=1,
        help="DNS TTL；1 表示 Auto，默认 1。",
    )
    wildcard_group = parser.add_mutually_exclusive_group()
    wildcard_group.add_argument(
        "--include-wildcard",
        dest="include_wildcard",
        action="store_true",
        default=False,
        help="同时写入泛解析 *.域名 的 A/AAAA 记录（默认只写 @ 与 www）。",
    )
    wildcard_group.add_argument(
        "--no-include-wildcard",
        dest="include_wildcard",
        action="store_false",
        help="不写入泛解析 *.域名 记录（覆盖默认参数中的开启配置）。",
    )
    parser.add_argument(
        "--ssl-mode",
        choices=("flexible", "full", "strict", "off"),
        default="",
        help="Cloudflare SSL 模式；默认读取 --cf-defaults 或同目录 cf_config.json 顶层 ssl_mode。",
    )
    parser.add_argument(
        "--forward-email",
        default="",
        help=(
            "整批显式指定网站域名邮箱转发目标；省略时按当前行 CF 账号解析："
            "账号配置 forward_email 列 > 账号注册邮箱 cf_api_email > "
            "默认参数 JSON 顶层 default_forward_email（仅账号无注册邮箱时兜底）。"
        ),
    )
    security_group = parser.add_mutually_exclusive_group()
    security_group.add_argument(
        "--security",
        dest="security",
        action="store_true",
        default=None,
        help="启用 Cloudflare 基础安全设置（always_use_https/browser_check）。",
    )
    security_group.add_argument(
        "--no-security",
        dest="security",
        action="store_false",
        help="不修改 Cloudflare 基础安全设置；覆盖 cf_config JSON 的 security_mode。",
    )
    optimize_group = parser.add_mutually_exclusive_group()
    optimize_group.add_argument(
        "--optimize",
        dest="optimize",
        action="store_true",
        default=None,
        help="启用 Cloudflare 免费加速设置（默认开启）。",
    )
    optimize_group.add_argument(
        "--no-optimize",
        dest="optimize",
        action="store_false",
        help="不修改 Cloudflare 免费加速设置。",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=5,
        help="各阶段默认并发数（1-20），默认 5。",
    )
    parser.add_argument(
        "--cf-workers",
        type=int,
        default=None,
        help="Cloudflare zone/DNS 并发；默认跟随 --workers。",
    )
    parser.add_argument(
        "--ss-workers",
        type=int,
        default=None,
        help="NS 更新并发（Spaceship 等 API 域名商）；默认跟随 --workers。",
    )
    parser.add_argument(
        "--bt-workers",
        type=int,
        default=None,
        help="宝塔建站并发；默认跟随 --workers。",
    )
    parser.add_argument(
        "--activation-workers",
        type=int,
        default=None,
        help="激活状态查询并发；默认跟随 --workers。",
    )
    parser.add_argument(
        "--bt-interval",
        type=float,
        default=0.5,
        help="宝塔 API 调用最小间隔（秒），默认 0.5；0 表示不额外等待。",
    )
    parser.add_argument(
        "--php-version",
        type=_php_version,
        default=DEFAULT_PHP_VERSION,
        metavar="VERSION",
        help=(
            f"宝塔建站使用的 PHP 版本（如 8.5 或 85），默认 {format_php_version(DEFAULT_PHP_VERSION)}；"
            "可在 deploy_defaults.json 的 deploy.php_version 配置；"
            "服务器未安装该版本时自动回退到已安装的最高 PHP 版本。"
        ),
    )
    parser.add_argument(
        "--cf-rate-interval",
        type=float,
        default=0.5,
        help="Cloudflare API 最小请求间隔（秒），默认 0.5。",
    )
    parser.add_argument(
        "--retry-gap",
        type=float,
        default=30.0,
        help="激活轮询间隔（秒），默认 30。",
    )
    parser.add_argument(
        "--max-retries",
        type=int,
        default=20,
        help="激活轮询最大轮数，默认 20（首轮检查 + 20 次重试）。",
    )
    parser.add_argument(
        "--wait-basic",
        type=float,
        default=0.0,
        help="首轮激活检查前的基础等待秒数，默认 0。",
    )
    parser.add_argument(
        "--progress-interval",
        type=float,
        default=2.0,
        help="批量进度输出最小间隔（秒），默认 2.0；0 表示关闭周期性进度。",
    )
    parser.add_argument(
        "--wait-log-interval",
        type=float,
        default=10.0,
        help="激活等待心跳输出间隔（秒），默认 10.0；0 表示关闭中间心跳。",
    )
    trigger_group = parser.add_mutually_exclusive_group()
    trigger_group.add_argument(
        "--trigger-check",
        dest="trigger_check",
        action="store_true",
        default=False,
        help="等待激活时对 pending zone 触发一次激活检查。",
    )
    trigger_group.add_argument(
        "--no-trigger-check",
        dest="trigger_check",
        action="store_false",
        help="等待激活时不触发 activation_check（覆盖默认参数中的开启配置）。",
    )
    parser.add_argument(
        "--local-debug",
        action="store_true",
        help="只做本地解析与 routes.map 生成，不联网、不写入远端。",
    )
    parser.add_argument(
        "--show-effective-config",
        action="store_true",
        help="解析并输出最终生效的部署配置（JSON，代理凭据打码）后退出，不执行部署。",
    )
    parser.add_argument(
        "--no-preflight",
        action="store_true",
        help="跳过 SSH 连通性预检（仍检查 ssh/scp 命令是否存在）。",
    )
    parser.add_argument(
        "--no-wait",
        action="store_true",
        help="不等待 CF 激活，创建/更新完成后立即结束。",
    )
    parser.add_argument(
        "--force-nginx",
        action="store_true",
        help="目标机 nginx reload 前先 pkill -9 nginx。",
    )
    parser.add_argument(
        "--one-by-one",
        action="store_true",
        help="各阶段内部并发数设为 1（NS、provision、宝塔阶段仍并行）。",
    )
    parser.add_argument(
        "--skip-routes",
        action="store_true",
        help=(
            "强制跳过 routes.map 远端更新；默认按主表解析结果处理："
            "基础方案（反代=后端自身）自动跳过，独立反代逐台更新。"
        ),
    )
    parser.add_argument(
        "--skip-cf", action="store_true", help="跳过 Cloudflare zone/DNS 阶段。"
    )
    parser.add_argument(
        "--skip-ns", action="store_true", help="跳过 API 域名商 NS 更新。"
    )
    parser.add_argument(
        "--allow-dnssec-risk",
        action="store_true",
        help="显式放行 DNSSEC 状态为 enabled/unknown 的域名继续更新 NS（不推荐，可能导致解析中断）。",
    )
    parser.add_argument(
        "--skip-provision",
        action="store_true",
        help="跳过 CF provision（DNS 补齐/SSL/邮箱/安全/加速）。",
    )
    parser.add_argument("--skip-bt", action="store_true", help="跳过宝塔建站。")
    parser.add_argument(
        "--skip-nginx", action="store_true", help="跳过目标机 nginx vhost 维护。"
    )
    parser.add_argument("--skip-activation", action="store_true", help="跳过激活等待。")
    verbosity = parser.add_mutually_exclusive_group()
    verbosity.add_argument(
        "--verbose", action="store_true", help="控制台输出调试详情（DEBUG）。"
    )
    verbosity.add_argument(
        "--quiet", action="store_true", help="控制台只输出警告与错误（WARNING）。"
    )
    parser.add_argument(
        "--log-file",
        default="",
        help=(
            "同时写 UTF-8 日志文件（DEBUG 级别，含线程名与第三方库详细日志）；"
            "建议放入 deploy_results/logs/ 等专门目录。"
        ),
    )
    parser.add_argument(
        "--result-csv",
        default="",
        help="结果 CSV 路径；默认与域名表同目录并带运行时间。",
    )
    parser.add_argument(
        "--no-result-csv",
        action="store_true",
        help="不写结果 CSV。",
    )
    parser.add_argument(
        "--deploy-ledger",
        "--ledger",
        "-L",
        dest="ledger",
        default="",
        metavar="PATH",
        help=(
            "部署记录 JSON 路径；默认桌面 deploy_results/<主表名>.deploy-ledger.json。"
            "记录按域名×阶段保存成功状态与参数指纹，参数一致时再次执行自动跳过。"
        ),
    )
    parser.add_argument(
        "--no-deploy-ledger",
        action="store_true",
        help="禁用部署记录：不读取已有跳过规则，也不写回本次成功记录。",
    )
    parser.add_argument(
        "--force-stages",
        "-F",
        default="",
        metavar="STAGES",
        help=(
            "强制重跑指定阶段，逗号分隔；可选 cf、ns、provision、bt、activation、"
            "routes、nginx 或 all。被强制阶段忽略部署记录并重跑。"
        ),
    )
    return parser


def _validate_workers(args: argparse.Namespace) -> tuple[int, int, int, int, int]:
    if not 1 <= args.workers <= 20:
        raise ConfigError("--workers 必须在 1 到 20 之间。")
    values = {
        "cf": args.cf_workers if args.cf_workers is not None else args.workers,
        "ss": args.ss_workers if args.ss_workers is not None else args.workers,
        "bt": args.bt_workers if args.bt_workers is not None else args.workers,
        "activation": (
            args.activation_workers
            if args.activation_workers is not None
            else args.workers
        ),
    }
    if args.one_by_one:
        for key, value in values.items():
            if value != 1:
                logging.getLogger("wp_site_deploy").warning(
                    "--one-by-one 已生效：%s 并发从 %d 改为 1", key, value
                )
        values = {key: 1 for key in values}
    for key, value in values.items():
        if not 1 <= value <= 20:
            raise ConfigError(f"{key} 并发数必须在 1 到 20 之间。")
    return (
        args.workers if not args.one_by_one else 1,
        values["cf"],
        values["ss"],
        values["bt"],
        values["activation"],
    )


def build_options(args: argparse.Namespace) -> DeployOptions:
    workers, cf_workers, ss_workers, bt_workers, activation_workers = _validate_workers(
        args
    )
    if args.cf_rate_interval < 0:
        raise ConfigError("--cf-rate-interval 不能为负数。")
    if args.retry_gap <= 0:
        raise ConfigError("--retry-gap 必须大于 0。")
    if args.max_retries < 0:
        raise ConfigError("--max-retries 不能为负数。")
    if args.wait_basic < 0:
        raise ConfigError("--wait-basic 不能为负数。")
    if args.offset < 0:
        raise ConfigError("--offset 不能为负数。")
    if args.limit < 0:
        raise ConfigError("--limit 不能为负数。")
    if args.progress_interval < 0:
        raise ConfigError("--progress-interval 不能为负数。")
    if args.wait_log_interval < 0:
        raise ConfigError("--wait-log-interval 不能为负数。")
    if args.ttl < 1:
        raise ConfigError("--ttl 必须大于等于 1。")
    if args.bt_interval < 0:
        raise ConfigError("--bt-interval 不能为负数。")
    ssl_mode = str(args.ssl_mode or "").strip()
    try:
        php_version = normalize_php_version(args.php_version)
    except ValueError as exc:
        raise ConfigError(f"--php-version：{exc}") from exc
    forward_email, forward_email_fallback = defaults.effective_forward_email(
        args
    )
    default_email_prefixes = defaults.effective_default_email_prefixes(args)

    table = Path(args.table).expanduser()
    if not table.exists():
        raise ConfigError(f"域名表不存在：{table}")
    table_config: Path | None = None
    if args.table_config:
        table_config = resolve_table_config_path(args.table_config)
        if table_config is None:
            raise ConfigError(f"建站表别名配置不存在：{args.table_config}")

    server_config = config.resolve_server_config_path(args.server_config)
    cf_config: Path | None = None
    if args.cf_config:
        cf_config = config.resolve_cf_config_path(args.cf_config)
    elif not args.local_debug and not args.skip_cf:
        cf_config = config.resolve_cf_config_path(None)
    cf_defaults = config.resolve_cf_defaults_path(
        args.cf_defaults or None,
        accounts_path=cf_config,
    )

    registrar_configs, registrar_accounts, registrar_proxies = (
        defaults.effective_registrar_options(args)
    )
    if args.spaceship_config:
        spaceship_config: Path | None = config.resolve_spaceship_config_path(
            args.spaceship_config
        )
    elif not args.local_debug and not args.skip_ns and not args.skip_cf:
        if "spaceship" in registrar_configs:
            spaceship_config = None
        else:
            try:
                spaceship_config = config.resolve_spaceship_config_path(None)
            except ConfigError:
                # 未找到 Spaceship 默认配置时，允许使用其他已注册域名商适配器的默认配置；
                # 若最终没有任何可用域名商，预检阶段会统一报错。
                spaceship_config = None
    else:
        spaceship_config = None
    if args.spaceship_config and spaceship_config is not None:
        registrar_configs["spaceship"] = spaceship_config
    elif spaceship_config is not None:
        registrar_configs.setdefault("spaceship", spaceship_config)
    if args.ss_account:
        registrar_accounts["spaceship"] = args.ss_account
    for name, path in registrar_configs.items():
        if not Path(path).exists():
            raise ConfigError(f"域名商 {name} 配置文件不存在：{path}")

    team_json = config.resolve_team_json_path(args.team_json)

    result_csv: Path | None
    if args.no_result_csv:
        result_csv = None
    elif args.result_csv:
        result_csv = Path(args.result_csv).expanduser()
    else:
        result_csv = default_result_csv(
            table, getattr(args, "_defaults_results_dir", "") or None
        )

    if args.no_deploy_ledger and args.ledger:
        raise ConfigError("--no-deploy-ledger 不能与 --deploy-ledger/--ledger 同时使用。")
    force_stages = ledger_module.parse_force_stages(args.force_stages)
    if args.no_deploy_ledger and force_stages:
        raise ConfigError("--no-deploy-ledger 不能与 --force-stages 同时使用。")
    ledger_path: Path | None = None
    if not args.no_deploy_ledger:
        ledger_path = (
            Path(args.ledger).expanduser()
            if args.ledger
            else default_ledger_path(table)
        )

    metadata = {"ss_account": args.ss_account}
    return DeployOptions(
        server_name=args.server,
        cf_account=args.cf_account,
        table=table,
        ns_table=Path(args.ns_table).expanduser(),
        routes_map=Path(args.routes_map).expanduser(),
        server_config=server_config,
        offset=args.offset,
        limit=args.limit,
        cf_config=cf_config,
        cf_defaults=cf_defaults,
        spaceship_config=spaceship_config,
        registrar_configs={key: str(value) for key, value in registrar_configs.items()},
        registrar_accounts=registrar_accounts,
        registrar_proxies=registrar_proxies,
        team_json=team_json,
        sites_home=args.sites_home,
        remote_site_table=args.remote_site_table,
        php_version=php_version,
        scheme=args.scheme,
        reverse_mode=args.reverse_mode,
        admin_id=args.admin_id,
        reverse_nginx_conf_dir=args.reverse_nginx_conf_dir,
        record_type=args.record_type,
        proxied=args.proxied,
        ttl=args.ttl,
        include_wildcard=args.include_wildcard,
        ssl_mode=ssl_mode,
        forward_email=forward_email,
        forward_email_fallback=forward_email_fallback,
        default_email_prefixes=default_email_prefixes,
        security=args.security,
        optimize=args.optimize,
        workers=workers,
        cf_workers=cf_workers,
        ss_workers=ss_workers,
        bt_workers=bt_workers,
        bt_interval=args.bt_interval,
        activation_workers=activation_workers,
        cf_rate_interval=args.cf_rate_interval,
        retry_gap=args.retry_gap,
        max_retries=args.max_retries,
        wait_basic=args.wait_basic,
        progress_interval=args.progress_interval,
        wait_log_interval=args.wait_log_interval,
        trigger_check=args.trigger_check,
        local_debug=args.local_debug,
        no_preflight=args.no_preflight,
        no_wait=args.no_wait,
        force_nginx=args.force_nginx,
        one_by_one=args.one_by_one,
        skip_routes=args.skip_routes,
        skip_cf=args.skip_cf,
        skip_ns=args.skip_ns,
        allow_dnssec_risk=args.allow_dnssec_risk,
        skip_provision=args.skip_provision,
        skip_bt=args.skip_bt,
        skip_nginx=args.skip_nginx,
        skip_activation=args.skip_activation,
        verbose=args.verbose,
        quiet=args.quiet,
        log_file=args.log_file,
        result_csv=result_csv,
        deploy_ledger=not args.no_deploy_ledger,
        ledger_path=ledger_path,
        force_stages=force_stages,
        metadata=metadata,
        table_config=table_config,
    )


def main(argv: list[str] | None = None) -> int:
    try:
        parser = build_parser()
        args, profile = defaults.parse_args_with_defaults(
            parser, argv, program="deploy_wpsitesonline"
        )
    except ConfigError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_FAILED
    if bool(getattr(args, "show_effective_config", False)):
        try:
            options = build_options(args)
        except DeployError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return EXIT_FAILED
        payload = {
            "defaults": {
                "path": str(profile.path) if profile.path else "",
                "source": profile.source,
                "warnings": list(profile.warnings),
            },
            "options": defaults.options_summary(options),
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    logger = setup_logging(
        verbose=bool(args.verbose),
        quiet=bool(args.quiet),
        log_file=str(args.log_file or ""),
    )
    if profile.loaded:
        logger.info("部署默认参数：%s", defaults.defaults_log_target(profile))
    defaults.log_profile_warnings(profile, logger)
    try:
        options = build_options(args)
        return Deployment(options, logger).run()
    except DeployError as exc:
        logger.error("%s", exc)
        return EXIT_FAILED
    except KeyboardInterrupt:
        logger.warning("用户中断")
        return EXIT_INTERRUPTED
    except Exception:
        logger.exception("部署失败")
        return EXIT_FAILED


if __name__ == "__main__":
    raise SystemExit(main())
