"""Download manager — download images from CDN with state persistence."""

import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import requests

from config import RATE_LIMIT_DELAY, MAX_RETRIES
from resolver import RateLimitedSession, ModelInfo
from work_scraper import WorkDetail
from image_scraper import construct_image_url

logger = logging.getLogger(__name__)


@dataclass
class DownloadResult:
    """Result of downloading all filtered images for a single work."""

    work_title: str
    total_images: int
    downloaded: int
    failed: int
    file_paths: list[Path] = field(default_factory=list)


def _backoff_delay(attempt: int, max_delay: int = 60) -> float:
    """Exponential backoff: 2s -> 4s -> 8s ..., capped at max_delay."""
    return min(2 ** (attempt + 1), max_delay)


def download_image(
    url: str,
    dest_dir: Path,
    filename: str,
    session: Optional[RateLimitedSession] = None,
    dry_run: bool = False,
) -> Optional[Path]:
    """Download a single image with rate limiting and retry.

    Args:
        url: Full CDN URL to download.
        dest_dir: Destination directory.
        filename: Output filename (e.g. ``2806345-800w.jpg``).
        session: Reusable rate-limited session.  Creates one if *None*.
        dry_run: If *True*, print what *would* be downloaded and return *None*.

    Returns:
        Path to the downloaded file on success, *None* on failure.
    """
    if dry_run:
        msg = f"Would download: {url} -> {dest_dir}/{filename}"
        logger.info(msg)
        print(msg)
        return None

    # Resolve session — create a new one if none was provided
    own_session = session is None
    active_session: RateLimitedSession = session or RateLimitedSession()

    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_path = dest_dir / filename

    try:
        for attempt in range(MAX_RETRIES):
            try:
                resp = active_session.get(url, stream=True, timeout=30)

                # 404 — permanent miss, skip silently
                if resp.status_code == 404:
                    logger.warning("404 not found (skipped): %s", url)
                    return None

                # 429 — rate-limited, back off
                if resp.status_code == 429:
                    retry_after = resp.headers.get("Retry-After")
                    if retry_after and retry_after.isdigit():
                        delay = int(retry_after)
                    else:
                        delay = _backoff_delay(attempt)
                    delay = min(delay, 60)
                    logger.warning(
                        "429 rate limited, waiting %ds (attempt %d/%d)",
                        delay,
                        attempt + 1,
                        MAX_RETRIES,
                    )
                    time.sleep(delay)
                    continue

                # 5xx — transient server error, retry with backoff
                if resp.status_code >= 500:
                    if attempt < MAX_RETRIES - 1:
                        delay = _backoff_delay(attempt)
                        logger.warning(
                            "%d on %s, retrying in %ds (attempt %d/%d)",
                            resp.status_code,
                            url,
                            delay,
                            attempt + 1,
                            MAX_RETRIES,
                        )
                        time.sleep(delay)
                        continue
                    logger.error(
                        "%d on %s, max retries reached",
                        resp.status_code,
                        url,
                    )
                    return None

                resp.raise_for_status()

                with open(dest_path, "wb") as f:
                    for chunk in resp.iter_content(chunk_size=8192):
                        if chunk:
                            f.write(chunk)

                size = dest_path.stat().st_size
                logger.info("Downloaded: %s (%d bytes)", dest_path, size)
                return dest_path

            except requests.RequestException as e:
                logger.error("Request failed for %s: %s", url, e)
                return None
    finally:
        if own_session:
            active_session.close()

    return None


def download_work_images(
    work: WorkDetail,
    model: ModelInfo,
    dest_dir: Path,
    session: Optional[RateLimitedSession] = None,
    dry_run: bool = False,
    keep_files: bool = True,
) -> DownloadResult:
    """Download all filtered images for a single work.

    Creates ``{dest_dir}/{model.canonical_name}/{work.title}/`` and saves
    each filtered image inside it.

    Args:
        work: Work whose filtered images should be downloaded.
        model: Target model (used only for the directory name).
        dest_dir: Base download directory.
        session: Reusable rate-limited session.
        dry_run: If *True*, print what would be downloaded without saving.
        keep_files: Unused here; exists for the caller to decide later whether
            to delete local files after upload.

    Returns:
        A :class:`DownloadResult` with counts and file paths.
    """
    work_dir = dest_dir / model.canonical_name / work.title
    if not dry_run:
        work_dir.mkdir(parents=True, exist_ok=True)

    downloaded = 0
    failed = 0
    file_paths: list[Path] = []
    total_images = len(work.filtered_images)
    quality = "800w"

    for image in work.filtered_images:
        filename = f"{image.media_id}-{quality}.jpg"
        url = construct_image_url(
            image.media_id,
            image.year,
            image.month,
            quality,
        )
        result = download_image(
            url=url,
            dest_dir=work_dir,
            filename=filename,
            session=session,
            dry_run=dry_run,
        )
        if result:
            downloaded += 1
            file_paths.append(result)
        else:
            failed += 1

    logger.info(
        "Work '%s': %d/%d downloaded, %d failed",
        work.title,
        downloaded,
        total_images,
        failed,
    )
    return DownloadResult(
        work_title=work.title,
        total_images=total_images,
        downloaded=downloaded,
        failed=failed,
        file_paths=file_paths,
    )


class StateManager:
    """Persistent state for resuming interrupted scrapes.

    State is stored as a JSON file (default ``.scrape_state.json``) with the
    following structure::

        {
          "models": {
            "jiahui-zhang": {
              "completed": false,
              "works": {
                "/work/vogue/spring-2026": {"completed": true, "images": 5}
              }
            }
          }
        }
    """

    def __init__(self, state_file: Path = Path(".scrape_state.json")):
        self.state_file = state_file
        self._data: dict = {"models": {}}

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def load(self) -> None:
        """Load state from *state_file* if it exists; otherwise keep defaults."""
        if self.state_file.exists():
            with open(self.state_file, "r") as f:
                self._data = json.load(f)
            logger.info("Loaded state from %s", self.state_file)

    def save(self) -> None:
        """Persist current state to *state_file*."""
        with open(self.state_file, "w") as f:
            json.dump(self._data, f, indent=2)
        logger.debug("Saved state to %s", self.state_file)

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------

    def is_model_done(self, model_slug: str) -> bool:
        """Return *True* if *model_slug* has been fully processed."""
        return self._data["models"].get(model_slug, {}).get("completed", False)

    def is_work_done(self, model_slug: str, work_url: str) -> bool:
        """Return *True* if a specific work has already been downloaded."""
        return (
            self._data["models"]
            .get(model_slug, {})
            .get("works", {})
            .get(work_url, {})
            .get("completed", False)
        )

    def get_progress(self) -> dict:
        """Return a summary of overall progress."""
        models = self._data["models"]
        return {
            "total_models": len(models),
            "completed_models": sum(
                1 for m in models.values() if m["completed"]
            ),
            "model_details": models,
        }

    # ------------------------------------------------------------------
    # Mutations
    # ------------------------------------------------------------------

    def _ensure_model(self, model_slug: str) -> dict:
        if model_slug not in self._data["models"]:
            self._data["models"][model_slug] = {
                "completed": False,
                "works": {},
            }
        return self._data["models"][model_slug]

    def mark_model_done(self, model_slug: str) -> None:
        """Mark a model as fully processed."""
        self._ensure_model(model_slug)["completed"] = True

    def mark_work_done(
        self, model_slug: str, work_url: str, image_count: int = 0
    ) -> None:
        """Mark a single work as downloaded."""
        model = self._ensure_model(model_slug)
        model["works"][work_url] = {"completed": True, "images": image_count}
