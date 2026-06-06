"""Image URL construction and filename sanitization for model scraper.

Provides helpers for building CDN image URLs, sanitizing filenames
for filesystem/Drive safety, and extracting media ID metadata from
CDN URLs or HTML content.
"""

import re

from config import CDN_BASE, DEFAULT_QUALITY


def construct_image_url(
    media_id: str,
    year: str,
    month: str,
    quality: str = DEFAULT_QUALITY,
) -> str:
    """Build a CDN URL for a model image.

    Constructs a URL pointing to the models.com CDN:
    ``{CDN_BASE}/{year}/{month}/{media_id}/{media_id}-{quality}.jpg``

    Args:
        media_id: The numeric media ID from the work page.
        year: Year string (e.g. ``"2026"``).
        month: Month string (e.g. ``"5"``).
        quality: Quality/size suffix (default from config, typically ``"800w"``).

    Returns:
        Full CDN URL to the image.

    Example:
        >>> construct_image_url("2806345", "2026", "5", "800w")
        'https://i.mdel.net/i/db/2026/5/2806345/2806345-800w.jpg'
    """
    return f"{CDN_BASE}/{year}/{month}/{media_id}/{media_id}-{quality}.jpg"


def sanitize_filename(name: str) -> str:
    """Sanitize a string for use as a filename.

    Replaces characters invalid in filenames (``/ \\ : * ? " < > | \\0``)
    with ``_``, collapses runs of spaces, strips leading/trailing whitespace
    and dots, and preserves Unicode.  Returns ``"unnamed"`` when the result
    would be empty.

    Args:
        name: The raw filename string.

    Returns:
        A filesystem- and Drive-safe filename.

    Examples:
        >>> sanitize_filename("Vogue/Italia: Spring*2026")
        'Vogue_Italia_ Spring_2026'
        >>> sanitize_filename("张嘉慧")
        '张嘉慧'
        >>> sanitize_filename("   ")
        'unnamed'
    """
    sanitized = re.sub(r'[\\/:*?"<>|\0]', "_", name)
    sanitized = re.sub(r" {2,}", " ", sanitized)
    sanitized = sanitized.strip(" .")
    return sanitized if sanitized else "unnamed"


def extract_media_id_metadata(image_url_or_html: str) -> dict:
    """Extract year, month, and media ID from a CDN URL or HTML content.

    Scans *image_url_or_html* for the CDN URL pattern
    ``i.mdel.net/i/db/{year}/{month}/{media_id}/`` and returns the
    captured groups.  Works for both bare URLs and HTML that embeds them.

    Args:
        image_url_or_html: A CDN URL string, or arbitrary HTML that
            contains CDN URLs in ``src`` / ``data-lazy`` attributes.

    Returns:
        Dictionary with keys ``year``, ``month``, ``media_id``.

    Raises:
        ValueError: No CDN URL pattern could be found in the input.
    """
    escaped_base = re.escape(CDN_BASE)
    pattern = rf"{escaped_base}/(\d+)/(\d+)/(\d+)/"

    match = re.search(pattern, image_url_or_html)
    if not match:
        raise ValueError(
            f"Could not find CDN URL pattern in input "
            f"(first 120 chars: {image_url_or_html[:120]!r})"
        )

    return {
        "year": match.group(1),
        "month": match.group(2),
        "media_id": match.group(3),
    }
