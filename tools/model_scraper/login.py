"""models.com login module — Playwright-based authentication with cookie persistence.

Provides a one-time login flow that saves session cookies to a JSON file,
plus helpers to load, validate, and inject those cookies into a
:class:`resolver.RateLimitedSession` for authenticated scraping.

Usage:
    # One-time login
    python -c "from login import login_to_models_com; login_to_models_com('user@example.com', 'password')"

    # Reuse saved cookies
    from login import get_authenticated_session
    session = get_authenticated_session()
    if session:
        resp = session.get('https://www.models.com/models/jiahui-zhang/1/year/editorial')
"""

from __future__ import annotations

import json
import logging
import time
from http.cookiejar import Cookie
from pathlib import Path
from typing import Any, Optional

import cloudscraper

from config import BASE_URL, RATE_LIMIT_DELAY
from resolver import RateLimitedSession

logger = logging.getLogger(__name__)

# ─── Constants ──────────────────────────────────────────────────────────────

LOGIN_WALL_PHRASES = ("log in", "to view the work history")

_TEST_SLUG = "jiahui-zhang"
_TEST_LISTING_URL = f"{BASE_URL}/models/{_TEST_SLUG}/1/year/editorial"

_COOKIE_FILE_DEFAULT = Path(".models_cookies.json")

# ─── Login via Playwright ───────────────────────────────────────────────────


def login_to_models_com(
    email: str,
    password: str,
    cookie_file: Path = _COOKIE_FILE_DEFAULT,
) -> bool:
    """Log in to models.com via Playwright and save cookies to *cookie_file*.

    Launches a headed Chromium browser, navigates to a profile page, shows the
    login modal via JavaScript (bypassing the React-based trigger), fills the
    form with *email* and *password*, submits, and persists session cookies to
    *cookie_file* on success.

    Returns ``True`` on success, ``False`` on failure.
    """
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright
    except ImportError:
        logger.error(
            "playwright is not installed. "
            "Run: pip install playwright && playwright install chromium"
        )
        return False

    profile_url = f"{BASE_URL}/models/{_TEST_SLUG}"

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=False)
            context = browser.new_context(
                viewport={"width": 1280, "height": 800}
            )
            page = context.new_page()

            # ── Navigate to profile page ────────────────────────────────
            logger.info("Navigating to %s", profile_url)
            try:
                page.goto(profile_url, wait_until="networkidle", timeout=30000)
            except (PlaywrightError, TimeoutError) as exc:
                logger.warning("Navigation timeout/error: %s — continuing", exc)

            # ── Show login modal via JavaScript (bypass React trigger) ───
            logger.info("Showing login modal via JavaScript")
            page.evaluate("""
                const modal = document.getElementById('loginModal');
                if (modal) {
                    modal.style.display = 'block';
                    modal.classList.add('open');
                }
            """)

            # ── Wait for modal to become visible with form fields ──────
            if not _wait_for_login_modal(page):
                logger.error("Login modal did not become visible")
                browser.close()
                return False

            # ── Fill credentials ────────────────────────────────────────
            logger.info("Filling login form")
            if not _fill_login_form(page, email, password):
                logger.error("Failed to fill login form")
                browser.close()
                return False

            # ── Submit ──────────────────────────────────────────────────
            logger.info("Submitting login form")
            if not _submit_login(page):
                logger.error("Failed to submit login form")
                browser.close()
                return False

            # ── Wait for post-login state ───────────────────────────────
            logger.info("Waiting for login to complete")
            try:
                page.wait_for_load_state("networkidle", timeout=15000)
            except (PlaywrightError, TimeoutError):
                logger.warning("Page did not reach networkidle after login")

            # ── Verify success ──────────────────────────────────────────
            if _is_login_successful(page):
                logger.info("Login successful!")
            else:
                logger.warning(
                    "Could not confirm login success — login wall may still be present"
                )
                browser.close()
                return False

            # ── Extract and save cookies ────────────────────────────────
            cookies = context.cookies()
            if not cookies:
                logger.warning("No cookies extracted after login")
                browser.close()
                return False

            cookie_file = Path(cookie_file)
            cookie_file.write_text(json.dumps(cookies, indent=2))
            logger.info(
                "Saved %d cookies to %s", len(cookies), cookie_file
            )

            browser.close()
            return True

    except Exception:
        logger.exception("Unexpected error during Playwright login")
        return False


