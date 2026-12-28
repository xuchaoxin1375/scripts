# -*- coding: utf-8 -*-
"""Cloudflare Email Routing 管理工具。

复用 cloudflare_dns_tool.py 的认证、限流与重试实现，提供账号级目标邮箱、
zone 级路由设置、命名路由规则、catch-all 与子地址匹配的管理入口。

主要能力：
- 账号级目标邮箱：列出、添加（触发验证邮件）、删除（支持 --dry-run 预览）。
- zone 级路由：setup 仅配置邮箱路由（补齐 DNS、启用、可选 catch-all），
  status 只读汇总设置、catch-all、命名规则、所需 DNS 与目标验证状态。
- 命名路由规则：列出、创建 forward/drop、更新启停与转发目标、删除。
- catch-all：设置 forward/drop/disable；subaddress：开启或关闭 + 子地址匹配。

退出码：
- 0：命令成功完成。
- 1：参数、API 或状态错误。
- 2：操作已受理但需要人工跟进（目标邮箱待验证或 zone 未激活）。
- 130：用户中断。

常用示例（全局参数放在子命令之前）：
  python cloudflare_email_routing_tool.py -s account1 addresses list
  python cloudflare_email_routing_tool.py -s account1 addresses add inbox@example.org
  python cloudflare_email_routing_tool.py -s account1 addresses delete inbox@example.org --dry-run
  python cloudflare_email_routing_tool.py -s account1 setup example.com --forward-to inbox@example.org
  python cloudflare_email_routing_tool.py -s account1 rules add example.com --address support --forward-to inbox@example.org
  python cloudflare_email_routing_tool.py -s account1 rules list example.com
  python cloudflare_email_routing_tool.py -s account1 rules update example.com RULE_ID --disable
  python cloudflare_email_routing_tool.py -s account1 subaddress example.com on
  python cloudflare_email_routing_tool.py -s account1 catch-all set example.com --forward-to inbox@example.org
  python cloudflare_email_routing_tool.py -s account1 status example.com
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from threading import Event
from typing import Any, Optional, Sequence

import cloudflare_dns_tool as cf

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_PENDING = 2
EXIT_INTERRUPTED = 130
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
EMAIL_MAX_LENGTH = 90


def normalize_email(raw: str) -> str:
    """校验并归一化邮箱地址（Cloudflare 目标地址/规则值上限 90 字符）。"""
    email = (raw or "").strip().lower()
    if not email:
        raise ValueError("邮箱地址不能为空")
    if len(email) > EMAIL_MAX_LENGTH:
        raise ValueError(
            f"邮箱地址过长（Cloudflare 接口上限 {EMAIL_MAX_LENGTH} 字符）: {raw}"
        )
    if ".." in email or not EMAIL_RE.match(email):
        raise ValueError(f"邮箱地址格式不正确: {raw}")
    return email


def normalize_rule_address(raw: str, zone_name: str) -> str:
    """路由规则地址支持本地部分或完整邮箱；本地部分自动补 @zone。"""
    text = (raw or "").strip()
    if not text:
        raise ValueError("路由规则地址不能为空")
    if "@" not in text:
        text = f"{text}@{zone_name}"
    return normalize_email(text)


def reject_same_zone_target(zone_name: str, email: str) -> None:
    """拒绝目标邮箱与当前 zone 同域的转发配置（会形成 Email Routing 循环）。"""
    if cf.email_target_matches_zone(zone_name, email):
        raise ValueError(
            f"转发目标 {email} 与当前域名 {zone_name} 相同，会形成转发循环；"
            "请改用当前域名之外的已验证目标邮箱"
        )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cloudflare_email_routing_tool.py",
        description="Cloudflare Email Routing 管理工具：目标邮箱、路由规则、catch-all、子地址与状态核对。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
退出码：
  0=成功；1=参数/API/状态错误；2=已受理但需人工跟进（目标待验证或 zone 未激活）；130=中断

常用示例（全局参数放在子命令之前）：
  python cloudflare_email_routing_tool.py -s account1 addresses list
  python cloudflare_email_routing_tool.py -s account1 addresses add inbox@example.org
  python cloudflare_email_routing_tool.py -s account1 addresses delete inbox@example.org --dry-run
  python cloudflare_email_routing_tool.py -s account1 setup example.com --forward-to inbox@example.org
  python cloudflare_email_routing_tool.py -s account1 rules add example.com --address support --forward-to inbox@example.org
  python cloudflare_email_routing_tool.py -s account1 rules list example.com
  python cloudflare_email_routing_tool.py -s account1 rules update example.com RULE_ID --disable
  python cloudflare_email_routing_tool.py -s account1 rules delete example.com RULE_ID --dry-run
  python cloudflare_email_routing_tool.py -s account1 subaddress example.com on
  python cloudflare_email_routing_tool.py -s account1 catch-all set example.com --forward-to inbox@example.org
  python cloudflare_email_routing_tool.py -s account1 status example.com
  python cloudflare_email_routing_tool.py -s account1 --json --quiet status example.com

限制：转发目标邮箱不能与当前 zone 同域（会形成转发循环）；配置命令会直接拒绝。
        """,
    )
    parser.add_argument(
        "-C",
        "--config",
        default=cf.CF_CONFIG_PATH,
        help="账号配置文件路径（CSV/Excel 或含 accounts 的旧版 JSON，多账号）。",
    )
    parser.add_argument(
        "-s",
        "--select-account",
        nargs="?",
        const=cf.SELECT_ACCOUNT_INTERACTIVE,
        default=None,
        metavar="ACCOUNT",
        help="选择配置中的账号；除 addresses list 外需要定位到唯一账号（仅配置一个账号时可省略）。",
    )
    parser.add_argument("-t", "--token", default=None, help="Cloudflare API Token。")
    parser.add_argument(
        "-e", "--email", default=None, help="Cloudflare 账号邮箱（配合 --api-key）。"
    )
    parser.add_argument(
        "-k",
        "--key",
        "--api-key",
        dest="api_key",
        default=None,
        help="Cloudflare Global API Key。",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="以 JSON 输出；日志改道 stderr，stdout 只保留机器可解析结果。",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="把人类可读日志改道 stderr（--json 隐含此行为）。",
    )
    parser.add_argument(
        "-P",
        "--proxy",
        action="append",
        default=None,
        metavar="URL",
        help="出口代理，可多次使用；仅支持 http/https，URL 凭据只用于连接、不写日志。",
    )
    parser.add_argument(
        "--request-interval",
        type=float,
        default=cf.CONSERVATIVE_REQUEST_INTERVAL,
        metavar="SECONDS",
        help="相邻 Cloudflare API 请求的最小间隔，默认 0.5 秒；0 表示不额外限速。",
    )
    parser.set_defaults(show_secrets=False)

    subparsers = parser.add_subparsers(
        dest="command", required=True, metavar="COMMAND"
    )

    addresses = subparsers.add_parser(
        "addresses", help="管理账号级目标邮箱（验证后可被同账号所有域名复用）"
    )
    addresses_sub = addresses.add_subparsers(
        dest="addresses_action", required=True, metavar="ACTION"
    )
    addresses_sub.add_parser("list", help="列出当前账号（或全部账号）的目标邮箱及验证状态")
    addresses_add = addresses_sub.add_parser(
        "add", help="添加目标邮箱并触发 Cloudflare 验证邮件"
    )
    addresses_add.add_argument("email", metavar="EMAIL", help="要添加的目标邮箱")
    addresses_delete = addresses_sub.add_parser(
        "delete", help="删除目标邮箱；指向它的转发规则会被 Cloudflare 自动停用"
    )
    addresses_delete.add_argument("email", metavar="EMAIL", help="要删除的目标邮箱")
    addresses_delete.add_argument(
        "--dry-run", action="store_true", help="只显示将删除的目标，不调用删除接口"
    )

    rules = subparsers.add_parser("rules", help="管理 zone 的命名路由规则（不含 catch-all）")
    rules_sub = rules.add_subparsers(
        dest="rules_action", required=True, metavar="ACTION"
    )
    rules_list = rules_sub.add_parser("list", help="列出指定域名的命名路由规则")
    rules_list.add_argument("domain", metavar="DOMAIN", help="Cloudflare zone 域名")
    rules_add = rules_sub.add_parser("add", help="创建命名路由规则")
    rules_add.add_argument("domain", metavar="DOMAIN", help="Cloudflare zone 域名")
    rules_add.add_argument(
        "--address",
        required=True,
        metavar="ADDRESS",
        help="本地部分或完整收件地址；只写本地部分时自动补 @DOMAIN",
    )
    rules_add_action = rules_add.add_mutually_exclusive_group(required=True)
    rules_add_action.add_argument(
        "--forward-to", metavar="EMAIL", help="转发到账号内已验证目标邮箱"
    )
    rules_add_action.add_argument("--drop", action="store_true", help="丢弃匹配邮件，不转发")
    rules_add.add_argument("--name", default="", metavar="NAME", help="规则名称（可选）")
    rules_add.add_argument(
        "--disabled", action="store_true", help="创建为禁用状态（默认启用）"
    )
    rules_update = rules_sub.add_parser(
        "update", help="更新命名规则的启停状态或 forward 动作目标"
    )
    rules_update.add_argument("domain", metavar="DOMAIN", help="Cloudflare zone 域名")
    rules_update.add_argument("rule_id", metavar="RULE_ID", help="路由规则 ID")
    rules_update.add_argument(
        "--forward-to", metavar="EMAIL", help="把 forward 目标改为已验证邮箱"
    )
    rules_update_toggle = rules_update.add_mutually_exclusive_group()
    rules_update_toggle.add_argument("--enable", action="store_true", help="启用规则")
    rules_update_toggle.add_argument("--disable", action="store_true", help="禁用规则")
    rules_update.add_argument(
        "--dry-run", action="store_true", help="只显示当前规则与计划变更，不调用更新接口"
    )
    rules_delete = rules_sub.add_parser("delete", help="删除命名路由规则")
    rules_delete.add_argument("domain", metavar="DOMAIN", help="Cloudflare zone 域名")
    rules_delete.add_argument("rule_id", metavar="RULE_ID", help="路由规则 ID")
    rules_delete.add_argument(
        "--dry-run", action="store_true", help="只显示将删除的规则，不调用删除接口"
    )

    status = subparsers.add_parser(
        "status", help="只读查看 zone 的路由设置、catch-all、命名规则与所需 DNS"
    )
    status.add_argument("domain", metavar="DOMAIN", help="Cloudflare zone 域名")

    setup = subparsers.add_parser(
        "setup", help="仅配置邮箱路由：补齐 DNS、启用并可选设置 catch-all（不改 SSL/安全/加速）"
    )
    setup.add_argument("domain", metavar="DOMAIN", help="Cloudflare zone 域名")
    setup.add_argument(
        "--forward-to", required=True, metavar="EMAIL", help="catch-all 转发目标邮箱"
    )
    setup.add_argument(
        "--no-catch-all", action="store_true", help="只启用路由并补齐 DNS，不设置 catch-all"
    )

    catch_all = subparsers.add_parser("catch-all", help="设置 catch-all 规则")
    catch_all_sub = catch_all.add_subparsers(
        dest="catch_all_action", required=True, metavar="ACTION"
    )
    catch_all_set = catch_all_sub.add_parser(
        "set", help="设置 catch-all 的转发目标、丢弃动作或禁用状态"
    )
    catch_all_set.add_argument("domain", metavar="DOMAIN", help="Cloudflare zone 域名")
    catch_all_set_action = catch_all_set.add_mutually_exclusive_group(required=True)
    catch_all_set_action.add_argument(
        "--forward-to", metavar="EMAIL", help="转发到账号内已验证目标邮箱"
    )
    catch_all_set_action.add_argument("--drop", action="store_true", help="丢弃匹配邮件")
    catch_all_set_action.add_argument(
        "--disable", action="store_true", help="禁用 catch-all（保留现有动作）"
    )

    subaddress = subparsers.add_parser(
        "subaddress", help="开启或关闭 zone 的 + 子地址匹配"
    )
    subaddress.add_argument("domain", metavar="DOMAIN", help="Cloudflare zone 域名")
    subaddress.add_argument("state", choices=["on", "off"], help="on=开启，off=关闭")

    return parser


