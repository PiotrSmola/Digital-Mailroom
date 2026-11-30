"""Document lists: filters, order, cursor paging, counts (`documents`, `failedDocuments`).

Every statement starts from `scope_documents`, so a list never shows (or counts) a
document outside the caller's scope.

Paging is keyset-based and forwards only (`docs/api/README.md`, decision 10): a cursor
carries the sort key and the id of the last node, plus a fingerprint of the query (root
field, normalised filter, order), so a cursor from another query is `invalid_cursor`
rather than a silently wrong page. Keyset paging stays correct while documents arrive:
a new document never shifts the next page.

Orders (ties broken by `id`, ascending):

- `received_at_desc` (default), `received_at_asc`: `documents.created_at`;
- `updated_at_desc`: `documents.updated_at`;
- `failedDocuments`: the time of the latest failed stage run (`failure.at`), newest first.

`totalCount` and `statusCounts` run only when selected; `statusCounts` ignore the status
part of the filter and list every status in declaration order, zeros included.
"""

import asyncio
import base64
import binascii
import dataclasses
import hashlib
import json
import re
import uuid
from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from typing import Any, Final

import strawberry
from sqlalchemy import Select, SQLColumnExpression, and_, func, or_, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import defer
from sqlalchemy.sql.elements import ColumnElement

from digital_mailroom.api.auth import CurrentUser
from digital_mailroom.api.errors import ErrorCode
from digital_mailroom.api.graphql import enums
from digital_mailroom.api.graphql.context import Database
from digital_mailroom.api.graphql.errors import field_error, request_error
from digital_mailroom.api.graphql.scalars import Date
from digital_mailroom.api.graphql.types import (
    DocumentNode,
    PageInfoNode,
    StatusCountNode,
)
from digital_mailroom.api.scope import scope_documents
from digital_mailroom.db.models import (
    Department,
    Document,
    StageRun,
    invoice_number,
    invoice_seller_nip,
)
from digital_mailroom.domain.document import DocType
from digital_mailroom.domain.rules.nip import normalize_nip
from digital_mailroom.domain.status import DocumentStatus, StageOutcome
from digital_mailroom.pipeline.contracts import BUSINESS_TIME_ZONE
from digital_mailroom.review.assignments import review_pending_clause

DEFAULT_PAGE_SIZE: Final = 25
MAX_PAGE_SIZE: Final = 100
MAX_SEARCH_LENGTH: Final = 200

_NIP_DIGITS: Final = re.compile(r"[0-9]{10}")


# ----------------------------------------------------------------------------- inputs


# Optional inputs default to UNSET (falsy), not None, so the printed schema has no
# `= null` defaults, exactly as the contract; code reads them with `or`.
@strawberry.input(name="DocumentFilter")
class DocumentFilterInput:
    status: list[enums.DocumentStatus] | None = strawberry.UNSET
    doc_type: list[enums.DocType] | None = strawberry.UNSET
    department: list[enums.Department] | None = strawberry.UNSET
    search: str | None = strawberry.UNSET
    received_from: Date | None = strawberry.UNSET
    received_to: Date | None = strawberry.UNSET
    assigned_to_me: bool | None = strawberry.UNSET
    review_overdue: bool | None = strawberry.UNSET


@strawberry.input(name="PageInput")
class PageInput:
    first: int | None = DEFAULT_PAGE_SIZE
    after: str | None = strawberry.UNSET