# ─── Internal Playwright helpers ────────────────────────────────────────────


def _find_login_button(page):
    """Return the first matching 'Log in' element or None."""
    from playwright.sync_api import Error as PlaywrightError

    selectors = [
        "a:has-text('Log in')",
        "button:has-text('Log in')",
        "a:has-text('Login')",
        "button:has-text('Login')",
        ".login-link",
        "#login-link",
        "a[href*='login']",
        "a.reveal-modal-trigger",
    ]
    for sel in selectors:
        try:
            el = page.query_selector(sel)
            if el:
                logger.debug("Found login button via: %s", sel)
                return el
        except PlaywrightError:
            continue
    return None


def _wait_for_login_modal(page, timeout: int = 10000) -> bool:
    """Wait for the login modal form fields to become visible. Returns True if found."""
    from playwright.sync_api import Error as PlaywrightError

    try:
        page.wait_for_selector(
            "input[name='USERID']", state="visible", timeout=timeout
        )
        return True
    except (PlaywrightError, TimeoutError):
        pass

    # Fallback: wait for the password field to be visible
    try:
        page.wait_for_selector(
            "input[name='PASSWORD']", state="visible", timeout=5000
        )
        return True
    except (PlaywrightError, TimeoutError):
        pass

    return False


def _fill_login_form(page, email: str, password: str) -> bool:
    """Fill ``USERID`` and ``PASSWORD`` fields in the login modal."""
    from playwright.sync_api import Error as PlaywrightError

    try:
        # Wait a moment for the modal animation
        page.wait_for_timeout(500)

        # Fill USERID (email)
        userid_el = page.query_selector("input[name='USERID']")
        if userid_el:
            userid_el.fill("")
            page.fill("input[name='USERID']", email)
        else:
            # Broader fallback: first text input inside the modal
            modal = page.query_selector("#loginModal, .reveal-modal")
            if modal:
                text_input = modal.query_selector("input[type='text'], input:not([type])")
                if text_input:
                    text_input.fill("")
                    text_input.fill(email)

        # Fill PASSWORD
        pw_el = page.query_selector("input[name='PASSWORD']")
        if pw_el:
            pw_el.fill("")
            page.fill("input[name='PASSWORD']", password)
        else:
            modal = page.query_selector("#loginModal, .reveal-modal")
            if modal:
                pw_input = modal.query_selector("input[type='password']")
                if pw_input:
                    pw_input.fill("")
                    pw_input.fill(password)

        return True
    except PlaywrightError as exc:
        logger.error("Error filling login form: %s", exc)
        return False


def _submit_login(page) -> bool:
    """Click the submit button or press Enter on the password field."""
    from playwright.sync_api import Error as PlaywrightError

    submit_selectors = [
        "input[name='loginB']",
        "button:has-text('Log in')",
        "input[value*='Log in']",
        "#loginModal input[type='submit']",
        "#loginModal button[type='submit']",
    ]

    for sel in submit_selectors:
        try:
            btn = page.query_selector(sel)
            if btn:
                btn.click()
                return True
        except PlaywrightError:
            continue

    # Last resort — press Enter on password field
    try:
        page.press("input[name='PASSWORD']", "Enter")
        return True
    except PlaywrightError:
        pass

    return False


def _is_login_successful(page) -> bool:
    """Check whether the page indicates a logged-in state."""
    from playwright.sync_api import Error as PlaywrightError

    # Positive indicators (logged in)
    success_selectors = [
        ".user-avatar",
        ".logout",
        "a:has-text('Log out')",
        "a:has-text('Logout')",
        ".my-account",
        "a:has-text('My Account')",
        ".user-menu",
    ]
    for sel in success_selectors:
        try:
            if page.query_selector(sel):
                logger.debug("Login confirmed via selector: %s", sel)
                return True
        except PlaywrightError:
            continue

    # Negative indicators (still on login wall)
    try:
        body_text = page.inner_text("body")
    except PlaywrightError:
        body_text = ""

    login_wall = all(phrase in body_text.lower() for phrase in LOGIN_WALL_PHRASES)

    if login_wall:
        logger.debug("Login wall still present — login likely failed")
        return False

    # If we can't find positive indicators but the wall is gone, consider it success
    logger.debug("No explicit logged-in indicator found, but login wall is absent")
    return True


# ─── Cookie helpers ─────────────────────────────────────────────────────────


