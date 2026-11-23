"""Offline XSD validation of KSeF FA(3) invoices.

The schema is the bundled production FA(3) schema (`wersjaSchemy` 1-0E, entry point
`xsd/schemat.xsd`), loaded once per process on first use. Nothing is ever fetched:

- parsers are created with `no_network=True`, `resolve_entities=False` and no DTD loading;
- a resolver refuses every http/https/ftp URL, so a remote reference fails loudly
  (`RemoteResourceError` or an lxml parse error) instead of being downloaded;
- documents with a DOCTYPE are rejected (a KSeF invoice never has one).

lxml ships no type information (it is `Any` for mypy); its calls stay in this module.
"""

import threading
from functools import cache
from pathlib import Path
from typing import Any, Final

from lxml import etree

FA3_NAMESPACE: Final = "http://crd.gov.pl/wzor/2025/06/25/13775/"
FA3_SCHEMA_VERSION: Final = "1-0E"

XSD_DIR: Final = Path(__file__).parent / "xsd"
SCHEMA_ENTRY_POINT: Final = XSD_DIR / "schemat.xsd"

_REMOTE_SCHEMES: Final = frozenset({"http", "https", "ftp"})
# Validation errors are read from the schema object's error log, which every call
# overwrites; the lock keeps one validation and its log together across threads.
_VALIDATE_LOCK: Final = threading.Lock()


class RemoteResourceError(RuntimeError):
    """A schema or document tried to load a resource over the network."""


class _RefuseRemote(etree.Resolver):  # type: ignore[misc]  # lxml is untyped (Any)
    """Lets local files through (returns None) and refuses network URLs."""

    def resolve(self, system_url: str | None, public_id: str | None, context: Any) -> None:
        scheme = (system_url or "").split(":", 1)[0].lower()
        if scheme in _REMOTE_SCHEMES:
            raise RemoteResourceError(f"remote resource requested: {system_url}")
        return None


def _safe_parser() -> Any:
    parser = etree.XMLParser(
        no_network=True,
        resolve_entities=False,
        load_dtd=False,
        dtd_validation=False,
        huge_tree=False,
    )
    parser.resolvers.add(_RefuseRemote())
    return parser


def load_schema(entry_point: Path) -> Any:
    """Parse an XSD and its imports offline; raises if a remote reference is met."""
    document = etree.parse(str(entry_point), _safe_parser())
    return etree.XMLSchema(document)


@cache
def _fa3_schema() -> Any:
    return load_schema(SCHEMA_ENTRY_POINT)


def _readable(message: str) -> str:
    # lxml writes qualified names as `{namespace}Name`; FA(3) names read better bare.
    return message.replace("{" + FA3_NAMESPACE + "}", "")


def _log_messages(error_log: Any) -> list[str]:
    return [f"line {entry.line}: {_readable(entry.message.strip())}" for entry in error_log]


def validate_fa3(xml: bytes) -> list[str]:
    """Validate a document against the FA(3) schema (1-0E).

    Returns an empty list for a valid invoice, otherwise one `"line N: message"` per
    problem. Malformed XML is reported in the list, not raised.
    """
    parser = _safe_parser()
    try:
        root = etree.fromstring(xml, parser)
    except etree.XMLSyntaxError as exc:
        # The parser's own log: `exc.error_log` is lxml's process-wide log and also holds
        # the errors of earlier, unrelated parses.
        return _log_messages(parser.error_log) or [f"line {exc.lineno}: {exc.msg}"]

    if root.getroottree().docinfo.doctype:
        return ["line 1: DOCTYPE declarations are not allowed in a KSeF invoice"]

    schema = _fa3_schema()
    with _VALIDATE_LOCK:
        if schema.validate(root):
            return []
        return _log_messages(schema.error_log)
