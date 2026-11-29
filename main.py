"""
main.py
-------
Entry point for the DSO Correction Tool.

Run from the terminal (Windows PowerShell or Command Prompt):
    python main.py

The DSO is asked to confirm before anything happens. After confirmation, the
tool fetches every PDF uploaded to the configured Google Drive folder TODAY,
OCRs page 1 of each, asks an LLM to extract the correction fields, and writes
one row per file to the configured Google Sheet.

A summary is printed at the end so the DSO can see exactly what happened.
"""

from __future__ import annotations

import sys
from datetime import datetime

import pytz

from chain import extract_correction_record
from config import (
    GOOGLE_DRIVE_FOLDER_ID,
    GOOGLE_SHEET_ID,
    IST_TIMEZONE_NAME,
    LLM_MODEL_NAME,
)
from drive_poller import fetch_todays_pdfs
from ocr import extract_text_from_pdf
from sheets_writer import append_record


# ---------------------------------------------------------------------------
# UI helpers — small functions that just print formatted text. Kept tiny so
# the orchestration code below stays easy to read.
# ---------------------------------------------------------------------------
def _print_banner() -> None:
    line = "=" * 70
    print(line)
    print("  DSO Correction Tool — Vijayawada Municipal Corporation")
    print(line)


def _print_summary(found: int, processed: int, failed: int, sheet_updated: bool) -> None:
    line = "-" * 70
    print()
    print(line)
    print("  RUN SUMMARY")
    print(line)
    print(f"  Files found today    : {found}")
    print(f"  Successfully processed: {processed}")
    print(f"  Failed / skipped     : {failed}")
    print(f"  Sheet updated        : {'Yes' if sheet_updated else 'No'}")
    print(line)


def _today_ist_string() -> str:
    return datetime.now(pytz.timezone(IST_TIMEZONE_NAME)).strftime("%A, %d %B %Y")


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------
def run() -> int:
    _print_banner()
    print(f"  Today's date (IST)   : {_today_ist_string()}")
    print(f"  Drive folder ID      : {GOOGLE_DRIVE_FOLDER_ID}")
    print(f"  Google Sheet ID      : {GOOGLE_SHEET_ID}")
    print(f"  LLM model            : {LLM_MODEL_NAME}")
    print()

    # Pause for confirmation. Ctrl+C cleanly aborts before any API calls.
    try:
        input("Ready to process today's files. Press ENTER to start or Ctrl+C to cancel. ")
    except KeyboardInterrupt:
        print("\nCancelled by user. No files were processed.")
        return 0

    # ---------- Step 1: fetch today's files ----------
    print("\nLooking for new PDF uploads in Google Drive...")
    try:
        pdf_files = fetch_todays_pdfs()
    except RuntimeError as e:
        print(f"\nERROR: {e}")
        print("Nothing was processed. Please fix the issue above and try again.")
        return 1

    if not pdf_files:
        # drive_poller already printed a friendly message — just summarise.
        _print_summary(found=0, processed=0, failed=0, sheet_updated=False)
        return 0

    # ---------- Step 2: process each file ----------
    total = len(pdf_files)
    processed_count = 0
    failed_count = 0
    sheet_updated = False

    for index, pdf in enumerate(pdf_files, start=1):
        file_name = pdf["file_name"]
        print(f"\nProcessing [{index}/{total}]: {file_name}...")

        # 2a. OCR page 1 only.
        ocr_text = extract_text_from_pdf(pdf["pdf_bytes"], file_name=file_name)
        if not ocr_text:
            print(f"  ! Could not read any text from '{file_name}'. Skipping.")
            failed_count += 1
            continue

        # 2b. LLM extraction with structured output.
        record = extract_correction_record(ocr_text)
        if record is None:
            print(f"  ! Extraction failed for '{file_name}'. Skipping.")
            failed_count += 1
            continue

        # 2c. Stamp the file name; the writer will stamp processed_at.
        record.file_name = file_name

        # 2d. Append the row to the Google Sheet.
        if append_record(record):
            processed_count += 1
            sheet_updated = True
        else:
            failed_count += 1

    # ---------- Step 3: summary ----------
    _print_summary(
        found=total,
        processed=processed_count,
        failed=failed_count,
        sheet_updated=sheet_updated,
    )
    return 0 if failed_count == 0 else 2


