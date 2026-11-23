"""Stage-specific codes (stable snake_case, at most 64 characters).

The codes shared with the runner and the API (`unknown_doc_type`,
`fake_provider_unknown_file`, `unsupported_variant`, `no_extractor_for_type`,
`field_state`) live in `pipeline/contracts.py`.

Error codes go to `documents.last_error_code` with a `Retry` or `Fail`; review codes are
`Finding(code=..., passed=False)` on an `Advance` to NEEDS_REVIEW.
"""

from typing import Final

# ---------------------------------------------------------------- errors (Retry / Fail)

# Retry: the stored file is not there (yet): a volume not mounted, a slow shared disk.
FILE_NOT_FOUND: Final = "file_not_found"
# Fail: neither PDF, JPEG, PNG, e-mail (.eml) nor KSeF XML.
UNSUPPORTED_FILE_TYPE: Final = "unsupported_file_type"
# Fail: the file claims a format it does not follow (broken PDF or XML, a DOCTYPE).
CORRUPT_FILE: Final = "corrupt_file"
# Fail: the configured model provider cannot work here (not implemented, no manifest).
LLM_PROVIDER_NOT_CONFIGURED: Final = "llm_provider_not_configured"
# Retry: the model server did not answer.
LLM_PROVIDER_UNAVAILABLE: Final = "llm_provider_unavailable"
# Fail: the document lacks what this stage needs (e.g. validate without extracted data);
# a bug or a hand-edited row, not something a retry fixes.
INVALID_STAGE_INPUT: Final = "invalid_stage_input"

# ------------------------------------------------------------------- review reasons

# An FA(3) document the schema refuses (the first messages are in the params).
KSEF_SCHEMA_INVALID: Final = "ksef_schema_invalid"
# Extracted data `Invoice` refuses (kind `ksef_xml` or `model`).
INVALID_EXTRACTION: Final = "invalid_extraction"
