"""robots.txt 规则重写。

与 PowerShell ``Update-WpSitesRobots`` 保持同一语义：
- 移除已有 ``Sitemap:`` 行（大小写不敏感）；
- 保留其余规则与空行；
- 追加三条 ``https://www.<域名>/sitemap_*.xml``；
- 输出 UTF-8 无 BOM、LF 换行，重复执行结果一致；
- 目标文件不存在时优先从仓库模板初始化。
"""

from __future__ import annotations

import os
import re
import uuid
from pathlib import Path

from ..errors import ConfigError
from ..paths import REPO_ROOT
from ..text_codec import TextDecodeError, decode_text_bytes

SITEMAP_FILES = (
    "sitemap_index.xml",
    "sitemap_more.xml",
    "sitemap_new.xml",
)
_SITEMAP_LINE = re.compile(r"^\s*Sitemap\s*:", re.IGNORECASE)


def default_robots_template() -> Path:
    return REPO_ROOT / "wp" / "woocommerce" / "woo_df" / "sh" / "robots.txt"


def normalize_robots_domain(value: object) -> str:
    """规范化 robots 使用的裸域名；非法时抛出 ConfigError。"""
    domain = str(value or "").strip().lower()
    domain = re.sub(r"^https?://", "", domain)
    domain = re.split(r"[/?#]", domain, maxsplit=1)[0]
    domain = re.sub(r"^www\.", "", domain)
    domain = domain.rstrip(".")
    if (
        not domain
        or not re.fullmatch(r"[a-z0-9.-]+", domain)
        or "." not in domain
        or ".." in domain
    ):
        raise ConfigError(f"无效域名: [{value}]。请提供形如 example.com 的域名。")
    return domain


def rewrite_robots_content(content: str, domain: str) -> str:
    """按域名重写 robots 文本内容；返回 UTF-8 文本（LF 结尾）。"""
    normalized = normalize_robots_domain(domain)
    raw = str(content or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = raw.split("\n") if raw else []
    kept = [line for line in lines if not _SITEMAP_LINE.match(line)]
    while kept and not kept[-1].strip():
        kept.pop()

    output = list(kept)
    if output:
        output.append("")
    site_url = f"https://www.{normalized}"
    output.extend(f"Sitemap: {site_url}/{name}" for name in SITEMAP_FILES)
    return "\n".join(output) + "\n"


def _read_robots_text(path: Path) -> str:
    try:
        return decode_text_bytes(path.read_bytes()).text
    except OSError as exc:
        raise ConfigError(f"读取 robots.txt 失败：{path}（{exc}）") from exc
    except TextDecodeError as exc:
        raise ConfigError(f"robots.txt 编码无法识别：{path}；{exc}") from exc


def update_robots_file(
    path: str | Path,
    domain: str,
    *,
    template_path: str | Path | None = None,
) -> Path:
    """更新 robots.txt；文件不存在时优先使用模板初始化。"""
    target = Path(path).expanduser()
    parent = target.parent
    if not parent.exists() or not parent.is_dir():
        raise ConfigError(f"robots.txt 所在目录不存在: [{parent}]。")

    content = ""
    if target.is_file():
        content = _read_robots_text(target)
    else:
        candidate = (
            Path(template_path).expanduser()
            if template_path not in (None, "")
            else default_robots_template()
        )
        if candidate.is_file():
            content = _read_robots_text(candidate)

    new_content = rewrite_robots_content(content, domain)
    tmp = parent / f".robots.txt.tmp.{uuid.uuid4().hex}"
    try:
        tmp.write_bytes(new_content.encode("utf-8"))
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return target