def load_cookies(cookie_file: Path = _COOKIE_FILE_DEFAULT) -> Optional[list[dict[str, Any]]]:
    """Load cookies from *cookie_file*.

    Returns a list of cookie dicts (matching Playwright's cookie format) or
    ``None`` when the file does not exist or cannot be parsed.
    """
    cookie_file = Path(cookie_file)
    if not cookie_file.exists():
        logger.info("Cookie file not found: %s", cookie_file)
        return None

    try:
        data = json.loads(cookie_file.read_text())
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("Failed to parse cookie file %s: %s", cookie_file, exc)
        return None

    if not isinstance(data, list):
        logger.warning("Cookie file %s does not contain a list", cookie_file)
        return None

    # Filter out expired cookies
    now = time.time()
    valid = [c for c in data if c.get("expires", 0) < 0 or c.get("expires", 0) > now]
    expired_count = len(data) - len(valid)
    if expired_count:
        logger.info("Filtered out %d expired cookies", expired_count)

    return valid if valid else None


def is_cookie_valid(cookies: list[dict[str, Any]]) -> bool:
    """Test whether *cookies* grant access to authenticated work listings.

    Injects the cookies into a ``cloudscraper`` session and tries to fetch a
    work listing page.  Returns ``True`` when real work entries are returned
    (no login wall).
    """
    scraper = cloudscraper.create_scraper()
    _inject_cookies_into_requests(scraper, cookies)

    try:
        resp = scraper.get(_TEST_LISTING_URL, timeout=30)
    except Exception as exc:
        logger.warning("Cookie validation request failed: %s", exc)
        return False

    if resp.status_code != 200:
        logger.warning("Cookie validation got HTTP %d", resp.status_code)
        return False

    body_lower = resp.text.lower()
    is_walled = all(phrase in body_lower for phrase in LOGIN_WALL_PHRASES)

    if is_walled:
        logger.info("Cookies invalid — login wall still present")
        return False

    logger.info("Cookies are valid — work listing accessible")
    return True


def get_authenticated_session(
    cookie_file: Path = _COOKIE_FILE_DEFAULT,
) -> Optional[RateLimitedSession]:
    """Return a :class:`resolver.RateLimitedSession` with saved cookies injected.

    Loads cookies from *cookie_file* and validates them against a work listing
    page.  Returns the authenticated session on success, or ``None`` when
    cookies are missing, expired, or invalid.

    The returned session can be used directly for authenticated scraping::

        session = get_authenticated_session()
        if session:
            resp = session.get('https://www.models.com/models/jiahui-zhang/1/year/editorial')
    """
    cookies = load_cookies(cookie_file)
    if cookies is None:
        logger.warning("No cookies available — run --login-only first")
        return None

    if not is_cookie_valid(cookies):
        logger.warning("Cookies expired or invalid — re-run --login-only")
        return None

    session = RateLimitedSession(delay=RATE_LIMIT_DELAY)
    _inject_cookies_into_requests(session.session, cookies)
    logger.info("Authenticated session ready")
    return session


def _inject_cookies_into_requests(session, cookies: list[dict[str, Any]]) -> None:
    """Inject a list of cookie dicts into a ``requests.Session`` (or cloudscraper).

    Each cookie dict should have at least ``name`` and ``value``.  Optional
    keys: ``domain``, ``path``, ``secure``, ``expires``, ``httpOnly``.
    """
    for c in cookies:
        if not isinstance(c, dict):
            continue
        name = c.get("name")
        value = c.get("value")
        if not name or value is None:
            continue

        domain = c.get("domain", "")
        path = c.get("path", "/")
        secure = c.get("secure", False)
        expires = c.get("expires")

        # Build a proper http.cookiejar.Cookie so that domain/path matching
        # works correctly when cloudscraper sends the request.
        cookie_obj = Cookie(
            version=0,
            name=name,
            value=value,
            port=None,
            port_specified=False,
            domain=domain,
            domain_specified=bool(domain),
            domain_initial_dot=domain.startswith(".") if domain else False,
            path=path,
            path_specified=True,
            secure=secure,
            expires=expires if expires and expires > 0 else None,
            discard=True,
            comment=None,
            comment_url=None,
            rest={"HttpOnly": c.get("httpOnly", False)},
            rfc2109=False,
        )
        session.cookies.set_cookie(cookie_obj)
