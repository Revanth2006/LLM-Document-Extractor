# DSO Correction Tool — Technical Overview

A reference document for the DSO Correction Tool. Use it to:

- Understand the end-to-end flow in detail
- Refresh on the technologies and libraries used
- Prepare resume bullet points
- Practise interview answers

---

## 1. Project at a glance

**One-line description**
An end-to-end document-automation pipeline that ingests scanned birth-certificate correction applications from Google Drive, performs OCR on the cover page, extracts structured fields with an LLM, and writes one row per application into a Google Sheet — replacing manual data entry at the Vijayawada Municipal Corporation Deputy Statistical Officer (DSO) office.

**Domain context**
Citizens submit correction requests against existing birth certificates (e.g. wrong spelling of a name, wrong address). Each request is a multi-page PDF: page 1 is a standardised correction sheet; pages 2+ are supporting documents (Aadhaar copy, marriage certificate, etc.). Only page 1 carries the correction data the office needs to record.

**Why a tool was needed**
The DSO office was manually retyping 30+ fields per application into a spreadsheet. The process was slow, error-prone, and offered no audit trail of when each application was processed.

---

## 2. High-level architecture

```
+-------------------+        +------------------+
|   DSO uploads     |        |    Trigger       |
|  PDFs to a Drive  |        |  python main.py  |
|     folder        |        +------------------+
+-------------------+                  |
                                       v
                            +-----------------------+
                            |   drive_poller.py     |
                            |   Google Drive API    |
                            |   - filter today (IST)|
                            |   - download bytes    |
                            +-----------------------+
                                       |
                                       v   list of PDFs
                            +-----------------------+
                            |       ocr.py          |
                            |   pdf2image (page 1)  |
                            |   Google Vision API   |
                            +-----------------------+
                                       |
                                       v   raw OCR text
                            +-----------------------+
                            |      chain.py         |
                            |   LangChain + LLM     |
                            |   structured output   |
                            +-----------------------+
                                       |
                                       v   CorrectionRecord
                            +-----------------------+
                            |  sheets_writer.py     |
                            |  Google Sheets API    |
                            |  append row + sl_no   |
                            +-----------------------+
                                       |
                                       v
                            +-----------------------+
                            |   Google Sheet row    |
                            +-----------------------+
```

Three Google services authenticated by a single service-account JSON key:

| Service       | Purpose                                                        |
|---------------|----------------------------------------------------------------|
| Drive API v3  | List today's PDFs in the upload folder; download the bytes.    |
| Cloud Vision  | OCR the rendered first-page image (English + Telugu).          |
| Sheets API    | Append one row per processed application to the master sheet.  |

---

## 3. Step-by-step flow (what happens during one run)