def account_name(account: dict) -> str:
    return str(account.get("name") or account.get("email") or "unknown")


def require_single_account(accounts: list[dict], action: str) -> dict:
    if len(accounts) == 1:
        return accounts[0]
    names = ", ".join(account_name(account) for account in accounts[:8])
    if len(accounts) > 8:
        names += f" ...(共 {len(accounts)} 个)"
    raise ValueError(
        f"{action} 需要单个 Cloudflare 账号，请用 -s/--select-account 指定；"
        f"当前账号: {names or '(无)'}"
    )


def build_proxy_pool(args: argparse.Namespace) -> Optional[cf.ProxyPool]:
    if not args.proxy:
        return None
    urls: list[str] = []
    for raw in args.proxy:
        urls.append(cf.validate_proxy_url(raw))
    return cf.ProxyPool(urls)


def build_updater(
    account: dict,
    args: argparse.Namespace,
    stop_event: Event,
    rate_limiter: Optional[cf.ApiRateLimiter],
    proxy_pool: Optional[cf.ProxyPool],
) -> cf.CloudflareDNSUpdater:
    return cf.CloudflareDNSUpdater(
        auth_method=account["auth_method"],
        api_token=account.get("token"),
        api_email=account.get("email"),
        api_key=account.get("key"),
        account_name=account_name(account),
        stop_event=stop_event,
        rate_limiter=rate_limiter,
        proxy_pool=proxy_pool,
    )


