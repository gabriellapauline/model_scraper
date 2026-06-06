"""Model Image Scraper — scrape lookbook/editorial images from models.com."""

import argparse
import logging
import os
import sys
from pathlib import Path
from typing import Optional

from config import (
    BASE_URL,
    CDN_BASE,
    DEFAULT_CREDENTIALS_PATH,
    DEFAULT_FOLDER_ID,
    DEFAULT_QUALITY,
    DEFAULT_WORK_TYPES,
    MAX_RETRIES,
    MAX_WORKS_PER_MODEL,
    MIN_IMAGES_PER_WORK,
    RATE_LIMIT_DELAY,
)
from resolver import resolve_model, ModelInfo, RateLimitedSession, ModelNotFoundError
from work_scraper import get_qualifying_works, WorkDetail
from downloader import download_work_images, StateManager, DownloadResult
from image_scraper import sanitize_filename
from login import get_authenticated_session, login_to_models_com

logger = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Scrape model images from models.com and upload to Google Drive."
    )
    parser.add_argument(
        "--models",
        nargs="+",
        help="Model names to process (e.g. 'Jiahui Zhang')",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be downloaded without downloading",
    )
    parser.add_argument(
        "--limit-works",
        type=int,
        default=MAX_WORKS_PER_MODEL,
        help=f"Cap works per model (default: {MAX_WORKS_PER_MODEL})",
    )
    parser.add_argument(
        "--folder-id",
        default=DEFAULT_FOLDER_ID,
        help=f"Google Drive folder ID (default: {DEFAULT_FOLDER_ID})",
    )
    parser.add_argument(
        "--keep-files",
        action="store_true",
        help="Retain local files after upload (default: delete after upload)",
    )
    parser.add_argument(
        "--quality",
        default=DEFAULT_QUALITY,
        help=f"Image quality suffix (default: {DEFAULT_QUALITY})",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging",
    )
    parser.add_argument(
        "--drive-auth",
        choices=["oauth", "playwright"],
        default="oauth",
        help="Drive upload method (default: oauth)",
    )
    parser.add_argument(
        "--credentials",
        default=DEFAULT_CREDENTIALS_PATH,
        help=f"Path to OAuth credentials JSON (default: {DEFAULT_CREDENTIALS_PATH})",
    )
    parser.add_argument(
        "--models-email",
        default=None,
        help="models.com account email (or env var MODELS_EMAIL)",
    )
    parser.add_argument(
        "--models-password",
        default=None,
        help="models.com account password (or env var MODELS_PASSWORD)",
    )
    parser.add_argument(
        "--login-only",
        action="store_true",
        help="Run Playwright login flow and save cookies, then exit",
    )
    return parser


def _setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def _get_session(
    email_: Optional[str],
    password_: Optional[str],
) -> RateLimitedSession:
    """Obtain an authenticated session or fall back to unauthenticated.

    Tries saved cookies first, then login with credentials if provided.
    Returns a RateLimitedSession (potentially unauthenticated) as fallback.
    """
    logger.info("Attempting to load saved session cookies...")
    session = get_authenticated_session()
    if session is not None:
        logger.info("Authenticated session established from saved cookies.")
        return session

    # No valid cookies — try logging in if credentials are provided
    if email_ and password_:
        logger.info(
            "No valid cookies found. Attempting login with provided credentials..."
        )
        if login_to_models_com(email_, password_):
            session = get_authenticated_session()
            if session is not None:
                logger.info("Login successful, authenticated session established.")
                return session
        logger.warning("Login failed.")
    else:
        logger.warning(
            "No credentials provided. Use --models-email / --models-password "
            "or set MODELS_EMAIL / MODELS_PASSWORD env vars."
        )

    logger.warning(
        "Continuing without authentication. Work listings will be empty — "
        "use --login-only to re-authenticate."
    )
    return RateLimitedSession()


