"""飞书本地配置 CSV 的发现、读取与校验。

配置文件只放本地凭据与常用默认值，不提交仓库。默认路径为
``deploy_configs/feishu_config.csv``；``FEISHU_CONFIG_PATH`` 可覆盖路径，
显式路径优先级最高。
"""

from __future__ import annotations

import csv
import io
import os
from dataclasses import dataclass, field
from pathlib import Path

from ..errors import ConfigError
from ..paths import deploy_configs_dir
from ..text_codec import TextDecodeError, decode_text_bytes

FEISHU_CONFIG_FILENAME = "feishu_config.csv"
ENV_CONFIG_PATH = "FEISHU_CONFIG_PATH"

FIELD_NAMES = (
    "app_id",
    "app_secret",
    "base_url",
    "spreadsheet_url",
    "spreadsheet_token",
    "sheet_id",
    "sheet_name",
    "status_column",
    "pending_value",
    "result_column",
    "time_column",
    "notes",
)
_REQUIRED_FIELDS = ("app_id", "app_secret")


@dataclass(frozen=True)
class FeishuConfig:
    """从 CSV 读取的单行飞书配置；``path`` 记录实际加载的文件。"""

    path: Path | None = None
    app_id: str = ""
    app_secret: str = field(default="", repr=False)
    base_url: str = ""
    spreadsheet_url: str = ""
    spreadsheet_token: str = ""
    sheet_id: str = ""
    sheet_name: str = ""
    status_column: str = ""
    pending_value: str = ""
    result_column: str = ""
    time_column: str = ""
    notes: str = ""

    @property
    def has_credentials(self) -> bool:
        return bool(self.app_id and self.app_secret)


def default_config_path() -> Path:
    return deploy_configs_dir() / FEISHU_CONFIG_FILENAME


def resolve_config_path(
    explicit: str | Path | None = None,
    *,
    disabled: bool = False,
) -> Path | None:
    """解析飞书配置路径：显式参数 > 环境变量 > 默认目录；未找到返回 None。"""
    if disabled:
        if explicit not in (None, ""):
            raise ConfigError("--feishu-config 与 --no-feishu-config 不能同时使用。")
        return None
    if explicit not in (None, ""):
        path = Path(str(explicit)).expanduser()
        if not path.is_file():
            raise ConfigError(f"飞书配置文件不存在：{path}")
        return path
    env_path = os.environ.get(ENV_CONFIG_PATH, "").strip()
    if env_path:
        path = Path(env_path).expanduser()
        if not path.is_file():
            raise ConfigError(f"{ENV_CONFIG_PATH} 指向的飞书配置文件不存在：{path}")
        return path
    candidate = default_config_path()
    return candidate if candidate.is_file() else None


def _parse_config_text(text: str, path: Path) -> FeishuConfig:
    try:
        rows = list(csv.reader(io.StringIO(text), strict=True))
    except csv.Error as exc:
        raise ConfigError(f"解析飞书配置文件失败：{path}（{exc}）") from exc
    nonempty = [row for row in rows if any(cell.strip() for cell in row)]
    if not nonempty:
        raise ConfigError(f"飞书配置文件为空：{path}")

    header_row = list(nonempty[0])
    while header_row and not header_row[-1].strip():
        header_row.pop()
    headers = [cell.strip().lower() for cell in header_row]
    if not headers:
        raise ConfigError(f"飞书配置文件缺少表头：{path}")
    if any(not name for name in headers):
        raise ConfigError(f"飞书配置文件表头存在空列名：{path}")
    duplicates = sorted({name for name in headers if headers.count(name) > 1})
    if duplicates:
        raise ConfigError(
            f"飞书配置文件表头重复：{'、'.join(duplicates)}（{path}）"
        )
    unknown = sorted(set(headers) - set(FIELD_NAMES))
    if unknown:
        raise ConfigError(
            f"飞书配置文件包含未知列：{'、'.join(unknown)}；"
            f"允许列：{'、'.join(FIELD_NAMES)}（{path}）"
        )
    missing = [name for name in _REQUIRED_FIELDS if name not in headers]
    if missing:
        raise ConfigError(
            f"飞书配置文件缺少必需列：{'、'.join(missing)}（{path}）"
        )

    data_rows = nonempty[1:]
    if not data_rows:
        raise ConfigError(f"飞书配置文件缺少数据行：{path}")
    if len(data_rows) > 1:
        raise ConfigError(
            f"飞书配置文件仅支持一行数据（当前 {len(data_rows)} 行）：{path}"
        )
    row = data_rows[0]
    extra_cells = row[len(headers) :]
    if any(cell.strip() for cell in extra_cells):
        raise ConfigError(f"飞书配置文件数据行列数超过表头：{path}")
    values = {
        name: (row[index].strip() if index < len(row) else "")
        for index, name in enumerate(headers)
    }
    return FeishuConfig(
        path=path,
        **{name: values.get(name, "") for name in FIELD_NAMES},
    )


def load_feishu_config(
    explicit: str | Path | None = None,
    *,
    disabled: bool = False,
) -> FeishuConfig:
    """读取本地飞书配置 CSV；未找到文件时返回空配置。"""
    path = resolve_config_path(explicit, disabled=disabled)
    if path is None:
        return FeishuConfig()
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ConfigError(f"读取飞书配置文件失败：{path}（{exc}）") from exc
    try:
        text = decode_text_bytes(raw).text
    except TextDecodeError as exc:
        raise ConfigError(f"读取飞书配置文件失败：{path}（{exc}）") from exc
    return _parse_config_text(text, path)
