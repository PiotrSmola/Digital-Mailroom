"""GraphQL `documents` and `failedDocuments`: scope, filters, order, cursor paging, counts."""

from datetime import UTC, datetime, timedelta
from typing import Any, Final

import pytest
from test_api_graphql_support import BASE_TIME, GqlEnv, GqlUser, gql_env, invoice

from digital_mailroom.db.models import Department, Document
from digital_mailroom.domain.document import DocType
from digital_mailroom.domain.status import DocumentStatus, Stage, StageOutcome

__all__ = ["gql_env"]

INBOX: Final = """
fragment InboxDocumentRow on Document {
  id version status docType department receivedAt
  file { filename contentType sizeBytes }
  summary { reference counterpartyName totalGross currency }
}
query InboxDocuments($filter: DocumentFilter, $page: PageInput, $order: DocumentOrder) {
  documents(filter: $filter, page: $page, order: $order) {
    nodes { ...InboxDocumentRow }
    pageInfo { hasNextPage endCursor }
    totalCount
    statusCounts { status count }
  }
}
"""
NAV_COUNTS: Final = (
    "query NavCounts { documents(page: { first: 1 }) { statusCounts { status count } } }"
)
FAILED: Final = """
query FailedDocuments($page: PageInput) {
  failedDocuments(page: $page) {
    nodes {
      id version docType department file { filename }
      failure { stage errorCode at attempts }
      stageRuns { id stage outcome errorMessage }
      availableActions
    }
    totalCount
    pageInfo { hasNextPage endCursor }
  }
}
"""


async def inbox(env: GqlEnv, user: GqlUser, **variables: Any) -> dict[str, Any]:
    data = await env.query(user, INBOX, variables)
    result: dict[str, Any] = data["documents"]
    return result


def ids(connection: dict[str, Any]) -> list[str]:
    return [node["id"] for node in connection["nodes"]]


async def scoped_documents(env: GqlEnv) -> dict[str, Document]:
    return {
        "accounting": await env.add_document(),
        "trainee": await env.add_document(
            department=Department.TRAINEE_OFFICE, doc_type=DocType.TRAINEE_REQUEST, extracted=None
        ),
        "own_upload": await env.add_document(
            status=DocumentStatus.RECEIVED,
            doc_type=None,
            department=None,
            content_kind=None,
            extracted=None,
            uploaded_by=env.accounting.id,
        ),
        "others_upload": await env.add_document(
            status=DocumentStatus.RECEIVED,
            doc_type=None,
            department=None,
            content_kind=None,
            extracted=None,
            uploaded_by=env.trainee_office.id,
        ),
        "seed": await env.add_document(
            doc_type=DocType.UNKNOWN, department=None, extracted=None, uploaded_by=None
        ),
        "failed": await env.add_document(status=DocumentStatus.FAILED),
    }


async def test_reviewer_scope_on_every_list_and_count(gql_env: GqlEnv) -> None:
    docs = await scoped_documents(gql_env)
    visible = {str(docs[name].id) for name in ("accounting", "own_upload", "failed")}

    page = await inbox(gql_env, gql_env.accounting)
    assert set(ids(page)) == visible
    assert page["totalCount"] == 3
    counts = {entry["status"]: entry["count"] for entry in page["statusCounts"]}
    assert counts["NEEDS_REVIEW"] == 1 and counts["RECEIVED"] == 1 and counts["FAILED"] == 1

    failed = (await gql_env.query(gql_env.accounting, FAILED))["failedDocuments"]
    assert ids(failed) == [str(docs["failed"].id)]
    trainee_failed = (await gql_env.query(gql_env.trainee_office, FAILED))["failedDocuments"]
    assert trainee_failed["nodes"] == [] and trainee_failed["totalCount"] == 0

    trainee = await inbox(gql_env, gql_env.trainee_office)
    assert set(ids(trainee)) == {str(docs["trainee"].id), str(docs["others_upload"].id)}

    admin = await inbox(gql_env, gql_env.admin)
    assert admin["totalCount"] == len(docs)

    # Not even by id: another department, someone else's upload, the seed's unknown file.
    for name in ("trainee", "others_upload", "seed"):
        data = await gql_env.query(
            gql_env.accounting,
            "query($id: ID!) { document(id: $id) { id } }",
            {"id": str(docs[name].id)},
        )
        assert data["document"] is None, name


