"""Google Drive upload module using OAuth API.

Provides DriveUploader class for authenticating with Google Drive API
and uploading files organized by model name and work title.
"""

import json
import logging
import mimetypes
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import Resource, build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

from config import DEFAULT_CREDENTIALS_PATH, DEFAULT_FOLDER_ID

logger = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/drive.file"]


@dataclass
class UploadResult:
    """Result of uploading images for a model's work."""

    model_name: str
    work_title: str
    total_files: int = 0
    uploaded: int = 0
    failed: int = 0
    skipped: int = 0
    error_details: list[str] = field(default_factory=list)


class DriveUploader:
    """Uploads files to Google Drive using OAuth authentication.

    Handles OAuth flow (first-run browser consent), token persistence,
    folder creation, and file upload via the Drive API v3.
    """

    def __init__(
        self,
        credentials_path: str = DEFAULT_CREDENTIALS_PATH,
        token_file_path: str = ".drive_token.json",
    ):
        self.credentials_path = credentials_path
        self.token_file = Path(token_file_path)
        self._service: Optional[Resource] = None

    def authenticate(self) -> None:
        """Perform OAuth authentication, saving token for reuse.

        First run: opens browser for user consent, saves token to
        ``self.token_file`` (default ``.drive_token.json``).
        Subsequent runs: loads saved token and refreshes if expired.
        """
        creds = None

        # Load previously saved token
        token_file = self.token_file
        if token_file.exists():
            try:
                creds = Credentials.from_authorized_user_file(
                    str(token_file), SCOPES
                )
            except (ValueError, json.JSONDecodeError) as e:
                logger.warning("Failed to load saved token: %s", e)

        # Refresh if expired
        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
                logger.info("Token refreshed successfully")
            except Exception as e:
                logger.warning("Token refresh failed, re-authenticating: %s", e)
                creds = None

        # Perform OAuth flow if no valid credentials
        if not creds or not creds.valid:
            if not Path(self.credentials_path).exists():
                raise FileNotFoundError(
                    f"OAuth credentials file not found: {self.credentials_path}"
                )
            flow = InstalledAppFlow.from_client_secrets_file(
                self.credentials_path, SCOPES
            )
            creds = flow.run_local_server(port=0)
            logger.info("OAuth consent completed")

            # Save token for reuse
            token_file.parent.mkdir(parents=True, exist_ok=True)
            token_file.write_text(creds.to_json())
            logger.info("Token saved to %s", token_file)

        self._creds = creds

    def _get_service(self) -> Resource:
        """Return authenticated Drive API service, creating if needed."""
        if self._service is None:
            if not hasattr(self, "_creds") or not self._creds:
                raise RuntimeError(
                    "Not authenticated. Call authenticate() first."
                )
            self._service = build("drive", "v3", credentials=self._creds)
        return self._service

    def ensure_folder(self, name: str, parent_id: str) -> str:
        """Create folder under parent if it doesn't exist, return folder ID.

        Searches for an existing folder with the given name under the
        specified parent. If found, returns its ID. Otherwise creates
        a new folder and returns the new ID.
        """
        service = self._get_service()

        # Search for existing folder
        query = (
            f"name = '{_escape_query(name)}' "
            f"and '{parent_id}' in parents "
            f"and mimeType = 'application/vnd.google-apps.folder' "
            f"and trashed = false"
        )
        try:
            results = (
                service.files()
                .list(q=query, spaces="drive", fields="files(id, name)")
                .execute()
            )
            items = results.get("files", [])
            if items:
                folder_id = items[0]["id"]
                logger.info("Found existing folder '%s' (ID: %s)", name, folder_id)
                return folder_id
        except HttpError as e:
            logger.warning("Error searching for folder '%s': %s", name, e)

        # Create new folder
        file_metadata = {
            "name": name,
            "mimeType": "application/vnd.google-apps.folder",
            "parents": [parent_id],
        }
        try:
            folder = (
                service.files()
                .create(body=file_metadata, fields="id")
                .execute()
            )
            folder_id = folder["id"]
            logger.info("Created folder '%s' (ID: %s)", name, folder_id)
            return folder_id
        except HttpError as e:
            raise RuntimeError(f"Failed to create folder '{name}': {e}") from e

    def upload_file(self, file_path: Path, parent_id: str) -> str:
        """Upload a single file to Drive, returning its file ID.

        Determines MIME type from file extension. Skips upload if a file
        with the same name already exists in the target folder.
        """
        service = self._get_service()

        if not file_path.exists():
            raise FileNotFoundError(f"File not found: {file_path}")

        # Check if file already exists
        query = (
            f"name = '{_escape_query(file_path.name)}' "
            f"and '{parent_id}' in parents "
            f"and trashed = false"
        )
        try:
            results = (
                service.files()
                .list(q=query, spaces="drive", fields="files(id, name)")
                .execute()
            )
            items = results.get("files", [])
            if items:
                logger.info(
                    "File '%s' already exists (ID: %s), skipping",
                    file_path.name,
                    items[0]["id"],
                )
                return items[0]["id"]
        except HttpError as e:
            logger.warning("Error checking for existing file: %s", e)

        # Determine MIME type
        mime_type, _ = mimetypes.guess_type(str(file_path))
        if mime_type is None:
            mime_type = "application/octet-stream"

        # Upload file
        media = MediaFileUpload(str(file_path), mimetype=mime_type, resumable=True)
        file_metadata = {
            "name": file_path.name,
            "parents": [parent_id],
        }
        try:
            uploaded_file = (
                service.files()
                .create(body=file_metadata, media_body=media, fields="id")
                .execute()
            )
            file_id = uploaded_file["id"]
            logger.info(
                "Uploaded '%s' (ID: %s, size: %d bytes)",
                file_path.name,
                file_id,
                file_path.stat().st_size,
            )
            return file_id
        except HttpError as e:
            raise RuntimeError(
                f"Failed to upload '{file_path.name}': {e}"
            ) from e

    def upload_work_images(
        self,
        model_name: str,
        work_title: str,
        image_dir: Path,
        parent_folder_id: str = DEFAULT_FOLDER_ID,
    ) -> UploadResult:
        """Upload all images for a model's work to Drive.

        Creates folder structure: ModelName/WorkTitle/ under parent_folder_id.
        Uploads all .jpg files from image_dir. Skips files already present.
        """
        result = UploadResult(model_name=model_name, work_title=work_title)

        if not image_dir.is_dir():
            result.failed = 1
            result.error_details.append(f"Image directory not found: {image_dir}")
            logger.error("Image directory not found: %s", image_dir)
            return result

        # Collect image files
        image_files = sorted(image_dir.glob("*.jpg"))
        result.total_files = len(image_files)

        if not image_files:
            logger.warning("No .jpg files found in %s", image_dir)
            return result

        logger.info(
            "Uploading %d images for %s / %s",
            len(image_files),
            model_name,
            work_title,
        )

        # Create folder structure
        try:
            model_folder_id = self.ensure_folder(model_name, parent_folder_id)
            work_folder_id = self.ensure_folder(work_title, model_folder_id)
        except RuntimeError as e:
            result.failed = result.total_files
            result.error_details.append(str(e))
            logger.error("Failed to create folder structure: %s", e)
            return result

        # Upload each image
        for img_path in image_files:
            try:
                self.upload_file(img_path, work_folder_id)
                result.uploaded += 1
            except FileNotFoundError:
                result.failed += 1
                result.error_details.append(f"File not found: {img_path}")
            except RuntimeError as e:
                # Check if it was a skip (file already exists)
                err_msg = str(e)
                if "already exists" in err_msg or "skipping" in err_msg.lower():
                    result.skipped += 1
                else:
                    result.failed += 1
                    result.error_details.append(f"Upload failed: {img_path} - {e}")
            except HttpError as e:
                result.failed += 1
                result.error_details.append(
                    f"Upload failed: {img_path} - {e}"
                )

        logger.info(
            "Upload complete for %s / %s: %d uploaded, %d skipped, %d failed",
            model_name,
            work_title,
            result.uploaded,
            result.skipped,
            result.failed,
        )
        return result


def _escape_query(value: str) -> str:
    """Escape a string value for use in a Drive API query.

    Escapes single quotes by replacing them with '' (Drive API escape).
    """
    return value.replace("'", "\\'")
