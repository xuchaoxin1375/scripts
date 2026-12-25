from __future__ import annotations

import pytest

from wp_site_deploy.email_prefixes import (
    MAX_EMAIL_PREFIXES,
    normalize_email_prefixes,
    parse_row_email_prefixes,
)


def test_normalize_email_prefixes_splits_dedupes_and_lowercases() -> None:
    assert normalize_email_prefixes("Support, contact；support") == "support,contact"
    assert normalize_email_prefixes(["Support", "info"]) == "support,info"
    assert normalize_email_prefixes("") == ""
    assert normalize_email_prefixes(None) == ""


def test_normalize_email_prefixes_rejects_full_address_and_invalid_tokens() -> None:
    with pytest.raises(ValueError, match="本地部分"):
        normalize_email_prefixes("support@example.com")
    with pytest.raises(ValueError, match="邮箱前缀不合法"):
        normalize_email_prefixes("bad prefix!")
    with pytest.raises(ValueError, match="连续点"):
        normalize_email_prefixes("support..team")
    with pytest.raises(ValueError, match="最多"):
        normalize_email_prefixes(
            [f"p{i}" for i in range(MAX_EMAIL_PREFIXES + 1)]
        )


def test_parse_row_email_prefixes_blank_default_and_explicit_catch_all() -> None:
    assert parse_row_email_prefixes("") == (False, "")
    assert parse_row_email_prefixes("   ") == (False, "")
    assert parse_row_email_prefixes("catch-all") == (True, "")
    assert parse_row_email_prefixes("*") == (True, "")
    assert parse_row_email_prefixes("Support, Contact") == (
        True,
        "support,contact",
    )
    with pytest.raises(ValueError):
        parse_row_email_prefixes("support@example.com")
