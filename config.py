"""
config.py
---------
Central configuration for the DSO Correction Tool.

Everything sensitive (API keys, file paths, IDs) is read from a `.env` file
that lives next to this script. Use the included `.env.example` as a starting
point — copy it to `.env` and fill in the real values.

Why this file exists:
- Keeps secrets out of the source code (so we can share the code safely).
- Gives the rest of the project ONE place to look for settings.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

# ---------------------------------------------------------------------------
# Load the .env file that sits next to this config.py.
# We pin the path explicitly so the tool works no matter which folder the
# DSO runs `python main.py` from.
# ---------------------------------------------------------------------------
_PROJECT_ROOT = Path(__file__).resolve().parent
_ENV_PATH = _PROJECT_ROOT / ".env"
load_dotenv(dotenv_path=_ENV_PATH, override=False)


def _get_env(name: str, default: str | None = None, required: bool = False) -> str | None:
    """Small helper that reads an env var and (optionally) errors out clearly
    if a required value is missing. The error message tells the user exactly
    what to do — important because a non-developer DSO will see it."""
    value = os.getenv(name, default)
    if required and (value is None or str(value).strip() == ""):
        raise RuntimeError(
            f"Missing required setting '{name}'. "
            f"Open the .env file at: {_ENV_PATH} and set {name}=<your value>. "
            f"See .env.example for a template."
        )
    return value


# ---------------------------------------------------------------------------
# Google Drive — folder where the DSO uploads scanned correction PDFs.
# Find the ID at the end of the folder's URL in the browser.
# ---------------------------------------------------------------------------
GOOGLE_DRIVE_FOLDER_ID: str = _get_env("GOOGLE_DRIVE_FOLDER_ID", required=True)  # type: ignore[assignment]

# ---------------------------------------------------------------------------
# Google Sheets — the spreadsheet where extracted rows are written.
# Find the ID in the spreadsheet URL between `/d/` and `/edit`.
# ---------------------------------------------------------------------------
GOOGLE_SHEET_ID: str = _get_env("GOOGLE_SHEET_ID", required=True)  # type: ignore[assignment]

# Optional: name of the worksheet/tab inside the spreadsheet to write to.
# The tool creates this tab automatically on first run if it doesn't exist.
GOOGLE_SHEET_TAB_NAME: str = _get_env("GOOGLE_SHEET_TAB_NAME", default="Applications") or "Applications"

# ---------------------------------------------------------------------------
# Path to the Google Service Account JSON key file.
# This single key is used for Drive, Sheets, and Vision (all Google APIs).
# ---------------------------------------------------------------------------
GOOGLE_CREDENTIALS_JSON_PATH: str = _get_env("GOOGLE_CREDENTIALS_JSON_PATH", required=True)  # type: ignore[assignment]

# ---------------------------------------------------------------------------
# LLM provider keys. The DSO only needs ONE of these — whichever provider
# the chosen LLM_MODEL_NAME belongs to.
# ---------------------------------------------------------------------------
OPENAI_API_KEY: str | None = _get_env("OPENAI_API_KEY")
ANTHROPIC_API_KEY: str | None = _get_env("ANTHROPIC_API_KEY")

# Default model is OpenAI's "gpt-4o-mini" (cheap and accurate enough for
# simple single-correction forms). For complex multi-correction forms with
# 4+ filled blanks, set LLM_MODEL_NAME=gpt-4o in your .env for higher
# accuracy (still affordable — a few cents per page).
LLM_MODEL_NAME: str = _get_env("LLM_MODEL_NAME", default="gpt-4o-mini") or "gpt-4o-mini"


# ---------------------------------------------------------------------------
# Time zone — all "today" filtering and timestamps are in IST (Asia/Kolkata)
# because the DSO works in India and uploads files on local time.
# ---------------------------------------------------------------------------
IST_TIMEZONE_NAME: str = "Asia/Kolkata"


# ---------------------------------------------------------------------------
# Column order for the Google Sheet.
#
# The columns are grouped to mirror the layout of the correction form:
#   [meta] -> [Birth details] -> [Corrections] -> [Informant] -> [note]
#
# Keep this list in sync with the field names on `CorrectionRecord` in
# models.py — sheets_writer maps fields to columns by name.
# ---------------------------------------------------------------------------
SHEET_HEADERS: list[str] = [
    # --- meta ---
    "sl_no",
    "file_name",
    "processed_at",
    # --- Section 1: Birth details (identify the existing certificate) ---
    "district",
    "registration_unit_id",
    "registration_number",
    "registration_year",
    "birth_year",
    "gender_on_certificate",
    # --- Section 2: Corrections requested (one column per correctable row) ---
    "child_surname",
    "child_name",
    "date_of_birth",
    "gender",
    "father_surname",
    "father_name",
    "mother_surname",
    "mother_name",
    "birth_place",
    "address",
    # --- Section 3: Informant ---
    "informant_name",
    "informant_mobile",
    # --- Notes ---
    "confidence_note",
]


# ---------------------------------------------------------------------------
# OAuth scopes — read/write access to Drive and Sheets is needed.
# Vision API does not use scopes (the JSON key alone is enough).
# ---------------------------------------------------------------------------
GOOGLE_API_SCOPES: list[str] = [
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/cloud-platform",
]


def credentials_path_resolved() -> str:
    """Return the absolute path to the service account JSON, with a friendly
    error if the file is missing. Resolves relative paths against the project
    folder so the DSO can keep the JSON next to main.py if they prefer."""
    raw = GOOGLE_CREDENTIALS_JSON_PATH
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = (_PROJECT_ROOT / raw).resolve()
    if not candidate.exists():
        raise FileNotFoundError(
            "Could not find the Google service account JSON file. "
            f"Looked at: {candidate}. "
            "Open .env and set GOOGLE_CREDENTIALS_JSON_PATH to the correct file path."
        )
    return str(candidate)