def resolve_zone(
    updater: cf.CloudflareDNSUpdater, domain: str
) -> tuple[dict, str, str]:
    target = (domain or "").strip()
    if not target:
        raise ValueError("域名不能为空")
    zone = updater.get_zone_by_name(target)
    if not zone:
        raise ValueError(f"未在当前账号找到 zone: {target}")
    zone_id = str(zone.get("id") or "").strip()
    if not zone_id:
        raise ValueError(f"zone {target} 缺少有效 id")
    zone_name = str(zone.get("name") or target).strip().lower()
    return zone, zone_id, zone_name


def require_verified_target(
    updater: cf.CloudflareDNSUpdater, email: str
) -> dict:
    target = normalize_email(email)
    address = updater.find_email_routing_address(target)
    if address is None:
        raise ValueError(
            f"目标邮箱未在账号中添加: {target}；请先执行 addresses add，"
            "并在目标邮箱完成 Cloudflare 验证"
        )
    if not address.get("verified"):
        raise ValueError(
            f"目标邮箱尚未验证: {target}；请在收件箱点击验证邮件，"
            "或到 Cloudflare 控制台 Destination Addresses 重发验证邮件"
        )
    return address


def _unwrap_result(payload: Any) -> Any:
    if isinstance(payload, dict) and "result" in payload:
        return payload.get("result")
    return payload


