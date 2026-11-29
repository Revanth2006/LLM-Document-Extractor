"""
drive_poller.py
---------------
Talks to Google Drive and downloads every PDF that was uploaded TODAY
(in IST) to the configured folder.

Returns a list of dicts: [{"file_id", "file_name", "pdf_bytes"}, ...]
"""

from __future__ import annotations

import io
from datetime import datetime, time, timedelta
from typing import List, TypedDict

import pytz
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseDownload

from config import (
    GOOGLE_API_SCOPES,
    GOOGLE_DRIVE_FOLDER_ID,
    IST_TIMEZONE_NAME,
    credentials_path_resolved,
)


class DrivePdfFile(TypedDict):
    """One PDF downloaded from Drive, ready to OCR."""

    file_id: str
    file_name: str
    pdf_bytes: bytes


def _build_drive_service():
    """Build an authenticated Google Drive v3 client.

    We use a service account (a special "robot" Google account). The DSO must
    have shared the Drive folder with this robot's email address — otherwise
    Drive will return zero files even if the folder has uploads.
    """
    try:
        creds = service_account.Credentials.from_service_account_file(
            credentials_path_resolved(),
            scopes=GOOGLE_API_SCOPES,
        )
    except FileNotFoundError as e:
        raise RuntimeError(str(e)) from e
    except Exception as e:
        raise RuntimeError(
            "Could not load the Google service account JSON file. "
            "Open .env and check GOOGLE_CREDENTIALS_JSON_PATH points to a valid file. "
            f"Underlying error: {e}"
        ) from e

    # cache_discovery=False avoids a noisy warning on Windows about file-cache.
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def _today_ist_window() -> tuple[str, str]:
    """Return (start_iso, end_iso) for "today in IST", expressed in UTC RFC3339.

    Google Drive's `createdTime` is stored in UTC, but the DSO thinks in IST.
    So we compute the IST start-of-day and end-of-day, convert them to UTC,
    and use those as the search window.
    """
    ist = pytz.timezone(IST_TIMEZONE_NAME)
    now_ist = datetime.now(ist)
    start_ist = ist.localize(datetime.combine(now_ist.date(), time.min))
    end_ist = start_ist + timedelta(days=1)

    # Drive expects RFC3339 timestamps with a Z suffix for UTC.
    start_utc = start_ist.astimezone(pytz.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    end_utc = end_ist.astimezone(pytz.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return start_utc, end_utc


def _download_pdf_bytes(service, file_id: str, file_name: str) -> bytes:
    """Stream a single PDF from Drive into memory and return the raw bytes."""
    request = service.files().get_media(fileId=file_id)
    buffer = io.BytesIO()
    downloader = MediaIoBaseDownload(buffer, request)
    done = False
    while not done:
        try:
            _status, done = downloader.next_chunk()
        except HttpError as e:
            raise RuntimeError(
                f"Could not download '{file_name}' from Google Drive. "
                "Check that the service account has access to the folder. "
                f"Underlying error: {e}"
            ) from e
    return buffer.getvalue()


def fetch_todays_pdfs() -> List[DrivePdfFile]:
    """Find every PDF uploaded today (IST) into the configured Drive folder
    and download each one's bytes.

    Returns an empty list if nothing was uploaded today.
    """
    service = _build_drive_service()
    start_utc, end_utc = _today_ist_window()

    # Drive query syntax — see: https://developers.google.com/drive/api/guides/search-files
    # We restrict by:
    #   - the parent folder
    #   - mimeType = application/pdf
    #   - createdTime within today's IST window
    #   - trashed = false (skip deleted files)
    query = (
        f"'{GOOGLE_DRIVE_FOLDER_ID}' in parents "
        f"and mimeType = 'application/pdf' "
        f"and trashed = false "
        f"and createdTime >= '{start_utc}' "
        f"and createdTime < '{end_utc}'"
    )

    files: list[dict] = []
    page_token: str | None = None
    try:
        while True:
            response = (
                service.files()
                .list(
                    q=query,
                    spaces="drive",
                    fields="nextPageToken, files(id, name, createdTime)",
                    pageToken=page_token,
                    pageSize=100,
                    orderBy="createdTime",
                )
                .execute()
            )
            files.extend(response.get("files", []))
            page_token = response.get("nextPageToken")
            if not page_token:
                break
    except HttpError as e:
        raise RuntimeError(
            "Could not list files in Google Drive. "
            "Check that GOOGLE_DRIVE_FOLDER_ID in .env is correct, and that the "
            "service account email has been granted access to that folder. "
            f"Underlying error: {e}"
        ) from e

    if not files:
        print("No new PDF files were uploaded to the Drive folder today.")
        print("If you expected files, please check:")
        print("  1. They were uploaded after midnight IST today.")
        print("  2. They are PDFs (not JPG/PNG/Word docs).")
        print("  3. The folder ID in .env matches the folder you uploaded to.")
        return []

    file_names = [f["name"] for f in files]
    print(f"Found {len(files)} file(s) for today: {file_names}")

    # Download each file's contents into memory.
    downloaded: list[DrivePdfFile] = []
    for f in files:
        try:
            pdf_bytes = _download_pdf_bytes(service, f["id"], f["name"])
            downloaded.append(
                DrivePdfFile(file_id=f["id"], file_name=f["name"], pdf_bytes=pdf_bytes)
            )
        except RuntimeError as e:
            # Don't kill the whole batch if a single file can't be downloaded.
            print(f"  - Skipping '{f['name']}' (download failed): {e}")
            continue
    return downloaded