@dataclasses.dataclass(frozen=True, slots=True)
class Filter:
    """`DocumentFilter`, normalised: empty lists and a blank search mean "no condition"."""

    status: tuple[DocumentStatus, ...] = ()
    doc_type: tuple[DocType, ...] = ()
    department: tuple[Department, ...] = ()
    search: str | None = None
    received_from: date | None = None
    received_to: date | None = None
    assigned_to_me: bool = False
    review_overdue: bool = False

    @classmethod
    def from_input(cls, value: DocumentFilterInput | None) -> "Filter":
        if not value:
            return cls()
        search = (value.search or "").strip()
        if len(search) > MAX_SEARCH_LENGTH:
            raise field_error(
                ErrorCode.INVALID_REQUEST,
                f"search is longer than {MAX_SEARCH_LENGTH} characters",
                "filter.search",
                "string_too_long",
            )
        return cls(
            status=tuple(sorted({DocumentStatus(item.value) for item in value.status or ()})),
            doc_type=tuple(sorted({DocType(item.value) for item in value.doc_type or ()})),
            department=tuple(sorted({Department(item.value) for item in value.department or ()})),
            search=search or None,
            received_from=value.received_from or None,
            received_to=value.received_to or None,
            assigned_to_me=bool(value.assigned_to_me),
            review_overdue=bool(value.review_overdue),
        )

    def fingerprint_data(self) -> dict[str, Any]:
        return {
            "status": [item.value for item in self.status],
            "docType": [item.value for item in self.doc_type],
            "department": [item.value for item in self.department],
            "search": self.search,
            "receivedFrom": self.received_from.isoformat() if self.received_from else None,
            "receivedTo": self.received_to.isoformat() if self.received_to else None,
            **({"assignedToMe": True} if self.assigned_to_me else {}),
            **({"reviewOverdue": True} if self.review_overdue else {}),
        }


@dataclasses.dataclass(frozen=True, slots=True)
class Page:
    first: int
    after: str | None

    @classmethod
    def from_input(cls, value: PageInput | None) -> "Page":
        first = value.first if value and value.first is not None else DEFAULT_PAGE_SIZE
        if first < 1:
            raise field_error(
                ErrorCode.INVALID_REQUEST,
                "first must be at least 1",
                "page.first",
                "greater_than_equal",
            )
        if first > MAX_PAGE_SIZE:
            raise field_error(
                ErrorCode.INVALID_REQUEST,
                f"first must be at most {MAX_PAGE_SIZE}",
                "page.first",
                "less_than_equal",
            )
        return cls(first=first, after=(value.after or None) if value else None)


# ----------------------------------------------------------------------------- filter


def day_start(day: date) -> datetime:
    """The first instant of a Europe/Warsaw day."""
    return datetime.combine(day, time.min, tzinfo=BUSINESS_TIME_ZONE)


def received_between(first_day: date | None, last_day: date | None) -> list[ColumnElement[bool]]:
    """Documents received on Europe/Warsaw days `first_day`..`last_day` (inclusive)."""
    conditions: list[ColumnElement[bool]] = []
    if first_day is not None and first_day > date.min:
        conditions.append(Document.created_at >= day_start(first_day))
    if last_day is not None and last_day < date.max:
        conditions.append(Document.created_at < day_start(last_day + timedelta(days=1)))
    return conditions