def load_address_map(updater: cf.CloudflareDNSUpdater) -> tuple[dict[str, bool], str]:
    try:
        addresses = updater.list_email_routing_addresses()
    except Exception as exc:  # noqa: BLE001 - status 汇总需要保留其余可读信息
        return {}, str(exc)
    result: dict[str, bool] = {}
    for item in addresses:
        if isinstance(item, str):
            result[item.strip().lower()] = False
        elif isinstance(item, dict):
            email = str(item.get("email") or "").strip().lower()
            if email:
                result[email] = bool(item.get("verified"))
    return result, ""


def action_targets(rule: dict) -> list[str]:
    targets: list[str] = []
    for action in rule.get("actions") or []:
        if not isinstance(action, dict) or action.get("type") != "forward":
            continue
        value = action.get("value")
        if isinstance(value, list):
            targets.extend(str(item) for item in value if item)
        elif value:
            targets.append(str(value))
    return targets


def rule_address(rule: dict) -> str:
    for matcher in rule.get("matchers") or []:
        if isinstance(matcher, dict) and matcher.get("type") == "literal":
            value = matcher.get("value")
            if value:
                return str(value)
    return "(all)"


def rule_action_text(rule: dict) -> str:
    parts: list[str] = []
    for action in rule.get("actions") or []:
        if not isinstance(action, dict):
            continue
        action_type = str(action.get("type") or "")
        value = action.get("value")
        if isinstance(value, list):
            target = ", ".join(str(item) for item in value if item)
        else:
            target = str(value or "")
        parts.append(f"{action_type}->{target}" if target else action_type)
    return "; ".join(parts) or "(none)"


