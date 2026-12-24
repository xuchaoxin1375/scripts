from __future__ import annotations

import pytest

from wp_site_deploy.text_codec import (
    TextDecodeError,
    decode_text_bytes,
    encoding_warning,
)

SAMPLE = "域名,数据采集员\nexample.com,张三\n"


def test_decode_utf8_boms_and_utf16_utf32() -> None:
    utf8_bom = decode_text_bytes(SAMPLE.encode("utf-8-sig"))
    assert (utf8_bom.text, utf8_bom.encoding) == (SAMPLE, "utf-8-sig")
    assert encoding_warning("table.csv", utf8_bom) == ""

    for encoding in ("utf-16", "utf-32"):
        decoded = decode_text_bytes(SAMPLE.encode(encoding))
        assert decoded.text == SAMPLE
        assert decoded.encoding == encoding
        warning = encoding_warning("table.csv", decoded)
        assert encoding.upper() in warning


def test_decode_gb18030_fallback_and_warning() -> None:
    decoded = decode_text_bytes("域名\t数据采集员\n".encode("gbk"))
    assert decoded.text == "域名\t数据采集员\n"
    assert decoded.encoding == "gb18030"
    warning = encoding_warning("table.csv", decoded)
    assert "GB18030" in warning
    assert "GB2312" in warning
    assert "GBK" in warning


def test_decode_invalid_bom_and_unknown_bytes_fail() -> None:
    with pytest.raises(TextDecodeError, match="UTF-8 BOM"):
        decode_text_bytes(b"\xef\xbb\xbf\xff")
    with pytest.raises(TextDecodeError, match="UTF-16 BOM"):
        decode_text_bytes(b"\xff\xfe\x00")
    with pytest.raises(TextDecodeError, match="编码无法识别|已尝试"):
        decode_text_bytes(b"\xff\xff\xff")
