"""KSeF e-invoices in the FA(3) structure: safe parsing, offline schema validation and the
schema facts (namespace, form codes, summary fields) shared by readers and writers.

The FA(3) schema closure is bundled in `xsd/` (see `xsd/SOURCES.md`), so validation never
touches the network. Read invoices with `parse_fa3`, never with a parser of your own.

`KsefXmlExtractor` (`parser.py`) turns a plain domestic FA(3) invoice into an `Invoice`;
`unsupported_variant` (`variants.py`) names the first reason another one is not extracted.
"""

from digital_mailroom.extraction.ksef.parser import (
    Extracted,
    KsefExtraction,
    KsefXmlExtractor,
    NotKsef,
    SchemaInvalid,
    Unmappable,
    Unsupported,
)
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
from digital_mailroom.extraction.ksef.variants import (
    UnsupportedVariant,
    VariantHit,
    unsupported_variant,
)

__all__ = [
    "FA3_FORM_CODE",
    "FA3_FORM_VARIANT",
    "FA3_NAMESPACE",
    "FA3_SCHEMA_VERSION",
    "FA3_SYSTEM_CODE",
    "SUMMARY_NET_FIELDS",
    "Extracted",
    "KsefExtraction",
    "KsefXmlExtractor",
    "NotKsef",
    "RemoteResourceError",
    "SchemaInvalid",
    "Unmappable",
    "Unsupported",
    "UnsupportedVariant",
    "VariantHit",
    "parse_fa3",
    "unsupported_variant",
    "validate_fa3",
]