def emit_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def handle_addresses(
    args: argparse.Namespace,
    accounts: list[dict],
    stop_event: Event,
    rate_limiter: Optional[cf.ApiRateLimiter],
    proxy_pool: Optional[cf.ProxyPool],
) -> int:
    action = args.addresses_action
    if action == "list":
        results: list[dict[str, Any]] = []
        failed = False
        for account in accounts:
            name = account_name(account)
            try:
                updater = build_updater(
                    account, args, stop_event, rate_limiter, proxy_pool
                )
                addresses = updater.list_email_routing_addresses()
                results.append({"account": name, "addresses": addresses})
            except Exception as exc:  # noqa: BLE001 - 多账号列表保留其余账号结果
                failed = True
                results.append({"account": name, "error": str(exc)})
                if not args.json:
                    print(
                        f"[ERROR] 账号 {name} 读取目标邮箱失败: {exc}",
                        file=sys.stderr,
                    )
        if args.json:
            emit_json({"accounts": results})
        else:
            for item in results:
                if "error" in item:
                    continue
                addresses = item["addresses"]
                cf.log_print(
                    f"[ADDRESSES] 账号={item['account']} 数量={len(addresses)}"
                )
                if not addresses:
                    cf.log_print("  (无目标邮箱)")
                for address in addresses:
                    if isinstance(address, dict):
                        email = address.get("email", "")
                        verified = "yes" if address.get("verified") else "no"
                        ident = address.get("id", "")
                        cf.log_print(
                            f"  {email}\tverified={verified}\tid={ident}"
                        )
                    elif isinstance(address, str):
                        cf.log_print(f"  {address}\tverified=no\tid=")
        return EXIT_ERROR if failed else EXIT_OK

    account = require_single_account(accounts, f"addresses {action}")
    updater = build_updater(account, args, stop_event, rate_limiter, proxy_pool)
    name = account_name(account)
    if action == "add":
        email = normalize_email(args.email)
        existing = updater.find_email_routing_address(email)
        if existing is not None:
            verified = bool(existing.get("verified"))
            message = (
                "目标邮箱已验证，可直接用于转发规则"
                if verified
                else "目标邮箱已存在但尚未验证；请在收件箱点击验证邮件，"
                "或到 Cloudflare 控制台 Destination Addresses 重发验证邮件"
            )
            result = {
                "account": name,
                "email": email,
                "verified": verified,
                "created": False,
                "status": "verified" if verified else "pending_verification",
                "message": message,
            }
            if args.json:
                emit_json(result)
            else:
                cf.log_print(f"[ADDRESSES] {email}: {message}")
            return EXIT_OK if verified else EXIT_PENDING
        updater.create_email_routing_address(email)
        result = {
            "account": name,
            "email": email,
            "verified": False,
            "created": True,
            "status": "pending_verification",
            "message": "已添加目标邮箱，Cloudflare 已发送验证邮件；"
            "请到收件箱（含垃圾箱）点击验证链接后重跑",
        }
        if args.json:
            emit_json(result)
        else:
            cf.log_print(f"[ADDRESSES] {email}: {result['message']}")
        return EXIT_PENDING
    if action == "delete":
        email = normalize_email(args.email)
        existing = updater.find_email_routing_address(email)
        if existing is None:
            print(f"[ERROR] 目标邮箱不存在: {email}", file=sys.stderr)
            return EXIT_ERROR
        address_id = str(existing.get("id") or "").strip()
        if not address_id:
            print(
                f"[ERROR] 目标邮箱 {email} 缺少地址 ID（旧格式响应无法安全删除）",
                file=sys.stderr,
            )
            return EXIT_ERROR
        message = "目标邮箱删除后，所有以它为目标的转发规则会被 Cloudflare 自动停用"
        if args.dry_run:
            result = {
                "account": name,
                "email": email,
                "id": address_id,
                "dry_run": True,
                "message": f"将删除目标邮箱；{message}",
            }
            if args.json:
                emit_json(result)
            else:
                cf.log_print(
                    f"[DRY-RUN] 将删除目标邮箱 {email} (id={address_id})；{message}"
                )
            return EXIT_OK
        updater.delete_email_routing_address(address_id)
        result = {
            "account": name,
            "email": email,
            "id": address_id,
            "dry_run": False,
            "message": f"目标邮箱已删除；{message}",
        }
        if args.json:
            emit_json(result)
        else:
            cf.log_print(f"[ADDRESSES] {result['message']}")
        return EXIT_OK
    raise ValueError(f"未知 addresses 操作: {action}")