def _like_pattern(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def search_nip(search: str) -> str | None:
    """The 10 digits of a NIP typed with dashes, spaces or a `PL` prefix, else None."""
    candidate = normalize_nip(search)
    return candidate if _NIP_DIGITS.fullmatch(candidate) else None


def _seller_name() -> ColumnElement[str]:
    data = func.coalesce(Document.final, Document.extracted, type_=JSONB)
    name: ColumnElement[str] = data["seller"]["name"].astext
    return name


def filter_conditions(
    filter_: Filter, user: CurrentUser, *, with_status: bool, today: date
) -> list[ColumnElement[bool]]:
    conditions: list[ColumnElement[bool]] = []
    if with_status and filter_.status:
        conditions.append(Document.status.in_(filter_.status))
    if filter_.doc_type:
        conditions.append(Document.doc_type.in_(filter_.doc_type))
    if filter_.department:
        conditions.append(Document.department.in_(filter_.department))
    if filter_.search:
        pattern = _like_pattern(filter_.search)
        matches: list[ColumnElement[bool]] = [
            Document.original_filename.ilike(pattern, escape="\\"),
            invoice_number().ilike(pattern, escape="\\"),
            _seller_name().ilike(pattern, escape="\\"),
        ]
        nip = search_nip(filter_.search)
        if nip is not None:
            matches.append(invoice_seller_nip() == nip)
        conditions.append(or_(*matches))
    conditions.extend(received_between(filter_.received_from, filter_.received_to))
    if filter_.assigned_to_me or filter_.review_overdue:
        conditions.append(review_pending_clause())
    if filter_.assigned_to_me:
        conditions.append(Document.review_assignee_id == user.id)
    if filter_.review_overdue:
        conditions.append(Document.review_due_on < today)
    return conditions


# ------------------------------------------------------------------------------ order


def failure_time() -> ColumnElement[datetime]:
    """When a document last failed: its latest failed stage run (else `updated_at`)."""
    latest = (
        select(func.max(StageRun.finished_at))
        .where(StageRun.document_id == Document.id, StageRun.outcome == StageOutcome.FAILED)
        .correlate(Document)
        .scalar_subquery()
    )
    return func.coalesce(latest, Document.updated_at)


@dataclasses.dataclass(frozen=True, slots=True)
class Ordering:
    """A sort key (a timestamp expression and a direction), ties broken by id ascending."""

    name: str
    key: SQLColumnExpression[datetime]
    descending: bool

    def order_by(self) -> tuple[ColumnElement[Any], ...]:
        return (self.key.desc() if self.descending else self.key.asc(), Document.id.asc())

    def after(self, key: datetime, last_id: uuid.UUID) -> ColumnElement[bool]:
        beyond = self.key < key if self.descending else self.key > key
        return or_(beyond, and_(self.key == key, Document.id > last_id))


def ordering(order: enums.DocumentOrder) -> Ordering:
    if order is enums.DocumentOrder.received_at_asc:
        return Ordering(order.value, Document.created_at, descending=False)
    if order is enums.DocumentOrder.updated_at_desc:
        return Ordering(order.value, Document.updated_at, descending=True)
    return Ordering(order.value, Document.created_at, descending=True)


FAILED_ORDERING_NAME: Final = "failure_at_desc"


# ----------------------------------------------------------------------------- cursor


def query_fingerprint(field: str, filter_: Filter, order: str) -> str:
    payload = json.dumps(
        {"field": field, "filter": filter_.fingerprint_data(), "order": order},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def encode_cursor(key: datetime, document_id: uuid.UUID, fingerprint: str) -> str:
    payload = json.dumps({"k": key.isoformat(), "i": str(document_id), "q": fingerprint})
    return base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=")


def _invalid_cursor() -> Exception:
    return request_error(ErrorCode.INVALID_CURSOR, "the cursor does not belong to this query")


def decode_cursor(value: str, fingerprint: str) -> tuple[datetime, uuid.UUID]:
    """The sort key and id a cursor carries; `invalid_cursor` unless it is from this query."""
    try:
        padded = value + "=" * (-len(value) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
        if not isinstance(payload, dict) or payload.get("q") != fingerprint:
            raise ValueError("another query")
        key = datetime.fromisoformat(str(payload["k"]))
        if key.tzinfo is None:
            raise ValueError("naive key")
        return key, uuid.UUID(str(payload["i"]))
    except (ValueError, KeyError, TypeError, UnicodeError, binascii.Error):
        raise _invalid_cursor() from None


# ------------------------------------------------------------------------- connection


@dataclasses.dataclass(frozen=True, slots=True)
class _PageResult:
    nodes: list[DocumentNode]
    has_next_page: bool
    end_cursor: str | None


def documents_statement(user: CurrentUser) -> Select[Document]:
    """Documents in the user's scope, without the (large) source text."""
    return scope_documents(
        select(Document).options(defer(Document.source_text, raiseload=True)), user
    )


@strawberry.type(name="DocumentConnection")
class DocumentConnection:
    """A page of documents plus counts over the whole filtered set (each run on demand)."""

    db: strawberry.Private[Database]
    user: strawberry.Private[CurrentUser]
    conditions: strawberry.Private[list[ColumnElement[bool]]]
    count_conditions: strawberry.Private[list[ColumnElement[bool]]]
    order: strawberry.Private[Ordering]
    page: strawberry.Private[Page]
    fingerprint: strawberry.Private[str]
    tasks: strawberry.Private[dict[str, Any]] = dataclasses.field(default_factory=dict)

    def _page_result(self) -> "asyncio.Task[_PageResult]":
        # `nodes` and `pageInfo` resolve concurrently and share one statement.
        task: asyncio.Task[_PageResult] | None = self.tasks.get("page")
        if task is None:
            task = asyncio.ensure_future(self._load_page())
            self.tasks["page"] = task
        return task

    async def _load_page(self) -> _PageResult:
        statement = documents_statement(self.user).where(*self.conditions)
        if self.page.after is not None:
            key, last_id = decode_cursor(self.page.after, self.fingerprint)
            statement = statement.where(self.order.after(key, last_id))
        statement = statement.add_columns(self.order.key.label("sort_key"))
        statement = statement.order_by(*self.order.order_by()).limit(self.page.first + 1)
        rows: Sequence[Any] = await self.db.rows(statement)
        has_next = len(rows) > self.page.first
        rows = rows[: self.page.first]
        end_cursor = (
            encode_cursor(rows[-1].sort_key, rows[-1][0].id, self.fingerprint) if rows else None
        )
        return _PageResult(
            nodes=[DocumentNode(row=row[0]) for row in rows],
            has_next_page=has_next,
            end_cursor=end_cursor,
        )

    @strawberry.field
    async def nodes(self) -> list[DocumentNode]:
        return (await self._page_result()).nodes

    @strawberry.field
    async def page_info(self) -> PageInfoNode:
        result = await self._page_result()
        return PageInfoNode(has_next_page=result.has_next_page, end_cursor=result.end_cursor)

    @strawberry.field
    async def total_count(self) -> int:
        statement = scope_documents(select(func.count()).select_from(Document), self.user).where(
            *self.conditions
        )
        return int(await self.db.scalar(statement) or 0)

    @strawberry.field
    async def status_counts(self) -> list[StatusCountNode]:
        statement = (
            scope_documents(select(Document.status, func.count()), self.user)
            .where(*self.count_conditions)
            .group_by(Document.status)
        )
        counts = {status: int(count) for status, count in await self.db.rows(statement)}
        return [
            StatusCountNode(status=enums.DocumentStatus(status.value), count=counts.get(status, 0))
            for status in DocumentStatus
        ]


def documents_connection(
    db: Database,
    user: CurrentUser,
    filter_input: DocumentFilterInput | None,
    page_input: PageInput | None,
    order: enums.DocumentOrder,
    *,
    today: date,
) -> DocumentConnection:
    filter_ = Filter.from_input(filter_input)
    page = Page.from_input(page_input)
    sort = ordering(order)
    return DocumentConnection(
        db=db,
        user=user,
        conditions=filter_conditions(filter_, user, with_status=True, today=today),
        count_conditions=filter_conditions(filter_, user, with_status=False, today=today),
        order=sort,
        page=page,
        fingerprint=query_fingerprint("documents", filter_, sort.name),
    )


def failed_documents_connection(
    db: Database, user: CurrentUser, page_input: PageInput | None
) -> DocumentConnection:
    """FAILED documents, latest failure first (the Errors view)."""
    page = Page.from_input(page_input)
    failed = [Document.status == DocumentStatus.FAILED]
    return DocumentConnection(
        db=db,
        user=user,
        conditions=failed,
        count_conditions=failed,
        order=Ordering(FAILED_ORDERING_NAME, failure_time(), descending=True),
        page=page,
        fingerprint=query_fingerprint("failedDocuments", Filter(), FAILED_ORDERING_NAME),
    )
