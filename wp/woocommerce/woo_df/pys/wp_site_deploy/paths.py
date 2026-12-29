"""默认路径解析。

所有默认值都允许命令行覆盖；这里只集中维护“在本仓库/本机通常放在哪里”，
避免各模块各写一份路径常量，也避免把真实账号信息写进代码。
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

from .errors import ConfigError

PYS_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = PYS_DIR.parents[3]


def desktop_dir() -> Path:
    """优先使用 ``DESKTOP`` 环境变量，否则使用用户桌面。"""
    explicit = os.environ.get("DESKTOP", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    return Path.home() / "Desktop"


def deploy_configs_dir() -> Path:
    """部署配置目录；``DEPLOY_CONFIGS`` 可覆盖。"""
    explicit = os.environ.get("DEPLOY_CONFIGS", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    return desktop_dir() / "deploy_configs"


def run_stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def first_existing(candidates: Iterable[Path]) -> Path | None:
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return None


def resolve_input_path(
    explicit: str | Path | None,
    candidates: Iterable[Path],
    *,
    label: str,
    must_exist: bool = True,
) -> Path:
    """显式路径优先；否则按候选顺序找第一个存在的文件。"""
    if explicit not in (None, ""):
        path = Path(str(explicit)).expanduser()
        if must_exist and not path.exists():
            raise ConfigError(f"{label}不存在：{path}")
        return path

    found = first_existing(candidates)
    if found is not None:
        return found
    if must_exist:
        joined = "、".join(str(item) for item in candidates)
        raise ConfigError(f"未找到{label}；已检查：{joined}")
    return next(iter(candidates))


def default_ns_table_path() -> Path:
    return desktop_dir() / "domains_nameservers.csv"


def default_routes_map_path() -> Path:
    return desktop_dir() / "routes.map.conf"


def default_server_config_candidates() -> list[Path]:
    """服务器配置默认候选：优先全量宽表 servers.csv，旧版 JSON 兜底。"""
    base = deploy_configs_dir()
    return [base / "servers.csv", base / "server_config.json"]


def default_cf_config_candidates() -> list[Path]:
    """Cloudflare 账号配置默认候选；表格优先，JSON 仅作旧版内联账号回退。

    默认参数 JSON（cf_config.json）由 ``resolve_cf_defaults_path`` 独立解析，
    不与账号配置候选混用。
    """
    base = deploy_configs_dir()
    return [
        base / "cf_config.csv",
        base / "cf_config.xlsx",
        base / "cf_config.xls",
        base / "cf_config.json",
    ]


def default_cf_defaults_filename() -> str:
    return "cf_config.json"


def default_team_json_candidates() -> list[Path]:
    explicit = os.environ.get("WP_TEAM_JSON", "").strip()
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    candidates.extend(
        [
            Path("C:/sites/wp_sites/SpiderTeam.json"),
            Path.home() / "sites" / "wp_sites" / "SpiderTeam.json",
        ]
    )
    return candidates


def default_result_csv(
    table_path: Path, results_dir: str | Path | None = None
) -> Path:
    base = Path(results_dir) if results_dir else table_path.parent
    return base / f"deploy_wpsitesonline-{table_path.stem}-{run_stamp()}.csv"


def default_stage_result_csv(
    source_path: Path,
    stage: str,
    results_dir: str | Path | None = None,
) -> Path:
    source = Path(source_path)
    base = Path(results_dir) if results_dir else source.parent
    return base / f"stage_{stage}-{source.stem}-{run_stamp()}.csv"


def deploy_results_dir() -> Path:
    """部署记录等专属产物的默认目录；``DEPLOY_RESULTS_DIR`` 可覆盖。"""
    explicit = os.environ.get("DEPLOY_RESULTS_DIR", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    return desktop_dir() / "deploy_results"


def default_ledger_path(table_path: Path) -> Path:
    """部署记录默认路径：桌面 deploy_results/<主表名>.deploy-ledger.json。"""
    return deploy_results_dir() / f"{Path(table_path).stem}.deploy-ledger.json"