async def test_a_department_outside_the_scope_matches_nothing(gql_env: GqlEnv) -> None:
    await scoped_documents(gql_env)
    page = await inbox(gql_env, gql_env.accounting, filter={"department": ["trainee_office"]})
    assert page["nodes"] == [] and page["totalCount"] == 0
    assert all(entry["count"] == 0 for entry in page["statusCounts"])


async def test_status_counts_ignore_the_status_filter_and_list_every_status(
    gql_env: GqlEnv,
) -> None:
    await gql_env.add_document(status=DocumentStatus.NEEDS_REVIEW)
    await gql_env.add_document(status=DocumentStatus.NEEDS_REVIEW)
    await gql_env.add_document(status=DocumentStatus.APPROVED, final=invoice())
    await gql_env.add_document(
        status=DocumentStatus.APPROVED,
        final=invoice(),
        department=Department.TRAINEE_OFFICE,
        doc_type=DocType.TRAINEE_REQUEST,
    )

    page = await inbox(
        gql_env,
        gql_env.admin,
        filter={"status": ["APPROVED"], "department": ["accounting"]},
    )

    assert page["totalCount"] == 1
    assert [entry["status"] for entry in page["statusCounts"]] == [
        status.value for status in DocumentStatus
    ]
    counts = {entry["status"]: entry["count"] for entry in page["statusCounts"]}
    assert counts == {**dict.fromkeys(counts, 0), "NEEDS_REVIEW": 2, "APPROVED": 1}

    nav = (await gql_env.query(gql_env.admin, NAV_COUNTS))["documents"]["statusCounts"]
    assert {entry["status"]: entry["count"] for entry in nav}["APPROVED"] == 2


async def test_cursor_paging_walks_every_document_once(gql_env: GqlEnv) -> None:
    created = [await gql_env.add_document() for _ in range(7)]
    # Two documents received at the same instant: ties are broken by id.
    same = BASE_TIME + timedelta(hours=5)
    created += [await gql_env.add_document(created_at=same) for _ in range(2)]

    seen: list[str] = []
    after = None
    pages = 0
    while True:
        page = await inbox(gql_env, gql_env.admin, page={"first": 2, "after": after})
        pages += 1
        assert page["totalCount"] == 9
        seen += ids(page)
        if not page["pageInfo"]["hasNextPage"]:
            break
        after = page["pageInfo"]["endCursor"]
    assert pages == 5
    assert len(seen) == len(set(seen)) == 9

    newest_first = sorted(created, key=lambda doc: (-doc.created_at.timestamp(), str(doc.id)))
    assert seen == [str(doc.id) for doc in newest_first]

    oldest_first = await inbox(gql_env, gql_env.admin, order="received_at_asc", page={"first": 100})
    assert ids(oldest_first) == [
        str(doc.id) for doc in sorted(created, key=lambda doc: (doc.created_at, str(doc.id)))
    ]


async def test_empty_page_and_default_page_size(gql_env: GqlEnv) -> None:
    empty = await inbox(gql_env, gql_env.admin)
    assert empty["nodes"] == []
    assert empty["pageInfo"] == {"hasNextPage": False, "endCursor": None}

    for _ in range(26):
        await gql_env.add_document()
    page = await inbox(gql_env, gql_env.admin)
    assert len(page["nodes"]) == 25 and page["pageInfo"]["hasNextPage"] is True


