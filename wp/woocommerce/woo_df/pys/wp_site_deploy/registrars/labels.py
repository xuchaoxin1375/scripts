"""域名商与手动 NS 原因的展示文案。

结果 CSV 使用稳定的代码值，终端汇总与手动待办 CSV 使用本模块的中文文案，
避免在引擎、报告和表格输出中重复维护一套映射。
"""

from __future__ import annotations

MANUAL_REASON_NO_API_PROVIDER = "no-api-provider"
MANUAL_REASON_REGISTRAR_NOT_INTEGRATED = "registrar-not-integrated"
MANUAL_REASON_PROVIDER_NOT_CONFIGURED = "provider-not-configured"
MANUAL_REASON_ACCOUNT_NOT_COVERED = "account-not-covered"
MANUAL_REASON_UNMATCHED_PROVIDER = "unmatched-provider"
MANUAL_REASON_READ_ONLY_PROVIDER = "read-only-provider"

MANUAL_REASON_LABELS: dict[str, str] = {
    MANUAL_REASON_NO_API_PROVIDER: "未配置可用的 API 域名商",
    MANUAL_REASON_REGISTRAR_NOT_INTEGRATED: "注册商未接入 API 适配器",
    MANUAL_REASON_PROVIDER_NOT_CONFIGURED: "该注册商已有适配器但本次未加载可用配置",
    MANUAL_REASON_ACCOUNT_NOT_COVERED: "已接入 API 但当前配置账号未找到该域名",
    MANUAL_REASON_UNMATCHED_PROVIDER: "未命中任何已配置 API 域名商",
    MANUAL_REASON_READ_ONLY_PROVIDER: "域名商适配器只读，不支持更新 NS",
}

REGISTRAR_DISPLAY_NAMES: dict[str, str] = {
    "spaceship": "Spaceship",
    "ultahost": "Ultahost",
    "hostinger": "Hostinger",
    "namesilo": "NameSilo",
    "openprovider": "OpenProvider",
    "westcn": "西部数码",
    "wix": "Wix",
    "truehost": "Truehost",
    "godaddy": "GoDaddy",
    "namecheap": "Namecheap",
    "aliyun": "阿里云",
    "tencentcloud": "腾讯云",
}


def manual_reason_text(reason: str) -> str:
    """把 ``ns_manual_reason`` 代码转换为用户可读说明。"""
    key = str(reason or "").strip()
    return MANUAL_REASON_LABELS.get(key, key or "未说明原因")


def registrar_display_name(registrar: str) -> str:
    """把主表规范化后的注册商标识转换为展示名。"""
    key = str(registrar or "").strip().lower()
    if not key:
        return "(未填写)"
    return REGISTRAR_DISPLAY_NAMES.get(key, str(registrar).strip())