def _process_model(
    model_name: str,
    args: argparse.Namespace,
    session: RateLimitedSession,
    state: StateManager,
) -> dict:
    """Process a single model: resolve -> find works -> download images.

    Returns a dict with keys:
        name, slug, canonical_name, status, reason,
        works_found, works_processed, total_images, downloaded, failed
    """
    logger.info("=" * 60)
    logger.info("[MODEL] Resolving: %s", model_name)

    # Step A: Resolve model
    try:
        model = resolve_model(model_name, session=session)
    except ModelNotFoundError:
        logger.error("[MODEL] Not found: %s", model_name)
        return {
            "name": model_name,
            "slug": "",
            "canonical_name": model_name,
            "status": "FAILED",
            "reason": "Model not found on models.com",
            "works_found": 0,
            "works_processed": 0,
            "total_images": 0,
            "downloaded": 0,
            "failed": 0,
        }

    logger.info(
        "[MODEL] Resolved: %s (slug: %s, agency: %s)",
        model.canonical_name,
        model.slug,
        model.agency,
    )

    # Step B: Get qualifying works
    logger.info(
        "[MODEL] Finding qualifying works for %s "
        "(types: %s, min_images: %d, max_works: %d)",
        model.canonical_name,
        ", ".join(DEFAULT_WORK_TYPES),
        MIN_IMAGES_PER_WORK,
        args.limit_works,
    )

    try:
        works = get_qualifying_works(
            model,
            work_types=DEFAULT_WORK_TYPES,
            min_images=MIN_IMAGES_PER_WORK,
            max_works=args.limit_works,
            session=session,
        )
    except Exception:
        logger.exception(
            "[MODEL] Error finding works for %s", model.canonical_name
        )
        return {
            "name": model_name,
            "slug": model.slug,
            "canonical_name": model.canonical_name,
            "status": "FAILED",
            "reason": "Error finding works",
            "works_found": 0,
            "works_processed": 0,
            "total_images": 0,
            "downloaded": 0,
            "failed": 0,
        }

    if not works:
        logger.warning(
            "[MODEL] No qualifying works found for %s", model.canonical_name
        )
        state.mark_model_done(model.slug)
        state.save()
        return {
            "name": model_name,
            "slug": model.slug,
            "canonical_name": model.canonical_name,
            "status": "FAILED",
            "reason": "No qualifying works found",
            "works_found": 0,
            "works_processed": 0,
            "total_images": 0,
            "downloaded": 0,
            "failed": 0,
        }

    logger.info(
        "[MODEL] Found %d qualifying work(s) for %s",
        len(works),
        model.canonical_name,
    )

    # Step C: Download images for each qualifying work
    dest_dir = Path("downloads")
    works_processed = 0
    total_images = 0
    total_downloaded = 0
    total_failed = 0

    for work in works:
        logger.info(
            "[WORK] Processing: %s (%d matching images for %s)",
            work.title,
            len(work.filtered_images),
            model.canonical_name,
        )

        try:
            result = download_work_images(
                work=work,
                model=model,
                dest_dir=dest_dir,
                session=session,
                dry_run=args.dry_run,
                keep_files=args.keep_files,
            )
            state.mark_work_done(model.slug, work.url, result.downloaded)
            works_processed += 1
            total_images += result.total_images
            total_downloaded += result.downloaded
            total_failed += result.failed

            logger.info(
                "[DL] Work '%s': %d/%d downloaded, %d failed",
                work.title,
                result.downloaded,
                result.total_images,
                result.failed,
            )
        except Exception:
            logger.exception(
                "[DL] Error downloading work '%s' for %s",
                work.title,
                model.canonical_name,
            )
            total_failed += len(work.filtered_images)

    # Step D: Mark model as done
    state.mark_model_done(model.slug)
    state.save()

    # Determine status
    if args.dry_run:
        status = "DRY RUN"
        reason = ""
    elif works_processed >= args.limit_works and total_failed == 0:
        status = "OK"
        reason = ""
    elif works_processed > 0:
        status = "PARTIAL"
        parts = []
        if works_processed < args.limit_works:
            parts.append(f"{works_processed}/{args.limit_works} works")
        if total_failed > 0:
            parts.append(f"{total_failed} failed downloads")
        reason = "; ".join(parts)
    else:
        status = "FAILED"
        reason = "No works processed"

    return {
        "name": model_name,
        "slug": model.slug,
        "canonical_name": model.canonical_name,
        "status": status,
        "reason": reason,
        "works_found": len(works),
        "works_processed": works_processed,
        "total_images": total_images,
        "downloaded": total_downloaded,
        "failed": total_failed,
    }


