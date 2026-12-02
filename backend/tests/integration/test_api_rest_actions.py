"""The review actions over REST: approve, validate, reject, retry, reclassify.

Against the real application and a migrated scratch database: response shapes, status
and version checks with the contract's 409 codes, role scope, the rows each action writes
and the outbox messages it queues in the same transaction.
"""

import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select, update
from test_api_rest_support import (
    SELLER_NIP,
    VALID_INVOICE,
    RestEnv,
    invoice,
    invoice_input,
    rest_env,
)

from digital_mailroom.config import Settings
from digital_mailroom.db.models import Department, Export, ExportStatus, User
from digital_mailroom.domain.document import DocType, FieldState, FindingTarget
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.messaging.messages import DocumentEvent, StageMessage
from digital_mailroom.messaging.topology import EVENTS_EXCHANGE, PIPELINE_EXCHANGE
from digital_mailroom.review.assignments import review_today

ACTION_RESULT_KEYS = {"id", "status", "version", "department", "resumedStage"}


@pytest.fixture
async def env(migrated_database: Settings, tmp_path: Path) -> AsyncIterator[RestEnv]:
    async with rest_env(migrated_database, tmp_path) as environment:
        yield environment


def url(document_id: uuid.UUID | str, action: str) -> str:
    return f"/api/documents/{document_id}/{action}"


async def events(env: RestEnv) -> list[DocumentEvent]:
    return [
        DocumentEvent.model_validate(row.payload)
        for row in await env.outbox()
        if row.exchange == EVENTS_EXCHANGE
    ]


async def stage_messages(env: RestEnv) -> list[StageMessage]:
    return [
        StageMessage.model_validate(row.payload)
        for row in await env.outbox()
        if row.exchange == PIPELINE_EXCHANGE
    ]


# --------------------------------------------------------------- review assignment