def handle_rules(
    args: argparse.Namespace,
    accounts: list[dict],
    stop_event: Event,
    rate_limiter: Optional[cf.ApiRateLimiter],
    proxy_pool: Optional[cf.ProxyPool],
) -> int:
    action = args.rules_action
    account = require_single_account(accounts, f"rules {action}")
    updater = build_updater(account, args, stop_event, rate_limiter, proxy_pool)
    zone, zone_id, zone_name = resolve_zone(updater, args.domain)
    name = account_name(account)

    if action == "list":
        rules = updater.list_email_routing_rules(zone_id)
        if args.json:
            emit_json(
                {
                    "account": name,
                    "zone": zone_name,
                    "zone_id": zone_id,
                    "rules": rules,
                }
            )
        else:
            cf.log_print(
                f"[RULES] 账号={name} zone={zone_name} 规则数={len(rules)}"
            )
            if not rules:
                cf.log_print("  (无命名规则)")
            for rule in rules:
                enabled_text = "yes" if rule.get("enabled") else "no"
                cf.log_print(
                    f"  {rule.get('id', '')}\tenabled={enabled_text}\t"
                    f"{rule_address(rule)} -> {rule_action_text(rule)}"
                )
        return EXIT_OK

    if action == "add":
        address = normalize_rule_address(args.address, zone_name)
        forward_email = ""
        if args.drop:
            payload = updater.create_email_routing_rule(
                zone_id,
                address,
                drop=True,
                name=args.name,
                enabled=not args.disabled,
            )
        else:
            forward_email = normalize_email(args.forward_to)
            reject_same_zone_target(zone_name, forward_email)
            require_verified_target(updater, forward_email)
            payload = updater.create_email_routing_rule(
                zone_id,
                address,
                forward_email=forward_email,
                name=args.name,
                enabled=not args.disabled,
            )
        result = {
            "account": name,
            "zone": zone_name,
            "zone_id": zone_id,
            "rule": _unwrap_result(payload),
        }
        if args.json:
            emit_json(result)
        else:
            rule = result["rule"] if isinstance(result["rule"], dict) else {}
            action_text = (
                rule_action_text(rule)
                if rule
                else ("drop" if args.drop else f"forward->{forward_email}")
            )
            cf.log_print(
                f"[RULES] 已创建规则 id={rule.get('id', '')} "
                f"{address} -> {action_text}"
            )
        return EXIT_OK

    if action == "update":
        if args.forward_to is None and not args.enable and not args.disable:
            raise ValueError(
                "rules update 至少需要指定 --forward-to、--enable 或 --disable 之一"
            )
        forward_email = (
            normalize_email(args.forward_to)
            if args.forward_to is not None
            else None
        )
        if forward_email is not None:
            reject_same_zone_target(zone_name, forward_email)
            require_verified_target(updater, forward_email)
        if args.dry_run:
            current = updater.get_email_routing_rule(zone_id, args.rule_id)
            result = {
                "account": name,
                "zone": zone_name,
                "zone_id": zone_id,
                "rule_id": args.rule_id,
                "dry_run": True,
                "current": current,
                "planned": {
                    "enabled": True
                    if args.enable
                    else False
                    if args.disable
                    else current.get("enabled"),
                    "forward_to": forward_email,
                },
            }
            if args.json:
                emit_json(result)
            else:
                cf.log_print(
                    f"[DRY-RUN] 将更新规则 {args.rule_id}: "
                    f"enabled={result['planned']['enabled']}, "
                    f"forward_to={forward_email or '(不变)'}"
                )
            return EXIT_OK
        enabled = True if args.enable else False if args.disable else None
        payload = updater.update_email_routing_rule(
            zone_id,
            args.rule_id,
            enabled=enabled,
            forward_email=forward_email,
        )
        result = {
            "account": name,
            "zone": zone_name,
            "zone_id": zone_id,
            "rule": _unwrap_result(payload),
        }
        if args.json:
            emit_json(result)
        else:
            rule = result["rule"] if isinstance(result["rule"], dict) else {}
            cf.log_print(
                f"[RULES] 已更新规则 id={rule.get('id', args.rule_id)} "
                f"enabled={'yes' if rule.get('enabled') else 'no'} "
                f"{rule_address(rule) if rule else ''}"
            )
        return EXIT_OK

    if action == "delete":
        current = updater.get_email_routing_rule(zone_id, args.rule_id)
        if args.dry_run:
            result = {
                "account": name,
                "zone": zone_name,
                "zone_id": zone_id,
                "rule_id": args.rule_id,
                "dry_run": True,
                "rule": current,
                "message": "将删除规则；该地址的邮件之后会落入已启用的 catch-all，否则会被拒绝",
            }
            if args.json:
                emit_json(result)
            else:
                cf.log_print(
                    f"[DRY-RUN] 将删除规则 {args.rule_id} "
                    f"({rule_address(current)} -> {rule_action_text(current)})；"
                    "删除后邮件将落入已启用的 catch-all，否则被拒绝"
                )
            return EXIT_OK
        payload = updater.delete_email_routing_rule(zone_id, args.rule_id)
        result = {
            "account": name,
            "zone": zone_name,
            "zone_id": zone_id,
            "rule_id": args.rule_id,
            "deleted": _unwrap_result(payload),
            "message": "规则已删除；该地址的邮件之后会落入已启用的 catch-all，否则会被拒绝",
        }
        if args.json:
            emit_json(result)
        else:
            cf.log_print(f"[RULES] {result['message']}")
        return EXIT_OK

    raise ValueError(f"未知 rules 操作: {action}")


