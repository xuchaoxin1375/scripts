"""读取用户文本文件的编码兼容工具。

解码顺序：UTF-8 / UTF-32 / UTF-16 BOM 先按 BOM 对应的编码严格解码；
无 BOM 时先严格尝试 UTF-8，失败后回退 GB18030（兼容 GB2312/GBK）。
BOM 与内容不一致或全部编码均失败时抛出 :class:`TextDecodeError`。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

_UTF8_BOM = b"\xef\xbb\xbf"
_UTF32_BOMS = (b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")
_UTF16_BOMS = (b"\xff\xfe", b"\xfe\xff")


class TextDecodeError(ValueError):
    """文件编码无法识别，或内容与 BOM 声明不一致。"""


@dataclass(frozen=True)
class DecodedText:
    """解码结果；``encoding`` 为实际采用的编码名。"""

    text: str
    encoding: str

    @property
    def is_utf8(self) -> bool:
        return self.encoding in {"utf-8", "utf-8-sig"}


def decode_text_bytes(data: bytes) -> DecodedText:
    """按 BOM/UTF-8/GB18030 顺序解码文本字节。"""
    if data.startswith(_UTF8_BOM):
        try:
            return DecodedText(data.decode("utf-8-sig"), "utf-8-sig")
        except UnicodeDecodeError as exc:
            raise TextDecodeError("文件带 UTF-8 BOM 但内容不是有效 UTF-8") from exc
    if data.startswith(_UTF32_BOMS):
        try:
            return DecodedText(data.decode("utf-32"), "utf-32")
        except UnicodeDecodeError as exc:
            raise TextDecodeError("文件带 UTF-32 BOM 但内容不是有效 UTF-32") from exc
    if data.startswith(_UTF16_BOMS):
        try:
            return DecodedText(data.decode("utf-16"), "utf-16")
        except UnicodeDecodeError as exc:
            raise TextDecodeError("文件带 UTF-16 BOM 但内容不是有效 UTF-16") from exc
    try:
        return DecodedText(data.decode("utf-8"), "utf-8")
    except UnicodeDecodeError:
        pass
    try:
        return DecodedText(data.decode("gb18030"), "gb18030")
    except UnicodeDecodeError as exc:
        raise TextDecodeError(
            "已尝试 UTF-8、UTF-16/UTF-32（带 BOM）与 GB18030（兼容 GB2312/GBK）；"
            "请另存为 UTF-8"
        ) from exc


def read_text_file(path: Path) -> DecodedText:
    """读取文件字节并按 :func:`decode_text_bytes` 解码。"""
    return decode_text_bytes(path.read_bytes())


def encoding_warning(
    path: Path | str,
    decoded: DecodedText,
    *,
    hint: str = "建议另存为 UTF-8",
) -> str:
    """非 UTF-8 回退时生成统一提示；UTF-8 返回空字符串。"""
    if decoded.encoding == "gb18030":
        return (
            f"{path} 不是 UTF-8 编码，已按 GB18030（兼容 GB2312/GBK）解码；{hint}"
        )
    if decoded.encoding in {"utf-16", "utf-32"}:
        label = "UTF-16" if decoded.encoding == "utf-16" else "UTF-32"
        return (
            f"{path} 为 {label} 编码，已按 {label} 解码（兼容 Excel Unicode 文本）；"
            f"{hint}"
        )
    return ""
