"""Unit tests for image_scraper module."""

import pytest

from image_scraper import (
    construct_image_url,
    extract_media_id_metadata,
    sanitize_filename,
)


class TestConstructImageURL:
    """URL construction from media_id, year, month, quality."""

    def test_basic_url(self):
        url = construct_image_url("2806345", "2026", "5", "800w")
        assert (
            url
            == "https://i.mdel.net/i/db/2026/5/2806345/2806345-800w.jpg"
        )

    def test_default_quality(self):
        """Should use config DEFAULT_QUALITY when quality omitted."""
        url = construct_image_url("2806345", "2026", "5")
        assert url.endswith("-800w.jpg")

    def test_different_quality(self):
        url = construct_image_url("1234567", "2025", "12", "1600w")
        assert url.endswith("-1600w.jpg")

    def test_single_digit_month(self):
        url = construct_image_url("9999999", "2024", "3", "800w")
        assert "2024/3/9999999/" in url

    def test_two_digit_month(self):
        url = construct_image_url("9999999", "2024", "11", "800w")
        assert "2024/11/9999999/" in url


class TestSanitizeFilename:
    """Filename sanitization for filesystem/Drive safety."""

    def test_dangerous_chars_replaced(self):
        result = sanitize_filename("a/b")
        assert "/" not in result

        result = sanitize_filename("a:b")
        assert ":" not in result

        result = sanitize_filename("a*b")
        assert "*" not in result

        result = sanitize_filename('a"b')
        assert '"' not in result

        result = sanitize_filename("a<b>c")
        assert "<" not in result
        assert ">" not in result

    def test_unicode_preserved(self):
        result = sanitize_filename("张嘉慧")
        assert "张" in result

    def test_empty_returns_unnamed(self):
        assert sanitize_filename("   ") == "unnamed"
        assert sanitize_filename("") == "unnamed"
        assert sanitize_filename(".") == "unnamed"

    def test_multiple_spaces_collapsed(self):
        result = sanitize_filename("Shan  Ruo  Zhang")
        assert "  " not in result
        assert result == "Shan Ruo Zhang"

    def test_leading_trailing_whitespace_stripped(self):
        result = sanitize_filename("  hello world  ")
        assert result == "hello world"

    def test_mixed_special_chars(self):
        result = sanitize_filename('Vogue/Italia: Spring*2026"Photos"')
        assert "/" not in result
        assert ":" not in result
        assert "*" not in result
        assert '"' not in result

    def test_backslash_and_null(self):
        result = sanitize_filename("test\\file\0name")
        assert "\\" not in result
        assert "\0" not in result

    def test_question_mark_and_pipe(self):
        result = sanitize_filename("what?is|this")
        assert "?" not in result
        assert "|" not in result


class TestExtractMediaIdMetadata:
    """Extract year, month, media_id from CDN URLs."""

    def test_from_full_cdn_url(self):
        meta = extract_media_id_metadata(
            "https://i.mdel.net/i/db/2026/5/2806345/2806345-800w.jpg"
        )
        assert meta == {"year": "2026", "month": "5", "media_id": "2806345"}

    def test_two_digit_month(self):
        meta = extract_media_id_metadata(
            "https://i.mdel.net/i/db/2025/12/1234567/1234567-800w.jpg"
        )
        assert meta == {"year": "2025", "month": "12", "media_id": "1234567"}

    def test_from_html_content(self):
        html = (
            '<img data-lazy="https://i.mdel.net/i/db/2024/3/9999999/9999999-800w.jpg">'
        )
        meta = extract_media_id_metadata(html)
        assert meta == {"year": "2024", "month": "3", "media_id": "9999999"}

    def test_raises_value_error_on_no_match(self):
        with pytest.raises(ValueError, match="Could not find CDN URL pattern"):
            extract_media_id_metadata("no cdn url here")

    def test_raises_on_empty_string(self):
        with pytest.raises(ValueError):
            extract_media_id_metadata("")
