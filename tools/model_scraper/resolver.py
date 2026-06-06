"""Model resolution module — resolve model names to profiles and list works."""

import re
import time
import unicodedata
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Optional

import cloudscraper
from bs4 import BeautifulSoup

from config import BASE_URL, RATE_LIMIT_DELAY

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


class ModelNotFoundError(Exception):
    """Raised when a model cannot be found on models.com."""
    pass


@dataclass
class ModelInfo:
    name: str
    slug: str
    canonical_name: str
    agency: str
    work_counts: dict = field(default_factory=dict)


@dataclass
class WorkSummary:
    title: str
    brand: str
    url: str
    date: str
    thumbnail_url: str
    work_type: str


# ─── Rate-Limited Session ───────────────────────────────────────────────────


class RateLimitedSession:
    """Wrapper around requests.Session with configurable delay between requests.

    Uses cloudscraper to bypass Cloudflare protection on models.com.
    """

    def __init__(self, delay: float = RATE_LIMIT_DELAY):
        self.session = cloudscraper.create_scraper()
        self.session.headers.update({"User-Agent": USER_AGENT})
        self.delay = delay
        self._last_request_time = 0.0

    def get(self, url: str, **kwargs) -> Any:
        """Perform GET request with rate limiting."""
        elapsed = time.time() - self._last_request_time
        if elapsed < self.delay:
            time.sleep(self.delay - elapsed)
        self._last_request_time = time.time()
        return self.session.get(url, **kwargs)


# ─── Slug Utilities ─────────────────────────────────────────────────────────


def name_to_slug(name: str) -> str:
    """Convert a model name to a URL slug.

    Examples:
        "Jiahui Zhang" → "jiahui-zhang"
        "Mía García" → "mia-garcia"
    """
    slug = name.lower().strip()
    # Normalize unicode (NFD decomposes accented chars)
    slug = unicodedata.normalize("NFD", slug)
    # Remove combining diacritical marks
    slug = re.sub(r"[\u0300-\u036f]", "", slug)
    # Replace spaces with hyphens
    slug = slug.replace(" ", "-")
    # Remove non-alphanumeric except hyphens
    slug = re.sub(r"[^a-z0-9-]", "", slug)
    # Collapse multiple hyphens
    slug = re.sub(r"-+", "-", slug)
    # Strip leading/trailing hyphens
    slug = slug.strip("-")
    return slug


# ─── Profile Parsing ────────────────────────────────────────────────────────


def _parse_work_counts(soup: BeautifulSoup) -> dict:
    """Extract work type counts from profile page dropdown.

    Looks for <ul class="f-dropdown"> with <li><a> items
    containing text like "Editorial (28)".
    """
    counts: dict[str, int] = {}

    # Find the work type dropdown
    dropdown = soup.find("ul", class_="f-dropdown")
    if dropdown:
        for li in dropdown.find_all("li"):
            a = li.find("a")
            if not a:
                continue
            text = a.get_text(strip=True)
            match = re.match(r"^(.+?)\s*\((\d+)\)\s*$", text)
            if match:
                label = match.group(1).strip().lower()
                count = int(match.group(2))
                if count > 0:
                    counts[label] = count
        return counts

    # Fallback: look for any <li> or <a> with count pattern
    for el in soup.find_all(["li", "a", "option", "span"]):
        text = el.get_text(strip=True)
        match = re.match(r"^(.+?)\s*\((\d+)\)\s*$", text)
        if match:
            label = match.group(1).strip().lower()
            count = int(match.group(2))
            if count > 0:
                counts[label] = count

    return counts


def _extract_canonical_name(soup: BeautifulSoup, fallback_name: str) -> str:
    """Extract the canonical model name from the profile page."""
    # On models.com, the canonical name is in an <h3> element
    h3 = soup.find("h3")
    if h3:
        text = h3.get_text(strip=True)
        if text and text != "Log in to continue":
            return text

    # Try other headings
    for heading in soup.find_all(["h1", "h2"]):
        text = heading.get_text(strip=True)
        if text and "log in" not in text.lower() and "sign up" not in text.lower():
            return text

    # Try title tag
    title_tag = soup.find("title")
    if title_tag:
        title = title_tag.get_text(strip=True)
        title = re.sub(
            r"\s*[-–|]\s*(Model Profile|Models\.com).*$", "", title, flags=re.IGNORECASE
        )
        title = title.strip()
        if title:
            return title

    return fallback_name


