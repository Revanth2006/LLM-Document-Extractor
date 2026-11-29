"""
sheets_writer.py
----------------
Append CorrectionRecord rows to a Google Sheet.

Behaviour:
- The sheet must already exist; the DSO created it manually.
- If the configured tab doesn't exist, the tool creates it.
- On the first write of a fresh tab, the header row (SHEET_HEADERS) is written.
- Each new record gets:
    * sl_no       — auto-incremented from the existing row count
    * processed_at — current IST timestamp
- Rows are written in the column order defined by SHEET_HEADERS in config.py.
- If the configured tab already has a header row that does NOT match
  SHEET_HEADERS, the writer aborts with a clear message so we never spray
  data into the wrong columns.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

import gspread
import pytz
from google.oauth2 import service_account
from gspread.exceptions import APIError, SpreadsheetNotFound, WorksheetNotFound

from config import (
    GOOGLE_API_SCOPES,
    GOOGLE_SHEET_ID,
    GOOGLE_SHEET_TAB_NAME,
    IST_TIMEZONE_NAME,
    SHEET_HEADERS,
    credentials_path_resolved,
)
from models import CORRECTABLE_FIELDS, CorrectionRecord


# Module-level caches so we re-use the API connection across multiple rows
# in the same run instead of re-authenticating for each file.
_worksheet: Optional[gspread.Worksheet] = None
_header_verified: bool = False


def _ist_now_string() -> str:
    """Return current IST time as 'YYYY-MM-DD HH:MM:SS IST'."""
    ist = pytz.timezone(IST_TIMEZONE_NAME)
    return datetime.now(ist).strftime("%Y-%m-%d %H:%M:%S IST")


def _open_worksheet() -> gspread.Worksheet:
    """Authenticate, open the spreadsheet, and return the target tab.
    Creates the tab automatically if it doesn't exist yet."""
    global _worksheet
    if _worksheet is not None:
        return _worksheet

    try:
        creds = service_account.Credentials.from_service_account_file(
            credentials_path_resolved(),
            scopes=GOOGLE_API_SCOPES,
        )
    except Exception as e:
        raise RuntimeError(
            "Could not load the Google credentials JSON file for Sheets. "
            "Check GOOGLE_CREDENTIALS_JSON_PATH in your .env file. "
            f"Underlying error: {e}"
        ) from e

    client = gspread.authorize(creds)

    try:
        spreadsheet = client.open_by_key(GOOGLE_SHEET_ID)
    except SpreadsheetNotFound as e:
        raise RuntimeError(
            "Could not open the Google Sheet. "
            "Check that GOOGLE_SHEET_ID in .env is correct, and that the "
            "service account email has been given Editor access on the sheet."
        ) from e
    except APIError as e:
        raise RuntimeError(
            "Google Sheets API rejected the request. "
            "Check that the Sheets API is enabled in Google Cloud Console "
            "and that the service account has Editor access. "
            f"Underlying error: {e}"
        ) from e

    try:
        ws = spreadsheet.worksheet(GOOGLE_SHEET_TAB_NAME)
    except WorksheetNotFound:
        # If the tab doesn't exist yet, create it so the DSO doesn't have to.
        ws = spreadsheet.add_worksheet(
            title=GOOGLE_SHEET_TAB_NAME,
            rows=1000,
            cols=max(40, len(SHEET_HEADERS)),
        )
        print(f"Created a fresh tab named '{GOOGLE_SHEET_TAB_NAME}' in the sheet.")

    _worksheet = ws
    return ws


