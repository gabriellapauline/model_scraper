"""Work scraper module — fetch work details and filter images by credited model."""

import logging
import re
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from config import BASE_URL
from resolver import ModelInfo, RateLimitedSession, get_work_list

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class ImageInfo:
    """Metadata for a single image on a work page."""

    media_id: str
    url: str
    credits: list[str]  # model names credited in this image
    year: str
    month: str


@dataclass
class WorkDetail:
    """Aggregated detail for a single work page."""

    title: str
    brand: str
    url: str
    date: str
    images: list[ImageInfo]
    filtered_images: list[ImageInfo] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _ensure_viewall(work_url: str) -> str:
    """Append /viewAll to a work URL if not already present.

    The /viewAll endpoint returns every image on a single page instead of
    paginating them one-at-a-time.
    """
    work_url = work_url.rstrip("/")
    if not work_url.endswith("/viewAll"):
        work_url += "/viewAll"
    return work_url


def _get_session(session: Optional[RateLimitedSession] = None) -> RateLimitedSession:
    """Return *session* when provided, otherwise create a fresh session."""
    if session is not None:
        return session
    return RateLimitedSession()


_CDN_YEAR_MONTH_RE = re.compile(r"/(\d{4})/(\d{1,2})/\d+/")


def _parse_cdn_url(img_url: str) -> tuple[str, str]:
    """Extract *year* and *month* from a CDN URL.

    Expected path segment: ``/2026/5/2806345/...``
    Returns ``("", "")`` when the pattern cannot be found.
    """
    m = _CDN_YEAR_MONTH_RE.search(img_url)
    return (m.group(1), m.group(2)) if m else ("", "")


_MODEL_LINK_RE = re.compile(r"^/models/")


def _extract_credits(slide_div) -> list[str]:
    """Return list of credited model names for a single image slide.

    Credits are looked up in the following order:
    1. Anchor elements inside the slide ``div.thisHasMediaID`` whose
       ``href`` starts with ``/models/``.
    2. First sibling ``<div>`` that also contains ``/models/`` links.
    """
    credits: list[str] = []

    # 1. Model links inside the slide itself
    links = slide_div.find_all("a", href=_MODEL_LINK_RE)

    # 2. Fallback – look at the next sibling <div>
    if not links:
        for sibling in slide_div.find_next_siblings():
            if sibling.name == "div":
                links = sibling.find_all("a", href=_MODEL_LINK_RE)
                if links:
                    break

    for link in links:
        name = link.get_text(strip=True)
        if name and name not in credits:
            credits.append(name)

    return credits


def _extract_meta(soup: BeautifulSoup, work_url: str) -> tuple[str, str, str]:
    """Extract (title, brand, date) from the work detail page."""
    # -- Title --
    title = ""
    h1 = soup.find("h1")
    if h1:
        title = h1.get_text(strip=True)
    if not title:
        title_tag = soup.find("title")
        if title_tag:
            title = title_tag.get_text(strip=True).split("|")[0].strip()

    # -- Brand --
    brand = ""
    brand_el = (
        soup.find("a", class_=re.compile(r"brand", re.I))
        or soup.find("span", class_=re.compile(r"brand", re.I))
        or soup.find("meta", attrs={"property": "article:brand"})
    )
    if brand_el:
        brand = (
            brand_el.get("content")
            or brand_el.get_text(strip=True)
            or ""
        )
    if not brand:
        m = re.search(r"/work/([^/]+)/", work_url)
        if m:
            brand = m.group(1).replace("-", " ").title()

    # -- Date --
    date = ""
    date_el = (
        soup.find("time")
        or soup.find("span", class_=re.compile(r"date", re.I))
        or soup.find("meta", attrs={"itemprop": "datePublished"})
    )
    if date_el:
        date = (
            date_el.get("datetime")
            or date_el.get("content")
            or date_el.get_text(strip=True)
            or ""
        )

    return title, brand, date


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def get_work_detail(work_url: str, session: Optional[RateLimitedSession] = None) -> WorkDetail:
    """Fetch and parse a models.com work detail page.

    The URL is automatically suffixed with ``/viewAll`` if not already
    present so that *all* images are returned in a single page.

    Returns a :class:`WorkDetail` containing every image found on the page
    together with per-image credits, year and month extracted from the CDN
    URL, and page-level metadata (title, brand, date).
    """
    work_url = _ensure_viewall(work_url)
    sess = _get_session(session)

    resp = sess.get(work_url)
    resp.raise_for_status()

    soup = BeautifulSoup(resp.text, "lxml")

    title, brand, date = _extract_meta(soup, work_url)

    images: list[ImageInfo] = []
    for slide in soup.find_all("div", class_="thisHasMediaID"):
        media_id = (slide.get("data-mediaid") or "").strip()
        if not media_id:
            continue

        img_tag = slide.find("img")
        img_url = ""
        if img_tag:
            img_url = img_tag.get("data-lazy") or img_tag.get("src") or ""
        if not img_url:
            continue

        img_url = urljoin(BASE_URL, img_url)
        year, month = _parse_cdn_url(img_url)
        credits = _extract_credits(slide)

        images.append(
            ImageInfo(
                media_id=media_id,
                url=img_url,
                credits=credits,
                year=year,
                month=month,
            )
        )

    return WorkDetail(
        title=title,
        brand=brand,
        url=work_url,
        date=date,
        images=images,
    )


def filter_images_for_model(work: WorkDetail, model_canonical_name: str) -> list[ImageInfo]:
    """Filter *work.images* down to those where *model_canonical_name* is credited.

    The comparison is **case-insensitive substring** against each image's
    credits list.  The result is stored in *work.filtered_images* and also
    returned.
    """
    model_lower = model_canonical_name.lower()
    filtered = [
        img
        for img in work.images
        if any(model_lower in credit.lower() for credit in img.credits)
    ]
    work.filtered_images = filtered
    return filtered


def get_qualifying_works(
    model: ModelInfo,
    work_types: list[str],
    min_images: int = 3,
    max_works: int = 5,
    session: Optional[RateLimitedSession] = None,
) -> list[WorkDetail]:
    """Return up to *max_works* works where *model* appears in ≥ *min_images*.

    Iterates through *work_types* (e.g. ``["editorial", "lookbook"]``),
    fetches the work listing via :func:`resolver.get_work_list`, fetches
    the detail page for each listed work, and keeps only those works whose
    filtered image count meets the threshold.

    Results are sorted newest-first by date.
    """
    sess = _get_session(session)
    qualifying: list[WorkDetail] = []

    for work_type in work_types:
        if len(qualifying) >= max_works:
            break

        works = get_work_list(model.slug, work_type, session=sess)

        for ws in works:
            if len(qualifying) >= max_works:
                break

            try:
                detail = get_work_detail(ws.url, session=sess)
                filter_images_for_model(detail, model.canonical_name)

                if len(detail.filtered_images) >= min_images:
                    logger.info(
                        "Qualifying work: %s — %d images for %s",
                        detail.title,
                        len(detail.filtered_images),
                        model.canonical_name,
                    )
                    qualifying.append(detail)
            except Exception:
                logger.warning(
                    "Failed to process work %s", ws.url, exc_info=True
                )

    qualifying.sort(key=lambda w: w.date, reverse=True)
    return qualifying[:max_works]
