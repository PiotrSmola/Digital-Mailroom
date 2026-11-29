"""GraphQL `document(id)`, `me` and what a document nests, with the panel's own queries.

The query texts are the panel's operations (`frontend/src/features/*/*.graphql` on the
panel branch), so what the panel asks is what is tested.
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from test_api_graphql_support import (
    BASE_TIME,
    GqlEnv,
    field_state_row,
    gql_env,
    invoice,
)

from digital_mailroom.db.models import Department
from digital_mailroom.domain.document import ContentKind, DocType, FieldState, FindingTarget
from digital_mailroom.domain.status import DocumentStatus, Stage, StageOutcome

__all__ = ["gql_env"]

DOCUMENT_DETAIL: Final = """
query DocumentDetail($id: ID!) {
  document(id: $id) {
    id version status docType department contentKind
    file { filename contentType sizeBytes url downloadUrl }
    pages { number url }
    receivedAt updatedAt referenceDate
    uploadedBy { id displayName }
    extracted { ...DetailInvoice }
    final { ...DetailInvoice }
    findings { ...DetailFinding }
    fieldStates { path state basis start end rule findings { ...DetailFinding } }
    finalFindings { ...DetailFinding }
    finalFieldStates { path state basis start end rule findings { ...DetailFinding } }
    stageRuns {
      id stage attempt outcome startedAt finishedAt durationMs errorCode errorMessage model
    }
    failure { stage errorCode at attempts }
    review {
      decision reviewer { id displayName } reviewedAt rejectionReason note correctedFields
    }
    availableActions
  }
}
fragment DetailFinding on Finding { code kind field passed params stage }
fragment DetailParty on Party { name nip addressLine1 addressLine2 countryCode }
fragment DetailInvoice on Invoice {
  number issueDate saleDate placeOfIssue currency
  seller { ...DetailParty }
  buyer { ...DetailParty }
  lines { position name unit quantity unitNetPrice netValue vatRate }
  rateTotals { rate net vat }
  totalNet totalVat totalGross
  payment { dueDate form bankAccount paid paymentDate }
  exemptionBasis
}
"""

ME: Final = "{ me { id email displayName role department } }"


async def detail(env: GqlEnv, user: Any, document_id: uuid.UUID | str) -> Any:
    data = await env.query(user, DOCUMENT_DETAIL, {"id": str(document_id)})
    return data["document"]


async def test_me_is_the_signed_in_user(gql_env: GqlEnv) -> None:
    admin = (await gql_env.query(gql_env.admin, ME))["me"]
    reviewer = (await gql_env.query(gql_env.accounting, ME))["me"]

    assert admin["id"] == str(gql_env.admin.id)
    assert admin["role"] == "admin"
    assert admin["department"] is None
    assert reviewer == {
        "id": str(gql_env.accounting.id),
        "email": reviewer["email"],
        "displayName": "Anna Nowak",
        "role": "reviewer",
        "department": "accounting",
    }


async def test_document_details_in_the_contract_shape(gql_env: GqlEnv) -> None:
    received = datetime(2026, 11, 18, 10, 30, 12, 123456, tzinfo=UTC)
    document = await gql_env.add_document(
        created_at=received,
        updated_at=received + timedelta(minutes=5),
        page_count=2,
        uploaded_by=gql_env.accounting.id,
        extracted=invoice(),
    )
    await gql_env.add_results(
        document.id,
        {
            "code": "totals",
            "kind": "gross_mismatch",
            "field": "total_gross",
            "passed": False,
            "params": {"value": "246.00", "expected": "246.01"},
            "field_state": FieldState.RULE_FAILED,
        },
        {"code": "seller_nip", "passed": True},
        field_state_row("seller.nip", FieldState.CONFIRMED, basis="rule", rule="seller_nip"),
        field_state_row("total_gross", FieldState.RULE_FAILED, basis="rule", rule="totals"),
        field_state_row(
            "lines[0].net_value", FieldState.CONFIRMED, basis="source_text", start=12, end=18
        ),
        field_state_row("number", FieldState.UNCERTAIN),
    )
    await gql_env.add_runs(
        document.id,
        {"stage": Stage.TEXT, "started_at": received + timedelta(milliseconds=15)},
        {
            "stage": Stage.CLASSIFY,
            "started_at": received + timedelta(seconds=1),
            "model": "fake",
        },
    )

    doc = await detail(gql_env, gql_env.admin, document.id)

    assert doc["id"] == str(document.id)
    assert doc["version"] == 1
    assert doc["status"] == "NEEDS_REVIEW"
    assert (doc["docType"], doc["department"], doc["contentKind"]) == (
        "invoice",
        "accounting",
        "text",
    )
    url = f"/api/documents/{document.id}/file"
    assert doc["file"] == {
        "filename": document.original_filename,
        "contentType": "application/pdf",
        "sizeBytes": document.size_bytes,
        "url": url,
        "downloadUrl": f"{url}?download=1",
    }
    assert doc["pages"] == [
        {"number": 1, "url": f"/api/documents/{document.id}/pages/1.png"},
        {"number": 2, "url": f"/api/documents/{document.id}/pages/2.png"},
    ]
    # RFC 3339 UTC with milliseconds, cut (not rounded).
    assert doc["receivedAt"] == "2026-11-18T10:30:12.123Z"
    assert doc["updatedAt"] == "2026-11-18T10:35:12.123Z"
    assert doc["referenceDate"] == "2026-11-18"
    assert doc["uploadedBy"] == {"id": str(gql_env.accounting.id), "displayName": "Anna Nowak"}

    extracted = doc["extracted"]
    assert extracted["number"] == "FV/7/2026"
    assert extracted["seller"]["addressLine1"] == "ul. Prosta 1"
    assert extracted["buyer"]["addressLine2"] is None
    assert extracted["lines"] == [
        {
            "position": 1,
            "name": "Szkolenie BHP",
            "unit": None,
            "quantity": "2",
            "unitNetPrice": "100.00",
            "netValue": "200.00",
            "vatRate": "23",
        }
    ]
    assert extracted["rateTotals"] == [{"rate": "23", "net": "200.00", "vat": "46.00"}]
    assert extracted["payment"] == {
        "dueDate": "2026-12-02",
        "form": "6",
        "bankAccount": "61109010140000071219812874",
        "paid": False,
        "paymentDate": None,
    }
    assert doc["final"] is None

    gross = {
        "code": "totals",
        "kind": "gross_mismatch",
        "field": "totalGross",
        "passed": False,
        "params": {"value": "246.00", "expected": "246.01"},
        "stage": "validate",
    }
    assert doc["findings"] == [
        gross,
        {
            "code": "seller_nip",
            "kind": None,
            "field": None,
            "passed": True,
            "params": {},
            "stage": "validate",
        },
    ]
    assert doc["fieldStates"] == [
        {
            "path": "seller.nip",
            "state": "confirmed",
            "basis": "rule",
            "start": None,
            "end": None,
            "rule": "seller_nip",
            "findings": [],
        },
        {
            "path": "totalGross",
            "state": "rule_failed",
            "basis": "rule",
            "start": None,
            "end": None,
            "rule": "totals",
            "findings": [gross],
        },
        {
            "path": "lines[0].netValue",
            "state": "confirmed",
            "basis": "source_text",
            "start": 12,
            "end": 18,
            "rule": None,
            "findings": [],
        },
        {
            "path": "number",
            "state": "uncertain",
            "basis": None,
            "start": None,
            "end": None,
            "rule": None,
            "findings": [],
        },
    ]
    assert doc["finalFindings"] == []
    assert doc["finalFieldStates"] == []

    text, classify = doc["stageRuns"]
    assert text["stage"] == "text"
    assert text["startedAt"] == "2026-11-18T10:30:12.138Z"
    assert text["finishedAt"] == "2026-11-18T10:30:12.388Z"
    assert text["durationMs"] == 250
    assert classify["model"] == "fake"
    assert doc["failure"] is None
    assert doc["review"] is None
    assert doc["availableActions"] == [
        "approve",
        "approve_with_corrections",
        "reject",
        "reclassify",
    ]


async def test_evidence_outside_the_contract_table_is_dropped(gql_env: GqlEnv) -> None:
    document = await gql_env.add_document()
    await gql_env.add_results(
        document.id,
        # offsets only belong to source_text; a rule only to basis rule
        field_state_row("number", FieldState.CONFIRMED, basis="xml", start=1, end=4, rule="totals"),
        # a reversed span is not a span
        field_state_row("issue_date", FieldState.CONFIRMED, basis="source_text", start=9, end=3),
        # an unknown basis or rule code is not passed through
        field_state_row("sale_date", FieldState.CONFIRMED, basis="telepathy", rule="no_such_rule"),
    )

    states = (await detail(gql_env, gql_env.admin, document.id))["fieldStates"]

    assert [(s["path"], s["basis"], s["start"], s["end"], s["rule"]) for s in states] == [
        ("number", "xml", None, None, None),
        ("issueDate", "source_text", None, None, None),
        ("saleDate", None, None, None, None),
    ]


async def test_final_findings_are_the_final_target_rows(gql_env: GqlEnv) -> None:
    reviewed = BASE_TIME + timedelta(hours=2)
    extracted = invoice()
    final = invoice(payment={**extracted["payment"], "due_date": "2026-12-09"})
    document = await gql_env.add_document(
        status=DocumentStatus.APPROVED,
        extracted=extracted,
        final=final,
        reviewer_id=gql_env.accounting.id,
        reviewed_at=reviewed,
    )
    await gql_env.add_results(
        document.id,
        {
            "code": "due_date",
            "kind": "before_issue_date",
            "field": "payment.due_date",
            "passed": False,
            "field_state": FieldState.RULE_FAILED,
        },
        field_state_row("payment.due_date", FieldState.RULE_FAILED, basis="rule", rule="due_date"),
        {"code": "due_date", "passed": True, "target": FindingTarget.FINAL},
        {
            **field_state_row("payment.due_date", FieldState.CONFIRMED),
            "target": FindingTarget.FINAL,
        },
    )

    doc = await detail(gql_env, gql_env.accounting, document.id)

    assert [f["passed"] for f in doc["findings"]] == [False]
    assert [s["state"] for s in doc["fieldStates"]] == ["rule_failed"]
    assert [(f["code"], f["passed"]) for f in doc["finalFindings"]] == [("due_date", True)]
    assert doc["finalFieldStates"] == [
        {
            "path": "payment.dueDate",
            "state": "confirmed",
            "basis": None,
            "start": None,
            "end": None,
            "rule": None,
            "findings": [],
        }
    ]
    assert doc["final"]["payment"]["dueDate"] == "2026-12-09"
    assert doc["review"] == {
        "decision": "approved",
        "reviewer": {"id": str(gql_env.accounting.id), "displayName": "Anna Nowak"},
        "reviewedAt": "2026-11-20T11:00:00.000Z",
        "rejectionReason": None,
        "note": None,
        "correctedFields": ["payment.dueDate"],
    }
    assert doc["availableActions"] == []


async def test_rejected_review_and_deleted_reviewer(gql_env: GqlEnv) -> None:
    document = await gql_env.add_document(
        status=DocumentStatus.REJECTED,
        doc_type=DocType.UNKNOWN,
        department=None,
        extracted=None,
        reviewer_id=None,  # the reviewer's account was deleted (ON DELETE SET NULL)
        reviewed_at=BASE_TIME,
        rejection_reason="not_for_organization",
        review_note="Reklama.",
    )

    doc = await detail(gql_env, gql_env.admin, document.id)

    assert doc["review"] == {
        "decision": "rejected",
        "reviewer": None,
        "reviewedAt": "2026-11-20T09:00:00.000Z",
        "rejectionReason": "not_for_organization",
        "note": "Reklama.",
        "correctedFields": [],
    }
    assert doc["extracted"] is None
    assert doc["availableActions"] == []


async def test_failed_document_failure_and_admin_only_messages(gql_env: GqlEnv) -> None:
    document = await gql_env.add_document(
        status=DocumentStatus.FAILED,
        failed_stage=Stage.EXTRACT,
        last_error_code="llm_provider_unavailable",
        last_error="connection refused",
    )
    started = BASE_TIME + timedelta(minutes=10)
    await gql_env.add_runs(
        document.id,
        *(
            {
                "stage": Stage.EXTRACT,
                "attempt": attempt,
                "outcome": StageOutcome.RETRY if attempt < 4 else StageOutcome.FAILED,
                "started_at": started + timedelta(minutes=attempt),
                "error_code": "llm_provider_unavailable",
                "error_message": "connection refused",
            }
            for attempt in (1, 2, 3, 4)
        ),
    )

    admin_doc = await detail(gql_env, gql_env.admin, document.id)
    reviewer_doc = await detail(gql_env, gql_env.accounting, document.id)

    assert admin_doc["failure"] == {
        "stage": "extract",
        "errorCode": "llm_provider_unavailable",
        "at": "2026-11-20T09:14:00.250Z",
        "attempts": 4,
    }
    assert [run["errorMessage"] for run in admin_doc["stageRuns"]] == ["connection refused"] * 4
    assert [run["errorMessage"] for run in reviewer_doc["stageRuns"]] == [None] * 4
    assert [run["errorCode"] for run in reviewer_doc["stageRuns"]] == [
        "llm_provider_unavailable"
    ] * 4
    assert admin_doc["availableActions"] == ["reject", "retry"]
    assert reviewer_doc["availableActions"] == ["reject", "retry"]


async def test_stuck_processing_document_offers_retry_to_admins_only(gql_env: GqlEnv) -> None:
    stuck = await gql_env.add_document(status=DocumentStatus.CLASSIFIED, extracted=None)
    fresh = await gql_env.add_document(
        status=DocumentStatus.CLASSIFIED,
        extracted=None,
        updated_at=datetime.now(UTC),
    )

    assert (await detail(gql_env, gql_env.admin, stuck.id))["availableActions"] == ["retry"]
    assert (await detail(gql_env, gql_env.accounting, stuck.id))["availableActions"] == []
    assert (await detail(gql_env, gql_env.admin, fresh.id))["availableActions"] == []


async def test_needs_review_actions_by_type_and_data(gql_env: GqlEnv) -> None:
    unknown = await gql_env.add_document(doc_type=DocType.UNKNOWN, department=None, extracted=None)
    no_data = await gql_env.add_document(extracted=None)
    email = await gql_env.add_document(
        doc_type=DocType.CUSTOMER_EMAIL,
        department=Department.CUSTOMER_SERVICE,
        content_kind=ContentKind.EMAIL,
        extracted=None,
    )

    async def actions(document_id: uuid.UUID) -> list[str]:
        return list((await detail(gql_env, gql_env.admin, document_id))["availableActions"])

    assert await actions(unknown.id) == ["reject", "reclassify"]
    assert await actions(no_data.id) == ["approve_with_corrections", "reject", "reclassify"]
    assert await actions(email.id) == ["approve", "reject", "reclassify"]


async def test_summary_and_data_only_for_invoices(gql_env: GqlEnv) -> None:
    approved = await gql_env.add_document(
        status=DocumentStatus.APPROVED,
        extracted=invoice(total_gross="100.00"),
        final=invoice(total_gross="246.00", seller={"name": "Zmieniony Sp. z o.o."}),
        reviewed_at=BASE_TIME,
    )
    query = (
        "query($id: ID!) { document(id: $id) { summary { reference counterpartyName "
        "counterpartyNip totalGross currency issueDate } extracted { __typename } } }"
    )

    doc = (await gql_env.query(gql_env.admin, query, {"id": str(approved.id)}))["document"]

    # From `final` when set.
    assert doc["summary"] == {
        "reference": "FV/7/2026",
        "counterpartyName": "Zmieniony Sp. z o.o.",
        "counterpartyNip": "5260250274",
        "totalGross": "246.00",
        "currency": "PLN",
        "issueDate": "2026-11-18",
    }
    assert doc["extracted"] == {"__typename": "Invoice"}


async def test_unknown_stored_codes_do_not_break_the_document(gql_env: GqlEnv) -> None:
    document = await gql_env.add_document()
    await gql_env.add_results(
        document.id,
        {"code": "brand_new_rule", "passed": False, "kind": "odd"},
        {"code": "totals", "passed": False, "kind": "brand_new_kind", "field": "total_net"},
    )
    await gql_env.add_runs(
        document.id, {"outcome": StageOutcome.RETRY, "error_code": "brand_new_error"}
    )

    doc = await detail(gql_env, gql_env.admin, document.id)

    assert [(f["code"], f["kind"]) for f in doc["findings"]] == [("totals", None)]
    assert doc["stageRuns"][0]["errorCode"] is None


async def test_missing_malformed_and_out_of_scope_ids_are_null(gql_env: GqlEnv) -> None:
    other_department = await gql_env.add_document(
        department=Department.TRAINEE_OFFICE, doc_type=DocType.TRAINEE_REQUEST
    )
    for document_id in (str(uuid.uuid4()), "not-a-uuid", "", str(other_department.id)):
        data = await gql_env.query(
            gql_env.accounting, "query($id: ID!) { document(id: $id) { id } }", {"id": document_id}
        )
        assert data == {"document": None}