async def test_updated_at_order(gql_env: GqlEnv) -> None:
    first = await gql_env.add_document(updated_at=BASE_TIME + timedelta(days=2))
    second = await gql_env.add_document(updated_at=BASE_TIME + timedelta(days=1))
    third = await gql_env.add_document(updated_at=BASE_TIME + timedelta(days=3))

    page = await inbox(gql_env, gql_env.admin, order="updated_at_desc")

    assert ids(page) == [str(third.id), str(first.id), str(second.id)]


@pytest.mark.parametrize(
    ("after", "variables_change"),
    [
        ("not-a-cursor", {}),
        ("eyJrIjogIngifQ", {}),  # base64 JSON without the expected members
        (None, {"filter": {"status": ["FAILED"]}}),  # a cursor of another filter
        (None, {"order": "received_at_asc"}),  # a cursor of another order
    ],
)
async def test_invalid_cursor(
    gql_env: GqlEnv, after: str | None, variables_change: dict[str, Any]
) -> None:
    for _ in range(3):
        await gql_env.add_document()
    if after is None:
        first = await inbox(gql_env, gql_env.admin, page={"first": 1})
        after = first["pageInfo"]["endCursor"]

    errors = await gql_env.errors(
        gql_env.admin, INBOX, {"page": {"first": 1, "after": after}, **variables_change}
    )

    assert errors[0]["extensions"]["code"] == "invalid_cursor"


async def test_a_failed_documents_cursor_is_not_a_documents_cursor(gql_env: GqlEnv) -> None:
    for _ in range(2):
        await gql_env.add_document(status=DocumentStatus.FAILED)
    failed = (await gql_env.query(gql_env.admin, FAILED, {"page": {"first": 1}}))["failedDocuments"]
    errors = await gql_env.errors(
        gql_env.admin, INBOX, {"page": {"after": failed["pageInfo"]["endCursor"]}}
    )
    assert errors[0]["extensions"]["code"] == "invalid_cursor"


@pytest.mark.parametrize(
    ("first", "error_type"), [(0, "greater_than_equal"), (101, "less_than_equal")]
)
async def test_page_size_bounds(gql_env: GqlEnv, first: int, error_type: str) -> None:
    errors = await gql_env.errors(gql_env.admin, INBOX, {"page": {"first": first}})
    assert errors[0]["extensions"] == {
        "code": "invalid_request",
        "details": {"errors": [{"path": "page.first", "type": error_type}]},
    }


async def test_filters_combine_with_and_values_with_or(gql_env: GqlEnv) -> None:
    invoice_review = await gql_env.add_document()
    email = await gql_env.add_document(
        doc_type=DocType.CUSTOMER_EMAIL, department=Department.CUSTOMER_SERVICE, extracted=None
    )
    trainee = await gql_env.add_document(
        doc_type=DocType.TRAINEE_REQUEST,
        department=Department.TRAINEE_OFFICE,
        status=DocumentStatus.APPROVED,
        extracted=None,
    )

    by_type = await inbox(
        gql_env, gql_env.admin, filter={"docType": ["customer_email", "trainee_request"]}
    )
    assert set(ids(by_type)) == {str(email.id), str(trainee.id)}

    both = await inbox(
        gql_env,
        gql_env.admin,
        filter={"docType": ["invoice", "trainee_request"], "status": ["NEEDS_REVIEW"]},
    )
    assert ids(both) == [str(invoice_review.id)]

    ignored = await inbox(gql_env, gql_env.admin, filter={"status": [], "search": "   "})
    assert ignored["totalCount"] == 3