def _ensure_header_row(ws: gspread.Worksheet) -> None:
    """If row 1 of the sheet is empty, write SHEET_HEADERS. If row 1 already
    exists but doesn't match the expected schema, raise so we never write
    data into the wrong columns.

    This check runs only once per program run (cached via _header_verified).
    """
    global _header_verified
    if _header_verified:
        return

    try:
        first_row = ws.row_values(1)
    except APIError as e:
        raise RuntimeError(
            "Could not read the first row of the Google Sheet. "
            f"Underlying error: {e}"
        ) from e

    if not first_row:
        # Fresh tab — write the header row.
        ws.update(
            range_name="A1",
            values=[SHEET_HEADERS],
            value_input_option="USER_ENTERED",
        )
        print(f"Wrote header row ({len(SHEET_HEADERS)} columns) to a fresh sheet.")
        _header_verified = True
        return

    if first_row == SHEET_HEADERS:
        _header_verified = True
        return

    # Header exists but doesn't match — abort safely.
    raise RuntimeError(
        f"The header row on tab '{GOOGLE_SHEET_TAB_NAME}' does not match the "
        f"expected schema in config.py. To avoid writing into the wrong "
        f"columns, the tool will not append rows here.\n\n"
        f"What to do:\n"
        f"  Option A — Use a fresh tab:\n"
        f"      Open .env and change GOOGLE_SHEET_TAB_NAME to a new name "
        f"(for example 'Applications_v2'). Re-run the tool — it will create "
        f"the new tab and write the correct headers automatically.\n\n"
        f"  Option B — Reuse this tab:\n"
        f"      In Google Sheets, select row 1 of '{GOOGLE_SHEET_TAB_NAME}', "
        f"delete its contents (you can also delete any rows of old test data "
        f"below it), then re-run the tool.\n\n"
        f"Expected first column: 'sl_no'  -  found: '{first_row[0] if first_row else ''}'\n"
        f"Expected column count: {len(SHEET_HEADERS)}  -  found: {len(first_row)}"
    )


def _next_serial_number(ws: gspread.Worksheet) -> int:
    """Compute the next sl_no based on how many data rows already exist."""
    try:
        # col_values(1) ignores trailing empty cells — gives us the real
        # populated row count for column A (sl_no).
        col_a = ws.col_values(1)
    except APIError:
        col_a = []
    # Subtract 1 for the header row, then add 1 for the new row.
    used_data_rows = max(0, len(col_a) - 1)
    return used_data_rows + 1


def _record_to_row(record: CorrectionRecord, sl_no: int) -> list[str]:
    """Convert a CorrectionRecord into a list ordered to match SHEET_HEADERS.

    We use `model_dump` so this works automatically whenever fields are added
    or renamed on the schema — as long as the field name matches the column
    header in SHEET_HEADERS, it lines up.
    """
    # Always fill processed_at here — it is the moment we wrote to the sheet.
    record.processed_at = record.processed_at or _ist_now_string()

    dumped: dict = record.model_dump(mode="json")
    dumped["sl_no"] = sl_no  # sl_no is computed here, not on the model.

    row: list[str] = []
    for col in SHEET_HEADERS:
        value = dumped.get(col)
        row.append("" if value is None else str(value))
    return row


def _summary_of_corrections(record: CorrectionRecord) -> str:
    """Tiny human-readable summary of which correction rows were filled.
    Used in the per-file log line so the DSO can spot mis-extractions quickly.
    """
    filled = [f for f in CORRECTABLE_FIELDS if getattr(record, f, None)]
    if not filled:
        return "no corrections found"
    return f"{len(filled)} correction(s): {', '.join(filled)}"


def append_record(record: CorrectionRecord) -> bool:
    """Append one record as a new row. Returns True on success, False on error."""
    try:
        ws = _open_worksheet()
        _ensure_header_row(ws)
        sl_no = _next_serial_number(ws)
        row = _record_to_row(record, sl_no)
        ws.append_row(row, value_input_option="USER_ENTERED")
    except RuntimeError as e:
        # Already a friendly message — print and bail out.
        print(f"  ! Could not write row to Google Sheet: {e}")
        return False
    except APIError as e:
        print(
            "  ! Google Sheets API rejected the write. "
            "Check the service account has Editor access to this sheet. "
            f"Underlying error: {e}"
        )
        return False

    reg = record.registration_number or "(no reg number)"
    print(
        f"Written to sheet: registration_number={reg} - {_summary_of_corrections(record)}"
    )
    return True