async def test_review_assignment_is_visible_in_the_active_queues(env: RestEnv) -> None:
    today = review_today()
    deadline = today - timedelta(days=1)
    document_id = await env.add_document()
    due_today = await env.add_document(review_assignee_id=env.accounting.id, review_due_on=today)
    await env.add_document(
        status=DocumentStatus.APPROVED, review_assignee_id=env.accounting.id, review_due_on=deadline
    )
    refused = await env.add_document(
        status=DocumentStatus.FAILED,
        failed_stage=Stage.EXPORT,
        last_error_code="webhook_rejected",
        last_error="the receiver refused the invoice: HTTP 422 invalid_payload",
        review_assignee_id=env.accounting.id,
        review_due_on=deadline,
    )

    response = await env.http.post(
        url(document_id, "assignment"),
        json={"version": 1, "assigneeId": str(env.accounting.id), "dueOn": deadline.isoformat()},
        headers=env.admin.headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()["version"] == 2
    [event] = await events(env)
    assert (event.document_id, event.version, event.status) == (
        document_id,
        2,
        DocumentStatus.NEEDS_REVIEW,
    )

    async def documents(filters: dict[str, bool]) -> dict[str, Any]:
        result = await env.http.post(
            "/graphql",
            json={
                "query": """
                    query Queue($filter: DocumentFilter) {
                      documents(filter: $filter) {
                        totalCount
                        nodes { id reviewAssignment { dueOn overdue assignee { id } } }
                      }
                    }
                """,
                "variables": {"filter": filters},
            },
            headers=env.accounting.headers,
        )
        payload = result.json()
        assert "errors" not in payload, payload
        data: dict[str, Any] = payload["data"]["documents"]
        return data

    data = await documents({"assignedToMe": True})
    assert data["totalCount"] == 3
    assert {row["id"] for row in data["nodes"]} == {str(document_id), str(refused), str(due_today)}
    data = await documents({"assignedToMe": True, "reviewOverdue": True})
    assert data["totalCount"] == 2
    assert {row["id"] for row in data["nodes"]} == {str(document_id), str(refused)}
    assert all(
        row["reviewAssignment"]
        == {
            "assignee": {"id": str(env.accounting.id)},
            "dueOn": deadline.isoformat(),
            "overdue": True,
        }
        for row in data["nodes"]
    )


async def test_assignment_permissions_versions_and_reclassification(env: RestEnv) -> None:
    document_id = await env.add_document()
    endpoint = url(document_id, "assignment")
    payload = {"version": 1, "assigneeId": str(env.accounting.id), "dueOn": "2026-12-01"}

    hidden = await env.http.post(endpoint, json=payload, headers=env.trainee.headers)
    assert hidden.status_code == 404
    for bad_body in ({"dueOn": 0}, {"dueOn": "2026-12-01T00:00:00"}, {"version": True}):
        invalid = await env.http.post(
            endpoint, json={**payload, **bad_body}, headers=env.admin.headers
        )
        assert invalid.status_code == 422 and invalid.json()["code"] == "invalid_request"
    other_department = await env.http.post(
        endpoint, json={**payload, "assigneeId": str(env.trainee.id)}, headers=env.admin.headers
    )
    assert (other_department.status_code, other_department.json()["code"]) == (
        422,
        "invalid_review_assignee",
    )
    claim = await env.http.post(endpoint, json=payload, headers=env.accounting.headers)
    assert claim.status_code == 200
    stale = await env.http.post(endpoint, json=payload, headers=env.admin.headers)
    assert stale.status_code == 409 and stale.json()["code"] == "document_version_conflict"
    reassign = await env.http.post(
        endpoint,
        json={**payload, "version": 2, "assigneeId": str(env.admin.id)},
        headers=env.admin.headers,
    )
    assert reassign.status_code == 200
    blocked = await env.http.post(
        endpoint, json={**payload, "version": 3}, headers=env.accounting.headers
    )
    assert blocked.status_code == 403
    reclassified = await env.http.post(
        url(document_id, "reclassify"),
        json={"version": 3, "docType": "trainee_request"},
        headers=env.admin.headers,
    )
    assert reclassified.status_code == 202
    document = await env.document(document_id)
    assert document.department is Department.TRAINEE_OFFICE
    assert document.review_assignee_id is None
    assert document.review_due_on and document.review_due_on.isoformat() == "2026-12-01"


async def test_assignment_can_be_claimed_after_the_previous_owner_moves_department(
    env: RestEnv,
) -> None:
    document_id = await env.add_document(review_assignee_id=env.accounting.id)
    async with env.factory() as session, session.begin():
        await session.execute(
            update(User)
            .where(User.id == env.accounting.id)
            .values(department=Department.TRAINEE_OFFICE)
        )
        await session.execute(
            update(User).where(User.id == env.trainee.id).values(department=Department.ACCOUNTING)
        )
    result = await env.http.post(
        "/graphql",
        json={
            "query": """
                query Task($id: ID!) {
                  document(id: $id) { reviewAssignment { assignee { id } assigneeOptions { id } } }
                }
            """,
            "variables": {"id": str(document_id)},
        },
        headers=env.trainee.headers,
    )
    assert result.json()["data"]["document"]["reviewAssignment"] == {
        "assignee": None,
        "assigneeOptions": [{"id": str(env.trainee.id)}],
    }
    claimed = await env.http.post(
        url(document_id, "assignment"),
        json={"version": 1, "assigneeId": str(env.trainee.id), "dueOn": None},
        headers=env.trainee.headers,
    )
    assert claimed.status_code == 200, claimed.text


async def test_review_history_keeps_changes_and_uses_document_scope(env: RestEnv) -> None:
    document_id = await env.add_document()
    assignment = await env.http.post(
        url(document_id, "assignment"),
        json={"version": 1, "assigneeId": str(env.accounting.id), "dueOn": "2026-12-10"},
        headers=env.admin.headers,
    )
    assert assignment.status_code == 200, assignment.text
    stale = await env.http.post(
        url(document_id, "reject"),
        json={"version": 1, "reason": "duplicate"},
        headers=env.accounting.headers,
    )
    assert stale.status_code == 409, stale.text
    approval = await env.http.post(
        url(document_id, "approve"),
        json={"version": 2, "data": invoice_input(invoice(total_gross="248.00"))},
        headers=env.accounting.headers,
    )
    assert approval.status_code == 200, approval.text

    async def history(headers: dict[str, str], before: int | None = None) -> list[dict[str, Any]]:
        response = await env.http.post(
            "/graphql",
            json={
                "query": """
                    query History($id: ID!, $before: Int) {
                      reviewHistory(documentId: $id, beforeVersion: $before) {
                        entries { version actorName at action changes { path before after } }
                      }
                    }
                """,
                "variables": {"id": str(document_id), "before": before},
            },
            headers=headers,
        )
        payload = response.json()
        assert "errors" not in payload, payload
        entries: list[dict[str, Any]] = payload["data"]["reviewHistory"]["entries"]
        return entries

    approved, assigned = await history(env.accounting.headers)
    assert (approved["action"], approved["version"]) == ("approve", 3)
    assert approved["actorName"] and approved["at"]
    assert {"path": "invoice.totalGross", "before": "246.00", "after": "248.00"} in approved[
        "changes"
    ]
    assert (assigned["action"], assigned["version"]) == ("assign", 2)
    assert {"path": "dueOn", "before": None, "after": "2026-12-10"} in assigned["changes"]
    assert await history(env.accounting.headers, before=3) == [assigned]
    assert await history(env.accounting.headers, before=0) == []
    assert await history(env.trainee.headers) == []


async def test_validate_compares_a_new_account_with_human_approvals(env: RestEnv) -> None:
    current_account = "61109010140000071219812874"
    previous_account = "62248980712084818733301700"
    previous = invoice(
        number="FV/PREVIOUS", payment={"bank_account": previous_account, "form": "6"}
    )
    await env.add_document(status=DocumentStatus.APPROVED, final=previous)
    document_id = await env.add_document()

    async def warnings(account: str) -> list[dict[str, Any]]:
        proposed = invoice(payment={"bank_account": account, "form": "6"})
        response = await env.http.post(
            url(document_id, "validate"),
            json={"data": invoice_input(proposed)},
            headers=env.accounting.headers,
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        findings = [
            finding for finding in payload["findings"] if finding["code"] == "new_bank_account"
        ]
        account_state = next(
            entry for entry in payload["fieldStates"] if entry["path"] == "payment.bankAccount"
        )
        assert account_state["state"] == ("rule_failed" if findings else "confirmed")
        assert account_state["rule"] == ("new_bank_account" if findings else None)
        return findings

    [first] = await warnings(previous_account)
    assert first["params"] == {"account": previous_account, "known_accounts": ""}
    reviewed = await env.add_document(extracted=previous)
    approval = await env.http.post(url(reviewed, "approve"), headers=env.accounting.headers)
    assert approval.status_code == 200, approval.text
    [different] = await warnings(current_account)
    assert different["params"] == {"account": current_account, "known_accounts": previous_account}
    assert await warnings(previous_account) == []


# ------------------------------------------------------------------------- approve


async def test_approve_without_data_keeps_the_extracted_invoice(env: RestEnv) -> None:
    document_id = await env.add_document(version=3)

    response = await env.http.post(
        url(document_id, "approve"), json={"version": 3}, headers=env.accounting.headers
    )

    assert response.status_code == 200
    body = response.json()
    assert set(body) == ACTION_RESULT_KEYS
    assert body == {
        "id": str(document_id),
        "status": "APPROVED",
        "version": 4,
        "department": "accounting",
        "resumedStage": None,
    }
    document = await env.document(document_id)
    assert document.status is DocumentStatus.APPROVED
    assert document.final == VALID_INVOICE
    assert document.reviewer_id == env.accounting.id
    assert document.reviewed_at is not None
    assert await env.findings(document_id, FindingTarget.FINAL) == []
    [event] = await events(env)
    assert (event.status, event.version, event.department) == (
        DocumentStatus.APPROVED,
        4,
        Department.ACCOUNTING,
    )
    assert event.previous_department == "accounting"
    [export] = await stage_messages(env)
    assert (export.document_id, export.stage, export.version) == (document_id, Stage.EXPORT, 4)
    async with env.factory() as session:
        delivery = await session.scalar(select(Export).where(Export.document_id == document_id))
        assert delivery is not None and delivery.status is ExportStatus.PENDING


@pytest.mark.parametrize(
    ("extension", "media_type"), [("csv", "text/csv"), ("xml", "application/xml")]
)
async def test_invoice_export_download_checks_department_and_dates(
    env: RestEnv, extension: str, media_type: str
) -> None:
    included = await env.add_document(status=DocumentStatus.APPROVED, final=invoice())
    excluded = await env.add_document()
    endpoint = f"/api/exports/invoices.{extension}"
    query = {"from": "2026-11-25", "to": "2026-11-25"}
    assert (await env.http.get(endpoint, params=query)).status_code == 401
    forbidden = await env.http.get(endpoint, params=query, headers=env.trainee.headers)
    assert (forbidden.status_code, forbidden.json()["code"]) == (403, "forbidden")
    response = await env.http.get(endpoint, params=query, headers=env.accounting.headers)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith(media_type)
    assert f"invoices-2026-11-25-2026-11-25.{extension}" in response.headers["content-disposition"]
    assert str(included) in response.text and str(excluded) not in response.text
    invalid = await env.http.get(
        endpoint, params=query | {"to": "2026-11-24"}, headers=env.accounting.headers
    )
    assert (invalid.status_code, invalid.json()["code"]) == (422, "invalid_date_range")


async def test_approve_without_a_body_and_without_version(env: RestEnv) -> None:
    document_id = await env.add_document()

    response = await env.http.post(url(document_id, "approve"), headers=env.admin.headers)

    assert response.status_code == 200
    assert response.json()["status"] == "APPROVED"


async def test_approve_with_corrections_stores_final_findings(env: RestEnv) -> None:
    document_id = await env.add_document(extracted=invoice(total_gross="999.00"))
    corrected = invoice_input(invoice(total_gross="246.00", place_of_issue="Łódź"))

    response = await env.http.post(
        url(document_id, "approve"),
        json={"version": 1, "data": corrected},
        headers=env.accounting.headers,
    )

    assert response.status_code == 200, response.text
    document = await env.document(document_id)
    assert document.final is not None
    assert document.final["total_gross"] == "246.00"
    assert document.final["place_of_issue"] == "Łódź"
    assert document.extracted is not None
    assert document.extracted["total_gross"] == "999.00"  # the pipeline's data stays
    rows = await env.findings(document_id, FindingTarget.FINAL)
    assert rows and all(row.stage is Stage.VALIDATE for row in rows)
    assert all(row.passed for row in rows)
    states = {row.field: row.field_state for row in rows if row.code == "field_state"}
    assert states["total_gross"] is FieldState.CONFIRMED
    assert states["place_of_issue"] is FieldState.CONFIRMED
    assert "payment.bank_account" not in states  # null leaves have no state


async def test_approve_is_allowed_despite_failed_rules(env: RestEnv) -> None:
    document_id = await env.add_document()
    wrong = invoice_input(invoice(total_gross="250.00"))

    response = await env.http.post(
        url(document_id, "approve"), json={"data": wrong}, headers=env.admin.headers
    )

    assert response.status_code == 200
    rows = await env.findings(document_id, FindingTarget.FINAL)
    failed = [row for row in rows if not row.passed and row.code != "field_state"]
    assert [(row.code, row.kind, row.field) for row in failed] == [
        ("totals", "gross_mismatch", "total_gross")
    ]
    [state] = [row for row in rows if row.field == "total_gross" and row.code == "field_state"]
    assert state.field_state is FieldState.RULE_FAILED
    assert state.params == {"basis": "rule", "rule": "totals"}


async def test_approve_again_with_data_replaces_old_final_findings(env: RestEnv) -> None:
    document_id = await env.add_document()
    await env.add_findings(
        document_id, {"code": "totals", "field": "total_gross"}, target=FindingTarget.FINAL
    )
    await env.add_findings(
        document_id, {"code": "totals", "field": "total_gross"}, target=FindingTarget.EXTRACTED
    )

    response = await env.http.post(
        url(document_id, "approve"), json={"data": invoice_input()}, headers=env.admin.headers
    )

    assert response.status_code == 200
    final_rows = await env.findings(document_id, FindingTarget.FINAL)
    assert all(row.passed for row in final_rows)
    assert len(await env.findings(document_id, FindingTarget.EXTRACTED)) == 1  # untouched


async def test_approve_other_known_type_without_data(env: RestEnv) -> None:
    document_id = await env.add_document(
        doc_type=DocType.TRAINEE_REQUEST, department=Department.TRAINEE_OFFICE, extracted=None
    )

    response = await env.http.post(url(document_id, "approve"), headers=env.trainee.headers)

    assert response.status_code == 200
    document = await env.document(document_id)
    assert (document.status, document.final) == (DocumentStatus.APPROVED, None)


async def test_approve_with_data_for_another_type_is_not_supported(env: RestEnv) -> None:
    document_id = await env.add_document(
        doc_type=DocType.CUSTOMER_EMAIL, department=Department.CUSTOMER_SERVICE, extracted=None
    )

    response = await env.http.post(
        url(document_id, "approve"), json={"data": invoice_input()}, headers=env.admin.headers
    )

    assert response.status_code == 422
    assert response.json() == {"code": "document_data_not_supported"}


async def test_approve_invoice_without_data_needs_extracted_data(env: RestEnv) -> None:
    document_id = await env.add_document(extracted=None)

    response = await env.http.post(url(document_id, "approve"), headers=env.admin.headers)

    assert response.status_code == 422
    assert response.json() == {"code": "document_data_required"}
    assert (await env.document(document_id)).status is DocumentStatus.NEEDS_REVIEW
    assert await env.outbox() == []


async def test_approve_typed_in_data_when_nothing_was_extracted(env: RestEnv) -> None:
    document_id = await env.add_document(extracted=None)

    response = await env.http.post(
        url(document_id, "approve"), json={"data": invoice_input()}, headers=env.admin.headers
    )

    assert response.status_code == 200
    assert (await env.document(document_id)).final == VALID_INVOICE


async def test_approve_unknown_type_needs_reclassification(env: RestEnv) -> None:
    document_id = await env.add_document(doc_type=DocType.UNKNOWN, department=None)

    response = await env.http.post(url(document_id, "approve"), headers=env.admin.headers)

    assert response.status_code == 409
    assert response.json() == {"code": "document_type_required"}


@pytest.mark.parametrize("status", [DocumentStatus.APPROVED, DocumentStatus.FAILED])
async def test_approve_outside_needs_review(env: RestEnv, status: DocumentStatus) -> None:
    extra: dict[str, Any] = (
        {"failed_stage": Stage.EXTRACT} if status is DocumentStatus.FAILED else {}
    )
    document_id = await env.add_document(status=status, **extra)

    response = await env.http.post(url(document_id, "approve"), headers=env.admin.headers)

    assert response.status_code == 409
    assert response.json() == {"code": "document_not_reviewable", "details": {"status": status}}


async def test_approve_with_a_stale_version_is_a_conflict(env: RestEnv) -> None:
    document_id = await env.add_document(version=5)

    response = await env.http.post(
        url(document_id, "approve"), json={"version": 4}, headers=env.admin.headers
    )

    assert response.status_code == 409
    assert response.json() == {
        "code": "document_version_conflict",
        "details": {"status": "NEEDS_REVIEW", "version": 5},
    }
    document = await env.document(document_id)
    assert (document.status, document.version) == (DocumentStatus.NEEDS_REVIEW, 5)
    assert await env.outbox() == []


async def test_approve_invalid_data_lists_errors_relative_to_data(env: RestEnv) -> None:
    document_id = await env.add_document()
    data = invoice_input()
    data["lines"][0]["netValue"] = "12.345"
    data["seller"]["nip"] = "123"
    del data["number"]
    data["unexpected"] = True

    response = await env.http.post(
        url(document_id, "approve"), json={"data": data}, headers=env.admin.headers
    )

    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "invalid_document_data"
    errors = {(error["path"], error["type"]) for error in body["details"]["errors"]}
    assert ("number", "missing") in errors
    assert ("seller.nip", "string_pattern_mismatch") in errors
    assert ("lines[0].netValue", "value_error") in errors
    assert ("unexpected", "extra_forbidden") in errors
    assert (await env.document(document_id)).status is DocumentStatus.NEEDS_REVIEW


async def test_approve_refuses_snake_case_keys_in_data(env: RestEnv) -> None:
    document_id = await env.add_document()
    data = invoice_input()
    data["total_net"] = data.pop("totalNet")

    response = await env.http.post(
        url(document_id, "approve"), json={"data": data}, headers=env.admin.headers
    )

    assert response.status_code == 422
    assert response.json()["code"] == "invalid_document_data"


async def test_approve_malformed_body_is_invalid_request(env: RestEnv) -> None:
    document_id = await env.add_document()

    unknown = await env.http.post(
        url(document_id, "approve"), json={"note": "x"}, headers=env.admin.headers
    )
    bad_version = await env.http.post(
        url(document_id, "approve"), json={"version": 0}, headers=env.admin.headers
    )

    assert unknown.status_code == 422
    assert unknown.json()["code"] == "invalid_request"
    assert bad_version.status_code == 422
    assert bad_version.json()["details"]["errors"] == [
        {"path": "version", "type": "greater_than_equal"}
    ]


# ------------------------------------------------------------------------ validate


async def test_validate_answers_rule_results_without_saving(env: RestEnv) -> None:
    document_id = await env.add_document(version=2)
    data = invoice_input(invoice(total_gross="250.00"))

    response = await env.http.post(
        url(document_id, "validate"), json={"data": data}, headers=env.accounting.headers
    )

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"findings", "fieldStates"}
    failed = [finding for finding in body["findings"] if not finding["passed"]]
    assert failed == [
        {
            "code": "totals",
            "kind": "gross_mismatch",
            "field": "totalGross",
            "passed": False,
            "params": {"value": "250.00", "expected": "246.00"},
            "stage": "validate",
        }
    ]
    passed = [finding for finding in body["findings"] if finding["passed"]]
    assert passed and all(
        finding["kind"] is None and finding["field"] is None and finding["params"] == {}
        for finding in passed
    )
    assert "totals" not in {finding["code"] for finding in passed}
    states = {state["path"]: state for state in body["fieldStates"]}
    assert states["totalGross"] == {
        "path": "totalGross",
        "state": "rule_failed",
        "basis": "rule",
        "start": None,
        "end": None,
        "rule": "totals",
        "findings": failed,
    }
    assert states["lines[0].netValue"]["state"] == "confirmed"
    assert states["lines[0].netValue"]["basis"] is None
    assert states["lines[0].netValue"]["findings"] == []
    assert "paymentDate" not in str(states)  # null leaves have no entry
    document = await env.document(document_id)
    assert (document.version, document.status) == (2, DocumentStatus.NEEDS_REVIEW)
    assert await env.findings(document_id) == []
    assert await env.outbox() == []


async def test_validate_reports_a_duplicate_of_another_invoice(env: RestEnv) -> None:
    earlier = await env.add_document(status=DocumentStatus.APPROVED, final=VALID_INVOICE)
    await env.add_document(status=DocumentStatus.REJECTED, extracted=VALID_INVOICE)
    document_id = await env.add_document(extracted=invoice(number="OTHER/1"))

    response = await env.http.post(
        url(document_id, "validate"), json={"data": invoice_input()}, headers=env.admin.headers
    )

    assert response.status_code == 200
    [duplicate] = [f for f in response.json()["findings"] if f["code"] == "duplicate"]
    assert duplicate["passed"] is False
    assert duplicate["field"] == "number"
    assert duplicate["params"] == {
        "number": "FV/1/2026",
        "seller_nip": SELLER_NIP,
        "document_ids": str(earlier),
    }


async def test_validate_needs_data(env: RestEnv) -> None:
    document_id = await env.add_document()

    response = await env.http.post(url(document_id, "validate"), json={}, headers=env.admin.headers)

    assert response.status_code == 422
    assert response.json() == {
        "code": "invalid_request",
        "details": {"errors": [{"path": "data", "type": "missing"}]},
    }


async def test_validate_status_and_type_checks(env: RestEnv) -> None:
    approved = await env.add_document(status=DocumentStatus.APPROVED)
    unknown = await env.add_document(doc_type=DocType.UNKNOWN, department=None)
    email = await env.add_document(
        doc_type=DocType.CUSTOMER_EMAIL, department=Department.CUSTOMER_SERVICE
    )
    body = {"data": invoice_input()}

    not_reviewable = await env.http.post(
        url(approved, "validate"), json=body, headers=env.admin.headers
    )
    type_required = await env.http.post(
        url(unknown, "validate"), json=body, headers=env.admin.headers
    )
    not_supported = await env.http.post(
        url(email, "validate"), json=body, headers=env.admin.headers
    )

    assert not_reviewable.status_code == 409
    assert not_reviewable.json() == {
        "code": "document_not_reviewable",
        "details": {"status": "APPROVED"},
    }
    assert (type_required.status_code, type_required.json()) == (
        409,
        {"code": "document_type_required"},
    )
    assert (not_supported.status_code, not_supported.json()) == (
        422,
        {"code": "document_data_not_supported"},
    )


async def test_validate_invalid_data(env: RestEnv) -> None:
    document_id = await env.add_document()
    data = invoice_input()
    data["lines"] = []

    response = await env.http.post(
        url(document_id, "validate"), json={"data": data}, headers=env.admin.headers
    )

    assert response.status_code == 422
    assert response.json() == {
        "code": "invalid_document_data",
        "details": {"errors": [{"path": "lines", "type": "too_short"}]},
    }


# -------------------------------------------------------------------------- reject


async def test_reject_from_needs_review_with_a_note(env: RestEnv) -> None:
    document_id = await env.add_document(version=2)

    response = await env.http.post(
        url(document_id, "reject"),
        json={"version": 2, "reason": "other", "note": "  wrong\n  supplier  "},
        headers=env.accounting.headers,
    )

    assert response.status_code == 200
    assert response.json() == {
        "id": str(document_id),
        "status": "REJECTED",
        "version": 3,
        "department": "accounting",
        "resumedStage": None,
    }
    document = await env.document(document_id)
    assert document.rejection_reason == "other"
    assert document.review_note == "wrong supplier"
    assert document.reviewer_id == env.accounting.id
    [event] = await events(env)
    assert (event.status, event.version) == (DocumentStatus.REJECTED, 3)


async def test_reject_a_failed_document_clears_the_failed_stage(env: RestEnv) -> None:
    document_id = await env.add_document(
        status=DocumentStatus.FAILED, failed_stage=Stage.TEXT, last_error_code="corrupt_file"
    )

    response = await env.http.post(
        url(document_id, "reject"),
        json={"reason": "illegible", "note": "   "},
        headers=env.admin.headers,
    )

    assert response.status_code == 200
    document = await env.document(document_id)
    assert (document.status, document.failed_stage) == (DocumentStatus.REJECTED, None)
    assert document.review_note is None  # blank means none
    assert document.last_error_code == "corrupt_file"


@pytest.mark.parametrize("note", [None, "", " \t "])
async def test_reject_other_needs_a_note(env: RestEnv, note: str | None) -> None:
    document_id = await env.add_document()
    body: dict[str, Any] = {"reason": "other"}
    if note is not None:
        body["note"] = note

    response = await env.http.post(url(document_id, "reject"), json=body, headers=env.admin.headers)

    assert response.status_code == 422
    assert response.json() == {"code": "note_required"}


async def test_reject_body_checks(env: RestEnv) -> None:
    document_id = await env.add_document()

    no_reason = await env.http.post(url(document_id, "reject"), json={}, headers=env.admin.headers)
    bad_reason = await env.http.post(
        url(document_id, "reject"), json={"reason": "boring"}, headers=env.admin.headers
    )
    long_note = await env.http.post(
        url(document_id, "reject"),
        json={"reason": "duplicate", "note": "x" * 2001},
        headers=env.admin.headers,
    )

    assert [r.status_code for r in (no_reason, bad_reason, long_note)] == [422, 422, 422]
    assert all(r.json()["code"] == "invalid_request" for r in (no_reason, bad_reason, long_note))


@pytest.mark.parametrize(
    "status", [DocumentStatus.APPROVED, DocumentStatus.REJECTED, DocumentStatus.RECEIVED]
)
async def test_reject_other_statuses(env: RestEnv, status: DocumentStatus) -> None:
    document_id = await env.add_document(status=status)

    response = await env.http.post(
        url(document_id, "reject"), json={"reason": "duplicate"}, headers=env.admin.headers
    )

    assert response.status_code == 409
    assert response.json() == {"code": "document_not_rejectable", "details": {"status": status}}


async def test_reject_with_a_stale_version(env: RestEnv) -> None:
    document_id = await env.add_document(version=7)

    response = await env.http.post(
        url(document_id, "reject"),
        json={"reason": "duplicate", "version": 1},
        headers=env.admin.headers,
    )

    assert response.status_code == 409
    assert response.json()["details"] == {"status": "NEEDS_REVIEW", "version": 7}


# --------------------------------------------------------------------------- retry


async def test_retry_a_failed_document(env: RestEnv) -> None:
    document_id = await env.add_document(
        status=DocumentStatus.FAILED, failed_stage=Stage.EXTRACT, version=4
    )

    response = await env.http.post(
        url(document_id, "retry"), json={"version": 4}, headers=env.accounting.headers
    )

    assert response.status_code == 202
    assert response.json() == {
        "id": str(document_id),
        "status": "CLASSIFIED",
        "version": 5,
        "department": "accounting",
        "resumedStage": "extract",
    }
    [message] = await stage_messages(env)
    assert (message.stage, message.attempt, message.version) == (Stage.EXTRACT, 1, 5)
    [event] = await events(env)
    assert (event.status, event.version, event.previous_department) == (
        DocumentStatus.CLASSIFIED,
        5,
        "accounting",
    )


async def test_retry_without_body(env: RestEnv) -> None:
    document_id = await env.add_document(status=DocumentStatus.FAILED, failed_stage=Stage.TEXT)

    response = await env.http.post(url(document_id, "retry"), headers=env.admin.headers)

    assert response.status_code == 202
    assert response.json()["resumedStage"] == "text"
    assert response.json()["status"] == "RECEIVED"


async def test_admin_retries_a_stuck_document(env: RestEnv) -> None:
    document_id = await env.add_document(status=DocumentStatus.TEXT_READY, version=2)
    await env.age(document_id, minutes=16)

    response = await env.http.post(url(document_id, "retry"), headers=env.admin.headers)

    assert response.status_code == 202
    assert response.json() == {
        "id": str(document_id),
        "status": "TEXT_READY",
        "version": 3,
        "department": "accounting",
        "resumedStage": "classify",
    }
    document = await env.document(document_id)
    assert document.status is DocumentStatus.TEXT_READY
    [message] = await stage_messages(env)
    assert (message.stage, message.version) == (Stage.CLASSIFY, 3)
    [event] = await events(env)
    assert (event.status, event.version) == (DocumentStatus.TEXT_READY, 3)

    again = await env.http.post(url(document_id, "retry"), headers=env.admin.headers)
    assert again.status_code == 409  # `updatedAt` is now: not stuck for 15 minutes
    assert again.json() == {"code": "document_not_stuck", "details": {"status": "TEXT_READY"}}


async def test_retry_processing_documents_that_are_not_stuck(env: RestEnv) -> None:
    young = await env.add_document(status=DocumentStatus.EXTRACTED)
    old = await env.add_document(status=DocumentStatus.RECEIVED, department=Department.ACCOUNTING)
    await env.age(old, minutes=30)
    await env.age(young, minutes=14)

    by_admin = await env.http.post(url(young, "retry"), headers=env.admin.headers)
    by_reviewer = await env.http.post(url(old, "retry"), headers=env.accounting.headers)

    assert by_admin.status_code == 409
    assert by_admin.json() == {"code": "document_not_stuck", "details": {"status": "EXTRACTED"}}
    assert by_reviewer.status_code == 409
    assert by_reviewer.json() == {"code": "document_not_stuck", "details": {"status": "RECEIVED"}}
    assert await env.outbox() == []


@pytest.mark.parametrize(
    "status", [DocumentStatus.NEEDS_REVIEW, DocumentStatus.APPROVED, DocumentStatus.REJECTED]
)
async def test_retry_other_statuses(env: RestEnv, status: DocumentStatus) -> None:
    document_id = await env.add_document(status=status)
    await env.age(document_id, minutes=60)

    response = await env.http.post(url(document_id, "retry"), headers=env.admin.headers)

    assert response.status_code == 409
    assert response.json() == {"code": "document_not_retryable", "details": {"status": status}}


async def test_retry_with_a_stale_version(env: RestEnv) -> None:
    document_id = await env.add_document(
        status=DocumentStatus.FAILED, failed_stage=Stage.TEXT, version=3
    )

    response = await env.http.post(
        url(document_id, "retry"), json={"version": 2}, headers=env.admin.headers
    )

    assert response.status_code == 409
    assert response.json() == {
        "code": "document_version_conflict",
        "details": {"status": "FAILED", "version": 3},
    }


# ---------------------------------------------------------------------- reclassify


async def test_reclassify_moves_the_document_and_resumes_extraction(env: RestEnv) -> None:
    document_id = await env.add_document(doc_type=DocType.UNKNOWN, department=None, version=2)
    await env.add_findings(
        document_id,
        {"code": "unknown_doc_type", "stage": Stage.CLASSIFY},
        target=FindingTarget.EXTRACTED,
    )

    response = await env.http.post(
        url(document_id, "reclassify"),
        json={"version": 2, "docType": "trainee_request"},
        headers=env.admin.headers,
    )

    assert response.status_code == 202
    assert response.json() == {
        "id": str(document_id),
        "status": "CLASSIFIED",
        "version": 3,
        "department": "trainee_office",
        "resumedStage": "extract",
    }
    document = await env.document(document_id)
    assert (document.doc_type, document.department, document.extracted) == (
        DocType.TRAINEE_REQUEST,
        Department.TRAINEE_OFFICE,
        None,
    )
    assert await env.findings(document_id) == []
    [event] = await events(env)
    assert (event.department, event.previous_department, event.version) == (
        Department.TRAINEE_OFFICE,
        None,
        3,
    )
    [message] = await stage_messages(env)
    assert (message.stage, message.version) == (Stage.EXTRACT, 3)


async def test_reclassify_refuses_unknown_and_other_statuses(env: RestEnv) -> None:
    document_id = await env.add_document()
    failed = await env.add_document(status=DocumentStatus.FAILED, failed_stage=Stage.TEXT)

    unknown = await env.http.post(
        url(document_id, "reclassify"), json={"docType": "unknown"}, headers=env.admin.headers
    )
    missing = await env.http.post(
        url(document_id, "reclassify"), json={}, headers=env.admin.headers
    )
    wrong_status = await env.http.post(
        url(failed, "reclassify"), json={"docType": "invoice"}, headers=env.admin.headers
    )

    assert (unknown.status_code, unknown.json()["code"]) == (422, "invalid_request")
    assert unknown.json()["details"]["errors"][0]["path"] == "docType"
    assert (missing.status_code, missing.json()["code"]) == (422, "invalid_request")
    assert wrong_status.status_code == 409
    assert wrong_status.json() == {
        "code": "document_not_reclassifiable",
        "details": {"status": "FAILED"},
    }


async def test_reclassify_with_a_stale_version(env: RestEnv) -> None:
    document_id = await env.add_document(version=2)

    response = await env.http.post(
        url(document_id, "reclassify"),
        json={"version": 1, "docType": "invoice"},
        headers=env.admin.headers,
    )

    assert response.status_code == 409
    assert response.json()["code"] == "document_version_conflict"


# --------------------------------------------------------------------------- scope


ACTIONS: list[tuple[str, dict[str, Any] | None]] = [
    ("approve", None),
    ("validate", {"data": invoice_input()}),
    ("reject", {"reason": "duplicate"}),
    ("retry", None),
    ("reclassify", {"docType": "invoice"}),
]


@pytest.mark.parametrize(("action", "body"), ACTIONS)
async def test_outside_the_scope_is_not_found(
    env: RestEnv, action: str, body: dict[str, Any] | None
) -> None:
    other_department = await env.add_document()  # accounting
    seed_unknown = await env.add_document(doc_type=DocType.UNKNOWN, department=None)
    someone_elses = await env.add_document(
        doc_type=DocType.UNKNOWN, department=None, uploaded_by=env.accounting.id
    )

    for document_id in (other_department, seed_unknown, someone_elses):
        response = await env.http.post(
            url(document_id, action), json=body, headers=env.trainee.headers
        )
        assert response.status_code == 404, (action, response.text)
        assert response.json() == {"code": "document_not_found"}
    assert await env.outbox() == []


@pytest.mark.parametrize(("action", "body"), ACTIONS)
async def test_missing_and_malformed_ids_are_not_found(
    env: RestEnv, action: str, body: dict[str, Any] | None
) -> None:
    for document_id in (str(uuid.uuid4()), "not-a-uuid", "123"):
        response = await env.http.post(
            url(document_id, action), json=body, headers=env.admin.headers
        )
        assert response.status_code == 404
        assert response.json() == {"code": "document_not_found"}


async def test_reviewer_acts_on_own_upload_without_department(env: RestEnv) -> None:
    document_id = await env.add_document(
        doc_type=DocType.UNKNOWN, department=None, uploaded_by=env.trainee.id
    )

    response = await env.http.post(
        url(document_id, "reclassify"), json={"docType": "invoice"}, headers=env.trainee.headers
    )

    assert response.status_code == 202
    assert response.json()["department"] == "accounting"  # it now leaves their scope
    after = await env.http.post(
        url(document_id, "reject"), json={"reason": "duplicate"}, headers=env.trainee.headers
    )
    assert after.status_code == 404


@pytest.mark.parametrize(("action", "body"), ACTIONS)
async def test_actions_need_authentication(
    env: RestEnv, action: str, body: dict[str, Any] | None
) -> None:
    document_id = await env.add_document()

    response = await env.http.post(url(document_id, action), json=body)

    assert response.status_code == 401
    assert response.json() == {"code": "not_authenticated"}


async def test_cookie_session_works_with_an_allowed_origin(env: RestEnv) -> None:
    document_id = await env.add_document()

    async with env.cookie_client(env.accounting) as client:
        response = await client.post(url(document_id, "approve"), json={"version": 1})
        foreign = await client.post(
            url(document_id, "reject"),
            json={"reason": "duplicate"},
            headers={"Origin": "http://evil.example"},
        )

    assert response.status_code == 200
    assert foreign.status_code == 403
    assert foreign.json() == {"code": "origin_not_allowed"}


async def test_concurrent_approvals_one_wins(env: RestEnv) -> None:
    import asyncio

    document_id = await env.add_document(version=1)

    responses = await asyncio.gather(
        *(
            env.http.post(
                url(document_id, "approve"), json={"version": 1}, headers=env.admin.headers
            )
            for _ in range(4)
        )
    )

    codes = sorted(response.status_code for response in responses)
    assert codes == [200, 409, 409, 409]
    assert {response.json()["code"] for response in responses if response.status_code == 409} == {
        "document_version_conflict"
    }
    assert len(await events(env)) == 1