def _print_summary(results: list[dict]) -> None:
    """Print summary table of per-model statistics."""
    print("\n=== SCRAPER SUMMARY ===")
    print(f"{'Model':<22} | {'Works':>5} | {'Images':>6} | Status")
    print("-" * 60)

    total_works = 0
    total_images = 0

    for r in results:
        name = r.get("canonical_name") or r["name"]
        status = r["status"]
        if r.get("reason"):
            status = f"{r['status']} ({r['reason']})"
        print(
            f"{name:<22} | {r['works_found']:>5} | {r['downloaded']:>6} | {status}"
        )
        total_works += r["works_found"]
        total_images += r["downloaded"]

    print("-" * 60)
    print(f"{'TOTAL':<22} | {total_works:>5} | {total_images:>6}")
    print()


def _print_drive_instructions(args: argparse.Namespace) -> None:
    """Print instructions for uploading to Google Drive."""
    print("=" * 60)
    print("DRIVE UPLOAD INSTRUCTIONS")
    print("=" * 60)

    if args.drive_auth == "oauth":
        print(
            "OAuth upload selected. The Drive upload module is under development "
            "(T8). For now, downloads are saved locally under downloads/."
        )
    else:
        print(
            "Playwright upload selected. "
            "See upload_procedure.md (T8) for step-by-step instructions."
        )

    print(f"Target Google Drive folder ID: {args.folder_id}")
    print("To upload manually, copy the downloads/ directory to the target folder.")
    print()


def _compute_exit_code(results: list[dict]) -> int:
    """Determine exit code from results.

    Returns:
        0 = all models processed successfully
        1 = partial failure (some models had issues)
        2 = total failure (no models succeeded)
    """
    if not results:
        return 2

    all_ok = all(r["status"] in ("OK", "DRY RUN") for r in results)
    all_failed = all(r["status"] == "FAILED" for r in results)

    if all_ok:
        return 0
    if all_failed:
        return 2
    return 1


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    _setup_logging(args.verbose)

    # Resolve credentials from args or environment
    email = args.models_email or os.environ.get("MODELS_EMAIL")
    password = args.models_password or os.environ.get("MODELS_PASSWORD")

    # ── Login-only mode ──────────────────────────────────────────────
    if args.login_only:
        if not email or not password:
            print(
                "ERROR: --models-email and --models-password (or MODELS_EMAIL / "
                "MODELS_PASSWORD env vars) are required for --login-only"
            )
            return 2
        print("Starting models.com login flow...")
        success = login_to_models_com(email, password)
        if success:
            print("Login successful! Cookies saved to .models_cookies.json")
            return 0
        else:
            print("ERROR: Login failed. Check credentials or network.")
            return 2

    # ── Normal scraping mode ─────────────────────────────────────────
    if not args.models:
        parser.print_help()
        print("\nERROR: --models is required (unless --login-only is used)")
        return 2

    # ── Get authenticated session ────────────────────────────────────
    session = _get_session(email, password)

    # ── Initialize state manager ─────────────────────────────────────
    state = StateManager(Path(".scrape_state.json"))
    state.load()

    # ── Process each model ───────────────────────────────────────────
    results: list[dict] = []

    for model_name in args.models:
        result = _process_model(model_name, args, session, state)
        results.append(result)

    # ── Print summary table ──────────────────────────────────────────
    _print_summary(results)

    # ── Drive upload instructions (only when not dry-run) ────────────
    if not args.dry_run and any(
        r["status"] not in ("FAILED",) for r in results
    ):
        _print_drive_instructions(args)

    return _compute_exit_code(results)


if __name__ == "__main__":
    sys.exit(main())
