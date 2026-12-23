"""宝塔建站使用的 PHP 版本规范化与展示。"""

from __future__ import annotations

import re
from typing import Any

DEFAULT_PHP_VERSION = "85"
_PHP_VERSION_RE = re.compile(r"^(?:(\d)\.(\d)|(\d{2}))$")


def normalize_php_version(value: Any) -> str:
    """把 ``8.5`` / ``85`` 规范为宝塔 API 使用的两位版本号。"""
    text = str(value if value is not None else "").strip()
    if not text:
        raise ValueError("PHP 版本不能为空。")
    match = _PHP_VERSION_RE.fullmatch(text)
    if not match:
        raise ValueError("PHP 版本格式应为 8.5 或 85（如 7.4、8.2、85）。")
    code = match.group(3) or f"{match.group(1)}{match.group(2)}"
    if code == "00":
        raise ValueError("PHP 版本不能是纯静态 00。")
    return code


def format_php_version(value: Any) -> str:
    """把宝塔两位版本号格式化为 ``8.5`` 便于日志与文档展示。"""
    code = normalize_php_version(value)
    return f"{code[0]}.{code[1]}"
