"""
models.py
---------
Pydantic v2 schema for ONE extracted correction application form.

The schema mirrors the actual layout of the Vijayawada Municipal Corporation
birth-certificate correction form: each correctable row has ONE blank, where
the applicant writes the corrected (new) value if they want that field
changed. The DSO looks up the old/existing value from the certificate
database — it is NOT written on the form, so it is NOT in this schema.

Sections:
    1. Birth details — identifies the existing certificate to amend.
    2. Corrections  — one value per filled blank (the corrected value).
    3. Informant    — who is submitting the request.
    4. Meta         — file name, timestamp, confidence note (pipeline-filled).
"""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


class CorrectionRecord(BaseModel):
    """One row of extracted data from a single correction application form.

    ALL fields are Optional. The LLM leaves a field as None whenever the
    corresponding blank on the form is empty — most rows will be blank for
    any given application. The only field the LLM is told to fight hard to
    extract is `registration_number`, since without it the DSO cannot
    identify which certificate to amend.
    """

    # ------------------------------------------------------------------
    # Section 1 — Birth details (identify the existing certificate)
    # These fields describe the birth record that already exists and is
    # being corrected. They are NOT corrections — the applicant writes them
    # so the DSO can locate the right entry in the register.
    # ------------------------------------------------------------------
    district: Optional[str] = Field(
        default=None,
        description="District printed on the existing certificate (e.g. 'Vijayawada', 'NTR District').",
    )
    registration_unit_id: Optional[str] = Field(
        default=None,
        description="Registration unit identifier — the office/unit that issued the original certificate (e.g. 'VMC-23').",
    )
    registration_number: Optional[str] = Field(
        default=None,
        description=(
            "Registration number of the existing birth certificate. This is the "
            "most important identifier — always extract it if any registration / "
            "ID-like number appears in the birth-details section. Often numeric "
            "(e.g. '12345') or alphanumeric (e.g. 'VMC/2019/12345')."
        ),
    )
    registration_year: Optional[str] = Field(
        default=None,
        description="Year in which the existing certificate was registered.",
    )
    birth_year: Optional[str] = Field(
        default=None,
        description="Year the child was born (may differ from registration_year).",
    )
    gender_on_certificate: Optional[str] = Field(
        default=None,
        description="Gender printed on the existing certificate (e.g. 'Male', 'Female') — used to identify the record, NOT a correction.",
    )

    # ------------------------------------------------------------------
    # Section 2 — Corrections requested
    # Each correctable row has ONE blank. The applicant only fills the
    # rows they want changed; everything else stays blank.
    # A single application MAY have multiple rows filled at once. EVERY
    # filled row must be extracted — never collapse to just one correction.
    # ------------------------------------------------------------------
    child_surname: Optional[str] = Field(default=None, description="Corrected child surname requested by the applicant.")
    child_name: Optional[str] = Field(default=None, description="Corrected child given name requested.")
    date_of_birth: Optional[str] = Field(default=None, description="Corrected date of birth (in the format written on the form).")
    gender: Optional[str] = Field(default=None, description="Corrected gender (e.g. 'Male', 'Female').")
    father_surname: Optional[str] = Field(default=None, description="Corrected father's surname.")
    father_name: Optional[str] = Field(default=None, description="Corrected father's given name.")
    mother_surname: Optional[str] = Field(default=None, description="Corrected mother's surname.")
    mother_name: Optional[str] = Field(default=None, description="Corrected mother's given name.")
    birth_place: Optional[str] = Field(default=None, description="Corrected place of birth.")

    # The "Address at the time of birth" row spans 2-3 stacked sub-lines on
    # the form (e.g. house no., street/area, city/district/state/pincode).
    # Treat the whole address as ONE field — combine all written sub-lines
    # into a single string separated by ", ".
    address: Optional[str] = Field(
        default=None,
        description=(
            "Corrected address. The address row has 2-3 sub-lines (house no., "
            "area, city/district/state/pincode). Combine every written sub-line "
            "into a single string joined by ', ' and place it in this field. "
            "Never split the address across multiple records or drop sub-lines."
        ),
    )

    # ------------------------------------------------------------------
    # Section 3 — Informant details (the person submitting the form)
    # ------------------------------------------------------------------
    informant_name: Optional[str] = Field(
        default=None,
        description="Name of the informant submitting the correction request.",
    )
    informant_mobile: Optional[str] = Field(
        default=None,
        description="Mobile / phone number of the informant.",
    )

    # ------------------------------------------------------------------
    # Notes
    # ------------------------------------------------------------------
    confidence_note: Optional[str] = Field(
        default=None,
        description=(
            "Short note flagging anything the model was unsure about — for "
            "example illegible handwriting, mixed scripts, or labels that did "
            "not clearly match a standard form field."
        ),
    )

    # ------------------------------------------------------------------
    # Pipeline-populated (filled in by code, not by the LLM)
    # ------------------------------------------------------------------
    file_name: Optional[str] = Field(
        default=None,
        description="Name of the source PDF in Google Drive. Filled by the pipeline.",
    )
    processed_at: Optional[str] = Field(
        default=None,
        description="Timestamp (IST) when the row was written to the sheet. Filled by the pipeline.",
    )


# ---------------------------------------------------------------------------
# Names of the 10 correctable fields on the form (in the order they appear).
# Used by sheets_writer to print a quick summary of what was extracted.
# ---------------------------------------------------------------------------
CORRECTABLE_FIELDS: list[str] = [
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
]
