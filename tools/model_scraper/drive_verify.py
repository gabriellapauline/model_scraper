#!/usr/bin/env python3
"""Verify Google Drive folder structure after upload.

Lists all folders and files under a target Drive folder,
printing a tree structure with counts for verification.
"""

import argparse
import logging
import sys

from googleapiclient.errors import HttpError

from config import DEFAULT_FOLDER_ID
from drive_uploader import DriveUploader

logger = logging.getLogger(__name__)


def build_tree(service, folder_id: str, indent: str = "") -> list[str]:
    """Recursively build a tree representation of folder contents.

    Returns a list of lines forming a tree view of the folder hierarchy.
    """
    lines: list[str] = []
    try:
        # List all files and folders in the current directory
        query = (
            f"'{folder_id}' in parents "
            f"and trashed = false "
            f"and mimeType != 'application/vnd.google-apps.shortcut'"
        )
        results = (
            service.files()
            .list(
                q=query,
                spaces="drive",
                fields="files(id, name, mimeType)",
                orderBy="folder,name",
            )
            .execute()
        )
        items = results.get("files", [])

        # Separate folders from files
        folders = [f for f in items if f["mimeType"] == "application/vnd.google-apps.folder"]
        files = [f for f in items if f["mimeType"] != "application/vnd.google-apps.folder"]

        # Process subdirectories recursively
        folder_count = len(folders)
        for i, folder in enumerate(folders):
            is_last = (i == folder_count - 1) and not files
            prefix = "└── " if is_last else "├── "
            continuation = "    " if is_last else "│   "
            lines.append(f"{indent}{prefix}📁 {folder['name']}")
            sub_lines = build_tree(service, folder["id"], indent + continuation)
            lines.extend(sub_lines)

        # Process files
        file_count = len(files)
        for i, file in enumerate(files):
            is_last = (i == file_count - 1)
            prefix = "└── " if is_last else "├── "
            lines.append(f"{indent}{prefix}📄 {file['name']}")

    except HttpError as e:
        lines.append(f"{indent}⚠️  Error listing folder: {e}")

    return lines


def get_folder_stats(service, folder_id: str) -> dict:
    """Count total folders and files under a folder (recursive)."""
    total_folders = 0
    total_files = 0

    try:
        query = (
            f"'{folder_id}' in parents "
            f"and trashed = false "
            f"and mimeType != 'application/vnd.google-apps.shortcut'"
        )
        results = (
            service.files()
            .list(
                q=query,
                spaces="drive",
                fields="files(id, name, mimeType)",
            )
            .execute()
        )
        items = results.get("files", [])

        for item in items:
            if item["mimeType"] == "application/vnd.google-apps.folder":
                total_folders += 1
                sub_stats = get_folder_stats(service, item["id"])
                total_folders += sub_stats["folders"]
                total_files += sub_stats["files"]
            else:
                total_files += 1

        # Handle pagination
        page_token = results.get("nextPageToken")
        while page_token:
            results = (
                service.files()
                .list(
                    q=query,
                    spaces="drive",
                    fields="files(id, name, mimeType, nextPageToken)",
                    pageToken=page_token,
                )
                .execute()
            )
            items = results.get("files", [])
            for item in items:
                if item["mimeType"] == "application/vnd.google-apps.folder":
                    total_folders += 1
                    sub_stats = get_folder_stats(service, item["id"])
                    total_folders += sub_stats["folders"]
                    total_files += sub_stats["files"]
                else:
                    total_files += 1
            page_token = results.get("nextPageToken")

    except HttpError as e:
        logger.error("Error getting stats: %s", e)

    return {"folders": total_folders, "files": total_files}


def get_folder_name(service, folder_id: str) -> str:
    """Get the name of a folder by its ID."""
    try:
        folder = service.files().get(fileId=folder_id, fields="name").execute()
        return folder.get("name", folder_id)
    except HttpError:
        return folder_id


def main():
    parser = argparse.ArgumentParser(
        description="Verify Google Drive folder structure for model images.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Example:\n"
            f"  python drive_verify.py\n"
            f"  python drive_verify.py --folder-id {DEFAULT_FOLDER_ID}\n"
            "  python drive_verify.py --token-file .drive_token.json --verbose\n"
        ),
    )
    parser.add_argument(
        "--folder-id",
        default=DEFAULT_FOLDER_ID,
        help=f"Google Drive folder ID (default: {DEFAULT_FOLDER_ID})",
    )
    parser.add_argument(
        "--token-file",
        default=".drive_token.json",
        help="OAuth token file path (default: .drive_token.json)",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging",
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(message)s",
        stream=sys.stderr,
    )

    # Authenticate via DriveUploader with custom token path
    uploader = DriveUploader(token_file_path=args.token_file)
    uploader.authenticate()
    service = uploader._get_service()

    # Get root folder name
    root_name = get_folder_name(service, args.folder_id)
    folder_name_display = root_name if root_name != args.folder_id else f"Folder ({args.folder_id})"

    print(f"\n📁 {folder_name_display}")
    print("=" * (len(folder_name_display) + 3))

    # Build and print tree
    tree_lines = build_tree(service, args.folder_id)
    if tree_lines:
        for line in tree_lines:
            print(line)
    else:
        print("   (empty)")

    # Print stats
    stats = get_folder_stats(service, args.folder_id)
    print()
    print(f"Total folders: {stats['folders']}")
    print(f"Total files:   {stats['files']}")


if __name__ == "__main__":
    main()
