"""KSeF e-invoices in the FA(3) structure: safe parsing, offline schema validation and the
schema facts (namespace, form codes, summary fields) shared by readers and writers.

The FA(3) schema closure is bundled in `xsd/` (see `xsd/SOURCES.md`), so validation never
touches the network. Read invoices with `parse_fa3`, never with a parser of your own.
"""

from digital_mailroom.extraction.ksef.schema import (
    FA3_FORM_CODE,
    FA3_FORM_VARIANT,
    FA3_NAMESPACE,
    FA3_SCHEMA_VERSION,
    FA3_SYSTEM_CODE,
    SUMMARY_NET_FIELDS,
    RemoteResourceError,
    parse_fa3,
    validate_fa3,
)

__all__ = [
    "FA3_FORM_CODE",
    "FA3_FORM_VARIANT",
    "FA3_NAMESPACE",
    "FA3_SCHEMA_VERSION",
    "FA3_SYSTEM_CODE",
    "SUMMARY_NET_FIELDS",
    "RemoteResourceError",
    "parse_fa3",
    "validate_fa3",
]
