"""
chain.py
--------
LangChain extraction pipeline.

Given the OCR text from page 1 of a correction form, this module asks an LLM
to return a structured `CorrectionRecord` (defined in models.py). The LLM is
constrained to the schema using LangChain's `with_structured_output` helper,
so we get back a real Pydantic object — no JSON parsing by hand.

Design goals:
- EXHAUSTIVE: capture every filled blank, even when the form has multiple
  correction rows filled (child name + address + mother name in the same file).
- STRUCTURED: the schema explicitly mirrors the three sections of the form,
  so the LLM has a clear slot for each value it reads.
- ROBUST: one automatic retry with a simpler prompt if the first attempt
  fails or comes back empty.

Both OpenAI (gpt-4o family) and Anthropic (claude-3-5-sonnet family) are
supported. The chosen model is read from `LLM_MODEL_NAME` in `.env`.
"""

from __future__ import annotations

from typing import Optional

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.prompts import ChatPromptTemplate

from config import ANTHROPIC_API_KEY, LLM_MODEL_NAME, OPENAI_API_KEY
from models import CORRECTABLE_FIELDS, CorrectionRecord


# ---------------------------------------------------------------------------
# Prompt templates.
#
# _MAIN_SYSTEM_PROMPT  — the full extraction prompt, section by section.
# _SIMPLE_SYSTEM_PROMPT — a shorter fallback used on retry.
# ---------------------------------------------------------------------------
_MAIN_SYSTEM_PROMPT = """You are an expert data-extraction assistant for the Vijayawada Municipal Corporation (VMC) birth-certificate CORRECTION application form.

You will be given raw OCR text from page 1 of one such form. The form has THREE sections. Fill in a structured CorrectionRecord covering all of them. The form may be in English, Telugu, or a mix — handle both scripts and keep extracted text in the script it was written.

============================================================
SECTION 1 — BIRTH DETAILS (identify the existing certificate)
============================================================
This section sits near the top of the form. It tells the office WHICH certificate to amend. These fields are NOT corrections — extract them as-is.

Fields to extract:
- district                    -> the district printed on the existing certificate
- registration_unit_id        -> the office/unit ID (e.g. "VMC-23")
- registration_number         -> the certificate's registration number (MOST IMPORTANT field — try hard to extract any ID-like number that appears here)
- registration_year           -> year the certificate was registered
- birth_year                  -> year the child was born (may differ from registration_year)
- gender_on_certificate       -> the gender currently printed on the certificate (used to identify the record, NOT a correction)

============================================================
SECTION 2 — CORRECTIONS REQUESTED (multiple blanks, possibly all filled)
============================================================
The form lists 10 correctable rows. Each row has ONE blank where the applicant writes the CORRECTED value, IF they want that field changed. Rows the applicant didn't want to change are left BLANK.

A SINGLE application may have many rows filled at once. You MUST extract every filled row. Do NOT pick only one correction and ignore the others.

There is NO "old value" or "previous value" column on this form. Do NOT try to invent, guess, or infer old values from anywhere. Only extract what is actually written on the page.

The 10 correctable rows (extract the value that is written, leave the field null if the blank is empty):
  1. child_surname
  2. child_name
  3. date_of_birth
  4. gender
  5. father_surname
  6. father_name
  7. mother_surname
  8. mother_name
  9. birth_place
 10. address                   (SPECIAL — see below)

ADDRESS HANDLING (very important):
The "Address at the time of birth" row spans 2-3 stacked sub-lines on the form (house no. / area / city, district, state, pincode). Treat ALL those sub-lines as ONE field.
- Combine every written sub-line into a single string, joined by ", ", and put it in the `address` field.
- NEVER split the address into multiple records. NEVER drop sub-lines. If three lines are written, all three must appear inside the same string.

============================================================
SECTION 3 — INFORMANT DETAILS (who submitted the form)
============================================================
- informant_name              -> name of the person submitting the request
- informant_mobile            -> mobile / phone number

============================================================
GENERAL RULES
============================================================
1. BE EXHAUSTIVE. If five correction rows are filled, fill all five corresponding output fields, not just one.
2. ONLY extract values that are ACTUALLY written on the form. Leave blank fields as null. NEVER invent or guess.
3. Distinguish printed labels (e.g. "Child's Name:") from handwritten values. Only the handwritten value goes into the output.
4. For Telugu/English mixed forms, keep the original script. Don't translate.
5. If you are uncertain (illegible handwriting, ambiguous which row a value belongs to), note the specific concern in confidence_note in one short sentence.
6. registration_number is the single most important identifier — always extract it if any registration number, certificate number, or ID-like alphanumeric is present in the birth-details section.

============================================================
EXAMPLE (illustrative — do NOT copy these values)
============================================================
If the OCR text contains (paraphrased):
  "Birth details: District Vijayawada, Reg unit VMC-23, Reg No 12345, Year 2019, Birth year 2018, Gender Male.
   Corrections requested:
     Child surname: Reddy
     Mother name: Lakshmi Devi
     Address line 1: Plot 14, M.G. Road
     Address line 2: Vijayawada
     Address line 3: Andhra Pradesh 520001
   Informant: Ravi Kumar, 9876543210"

A correct output is:
{{
  "district": "Vijayawada",
  "registration_unit_id": "VMC-23",
  "registration_number": "12345",
  "registration_year": "2019",
  "birth_year": "2018",
  "gender_on_certificate": "Male",
  "child_surname": "Reddy",
  "mother_name": "Lakshmi Devi",
  "address": "Plot 14, M.G. Road, Vijayawada, Andhra Pradesh 520001",
  "informant_name": "Ravi Kumar",
  "informant_mobile": "9876543210"
}}
(All other fields are null because their blanks on the form are empty.)
"""