def _extract_agency(soup: BeautifulSoup) -> str:
    """Extract the primary agency name from the profile page."""
    # Primary agency is typically the first .agencyRepName link
    agency_link = soup.select_one("a.agencyRepName")
    if agency_link:
        return agency_link.get_text(strip=True)

    # Fallback: look for agency-like text patterns
    for p in soup.find_all(["p", "span", "div"]):
        text = p.get_text(strip=True)
        match = re.match(r"(?:Mother\s+)?Agency:\s*(.+)", text, re.IGNORECASE)
        if match:
            return match.group(1).strip()

    return ""


# ─── Search Fallback ────────────────────────────────────────────────────────


def _search_people_api(name: str, session: RateLimitedSession) -> Optional[str]:
    """Search for a model via the models.com JSON API.

    Returns the slug (e.g. \"jiahui-zhang\") if found, else None.
    """
    # API endpoint discovered from React app bundle
    api_url = "https://api.models.com/prosearch/sitesearch19-json.html"
    params = {"mdcsearch": name}
    resp = session.get(api_url, params=params)

    if resp.status_code != 200:
        return None

    try:
        data = resp.json()
    except Exception:
        return None

    people = data.get("people", [])
    if not people:
        return None

    name_lower = name.lower()
    name_parts = name_lower.split()

    # Find best match
    best_match = None
    for person in people:
        person_name = person.get("name", "").lower()
        person_slug = person.get("slug", "")

        # Extract slug from "models/jiahui-zhang" format
        slug_match = re.search(r"models/([^/]+)/?$", person_slug)
        if not slug_match:
            continue
        slug = slug_match.group(1)

        if _name_matches(person_name, name_parts):
            # Prefer exact match
            if person_name == name_lower:
                return slug
            if best_match is None:
                best_match = slug

    return best_match


def _name_matches(person_name: str, query_parts: list[str]) -> bool:
    """Check if a person's name plausibly matches the search query."""
    name_lower = person_name.lower().strip()

    if not query_parts:
        return False

    # If name contains all query parts
    name_words = set(name_lower.split())
    query_set = set(query_parts)
    if query_set.issubset(name_words):
        return True

    # Check last name + at least one other part
    if len(query_parts) > 1 and query_parts[-1] in name_words:
        others = [p for p in query_parts[:-1] if p in name_words]
        if others:
            return True

    return False


# ─── Main Resolution ────────────────────────────────────────────────────────


def resolve_model(name: str, session: Optional[RateLimitedSession] = None) -> ModelInfo:
    """Resolve a model name to ModelInfo with canonical name and work counts.

    Two-phase approach:
    1. Try direct slug: /models/{slug}
    2. If 404, search fallback via API
    """
    if session is None:
        session = RateLimitedSession()

    slug = name_to_slug(name)

    # Phase 1: Direct slug attempt
    profile_url = f"{BASE_URL}/models/{slug}"
    resp = session.get(profile_url)

    if resp.status_code == 200:
        soup = BeautifulSoup(resp.text, "lxml")
        canonical_name = _extract_canonical_name(soup, name)
        agency = _extract_agency(soup)
        work_counts = _parse_work_counts(soup)

        return ModelInfo(
            name=name,
            slug=slug,
            canonical_name=canonical_name,
            agency=agency,
            work_counts=work_counts,
        )

    # Phase 2: Search fallback via API
    found_slug = _search_people_api(name, session)
    if found_slug:
        profile_url = f"{BASE_URL}/models/{found_slug}"
        resp = session.get(profile_url)

        if resp.status_code == 200:
            soup = BeautifulSoup(resp.text, "lxml")
            canonical_name = _extract_canonical_name(soup, name)
            agency = _extract_agency(soup)
            work_counts = _parse_work_counts(soup)

            return ModelInfo(
                name=name,
                slug=found_slug,
                canonical_name=canonical_name,
                agency=agency,
                work_counts=work_counts,
            )

    raise ModelNotFoundError(f"Model not found: {name}")