def handle_status(
    args: argparse.Namespace,
    accounts: list[dict],
    stop_event: Event,
    rate_limiter: Optional[cf.ApiRateLimiter],
    proxy_pool: Optional[cf.ProxyPool],
) -> int:
    account = require_single_account(accounts, "status")
    updater = build_updater(account, args, stop_event, rate_limiter, proxy_pool)
    zone, zone_id, zone_name = resolve_zone(updater, args.domain)
    name = account_name(account)
    warnings: list[str] = []
    settings: dict = {}
    settings_error = ""
    try:
        settings = updater.get_email_routing_settings(zone_id, raise_errors=True)
    except Exception as exc:  # noqa: BLE001 - 汇总其余可读信息
        settings_error = str(exc)
        warnings.append(f"读取路由设置失败: {exc}")
    enabled = bool(settings.get("enabled")) if settings else False
    catch_all: dict = {}
    rules: list[dict] = []
    required: list[dict] = []
    if not settings_error:
        try:
            rules = updater.list_email_routing_rules(zone_id)
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"读取命名规则失败: {exc}")
        if enabled:
            try:
                catch_all = updater.get_email_routing_catch_all(zone_id)
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"读取 catch-all 失败: {exc}")
            try:
                required = updater.get_email_routing_required_records(zone_id)
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"读取所需 DNS 记录失败: {exc}")
        else:
            warnings.append("Email Routing 未启用")
    address_map, address_error = load_address_map(updater)
    if address_error:
        warnings.append(f"读取账号目标邮箱失败: {address_error}")
    target_emails: list[str] = []
    for rule in [catch_all, *rules]:
        if isinstance(rule, dict):
            for target in action_targets(rule):
                key = target.strip().lower()
                if key and key not in target_emails:
                    target_emails.append(key)
    for target in target_emails:
        if cf.email_target_matches_zone(zone_name, target):
            warnings.append(f"转发目标使用当前域名下的地址，会形成转发循环: {target}")
        if address_error:
            continue
        if target not in address_map:
            warnings.append(f"转发目标未在账号目标邮箱中: {target}")
        elif not address_map[target]:
            warnings.append(f"转发目标尚未验证: {target}")
    result = {
        "account": name,
        "zone": zone_name,
        "zone_id": zone_id,
        "zone_status": str(zone.get("status") or ""),
        "routing": settings,
        "routing_enabled": enabled,
        "catch_all": catch_all,
        "rules": rules,
        "required_dns_records": required,
        "targets": address_map,
        "warnings": warnings,
    }
    if args.json:
        emit_json(result)
    else:
        cf.log_print(
            f"[STATUS] 账号={name} zone={zone_name} zone_status={result['zone_status']} "
            f"routing={'enabled' if enabled else 'disabled'}"
        )
        if settings:
            cf.log_print(
                f"  subaddress={settings.get('support_subaddress')} "
                f"skip_wizard={settings.get('skip_wizard')}"
            )
        if catch_all:
            cf.log_print(
                f"  catch-all: enabled={'yes' if catch_all.get('enabled') else 'no'} "
                f"action={rule_action_text(catch_all)}"
            )
        else:
            cf.log_print("  catch-all: (未读取或未配置)")
        cf.log_print(f"  命名规则: {len(rules)} 条")
        for rule in rules:
            cf.log_print(
                f"    {rule.get('id', '')}\tenabled={'yes' if rule.get('enabled') else 'no'}\t"
                f"{rule_address(rule)} -> {rule_action_text(rule)}"
            )
        if required:
            cf.log_print(f"  所需 DNS 记录: {len(required)} 条")
            for record in required:
                priority = (
                    f" priority={record.get('priority')}"
                    if record.get("priority") is not None
                    else ""
                )
                cf.log_print(
                    f"    {record.get('type', '')} {record.get('name', '')} -> "
                    f"{record.get('content', '')}{priority}"
                )
        for warning in warnings:
            cf.log_print(f"  [WARN] {warning}")
    return EXIT_ERROR if settings_error else EXIT_OK


def handle_setup(
    args: argparse.Namespace,
    accounts: list[dict],
    stop_event: Event,
    rate_limiter: Optional[cf.ApiRateLimiter],
    proxy_pool: Optional[cf.ProxyPool],
) -> int:
    account = require_single_account(accounts, "setup")
    updater = build_updater(account, args, stop_event, rate_limiter, proxy_pool)
    zone, zone_id, zone_name = resolve_zone(updater, args.domain)
    name = account_name(account)
    zone_status = str(zone.get("status") or "").lower()
    if zone_status != "active":
        message = (
            f"zone 状态为 {zone_status or 'unknown'}；Email Routing 要求 zone 为 active，"
            "请等待激活后重跑"
        )
        result = {
            "account": name,
            "zone": zone_name,
            "zone_id": zone_id,
            "status": "deferred:requires-active-zone",
            "message": message,
        }
        if args.json:
            emit_json(result)
        else:
            cf.log_print(f"[SETUP] {message}")
        return EXIT_PENDING
    forward_email = normalize_email(args.forward_to)
    status, message, records = updater.configure_email_routing(
        zone_id,
        zone_name,
        forward_email,
        catch_all=not args.no_catch_all,
    )
    result = {
        "account": name,
        "zone": zone_name,
        "zone_id": zone_id,
        "forward_email": forward_email,
        "catch_all": not args.no_catch_all,
        "status": status,
        "message": message,
        "records": records,
    }
    if args.json:
        emit_json(result)
    else:
        cf.log_print(f"[SETUP] zone={zone_name} status={status}: {message}")
        for record_status in records:
            cf.log_print(f"  {record_status}")
    if status == "ok":
        return EXIT_OK
    if status == "pending_verification":
        return EXIT_PENDING
    return EXIT_ERROR