_SIMPLE_SYSTEM_PROMPT = """You read OCR text from a Vijayawada birth-certificate correction form and fill a CorrectionRecord.

The form has three sections:
  1. Birth details (district, registration_unit_id, registration_number, registration_year, birth_year, gender_on_certificate)
  2. Corrections — 10 rows. Each row has ONE blank where the applicant writes the corrected value if they want that field changed. Extract EVERY filled row, not just one. The address row has 2-3 sub-lines; combine them into one string separated by ", " and put it in the `address` field.
  3. Informant (informant_name, informant_mobile)

Extract registration_number if any ID-like number is present. Leave any field null when its blank on the form is empty. Never invent values. Note any uncertainty in confidence_note.
"""

_HUMAN_PROMPT = """Here is the OCR text from page 1 of the correction form:

---BEGIN OCR TEXT---
{ocr_text}
---END OCR TEXT---

Extract the structured CorrectionRecord. Remember to capture EVERY filled blank, especially when multiple corrections are requested."""


def _build_llm() -> BaseChatModel:
    """Instantiate a chat model based on `LLM_MODEL_NAME` in .env.

    Routing rules:
    - Names containing 'claude'         -> Anthropic.
    - Everything else (gpt-4o, gpt-4o-mini, o1-mini, ...) -> OpenAI.
    """
    name = LLM_MODEL_NAME.strip().lower()

    if name.startswith("claude"):
        if not ANTHROPIC_API_KEY:
            raise RuntimeError(
                "LLM_MODEL_NAME is set to a Claude model, but ANTHROPIC_API_KEY "
                "is missing in .env. Add your Anthropic API key and try again."
            )
        # Imported lazily so users who only have OpenAI installed don't need
        # the Anthropic SDK on PATH.
        from langchain_anthropic import ChatAnthropic

        return ChatAnthropic(
            model=LLM_MODEL_NAME,
            api_key=ANTHROPIC_API_KEY,
            temperature=0,
            max_tokens=2048,
            timeout=90,
        )

    # Default to OpenAI for anything else (gpt-4o, gpt-4o-mini, o1-mini, ...).
    if not OPENAI_API_KEY:
        raise RuntimeError(
            "LLM_MODEL_NAME points to an OpenAI model, but OPENAI_API_KEY is "
            "missing in .env. Add your OpenAI API key and try again."
        )
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(
        model=LLM_MODEL_NAME,
        api_key=OPENAI_API_KEY,
        temperature=0,
        timeout=90,
    )


def _run_with_prompt(
    structured_llm,
    system_prompt: str,
    ocr_text: str,
) -> CorrectionRecord:
    """Run a single LLM call with the given system prompt and OCR text."""
    prompt = ChatPromptTemplate.from_messages(
        [
            ("system", system_prompt),
            ("human", _HUMAN_PROMPT),
        ]
    )
    chain = prompt | structured_llm
    result = chain.invoke({"ocr_text": ocr_text})
    # `with_structured_output(CorrectionRecord)` returns a CorrectionRecord
    # directly, but be defensive in case a future LangChain returns a dict.
    if isinstance(result, CorrectionRecord):
        return result
    if isinstance(result, dict):
        return CorrectionRecord.model_validate(result)
    raise RuntimeError(f"Unexpected LLM result type: {type(result).__name__}")


def _count_filled_corrections(record: CorrectionRecord) -> int:
    """How many of the 10 correctable rows were extracted (non-empty)."""
    return sum(1 for f in CORRECTABLE_FIELDS if getattr(record, f, None))


def extract_correction_record(ocr_text: str) -> Optional[CorrectionRecord]:
    """Public API: take OCR text, return a CorrectionRecord (or None if both
    extraction attempts fail).

    Strategy:
        1. Try the detailed prompt with structured output.
        2. If the structured output throws OR comes back with neither a
           registration_number nor any filled correction row, retry once
           with a simpler prompt — sometimes a shorter system prompt is
           more robust on very noisy OCR.
        3. If even the retry fails, return None and let the caller skip.
    """
    if not ocr_text or not ocr_text.strip():
        print("  ! Skipping LLM extraction - no OCR text was provided.")
        return None

    try:
        llm = _build_llm()
    except RuntimeError as e:
        print(f"  ! Could not start the LLM: {e}")
        return None

    structured_llm = llm.with_structured_output(CorrectionRecord)

    # ------------------ Attempt 1: detailed prompt ------------------
    try:
        record = _run_with_prompt(structured_llm, _MAIN_SYSTEM_PROMPT, ocr_text)
        # Sanity check: at least registration_number OR one correction filled.
        has_reg = bool(record.registration_number and record.registration_number.strip())
        has_corr = _count_filled_corrections(record) > 0
        if has_reg or has_corr:
            return record
        print("  ! First extraction returned an empty record - retrying with a simpler prompt.")
    except Exception as e:
        print(f"  ! First extraction attempt failed ({e.__class__.__name__}): {e}")
        print("  ! Retrying once with a simplified prompt...")

    # ------------------ Attempt 2: simpler prompt -------------------
    try:
        record = _run_with_prompt(structured_llm, _SIMPLE_SYSTEM_PROMPT, ocr_text)
        return record
    except Exception as e:
        print(
            f"  ! Retry also failed ({e.__class__.__name__}): {e}. "
            "This file will be skipped."
        )
        return None