# ─── Work Listings ──────────────────────────────────────────────────────────


def get_work_list(
    slug: str,
    work_type: str,
    page: int = 1,
    session: Optional[RateLimitedSession] = None,
) -> list[WorkSummary]:
    """Fetch work listings for a model by slug and work type.

    Args:
        slug: Model slug (e.g., \"jiahui-zhang\").
        work_type: Type of work (e.g., \"editorial\", \"lookbook\").
        page: Page number (default: 1).
        session: Rate-limited session (created if not provided).

    Returns:
        List of WorkSummary dataclasses.
    """
    if session is None:
        session = RateLimitedSession()

    url = f"{BASE_URL}/models/{slug}/{page}/year/{work_type}"
    resp = session.get(url)

    if resp.status_code != 200:
        return []

    soup = BeautifulSoup(resp.text, "lxml")

    # Check if page requires login
    if _requires_login(soup):
        return []

    works: list[WorkSummary] = []

    for entry in _find_work_entries(soup):
        work = _parse_work_entry(entry, work_type)
        if work:
            works.append(work)

    return works


def _requires_login(soup: BeautifulSoup) -> bool:
    """Check if the page shows a login wall instead of content."""
    text_lower = soup.get_text().lower()
    if "log in" in text_lower and "to view the work history" in text_lower:
        return True
    return False


def _find_work_entries(soup: BeautifulSoup):
    """Find individual work entry elements on a listing page."""
    # Try common work card selectors (models.com uses various structures)
    selectors = [
        "article",
        ".work-item",
        ".work-card",
        '[class*="work"]',
        ".grid-item",
        "li.work",
    ]

    for selector in selectors:
        found = soup.select(selector)
        if len(found) > 2:
            return found

    # Fallback: find divs / li items that contain work links
    entries = []
    for el in soup.find_all(["div", "li", "article"]):
        if el.find("a", href=re.compile(r"/work/")):
            entries.append(el)

    return entries if len(entries) > 2 else []


def _parse_work_entry(entry_tag: Any, work_type: str) -> Optional[WorkSummary]:
    """Parse a single work entry from the listing page."""
    # Title — look in heading or link text
    title = ""
    for sel in ["h2", "h3", "h4", '[class*="title"]', "a[href*='/work/']"]:
        el = entry_tag.select_one(sel)
        if el:
            title = el.get_text(strip=True)
            break
    if not title:
        # Try any link with /work/ in href
        for a in entry_tag.find_all("a", href=True):
            if "/work/" in a["href"]:
                title = a.get_text(strip=True)
                if title:
                    break

    if not title:
        return None

    # Work URL
    work_url = ""
    for a in entry_tag.find_all("a", href=True):
        if "/work/" in a["href"]:
            href = a["href"]
            work_url = href if href.startswith("http") else BASE_URL + href
            break

    # Brand name (publication/brand)
    brand = ""
    for sel in [".brand", ".source", ".publication", '[class*="brand"]']:
        el = entry_tag.select_one(sel)
        if el:
            brand = el.get_text(strip=True)
            break

    # Date
    date = ""
    for sel in [".date", ".year", "time", '[class*="date"]', '[class*="year"]']:
        el = entry_tag.select_one(sel)
        if el:
            date = el.get_text(strip=True)
            break

    # Thumbnail URL
    thumbnail_url = ""
    img = entry_tag.find("img")
    if img:
        for attr in ["src", "data-src", "data-lazy", "data-original"]:
            src = img.get(attr)
            if src:
                thumbnail_url = src
                break

    return WorkSummary(
        title=title,
        brand=brand,
        url=work_url,
        date=date,
        thumbnail_url=thumbnail_url,
        work_type=work_type,
    )