async def test_search(gql_env: GqlEnv) -> None:
    by_number = await gql_env.add_document(extracted=invoice(number="ABC/100%_x"))
    by_seller = await gql_env.add_document(
        extracted=invoice(seller={"name": "Hurtownia Łódzka", "nip": "7897881342"})
    )
    by_name = await gql_env.add_document(original_filename="Skan-Umowy.PDF", extracted=None)
    approved = await gql_env.add_document(
        status=DocumentStatus.APPROVED,
        extracted=invoice(number="OLD/1"),
        final=invoice(number="NEW/1"),
    )

    async def search(text: str) -> set[str]:
        return set(ids(await inbox(gql_env, gql_env.admin, filter={"search": text})))

    assert await search("abc/100%_") == {str(by_number.id)}
    assert await search("%") == {str(by_number.id)}  # a literal %, not a wildcard
    assert await search("łódzka") == {str(by_seller.id)}
    assert await search("skan-umowy") == {str(by_name.id)}
    assert await search("PL 789-788-13-42") == {str(by_seller.id)}
    assert await search("new/1") == {str(approved.id)}  # final wins over extracted
    assert await search("old/1") == set()

    too_long = await gql_env.errors(gql_env.admin, INBOX, {"filter": {"search": "x" * 201}})
    assert too_long[0]["extensions"] == {
        "code": "invalid_request",
        "details": {"errors": [{"path": "filter.search", "type": "string_too_long"}]},
    }


async def test_received_day_filter_uses_warsaw_days(gql_env: GqlEnv) -> None:
    # 2026-11-23 23:30 UTC is already 2026-11-24 in Warsaw (UTC+1).
    late = await gql_env.add_document(created_at=datetime(2026, 11, 23, 23, 30, tzinfo=UTC))
    early = await gql_env.add_document(created_at=datetime(2026, 11, 22, 23, 30, tzinfo=UTC))

    on_24th = await inbox(
        gql_env, gql_env.admin, filter={"receivedFrom": "2026-11-24", "receivedTo": "2026-11-24"}
    )
    on_23rd = await inbox(
        gql_env, gql_env.admin, filter={"receivedFrom": "2026-11-23", "receivedTo": "2026-11-23"}
    )
    assert ids(on_24th) == [str(late.id)]
    assert ids(on_23rd) == [str(early.id)]

    bad = await gql_env.errors(gql_env.admin, INBOX, {"filter": {"receivedFrom": "24.11.2026"}})
    assert bad[0]["extensions"]["code"] == "invalid_request"


async def test_failed_documents_latest_failure_first(gql_env: GqlEnv) -> None:
    older = await gql_env.add_document(status=DocumentStatus.FAILED, last_error_code="corrupt_file")
    newer = await gql_env.add_document(
        status=DocumentStatus.FAILED,
        failed_stage=Stage.CLASSIFY,
        last_error_code="llm_provider_unavailable",
    )
    await gql_env.add_document(status=DocumentStatus.NEEDS_REVIEW)
    await gql_env.add_runs(
        older.id,
        {
            "stage": Stage.EXTRACT,
            "outcome": StageOutcome.FAILED,
            "error_code": "corrupt_file",
            "started_at": BASE_TIME + timedelta(hours=3),
        },
    )
    await gql_env.add_runs(
        newer.id,
        {
            "stage": Stage.CLASSIFY,
            "outcome": StageOutcome.FAILED,
            "error_code": "llm_provider_unavailable",
            "started_at": BASE_TIME + timedelta(hours=1),
        },
    )
    # `older` was received first but failed last.

    failed = (await gql_env.query(gql_env.admin, FAILED))["failedDocuments"]

    assert ids(failed) == [str(older.id), str(newer.id)]
    assert failed["totalCount"] == 2
    assert failed["nodes"][0]["failure"] == {
        "stage": "extract",
        "errorCode": "corrupt_file",
        "at": "2026-11-20T12:00:00.250Z",
        "attempts": 1,
    }
    assert failed["nodes"][1]["availableActions"] == ["reject", "retry"]

    first = (await gql_env.query(gql_env.admin, FAILED, {"page": {"first": 1}}))["failedDocuments"]
    rest = (
        await gql_env.query(
            gql_env.admin, FAILED, {"page": {"first": 1, "after": first["pageInfo"]["endCursor"]}}
        )
    )["failedDocuments"]
    assert ids(first) + ids(rest) == ids(failed)
    assert rest["pageInfo"]["hasNextPage"] is False
