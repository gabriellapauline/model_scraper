"""Unit tests for resolver module — slug construction and name matching."""

import pytest

from resolver import name_to_slug


class TestNameToSlug:
    """Slug construction from model names."""

    def test_basic(self):
        assert name_to_slug("Jiahui Zhang") == "jiahui-zhang"

    def test_accents(self):
        assert name_to_slug("Mía García") == "mia-garcia"

    def test_multiple_spaces(self):
        assert name_to_slug("Shan  Ruo  Zhang") == "shan-ruo-zhang"

    def test_lowercased(self):
        assert name_to_slug("JIAHUI ZHANG") == "jiahui-zhang"

    def test_leading_trailing_whitespace(self):
        assert name_to_slug("  Chen Yang  ") == "chen-yang"

    def test_hyphenated_names(self):
        result = name_to_slug("Jean-Baptiste Something")
        assert result == "jean-baptiste-something"

    def test_single_name(self):
        assert name_to_slug("Prince") == "prince"

    def test_numeric_suffix(self):
        assert name_to_slug("Model 123") == "model-123"

    def test_umlauts(self):
        assert name_to_slug("Müller Schön") == "muller-schon"

    def test_cedilla(self):
        assert name_to_slug("François") == "francois"
