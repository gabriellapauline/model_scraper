"""Shared fixtures and path setup for model scraper tests."""

import sys
from pathlib import Path

# Enable imports from tools/model_scraper/ (parent of tests/)
_test_root = Path(__file__).resolve().parent
_scraper_root = _test_root.parent
if str(_scraper_root) not in sys.path:
    sys.path.insert(0, str(_scraper_root))