if __name__ == "__main__":
    try:
        sys.exit(run())
    except KeyboardInterrupt:
        print("\nCancelled by user.")
        sys.exit(0)


# ===========================================================================
# SETUP CHECKLIST  (read this once before running for the first time)
# ===========================================================================
#
# 1. INSTALL PYTHON 3.10 OR NEWER
#    - Download from https://www.python.org/downloads/windows/
#    - During install, tick "Add python.exe to PATH".
#
# 2. INSTALL POPPLER (required by pdf2image to read PDFs on Windows)
#    a. Go to https://github.com/oschwartz10612/poppler-windows/releases
#    b. Download the latest "Release-xx.xx.x-0.zip" file.
#    c. Unzip it somewhere stable, for example: C:\poppler
#       After unzipping you should have a folder like C:\poppler\Library\bin
#    d. Add that 'bin' folder to your Windows PATH:
#       - Press Start, type "Edit the system environment variables", open it
#       - Click "Environment Variables..."
#       - Under "User variables", select Path and click Edit
#       - Click New and paste:  C:\poppler\Library\bin
#       - Click OK on every window, then close and re-open PowerShell.
#
# 3. CREATE A GOOGLE SERVICE ACCOUNT (the "robot" that does the work)
#    a. Go to https://console.cloud.google.com/
#    b. Create a new project (or pick an existing one) — top-left dropdown.
#    c. In the left menu: APIs & Services > Library. Search for and ENABLE:
#         - Google Drive API
#         - Google Sheets API
#         - Cloud Vision API
#    d. Left menu: IAM & Admin > Service Accounts > Create Service Account.
#         - Give it any name, e.g. "dso-correction-bot"
#         - Skip optional permissions, click Done.
#    e. Click the new service account, go to the "Keys" tab,
#       click "Add Key" > "Create new key" > JSON. A .json file downloads.
#    f. Save that JSON file somewhere safe, e.g. in this project folder as
#       service_account.json. Then in your .env set:
#         GOOGLE_CREDENTIALS_JSON_PATH=service_account.json
#    g. Open the JSON file and copy the value of "client_email" — it looks
#       like dso-correction-bot@your-project.iam.gserviceaccount.com.
#
# 4. SHARE YOUR DRIVE FOLDER AND SHEET WITH THE SERVICE ACCOUNT EMAIL
#    a. Open the Google Drive folder where scans are uploaded.
#       Click "Share", paste the client_email from step 3g, set access to
#       "Viewer" (or Editor if you also want this tool to delete/move files).
#    b. Open the Google Sheet that should receive the rows.
#       Click "Share", paste the same client_email, set access to "Editor".
#
# 5. CONFIGURE .env
#    a. Copy .env.example to .env in this folder.
#    b. Open .env and fill in:
#         GOOGLE_DRIVE_FOLDER_ID = the part of the folder URL after /folders/
#         GOOGLE_SHEET_ID        = the part of the sheet URL between /d/ and /edit
#         GOOGLE_CREDENTIALS_JSON_PATH = path to the JSON from step 3
#         OPENAI_API_KEY         = your OpenAI key (or ANTHROPIC_API_KEY)
#         LLM_MODEL_NAME         = gpt-4o-mini  (default — cheap and fast)
#
# 6. INSTALL PYTHON DEPENDENCIES (run once in PowerShell, in this folder)
#       pip install -r requirements.txt
#
# 7. RUN THE TOOL (each time the DSO wants to process today's uploads)
#       python main.py
#
# 8. CHECK YOUR SHEET — every processed PDF appears as a new row.
#
# ===========================================================================