def handle_catch_all(
    args: argparse.Namespace,
    accounts: list[dict],
    stop_event: Event,
    rate_limiter: Optional[cf.ApiRateLimiter],
    proxy_pool: Optional[cf.ProxyPool],
) -> int:
    account = require_single_account(accounts, "catch-all set")
    updater = build_updater(account, args, stop_event, rate_limiter, proxy_pool)
    zone, zone_id, zone_name = resolve_zone(updater, args.domain)
    name = account_name(account)
    forward_email: Optional[str] = None
    if args.forward_to is not None:
        forward_email = normalize_email(args.forward_to)
        reject_same_zone_target(zone_name, forward_email)
        require_verified_target(updater, forward_email)
    payload = updater.set_email_routing_catch_all(
        zone_id,
        enabled=not args.disable,
        forward_email=forward_email,
        drop=bool(args.drop),
    )
    catch_all = _unwrap_result(payload)
    result = {
        "account": name,
        "zone": zone_name,
        "zone_id": zone_id,
        "catch_all": catch_all,
    }
    if args.json:
        emit_json(result)
    else:
        rule = catch_all if isinstance(catch_all, dict) else {}
        cf.log_print(
            f"[CATCH-ALL] zone={zone_name} "
            f"enabled={'yes' if rule.get('enabled') else 'no'} "
            f"action={rule_action_text(rule) if rule else '(updated)'}"
        )
    return EXIT_OK


def handle_subaddress(
    args: argparse.Namespace,
    accounts: list[dict],
    stop_event: Event,
    rate_limiter: Optional[cf.ApiRateLimiter],
    proxy_pool: Optional[cf.ProxyPool],
) -> int:
    account = require_single_account(accounts, "subaddress")
    updater = build_updater(account, args, stop_event, rate_limiter, proxy_pool)
    zone, zone_id, zone_name = resolve_zone(updater, args.domain)
    name = account_name(account)
    enabled = args.state == "on"
    payload = updater.update_email_routing_settings(
        zone_id, support_subaddress=enabled
    )
    result = {
        "account": name,
        "zone": zone_name,
        "zone_id": zone_id,
        "support_subaddress": enabled,
        "settings": _unwrap_result(payload),
    }
    if args.json:
        emit_json(result)
    else:
        cf.log_print(
            f"[SUBADDRESS] zone={zone_name} support_subaddress={'on' if enabled else 'off'}"
        )
    return EXIT_OK


def dispatch(
    args: argparse.Namespace,
    accounts: list[dict],
    stop_event: Event,
    rate_limiter: Optional[cf.ApiRateLimiter],
    proxy_pool: Optional[cf.ProxyPool],
) -> int:
    handlers = {
        "addresses": handle_addresses,
        "rules": handle_rules,
        "status": handle_status,
        "setup": handle_setup,
        "catch-all": handle_catch_all,
        "subaddress": handle_subaddress,
    }
    handler = handlers.get(args.command)
    if handler is None:
        raise ValueError(f"未知命令: {args.command}")
    return handler(args, accounts, stop_event, rate_limiter, proxy_pool)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cf.QUIET = bool(getattr(args, "quiet", False) or getattr(args, "json", False))
    if args.request_interval < 0:
        print("--request-interval 不能为负数", file=sys.stderr)
        return EXIT_ERROR
    stop_event = Event()
    rate_limiter: Optional[cf.ApiRateLimiter] = None
    if args.request_interval > 0:
        rate_limiter = cf.ApiRateLimiter(
            min_interval=args.request_interval, stop_event=stop_event
        )
    try:
        proxy_pool = build_proxy_pool(args)
    except ValueError as exc:
        print(f"参数错误: {exc}", file=sys.stderr)
        return EXIT_ERROR
    try:
        accounts = cf.build_accounts(args)
        return dispatch(args, accounts, stop_event, rate_limiter, proxy_pool)
    except KeyboardInterrupt:
        print("已中断", file=sys.stderr)
        return EXIT_INTERRUPTED
    except Exception as exc:  # noqa: BLE001 - CLI 入口统一转为非零退出码
        print(f"[ERROR] {exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
