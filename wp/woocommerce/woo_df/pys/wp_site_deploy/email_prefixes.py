"""站点域名邮箱前缀白名单的规范化与校验。"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

MANAGED_EMAIL_PREFIX_RULE_PREFIX = "wp-site:prefix:"
MAX_EMAIL_PREFIXES = 200
_EMAIL_PREFIX_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._+-]{0,63}$")
_CATCH_ALL_TOKENS = frozenset({"catch-all", "catchall", "all", "*"})


def normalize_email_prefixes(value: Any) -> str:
    """把前缀配置归一化为小写、去重、逗号分隔的本地部分字符串。

    支持字符串（逗号、中文逗号、分号或空白分隔）与字符串列表；只填写
    邮箱本地部分（如 ``support``），不接受完整邮箱地址或通配符。
    """
    if value is None:
        return ""
    if isinstance(value, str):
        parts = re.split(r"[,，;；\s]+", value.strip())
    elif isinstance(value, Iterable):
        parts = [str(item).strip() for item in value]
    else:
        parts = [str(value).strip()]
    result: list[str] = []
    for raw in parts:
        token = str(raw or "").strip().lower()
        if not token:
            continue
        if "@" in token:
            raise ValueError(
                f"邮箱前缀只能填写本地部分（如 support），不能包含 @：{raw!r}"
            )
        if token.endswith(".") or ".." in token:
            raise ValueError(f"邮箱前缀首尾不能是点，也不能包含连续点：{raw!r}")
        if not _EMAIL_PREFIX_PATTERN.fullmatch(token):
            raise ValueError(
                f"邮箱前缀不合法：{raw!r}；只允许小写字母开头，包含字母、数字、"
                "点、下划线、加号或连字符，最长 64 个字符"
            )
        if token not in result:
            result.append(token)
    if len(result) > MAX_EMAIL_PREFIXES:
        raise ValueError(
            f"邮箱前缀数量超过上限：{len(result)}（最多 {MAX_EMAIL_PREFIXES} 个）"
        )
    return ",".join(result)


def parse_row_email_prefixes(value: Any) -> tuple[bool, str]:
    """解析主表行的邮箱前缀配置，返回 (是否显式配置, 规范化前缀)。

    空单元格或缺少列返回 ``(False, "")``，表示沿用默认配置或 catch-all；
    显式写 ``catch-all``、``all`` 或 ``*`` 表示该行明确切回 catch-all。
    """
    text = str(value or "").strip()
    if not text:
        return False, ""
    if text.lower() in _CATCH_ALL_TOKENS:
        return True, ""
    return True, normalize_email_prefixes(text)
