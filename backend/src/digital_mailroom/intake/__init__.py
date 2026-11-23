"""Document intake: the upload endpoint and the seed hand files to `service.ingest`."""

from digital_mailroom.intake.service import (
    EmptyFileError,
    FileTooLargeError,
    IngestResult,
    IntakeError,
    UnsupportedFileTypeError,
    ingest,
)

__all__ = [
    "EmptyFileError",
    "FileTooLargeError",
    "IngestResult",
    "IntakeError",
    "UnsupportedFileTypeError",
    "ingest",
]
