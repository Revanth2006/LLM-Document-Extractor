"""
ocr.py
------
Run OCR on PAGE 1 ONLY of a correction PDF using Google Cloud Vision.

The PDF supporting documents (page 2 onwards) are deliberately ignored — the
correction sheet on page 1 is the only thing the LLM needs to see.

Pipeline inside this module:
    pdf_bytes  ->  pdf2image (page 1, 300 DPI)  ->  PNG bytes  ->  Vision API
"""

from __future__ import annotations

import io
from typing import Optional

from google.cloud import vision
from google.oauth2 import service_account
from pdf2image import convert_from_bytes
from pdf2image.exceptions import (
    PDFInfoNotInstalledError,
    PDFPageCountError,
    PDFSyntaxError,
)

from config import credentials_path_resolved


# Cache the Vision client across calls — building it is slow and the
# credentials never change during a single run.
_vision_client: Optional[vision.ImageAnnotatorClient] = None


def _get_vision_client() -> vision.ImageAnnotatorClient:
    """Build (or reuse) the Google Vision client using the same service
    account JSON we use for Drive and Sheets."""
    global _vision_client
    if _vision_client is not None:
        return _vision_client
    try:
        creds = service_account.Credentials.from_service_account_file(
            credentials_path_resolved()
        )
    except Exception as e:
        raise RuntimeError(
            "Could not load Google credentials for the Vision API. "
            "Check GOOGLE_CREDENTIALS_JSON_PATH in your .env file. "
            f"Underlying error: {e}"
        ) from e
    _vision_client = vision.ImageAnnotatorClient(credentials=creds)
    return _vision_client


def _pdf_first_page_to_png(pdf_bytes: bytes) -> bytes:
    """Render only page 1 of the PDF at 300 DPI and return PNG bytes.

    300 DPI is the sweet spot for handwriting + small printed labels: high
    enough to read tick marks and Telugu characters, low enough that Vision
    accepts the request quickly.
    """
    try:
        images = convert_from_bytes(
            pdf_bytes,
            dpi=300,
            first_page=1,
            last_page=1,  # Hard limit — never touch supporting docs.
            fmt="png",
        )
    except PDFInfoNotInstalledError as e:
        # This is the most common Windows install issue — surface a clear fix.
        raise RuntimeError(
            "Poppler is not installed (or not on PATH). pdf2image needs Poppler "
            "to read PDFs. On Windows: download Poppler from "
            "https://github.com/oschwartz10612/poppler-windows/releases, unzip "
            "it, and add the unzipped 'bin' folder to your PATH environment "
            "variable. Then restart the terminal and run this tool again."
        ) from e
    except (PDFPageCountError, PDFSyntaxError) as e:
        raise RuntimeError(
            "This PDF appears to be corrupt or unreadable. "
            "Try re-scanning or re-uploading the file. "
            f"Underlying error: {e}"
        ) from e

    if not images:
        raise RuntimeError("PDF appears to have zero pages — nothing to OCR.")

    buf = io.BytesIO()
    images[0].save(buf, format="PNG")
    return buf.getvalue()


def extract_text_from_pdf(pdf_bytes: bytes, file_name: str = "<unknown>") -> Optional[str]:
    """Run OCR on page 1 of the given PDF and return the full text.

    Returns None on any failure — the caller (main.py) checks for None and
    skips that file so one bad PDF doesn't kill the whole batch.
    """
    try:
        png_bytes = _pdf_first_page_to_png(pdf_bytes)
    except RuntimeError as e:
        print(f"  ! OCR setup failed for '{file_name}': {e}")
        return None

    try:
        client = _get_vision_client()
        image = vision.Image(content=png_bytes)
        # document_text_detection is tuned for dense documents and forms.
        # It also handles Indian scripts (Telugu, Devanagari) out of the box.
        response = client.document_text_detection(image=image)
    except Exception as e:
        print(
            f"  ! Vision API call failed for '{file_name}'. "
            f"Check that the Vision API is enabled in Google Cloud Console "
            f"and that billing is active. Underlying error: {e}"
        )
        return None

    if response.error.message:
        # Vision returns errors inside the response object, not as exceptions.
        print(
            f"  ! Vision API returned an error for '{file_name}': "
            f"{response.error.message}"
        )
        return None

    text = (response.full_text_annotation.text or "").strip()
    if not text:
        print(f"  ! No text could be read from page 1 of '{file_name}'.")
        return None

    return text
