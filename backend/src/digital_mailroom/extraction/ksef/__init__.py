"""KSeF e-invoices in the FA(3) structure: offline schema validation (parsing follows).

The FA(3) schema closure is bundled in `xsd/` (see `xsd/SOURCES.md`), so validation never
touches the network.
"""

from digital_mailroom.extraction.ksef.schema import (
    FA3_NAMESPACE,
    FA3_SCHEMA_VERSION,
    RemoteResourceError,
    validate_fa3,
)

__all__ = ["FA3_NAMESPACE", "FA3_SCHEMA_VERSION", "RemoteResourceError", "validate_fa3"]
