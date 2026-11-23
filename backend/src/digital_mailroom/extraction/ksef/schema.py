"""Offline parsing and XSD validation of KSeF FA(3) invoices.

The schema is the bundled production FA(3) schema (`wersjaSchemy` 1-0E, entry point
`xsd/schemat.xsd`), loaded once per process on first use. Nothing is ever fetched:

- every parser is created with `no_network=True`, `resolve_entities=False` and no DTD
  loading, so external entities, DTDs and `xsi:schemaLocation` hints are never followed;
- a resolver refuses every http/https/ftp URL a schema refers to. libxml2 swallows the
  resolver's exception and reports a generic schema parse error, so the resolver records
  the URL and `load_schema` raises `RemoteResourceError` naming it;
- documents with a DOCTYPE are rejected (a KSeF invoice never has one).

`parse_fa3` is the single entry point for reading an invoice: the stage-2 extractor gets
the parsed tree from it and never builds a parser of its own. `validate_fa3` is built on it.

lxml ships no type information (it is `Any` for mypy); its calls stay in this module.
"""

import threading
from functools import cache
from pathlib import Path
from typing import Any, Final

from lxml import etree

# ------------------------------------------------------------- FA(3) schema facts

FA3_NAMESPACE: Final = "http://crd.gov.pl/wzor/2025/06/25/13775/"
FA3_SCHEMA_VERSION: Final = "1-0E"
# `Naglowek/KodFormularza` (text and its `kodSystemowy` attribute) and
# `Naglowek/WariantFormularza`, fixed by the schema for FA(3).
FA3_FORM_CODE: Final = "FA"
FA3_SYSTEM_CODE: Final = "FA (3)"
FA3_FORM_VARIANT: Final = "3"
# Net-sum fields of `Fa` in XSD sequence order; each `P_14_x` (VAT) follows its `P_13_x`.
SUMMARY_NET_FIELDS: Final = (
    "P_13_1",
    "P_13_2",
    "P_13_3",
    "P_13_4",
    "P_13_5",
    "P_13_6_1",
    "P_13_6_2",
    "P_13_6_3",
    "P_13_7",
    "P_13_8",
    "P_13_9",
    "P_13_10",
    "P_13_11",
)

XSD_DIR: Final = Path(__file__).parent / "xsd"
SCHEMA_ENTRY_POINT: Final = XSD_DIR / "schemat.xsd"

_REMOTE_SCHEMES: Final = frozenset({"http", "https", "ftp"})
_DOCTYPE_ERROR: Final = "line 1: DOCTYPE declarations are not allowed in a KSeF invoice"
# Validation errors are read from the schema object's error log, which every call
# overwrites; the lock keeps one validation and its log together across threads.
_VALIDATE_LOCK: Final = threading.Lock()


class RemoteResourceError(RuntimeError):
    """`load_schema` met a schema that refers to a network resource (nothing was fetched)."""


class _RefuseRemote(etree.Resolver):  # type: ignore[misc]  # lxml is untyped (Any)
    """Lets local files through (returns None) and refuses network URLs.

    The refusal is an exception, which makes libxml2 fail the load, but libxml2 does not
    pass the exception on; `refused` keeps the URLs so the caller can report them.
    """

    def __init__(self) -> None:
        super().__init__()
        self.refused: list[str] = []

    def resolve(self, system_url: str | None, public_id: str | None, context: Any) -> None:
        scheme = (system_url or "").split(":", 1)[0].lower()
        if scheme in _REMOTE_SCHEMES:
            self.refused.append(str(system_url))
            raise RemoteResourceError(f"remote resource requested: {system_url}")
        return None


def _safe_parser(resolver: _RefuseRemote | None = None) -> Any:
    parser = etree.XMLParser(
        no_network=True,
        resolve_entities=False,
        load_dtd=False,
        dtd_validation=False,
        huge_tree=False,
    )
    parser.resolvers.add(resolver if resolver is not None else _RefuseRemote())
    return parser


def load_schema(entry_point: Path) -> Any:
    """Parse an XSD and its imports offline.

    Raises `RemoteResourceError` (naming the URL) if the schema or one of its imports
    refers to a network resource; other problems raise lxml's `XMLSchemaParseError` or
    `XMLSyntaxError`.
    """
    resolver = _RefuseRemote()
    try:
        document = etree.parse(str(entry_point), _safe_parser(resolver))
        schema = etree.XMLSchema(document)
    except (etree.XMLSchemaParseError, etree.XMLSyntaxError) as exc:
        if resolver.refused:
            raise RemoteResourceError(
                "schema refers to a remote resource (not fetched): " + ", ".join(resolver.refused)
            ) from exc
        raise
    if resolver.refused:  # a refused reference libxml2 chose to tolerate
        raise RemoteResourceError(
            "schema refers to a remote resource (not fetched): " + ", ".join(resolver.refused)
        )
    return schema


@cache
def _fa3_schema() -> Any:
    return load_schema(SCHEMA_ENTRY_POINT)


def _readable(message: str) -> str:
    # lxml writes qualified names as `{namespace}Name`; FA(3) names read better bare.
    return message.replace("{" + FA3_NAMESPACE + "}", "")


def _log_messages(error_log: Any) -> list[str]:
    return [f"line {entry.line}: {_readable(entry.message.strip())}" for entry in error_log]


def parse_fa3(xml: bytes) -> tuple[etree._Element | None, list[str]]:
    """Parse a KSeF document safely and check it against the FA(3) schema (1-0E).

    Returns `(root, problems)`:

    - `root` is the document element, or None when the bytes are not well-formed XML or
      carry a DOCTYPE (nothing to read safely). A schema-invalid but well-formed document
      still gives its root, so a caller can read what it says.
    - `problems` is empty for a schema-valid invoice, otherwise one `"line N: message"`
      per problem. Malformed XML is reported here, never raised.

    The parser fetches nothing, expands no entities and loads no DTD.
    """
    parser = _safe_parser()
    try:
        root = etree.fromstring(xml, parser)
    except etree.XMLSyntaxError as exc:
        # The parser's own log: `exc.error_log` is lxml's global (per-thread) log and also
        # holds the errors of earlier, unrelated parses in this thread.
        return None, _log_messages(parser.error_log) or [f"line {exc.lineno}: {exc.msg}"]

    if root.getroottree().docinfo.doctype:
        return None, [_DOCTYPE_ERROR]

    schema = _fa3_schema()
    with _VALIDATE_LOCK:
        if schema.validate(root):
            return root, []
        return root, _log_messages(schema.error_log)


def validate_fa3(xml: bytes) -> list[str]:
    """Validate a document against the FA(3) schema (1-0E).

    Returns an empty list for a valid invoice, otherwise one `"line N: message"` per
    problem. Malformed XML is reported in the list, not raised. Same checks as `parse_fa3`.
    """
    return parse_fa3(xml)[1]