1. **Operator triggers the run** by executing `python main.py` in PowerShell. The script prints today's date in IST, the configured Drive folder, and the chosen LLM, then waits for the operator to press Enter.
2. **Drive scan**. `fetch_todays_pdfs()` builds a Drive query that filters by `parent folder = <id> AND mimeType = application/pdf AND createdTime within today's IST window`. Drive stores `createdTime` in UTC, so the tool computes start-of-day and end-of-day IST and converts both to UTC RFC3339 strings before querying. Each matching file is streamed into memory using `MediaIoBaseDownload`.
3. **Page-1 rendering**. For each PDF, `pdf2image.convert_from_bytes(...)` is called with `first_page=1, last_page=1, dpi=300`. The supporting pages (page 2+) are never decoded, never sent to Vision, never billed for. The output is one PIL image, encoded as PNG bytes.
4. **OCR**. The PNG bytes are wrapped in a `vision.Image()` and passed to `ImageAnnotatorClient.document_text_detection()`. `document_text_detection` is tuned for dense documents and forms (better than `text_detection` for stuctured pages) and supports Telugu + Devanagari + Latin scripts in a single pass. The full extracted text is read off `response.full_text_annotation.text`.
5. **LLM extraction**. The OCR text is fed to a LangChain pipeline:
   - A `ChatPromptTemplate` combines a long system prompt (describing the form's three sections) with a user message that wraps the OCR text.
   - The chain is `prompt | llm.with_structured_output(CorrectionRecord)`.
   - `with_structured_output` makes LangChain ask the model to emit a tool/function call whose arguments match the Pydantic schema. The library validates the arguments against `CorrectionRecord` and returns a real Python object — no manual JSON parsing.
   - On any exception (timeout, validation error, empty output), the pipeline retries once with a shorter, simpler system prompt.
6. **Row write**. The returned `CorrectionRecord` is given a `file_name` and `processed_at` (current IST timestamp). `sheets_writer.append_record()` opens the configured worksheet (creating it if missing), verifies the header row matches `SHEET_HEADERS` (or writes it on first run), computes the next `sl_no` from the existing populated rows in column A, and appends the new row using `ws.append_row(...)`. A one-line summary is printed: `Written to sheet: registration_number=12345 - 5 correction(s): child_name, mother_name, address, ...`.
7. **Resilient batching**. If any single file fails (corrupt PDF, OCR error, LLM timeout, write rejection), the error is logged and the loop moves on to the next file. After the last file, `main.py` prints a summary table: files found, processed, failed, and whether the sheet was updated.

---

## 4. Module-by-module reference

### `config.py` — single source of truth for settings
Loads the `.env` file with `python-dotenv`, exposes typed constants (folder ID, sheet ID, credentials path, model name, timezone, OAuth scopes), and the `SHEET_HEADERS` list that defines the column order. A small `_get_env(name, required=True)` helper raises a friendly error if a required variable is missing.

### `models.py` — typed contract between LLM and code
Defines `CorrectionRecord` (a `pydantic.BaseModel`) with 22 fields organised in four logical sections: birth details, corrections, informant, meta. Every field is `Optional[str]` because most blanks on the form are empty for any given application. `Field(description=...)` is used on every attribute so the description is forwarded into the JSON Schema sent to the LLM — better extraction quality without inflating the prompt length.

### `drive_poller.py` — Google Drive client
Builds an authenticated `google-api-python-client` Drive v3 service from the service-account JSON. Composes a query string in Drive's search syntax. Pages through results with `nextPageToken`. Downloads each file's bytes via a chunked `MediaIoBaseDownload`. Returns a list of `{file_id, file_name, pdf_bytes}` dicts (typed via `TypedDict`). Errors are wrapped into `RuntimeError` with operator-friendly messages.

### `ocr.py` — page-1 rendering and OCR
Lazy-initialises a Vision `ImageAnnotatorClient` (cached at module level — Vision client construction is slow). Renders only page 1 of the PDF at 300 DPI to PNG. Sends the PNG to `document_text_detection`. Maps common failure modes (Poppler not installed, corrupt PDF, Vision quota exceeded) to specific operator-readable error messages and returns `None` so the caller can skip that file.

### `chain.py` — LangChain extraction pipeline
Builds a chat model (`ChatOpenAI` or `ChatAnthropic`) based on `LLM_MODEL_NAME`, attaches structured output via `llm.with_structured_output(CorrectionRecord)`, and runs the prompt twice if needed: first with the detailed section-by-section prompt, then with a shorter fallback. The retry trigger is "no `registration_number` AND zero correction fields filled" — the heuristic that catches the most common silent failure (model returns an empty record).

### `sheets_writer.py` — Sheets append client
Authenticates via `gspread`, opens the spreadsheet by ID, opens (or creates) the configured worksheet tab. On the first append per run, verifies that row 1 matches `SHEET_HEADERS`; if the tab is empty, writes the headers; if the tab already has different headers, refuses to write and tells the operator how to fix it (rename tab in `.env` or wipe row 1). Uses `record.model_dump(mode="json")` so columns and fields stay in sync automatically — adding a new field on the model only requires adding the same name to `SHEET_HEADERS`.

### `main.py` — orchestrator
Prints a banner, prompts for confirmation, calls Drive → OCR → Chain → Sheets in a loop, and prints a final summary table. Top-level `KeyboardInterrupt` handling lets the operator abort cleanly with Ctrl+C at any time.

---

## 5. Technology stack and rationale

| Layer | Library / service | Why this choice |
|---|---|---|
| Configuration | `python-dotenv` | Standard for keeping secrets in a `.env` file outside source control. |
| Schema | `pydantic` v2 | Industry standard for typed validation in Python. v2 has strict, fast, and supports JSON Schema generation that LangChain consumes. |
| LLM orchestration | `langchain` + `langchain-openai` / `langchain-anthropic` | Single abstraction across LLM providers; `with_structured_output` does the heavy lifting of schema-conformant generation. |
| LLM | `gpt-4o-mini` (default) / `gpt-4o` (complex forms) | Cheap, multilingual, function-calling-capable; the family supports JSON-Schema-constrained output natively. |
| OCR | Google Cloud Vision (`document_text_detection`) | Best-in-class for dense documents and Indic scripts (Telugu) without per-language tuning. |
| PDF rendering | `pdf2image` + Poppler | Reliable, simple page-range API; only renders page 1 so cost and time are bounded. |
| Drive ingestion | `google-api-python-client` | Official client; supports search queries, pagination, and chunked downloads. |
| Sheets append | `gspread` | Pythonic wrapper over Sheets API v4 — `append_row`, `row_values`, etc. cleaner than calling the raw API for this use case. |
| Auth | Service-account JSON | One credential, three APIs (Drive, Sheets, Vision); no interactive OAuth flow needed for a headless tool. |
| Time handling | `pytz` | Explicit IST window calculation; UTC conversion required because Drive stores `createdTime` in UTC. |

---

## 6. LangChain concepts used (with explanation)

This section assumes very little prior LangChain knowledge.

### 6.1 Chat models
A "chat model" is LangChain's wrapper around an LLM that speaks the chat protocol (system / human / assistant messages). `ChatOpenAI` and `ChatAnthropic` are concrete subclasses of the abstract `BaseChatModel`. Both expose the same `.invoke()` API, so the rest of the code does not care which provider is used. This is why switching providers is a one-line change in `_build_llm()`.

### 6.2 Prompt templates
`ChatPromptTemplate.from_messages([...])` builds a reusable template with placeholder variables (e.g. `{ocr_text}`). When you call `.invoke({"ocr_text": "..."})`, LangChain substitutes the variable and produces a list of chat messages ready for the model. This separates prompt content from runtime data and makes prompt-engineering versionable.

### 6.3 Pipe operator and LCEL
LangChain Expression Language (LCEL) lets you compose runnables with the `|` operator: `prompt | llm | parser`. Each piece is a "Runnable" — an object with a uniform `.invoke()` and `.batch()` and `.stream()` API. The pipe is shorthand for "send the output of the left-hand side as input to the right-hand side." It is purely declarative; you can swap, replace, or add stages without touching the calling code.

### 6.4 Structured output
`llm.with_structured_output(CorrectionRecord)` returns a new runnable that, instead of free-text, returns a `CorrectionRecord` instance. Internally LangChain:

1. Generates a JSON Schema from the Pydantic model.
2. Asks the LLM to emit a tool/function call whose arguments match that schema (this is the same mechanism OpenAI uses for function calling).
3. Parses and validates the model's response into the Pydantic class.
4. Raises a validation error if the model returns malformed data.

This eliminates an entire class of bugs (regex JSON parsing, missing keys, wrong types) that plague free-text extraction.

### 6.5 Why this matters in interviews
Interviewers often probe candidates on "how do you make an LLM reliable?" The combination of strict schema + temperature 0 + descriptive `Field(description=...)` + a section-organised system prompt is the standard recipe and worth knowing inside out.

---

## 7. Pydantic concepts used

- `BaseModel` — declares a typed model class. Each annotated attribute becomes a validated field.
- `Field(default=None, description="...")` — attaches metadata. The description is forwarded into JSON Schema and read by the LLM.
- `Optional[str]` — equivalent to `Union[str, None]`. Used here so a missing form blank is represented as `None`, not an empty string. This matters because LangChain forwards "None" as JSON `null`, which the LLM understands.
- `model_dump(mode="json")` — serialises the instance to a plain dict using JSON-compatible types (so dates become strings, etc.). `sheets_writer` uses this to map fields to columns by name.
- v1 vs v2 — Pydantic v2 is significantly faster and stricter. The `requirements.txt` pins `pydantic>=2.0,<3.0` to avoid accidental v1 installs.

---

## 8. Google Cloud concepts used

### 8.1 Service accounts
A service account is a non-human Google identity used by code. It has its own email (e.g. `dso-tool@<project>.iam.gserviceaccount.com`) and a private key delivered as a JSON file. To call Google APIs:

1. Create the service account in the Google Cloud project.
2. Download the JSON key (this contains the private key).
3. Share the Drive folder and the Google Sheet with the service account's email — same way you would share with a human, with the appropriate role (Viewer / Editor).

### 8.2 OAuth scopes
Even though the service account has its own identity, it must declare *which* APIs it intends to call. Scopes used here:

- `https://www.googleapis.com/auth/drive.readonly` — read-only access to Drive (we never delete files).
- `https://www.googleapis.com/auth/spreadsheets` — read/write access to Sheets.
- `https://www.googleapis.com/auth/cloud-platform` — broad scope that covers Vision (Vision does not have a narrower scope).

### 8.3 API enabling
Each Google API must be explicitly enabled in the Cloud Console for the project that owns the service account. The three enabled here are Drive, Sheets, and Vision. If an API is not enabled, the call fails with a "API has not been used in project X before, or it is disabled" error.

### 8.4 Drive query syntax
Drive uses a small SQL-like search language. The query in this project is:

`'<folderId>' in parents AND mimeType = 'application/pdf' AND trashed = false AND createdTime >= '<utc>' AND createdTime < '<utc>'`

`createdTime` must be in RFC3339 with a Z suffix for UTC. Drive does not understand local time zones in queries.

### 8.5 Why `gspread` for Sheets and `google-api-python-client` for Drive
The two are interchangeable in principle; both ultimately call the underlying REST API. `gspread` is a higher-level wrapper that knows about worksheets, rows, and columns out of the box. For Drive, `google-api-python-client` already provides everything we need (list, get_media), and `MediaIoBaseDownload` handles chunking for free. Mixing the two libraries is a deliberate choice — pick the simplest API per use case.

---

## 9. OCR pipeline — practical notes

- **Why 300 DPI?** It is the recognised sweet spot for handwriting and small printed labels. Lower (200 DPI) loses tick marks and Telugu vowel modifiers; higher (600 DPI) explodes file sizes and Vision response times without measurable accuracy gain on standard government forms.
- **Why `document_text_detection` and not `text_detection`?** `text_detection` is optimised for sparse text (scene text, signs). `document_text_detection` understands paragraphs, tables, and rotated regions — much better for filled forms.
- **Multi-script handling.** Vision detects scripts automatically when no `language_hints` are provided. For Telugu mixed with English the auto-detection works well.
- **Why hard-cap to page 1?** Supporting documents (Aadhaar, marriage certificates, photographs) are not relevant to data extraction and would cost OCR quota and pollute the LLM prompt. The `first_page=1, last_page=1` argument to `pdf2image` is the cheapest possible enforcement.

---

## 10. Error-handling philosophy

The tool must keep going even if a single file is broken. The contract used throughout:

- Every external call (Drive list, Drive download, Vision OCR, Sheets append) is wrapped in try/except.
- Failures are logged with a one-line, operator-readable message that names *what* failed and *what to do*. Example: "Could not list files in Google Drive. Check that GOOGLE_DRIVE_FOLDER_ID in .env is correct, and that the service account email has been granted access to that folder."
- Functions that "should yield a result" return `None` on failure (Python convention) so the caller can skip rather than abort.
- The orchestrator counts `processed_count` and `failed_count` and prints them in a final summary so the operator can spot batch-level issues at a glance.

This is the reliability pattern interviewers like to hear about: "fail open at the unit level, summarise at the batch level."

---

## 11. Resume bullet points

Pick and adapt — replace placeholders with your real numbers once you have them.

**Compact (one-line) bullets**
- Built an end-to-end document-automation pipeline (Google Drive → OCR → LLM → Google Sheets) for a municipal Deputy Statistical Officer's office, replacing manual data entry of birth-certificate correction applications.
- Designed a Pydantic v2 schema and LangChain `with_structured_output` chain that extracts 22 typed fields per application across English and Telugu in a single LLM call.
- Integrated three Google Cloud APIs (Drive v3, Sheets v4, Vision) under one service-account credential with least-privilege OAuth scopes.

**Detailed (two-line) bullets**
- **Document-extraction pipeline (Python, LangChain, Google Cloud).** Designed and shipped an automation that ingests scanned PDFs from a Drive folder, OCRs page 1 with Google Vision, extracts 22 typed correction fields with an LLM via LangChain structured output, and appends rows to a Google Sheet — eliminating manual data entry for birth-certificate correction applications at the Vijayawada Municipal Corporation DSO office.
- **Reliable LLM extraction.** Built a Pydantic-typed extraction layer with a section-organised prompt, automatic single-shot retry on empty output, and per-file error isolation so one bad scan never aborts the batch.
- **Multilingual OCR.** Integrated Google Cloud Vision's `document_text_detection` to read English + Telugu mixed handwriting at 300 DPI, with strict page-1-only rendering via `pdf2image` to bound OCR cost and processing time.
- **Operator-friendly Windows tool.** Single `python main.py` trigger with confirmation prompt, friendly error messages mapped to user actions (e.g. "install Poppler", "share folder with service account"), and an end-of-run summary table.

**Quantifiable impact (fill in once measured)**
- Reduced average per-application processing time from ~X minutes (manual entry) to <30 seconds (automated).
- Eliminated Y data-entry errors per week, measured against the office's previous re-keying mistakes log.
- Processed Z applications across the first month with X% successful extraction without operator intervention.

---

## 12. Likely interview questions and how to answer

### Q. Walk me through this project.
"It is a Python automation tool I built for the DSO office at Vijayawada Municipal Corporation. The office receives birth-certificate correction applications as scanned PDFs uploaded to a Google Drive folder. The tool, triggered manually from the terminal, fetches all PDFs uploaded that day, OCRs only page 1 of each (the standard correction sheet), uses an LLM through LangChain to extract a typed `CorrectionRecord` with 22 fields, and appends one row per application to a Google Sheet. The whole pipeline is four modules — Drive poller, OCR, LangChain extractor, Sheets writer — orchestrated by a `main.py` that handles confirmation, batch summary, and per-file error isolation."

### Q. Why LangChain instead of calling the OpenAI SDK directly?
"Two reasons. First, `with_structured_output` gives me schema-validated output for free — I pass my Pydantic model and get back a typed instance. Without that I would be writing JSON parsers and re-prompting on schema violations. Second, LangChain abstracts the model provider — switching from OpenAI to Anthropic was a one-line change in my `_build_llm` factory. Everything else, prompt and pipeline, stayed identical."

### Q. How do you make the LLM output reliable?
"Four levers. (1) `with_structured_output(CorrectionRecord)` — Pydantic schema is enforced via tool/function calling, so the model cannot return malformed JSON. (2) `temperature=0` — deterministic decoding for the same input. (3) Detailed `Field(description=...)` on every model attribute — descriptions flow into JSON Schema, so the model sees what each field means. (4) A section-organised system prompt that explicitly enumerates the form's three sections, the ten correctable fields, the address-joining rule, and the no-invention rule. On top of that I have a single retry with a shortened fallback prompt if the first call returns an empty record."

### Q. Why a service account instead of OAuth?
"This is a headless tool — there is no human in the loop to consent. A service account is a non-human Google identity with a private-key JSON. The same key authenticates all three APIs (Drive, Sheets, Vision). The Drive folder and the Sheet are shared with the service account's email exactly the way you would share with a colleague, with Viewer or Editor permissions. No browser flow, no token refresh logic."

### Q. How do you handle "today" when servers and users live in different time zones?
"Drive stores `createdTime` in UTC. The DSO works in IST. So the tool computes the IST start-of-day and end-of-day (`pytz.timezone('Asia/Kolkata')`), converts both to UTC RFC3339 strings, and uses those as the lower and upper bounds in the Drive query. That guarantees that a file uploaded at 11:30 PM IST is included in 'today' even though its `createdTime` is 6:00 PM UTC."

### Q. What if a PDF is corrupt?
"The OCR module catches `PDFInfoNotInstalledError`, `PDFPageCountError`, and `PDFSyntaxError` from `pdf2image`, logs a specific operator-readable message, and returns `None`. The orchestrator treats `None` as 'skip this file', increments `failed_count`, and continues with the next file. So one bad scan never breaks the batch."

### Q. How would you scale this beyond one office?
"Three changes. (1) Replace the manual trigger with a Cloud Run job (Drive push notifications via webhook, or a daily Cloud Scheduler cron). (2) Persist a processed-files cache (Redis or a Sheet column) to make the run idempotent — at the moment, processing the same day twice would create duplicate rows. (3) Multi-tenant: extract per-office config (folder ID, sheet ID, service-account scope) into a database keyed by office, so a single deployment can serve many DSO offices."

### Q. What was the trickiest engineering decision?
"How to handle the address field, which spans 2-3 stacked sub-lines on the form. My first iteration treated each sub-line as a separate correction, which broke the schema and confused the office. I changed the approach: one `address` field on the schema, and an explicit prompt rule that says 'combine all written sub-lines into a single string joined by ", ", never split, never drop sub-lines'. That single rule fixed the multi-line address problem reliably."

### Q. Why Pydantic v2 specifically?
"v2 is faster (it has a Rust core) and stricter, and importantly it generates JSON Schema in a format that LangChain's structured-output integration consumes directly. The `requirements.txt` pins `pydantic>=2.0,<3.0` to avoid accidental v1 installs from transitive dependencies."

### Q. How do you keep secrets out of source control?
"Secrets live in a `.env` file loaded by `python-dotenv`, plus the service-account JSON next to the project. Both are listed in `.gitignore`. The repo only contains `.env.example` with placeholder values."

---

## 13. Vocabulary cheat-sheet

| Term | Meaning |
|---|---|
| OCR | Optical Character Recognition — turning an image of text into machine-readable text. |
| DPI | Dots per inch — the resolution at which a PDF page is rendered to a raster image before OCR. |
| Service account | Non-human Google identity used by code; authenticates with a JSON private key. |
| OAuth scope | A capability flag attached to a credential ("read Drive", "write Sheets") that restricts what the credential can do. |
| Pydantic model | A Python class that declares typed fields and validates instances against them at construction. |
| JSON Schema | A standard that describes the shape of JSON documents; LangChain generates one from the Pydantic model and gives it to the LLM. |
| Function / tool calling | A native LLM feature where the model returns a JSON-serialised function invocation matching a schema, instead of free text. |
| Structured output | LangChain's ergonomic wrapper over function calling that returns a validated Pydantic instance. |
| LCEL | LangChain Expression Language — the `|` syntax for composing prompts, models, and parsers. |
| Runnable | The abstract LangChain interface (`.invoke`, `.batch`, `.stream`) implemented by every pipeline component. |
| RFC3339 | A specific ISO 8601 timestamp format like `2026-05-15T18:30:00Z` used by Google APIs. |
| IST | India Standard Time, UTC+05:30. |
| Idempotent | Safe to run repeatedly without producing duplicate effects. |
| Batch / pagination | Splitting a large response into smaller pages (Drive returns up to 100 files per page; you follow `nextPageToken`). |
| Service-account email | The unique identifier for a service account, of the form `name@project.iam.gserviceaccount.com`; used to share Drive folders / Sheets. |

---

## 14. Possible follow-up enhancements (good to mention)

- Move the manual trigger to a small web UI (Flask + a "Run today's batch" button) so the DSO does not need a terminal.
- Add a "dry run" mode that prints what would be written to the sheet without actually writing.
- Persist processed file IDs in a hidden tab so the same file is never written twice.
- Add a confidence-score column derived from `confidence_note` length / keywords, then highlight low-confidence rows in the sheet.
- Replace `gpt-4o-mini` with a fine-tuned model trained on past correction forms, once enough labelled rows accumulate.
- Add a Streamlit or Cloud Run dashboard that exposes the Sheet contents as a searchable table.
- Schedule a nightly cron that auto-processes uploads, with email summary, removing the need for manual triggering.

---

## 15. Glossary of files

- `main.py` — entry point and orchestrator
- `config.py` — environment loading, headers, scopes, helpers
- `models.py` — `CorrectionRecord` Pydantic schema
- `drive_poller.py` — Drive listing and download
- `ocr.py` — page-1 rendering and Vision OCR
- `chain.py` — LangChain prompt + structured extraction
- `sheets_writer.py` — Sheets append + header guard
- `requirements.txt` — pinned dependency versions
- `.env.example` — template for environment variables (committable)
- `.env` — real credentials (gitignored)
- `service_account.json` — Google service-account key (gitignored)
- `.gitignore` — keeps secrets out of git

---

End of document.
