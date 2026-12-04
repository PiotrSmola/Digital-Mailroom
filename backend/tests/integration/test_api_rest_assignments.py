"""Review assignments over REST and GraphQL, the review journal and the account checks.

`POST /api/documents/{id}/assignment` with its own counter (`assignmentVersion`), the
rules of who may assign whom, assignments gating the decisions
(`review_assigned_elsewhere`), the journal (`reviewHistory`), the supplier-account
findings of `POST /validate` and `POST /approve`, and the recovery of a refused export.
"""

import random
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select, update
from test_api_rest_support import (
    SELLER_NIP,
    ApiUser,
    RestEnv,
    invoice,
    invoice_input,
    rest_env,
)

from digital_mailroom.config import Settings
from digital_mailroom.db.models import (
    Department,
    Document,
    Export,
    ExportStatus,
    ReviewChange,
    User,
    UserRole,
)
from digital_mailroom.domain.document import FindingTarget
from digital_mailroom.domain.rules.nip import generate_nip
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.messaging.messages import DocumentEvent
from digital_mailroom.messaging.topology import EVENTS_EXCHANGE
from digital_mailroom.review.assignments import review_today

PREVIOUS_ACCOUNT = "62248980712084818733301700"
CURRENT_ACCOUNT = "61109010140000071219812874"
PREVIOUS_PAYMENT = {"bank_account": PREVIOUS_ACCOUNT, "form": "6"}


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


async def journal_size(env: RestEnv, document_id: uuid.UUID) -> int:
    async with env.factory() as session:
        count = await session.scalar(
            select(func.count())
            .select_from(ReviewChange)
            .where(ReviewChange.document_id == document_id)
        )
        return int(count or 0)


async def graphql(env: RestEnv, user: ApiUser, query: str, **variables: Any) -> dict[str, Any]:
    response = await env.http.post(
        "/graphql", json={"query": query, "variables": variables}, headers=user.headers
    )
    payload = response.json()
    assert "errors" not in payload, payload
    data: dict[str, Any] = payload["data"]
    return data


async def actions_of(env: RestEnv, user: ApiUser, document_id: uuid.UUID) -> list[str]:
    data = await graphql(
        env,
        user,
        "query Actions($id: ID!) { document(id: $id) { availableActions } }",
        id=str(document_id),
    )
    actions: list[str] = data["document"]["availableActions"]
    return actions


async def assign(
    env: RestEnv,
    user: ApiUser,
    document_id: uuid.UUID,
    assignee: ApiUser | None,
    *,
    assignment_version: int = 1,
    due_on: str | None = None,
) -> Any:
    return await env.http.post(
        url(document_id, "assignment"),
        json={
            "assignmentVersion": assignment_version,
            "assigneeId": str(assignee.id) if assignee is not None else None,
            "dueOn": due_on,
        },
        headers=user.headers,
    )


# ------------------------------------------------------------------- the assignment


async def test_review_assignment_is_visible_in_the_active_queues(env: RestEnv) -> None:
    today = review_today()
    deadline = today - timedelta(days=1)
    document_id = await env.add_document()
    due_today = await env.add_document(review_assignee_id=env.accounting.id, review_due_on=today)
    await env.add_document(
        status=DocumentStatus.APPROVED, review_assignee_id=env.accounting.id, review_due_on=deadline
    )
    refused = await env.add_refused_export(
        review_assignee_id=env.accounting.id, review_due_on=deadline
    )

    response = await assign(
        env, env.admin, document_id, env.accounting, due_on=deadline.isoformat()
    )
    assert response.status_code == 200, response.text
    assert (response.json()["version"], response.json()["assignmentVersion"]) == (1, 2)
    [event] = await events(env)
    assert (event.document_id, event.version, event.assignment_version, event.status) == (
        document_id,
        1,
        2,
        DocumentStatus.NEEDS_REVIEW,
    )

    async def documents(filters: dict[str, bool]) -> dict[str, Any]:
        data = await graphql(
            env,
            env.accounting,
            """
            query Queue($filter: DocumentFilter) {
              documents(filter: $filter) {
                totalCount
                nodes { id reviewAssignment { dueOn overdue assignee { id } } }
              }
            }
            """,
            filter=filters,
        )
        documents: dict[str, Any] = data["documents"]
        return documents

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


async def test_assignment_has_its_own_version_and_keeps_the_document_version(
    env: RestEnv,
) -> None:
    document_id = await env.add_document(version=3)
    before = await env.document(document_id)

    claimed = await assign(env, env.accounting, document_id, env.accounting, due_on="2026-12-10")

    assert claimed.status_code == 200, claimed.text
    assert claimed.json() == {
        "id": str(document_id),
        "status": "NEEDS_REVIEW",
        "version": 3,
        "assignmentVersion": 2,
        "department": "accounting",
        "resumedStage": None,
    }
    after = await env.document(document_id)
    assert (after.version, after.assignment_version) == (3, 2)
    assert after.updated_at == before.updated_at
    data = await graphql(
        env,
        env.accounting,
        "query V($id: ID!) { document(id: $id) { version assignmentVersion } }",
        id=str(document_id),
    )
    assert data["document"] == {"version": 3, "assignmentVersion": 2}

    stale = await assign(env, env.admin, document_id, env.admin)
    assert stale.status_code == 409
    assert stale.json() == {
        "code": "assignment_version_conflict",
        "details": {"assignmentVersion": 2},
    }
    # A decision taken on the version shown before the assignment still goes through.
    approved = await env.http.post(
        url(document_id, "approve"), json={"version": 3}, headers=env.accounting.headers
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["assignmentVersion"] == 2


async def test_a_repeated_assignment_writes_nothing(env: RestEnv) -> None:
    document_id = await env.add_document()
    first = await assign(env, env.admin, document_id, env.accounting, due_on="2026-12-10")
    assert first.status_code == 200, first.text
    before = await env.document(document_id)
    outbox = len(await env.outbox())

    again = await assign(
        env, env.admin, document_id, env.accounting, assignment_version=2, due_on="2026-12-10"
    )

    assert again.status_code == 200, again.text
    assert (again.json()["version"], again.json()["assignmentVersion"]) == (1, 2)
    after = await env.document(document_id)
    assert (after.assignment_version, after.updated_at) == (2, before.updated_at)
    assert len(await env.outbox()) == outbox
    assert await journal_size(env, document_id) == 1


async def test_assignment_permissions_and_reclassification(env: RestEnv) -> None:
    document_id = await env.add_document()
    endpoint = url(document_id, "assignment")
    payload = {"assignmentVersion": 1, "assigneeId": str(env.accounting.id), "dueOn": "2026-12-01"}

    hidden = await env.http.post(endpoint, json=payload, headers=env.trainee.headers)
    assert hidden.status_code == 404
    for bad_body in (
        {"dueOn": 0},
        {"dueOn": "2026-12-01T00:00:00"},
        {"assignmentVersion": True},
        {"version": 1},
    ):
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
    reassign = await env.http.post(
        endpoint,
        json={**payload, "assignmentVersion": 2, "assigneeId": str(env.admin.id)},
        headers=env.admin.headers,
    )
    assert reassign.status_code == 200
    blocked = await env.http.post(
        endpoint, json={**payload, "assignmentVersion": 3}, headers=env.accounting.headers
    )
    assert (blocked.status_code, blocked.json()["code"]) == (403, "forbidden")
    reclassified = await env.http.post(
        url(document_id, "reclassify"),
        json={"version": 1, "docType": "trainee_request"},
        headers=env.admin.headers,
    )
    assert reclassified.status_code == 202, reclassified.text
    assert reclassified.json()["assignmentVersion"] == 4
    document = await env.document(document_id)
    assert document.department is Department.TRAINEE_OFFICE
    # Moving to another department clears the assignee and the due date.
    assert (document.review_assignee_id, document.review_due_on) == (None, None)
    assert document.assignment_version == 4
    event = (await events(env))[-1]
    assert (event.version, event.assignment_version) == (2, 4)


async def test_reclassifying_within_the_department_keeps_the_assignment(env: RestEnv) -> None:
    document_id = await env.add_document(
        review_assignee_id=env.accounting.id, review_due_on=review_today()
    )
    reclassified = await env.http.post(
        url(document_id, "reclassify"),
        json={"version": 1, "docType": "invoice"},
        headers=env.accounting.headers,
    )
    assert reclassified.status_code == 202, reclassified.text
    document = await env.document(document_id)
    assert document.review_assignee_id == env.accounting.id
    assert document.review_due_on == review_today()
    assert document.assignment_version == 1


async def test_a_reviewer_assigns_only_themselves(env: RestEnv) -> None:
    colleague = await env.add_user(UserRole.REVIEWER, Department.ACCOUNTING)
    document_id = await env.add_document()

    # Someone else onto an unassigned review.
    other = await assign(env, env.accounting, document_id, colleague)
    assert (other.status_code, other.json()["code"]) == (422, "invalid_review_assignee")
    # Only a due date on an unassigned review.
    due_only = await assign(env, env.accounting, document_id, None, due_on="2026-12-10")
    assert (due_only.status_code, due_only.json()["code"]) == (403, "forbidden")
    assert (await env.document(document_id)).assignment_version == 1

    claimed = await assign(env, env.accounting, document_id, env.accounting, due_on="2026-12-10")
    assert claimed.status_code == 200, claimed.text
    # Another reviewer cannot take it over or release it.
    taken = await assign(env, colleague, document_id, colleague, assignment_version=2)
    assert (taken.status_code, taken.json()["code"]) == (403, "forbidden")
    # Its assignee releases it (assignee and due date cleared).
    released = await assign(env, env.accounting, document_id, None, assignment_version=2)
    assert released.status_code == 200, released.text
    document = await env.document(document_id)
    assert (document.review_assignee_id, document.review_due_on) == (None, None)
    assert document.assignment_version == 3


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
    data = await graphql(
        env,
        env.trainee,
        """
        query Task($id: ID!) {
          document(id: $id) {
            availableActions
            reviewAssignment { assignee { id } assigneeOptions { id } }
          }
        }
        """,
        id=str(document_id),
    )
    # The former assignee no longer counts: the review is open to the new reviewer.
    assert data["document"]["reviewAssignment"] == {
        "assignee": None,
        "assigneeOptions": [{"id": str(env.trainee.id)}],
    }
    assert "approve" in data["document"]["availableActions"]
    claimed = await assign(env, env.trainee, document_id, env.trainee)
    assert claimed.status_code == 200, claimed.text


# ------------------------------------------------------------ assignments gate actions


async def test_a_review_assigned_to_another_reviewer_offers_them_no_action(
    env: RestEnv,
) -> None:
    colleague = await env.add_user(UserRole.REVIEWER, Department.ACCOUNTING)
    document_id = await env.add_document(review_assignee_id=env.accounting.id)
    full = ["approve", "approve_with_corrections", "reject", "reclassify"]

    assert await actions_of(env, colleague, document_id) == []
    assert await actions_of(env, env.accounting, document_id) == full
    assert await actions_of(env, env.admin, document_id) == full
    for action, body in (
        ("approve", {"version": 1}),
        ("reject", {"version": 1, "reason": "duplicate"}),
        ("reclassify", {"version": 1, "docType": "trainee_request"}),
        ("retry", {"version": 1}),
    ):
        refused = await env.http.post(
            url(document_id, action), json=body, headers=colleague.headers
        )
        assert (refused.status_code, refused.json()) == (
            403,
            {"code": "review_assigned_elsewhere"},
        ), action
    # Validation writes nothing and is not gated.
    checked = await env.http.post(
        url(document_id, "validate"), json={"data": invoice_input()}, headers=colleague.headers
    )
    assert checked.status_code == 200, checked.text
    assert await env.outbox() == []
    assert (await env.document(document_id)).version == 1

    # The assignee acts.
    rejected = await env.http.post(
        url(document_id, "reject"),
        json={"version": 1, "reason": "duplicate"},
        headers=env.accounting.headers,
    )
    assert rejected.status_code == 200, rejected.text


async def test_an_admin_acts_on_a_review_assigned_to_someone_else(env: RestEnv) -> None:
    document_id = await env.add_document(review_assignee_id=env.accounting.id)
    approved = await env.http.post(
        url(document_id, "approve"), json={"version": 1}, headers=env.admin.headers
    )
    assert approved.status_code == 200, approved.text


async def test_an_unassigned_review_is_open_to_every_reviewer_in_scope(env: RestEnv) -> None:
    colleague = await env.add_user(UserRole.REVIEWER, Department.ACCOUNTING)
    document_id = await env.add_document()
    assert await actions_of(env, colleague, document_id) == [
        "approve",
        "approve_with_corrections",
        "reject",
        "reclassify",
    ]
    approved = await env.http.post(
        url(document_id, "approve"), json={"version": 1}, headers=colleague.headers
    )
    assert approved.status_code == 200, approved.text


async def test_a_refused_export_assigned_elsewhere_cannot_be_retried_by_others(
    env: RestEnv,
) -> None:
    colleague = await env.add_user(UserRole.REVIEWER, Department.ACCOUNTING)
    document_id = await env.add_refused_export(review_assignee_id=env.accounting.id)
    assert await actions_of(env, colleague, document_id) == []
    assert await actions_of(env, env.accounting, document_id) == [
        "approve_with_corrections",
        "reject",
        "retry",
    ]
    refused = await env.http.post(
        url(document_id, "retry"), json={"version": 1}, headers=colleague.headers
    )
    assert (refused.status_code, refused.json()["code"]) == (403, "review_assigned_elsewhere")


async def test_a_finished_review_keeps_its_assignment_without_gating(env: RestEnv) -> None:
    colleague = await env.add_user(UserRole.REVIEWER, Department.ACCOUNTING)
    # Failed at extraction: not a pending review, so the saved assignment gates nothing.
    document_id = await env.add_document(
        status=DocumentStatus.FAILED,
        failed_stage=Stage.EXTRACT,
        review_assignee_id=env.accounting.id,
    )
    assert await actions_of(env, colleague, document_id) == ["reject", "retry"]


# ------------------------------------------------------------------ export recovery


async def test_export_recovery_follows_the_receivers_http_status(env: RestEnv) -> None:
    # The error text of a 422 changed: still a correctable refusal.
    refused = await env.add_refused_export(http_status=422, error="refused (wording changed)")
    # The English text of a 422, but the receiver answered 409: not correctable.
    conflict = await env.add_refused_export(
        http_status=409, error="the receiver refused the invoice: HTTP 422 invalid_payload"
    )
    assert "approve_with_corrections" in await actions_of(env, env.accounting, refused)
    assert "approve_with_corrections" not in await actions_of(env, env.accounting, conflict)
    data = await graphql(
        env, env.accounting, "query { documents { nodes { id reviewAssignment { overdue } } } }"
    )
    pending = {row["id"] for row in data["documents"]["nodes"] if row["reviewAssignment"]}
    assert pending == {str(refused)}


async def test_a_corrected_resubmission_resets_the_export_row(env: RestEnv) -> None:
    document_id = await env.add_refused_export()

    approved = await env.http.post(
        url(document_id, "approve"),
        json={"version": 1, "data": invoice_input(invoice(total_gross="248.00"))},
        headers=env.accounting.headers,
    )

    assert approved.status_code == 200, approved.text
    async with env.factory() as session:
        export = await session.scalar(select(Export).where(Export.document_id == document_id))
    assert export is not None
    assert (export.status, export.http_status, export.last_error_code, export.last_error) == (
        ExportStatus.PENDING,
        None,
        None,
        None,
    )
    assert export.attempts == 1  # the history of attempts stays
    document = await env.document(document_id)
    assert document.status is DocumentStatus.APPROVED and document.export_http_status is None


# ------------------------------------------------------------------------- journal


async def test_review_history_keeps_changes_and_uses_document_scope(env: RestEnv) -> None:
    document_id = await env.add_document()
    assignment = await assign(env, env.admin, document_id, env.accounting, due_on="2026-12-10")
    assert assignment.status_code == 200, assignment.text
    released = await assign(env, env.admin, document_id, None, assignment_version=2)
    assert released.status_code == 200, released.text
    approval = await env.http.post(
        url(document_id, "approve"),
        json={"version": 1, "data": invoice_input(invoice(total_gross="248.00"))},
        headers=env.accounting.headers,
    )
    assert approval.status_code == 200, approval.text

    async def history(user: ApiUser, before: int | None = None) -> dict[str, Any]:
        data = await graphql(
            env,
            user,
            """
            query History($id: ID!, $before: Int) {
              reviewHistory(documentId: $id, beforeSequence: $before) {
                entries { sequence version actorName at action changes { path before after } }
                nextBeforeSequence
              }
            }
            """,
            id=str(document_id),
            before=before,
        )
        page: dict[str, Any] = data["reviewHistory"]
        return page

    page = await history(env.accounting)
    approved, unassigned, assigned = page["entries"]
    assert page["nextBeforeSequence"] is None
    assert (approved["action"], approved["sequence"], approved["version"]) == ("approve", 3, 2)
    assert approved["actorName"] and approved["at"]
    assert {"path": "invoice.totalGross", "before": "246.00", "after": "248.00"} in approved[
        "changes"
    ]
    # Assignments keep the document version; the journal numbers them anyway.
    assert (assigned["action"], assigned["sequence"], assigned["version"]) == ("assign", 1, 1)
    assert sorted(assigned["changes"], key=lambda change: change["path"]) == [
        {"path": "assignee.displayName", "before": None, "after": "reviewer accounting"},
        {"path": "assignee.id", "before": None, "after": str(env.accounting.id)},
        {"path": "dueOn", "before": None, "after": "2026-12-10"},
    ]
    assert (unassigned["action"], unassigned["sequence"], unassigned["version"]) == (
        "assign",
        2,
        1,
    )
    assert {"path": "assignee.id", "before": str(env.accounting.id), "after": None} in unassigned[
        "changes"
    ]
    assert (await history(env.accounting, before=2))["entries"] == [assigned]
    assert (await history(env.accounting, before=1))["entries"] == []
    assert (await history(env.trainee))["entries"] == []


async def test_review_history_tells_apart_assignees_with_the_same_name(env: RestEnv) -> None:
    namesake = await env.add_user(UserRole.REVIEWER, Department.ACCOUNTING)  # same display name
    document_id = await env.add_document()
    assert (await assign(env, env.admin, document_id, env.accounting)).status_code == 200
    moved = await assign(env, env.admin, document_id, namesake, assignment_version=2)
    assert moved.status_code == 200, moved.text

    data = await graphql(
        env,
        env.admin,
        """
        query History($id: ID!) {
          reviewHistory(documentId: $id) { entries { sequence changes { path before after } } }
        }
        """,
        id=str(document_id),
    )
    latest = data["reviewHistory"]["entries"][0]
    assert latest["changes"] == [
        {"path": "assignee.id", "before": str(env.accounting.id), "after": str(namesake.id)}
    ]


async def test_review_history_pages_by_sequence(env: RestEnv) -> None:
    document_id = await env.add_document()
    for index in range(21):
        response = await assign(
            env,
            env.admin,
            document_id,
            env.accounting,
            assignment_version=index + 1,
            due_on=f"2026-12-{index + 1:02d}",
        )
        assert response.status_code == 200, response.text
    query = """
        query History($id: ID!, $before: Int) {
          reviewHistory(documentId: $id, beforeSequence: $before) {
            entries { sequence } nextBeforeSequence
          }
        }
    """
    first = (await graphql(env, env.admin, query, id=str(document_id), before=None))[
        "reviewHistory"
    ]
    assert [entry["sequence"] for entry in first["entries"]] == list(range(21, 1, -1))
    assert first["nextBeforeSequence"] == 2
    second = (await graphql(env, env.admin, query, id=str(document_id), before=2))["reviewHistory"]
    assert second == {"entries": [{"sequence": 1}], "nextBeforeSequence": None}


# --------------------------------------------------------------- supplier accounts


async def test_validate_compares_the_account_with_approved_invoices(env: RestEnv) -> None:
    document_id = await env.add_document()

    async def account_findings(account: str) -> list[dict[str, Any]]:
        proposed = invoice(payment={"bank_account": account, "form": "6"})
        response = await env.http.post(
            url(document_id, "validate"),
            json={"data": invoice_input(proposed)},
            headers=env.accounting.headers,
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        findings = [
            finding
            for finding in payload["findings"]
            if finding["code"] in {"bank_account_changed", "new_supplier_account"}
        ]
        state = next(
            entry for entry in payload["fieldStates"] if entry["path"] == "payment.bankAccount"
        )
        changed = any(finding["code"] == "bank_account_changed" for finding in findings)
        assert state["state"] == ("rule_failed" if changed else "confirmed")
        assert state["rule"] == ("bank_account_changed" if changed else None)
        return findings

    # No approved invoice of the seller yet: informational, passed.
    [first] = await account_findings(PREVIOUS_ACCOUNT)
    assert (first["code"], first["passed"], first["field"]) == (
        "new_supplier_account",
        True,
        "payment.bankAccount",
    )
    assert first["params"] == {"account": PREVIOUS_ACCOUNT}
    # An automatic approval is history too (trust on first use).
    previous = invoice(number="FV/PREVIOUS", payment=PREVIOUS_PAYMENT)
    await env.add_document(status=DocumentStatus.APPROVED, final=previous)
    [changed] = await account_findings(CURRENT_ACCOUNT)
    assert (changed["code"], changed["passed"]) == ("bank_account_changed", False)
    assert changed["params"] == {"account": CURRENT_ACCOUNT, "known_accounts": PREVIOUS_ACCOUNT}
    assert await account_findings(PREVIOUS_ACCOUNT) == []


# A valid NIP of another company.
IMPOSTOR_NIP = generate_nip(random.Random(21))


def supplier(name: str, nip: str, account: str) -> dict[str, Any]:
    data = invoice(
        number=f"FV/{nip}/{account[-4:]}", payment={"bank_account": account, "form": "6"}
    )
    data["seller"] = {**data["seller"], "name": name, "nip": nip}
    return data


async def supplier_findings(env: RestEnv, data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    document_id = await env.add_document()
    response = await env.http.post(
        url(document_id, "validate"),
        json={"data": invoice_input(data)},
        headers=env.accounting.headers,
    )
    assert response.status_code == 200, response.text
    codes = {
        "new_supplier_account",
        "bank_account_changed",
        "bank_account_other_seller",
        "seller_name_other_nip",
    }
    return {item["code"]: item for item in response.json()["findings"] if item["code"] in codes}


async def test_a_known_suppliers_name_under_another_nip_is_flagged(env: RestEnv) -> None:
    await env.add_document(
        status=DocumentStatus.EXPORTED,
        final=supplier("Hurtownia Kowalski Sp. z o.o.", SELLER_NIP, PREVIOUS_ACCOUNT),
    )

    findings = await supplier_findings(
        env,
        supplier(
            "HURTOWNIA  KOWALSKI spółka z ograniczoną odpowiedzialnością",
            IMPOSTOR_NIP,
            CURRENT_ACCOUNT,
        ),
    )

    assert set(findings) == {"new_supplier_account", "seller_name_other_nip"}
    impostor = findings["seller_name_other_nip"]
    assert (impostor["passed"], impostor["field"]) == (False, "seller.nip")
    assert impostor["params"] == {
        "name": "HURTOWNIA KOWALSKI spółka z ograniczoną odpowiedzialnością",
        "known_nips": SELLER_NIP,
    }
    # Another name is no impersonation; the same NIP is the same seller.
    assert "seller_name_other_nip" not in await supplier_findings(
        env, supplier("Hurtownia Nowak Sp. z o.o.", IMPOSTOR_NIP, CURRENT_ACCOUNT)
    )
    assert "seller_name_other_nip" not in await supplier_findings(
        env, supplier("Hurtownia Kowalski sp. z o. o.", SELLER_NIP, PREVIOUS_ACCOUNT)
    )


async def test_an_account_known_under_another_nip_is_flagged(env: RestEnv) -> None:
    await env.add_document(
        status=DocumentStatus.APPROVED,
        final=supplier("Hurtownia Kowalski Sp. z o.o.", SELLER_NIP, PREVIOUS_ACCOUNT),
    )

    findings = await supplier_findings(
        env, supplier("Zupełnie Inna Firma S.A.", IMPOSTOR_NIP, PREVIOUS_ACCOUNT)
    )

    assert set(findings) == {"new_supplier_account", "bank_account_other_seller"}
    shared = findings["bank_account_other_seller"]
    assert (shared["passed"], shared["field"]) == (False, "payment.bankAccount")
    assert shared["params"] == {"account": PREVIOUS_ACCOUNT, "known_nips": SELLER_NIP}


async def test_approve_with_corrections_stores_the_account_finding(env: RestEnv) -> None:
    previous = invoice(
        number="FV/PREVIOUS", payment={"bank_account": PREVIOUS_ACCOUNT, "form": "6"}
    )
    reviewed = await env.add_document(extracted=previous)
    assert (
        await env.http.post(url(reviewed, "approve"), headers=env.accounting.headers)
    ).status_code == 200
    document_id = await env.add_document()
    data = invoice_input(invoice(payment={"bank_account": CURRENT_ACCOUNT, "form": "6"}))

    shown = await env.http.post(
        url(document_id, "validate"), json={"data": data}, headers=env.accounting.headers
    )
    approved = await env.http.post(
        url(document_id, "approve"),
        json={"version": 1, "data": data},
        headers=env.accounting.headers,
    )

    assert approved.status_code == 200, approved.text
    stored = await env.findings(document_id, FindingTarget.FINAL)
    [account] = [row for row in stored if row.code == "bank_account_changed"]
    assert (account.passed, account.field, account.params) == (
        False,
        "payment.bank_account",
        {"account": CURRENT_ACCOUNT, "known_accounts": PREVIOUS_ACCOUNT},
    )
    validated_codes = [finding["code"] for finding in shown.json()["findings"]]
    assert [row.code for row in stored if row.code != "field_state"] == validated_codes


async def test_document_rows_load_the_export_status(env: RestEnv) -> None:
    document_id = await env.add_refused_export(http_status=422)
    async with env.factory() as session:
        document = await session.scalar(select(Document).where(Document.id == document_id))
    assert document is not None and document.export_http_status == 422


async def test_review_assignment_tells_a_pending_review_from_a_saved_assignment(
    env: RestEnv,
) -> None:
    yesterday = review_today() - timedelta(days=1)
    saved: dict[str, Any] = {"review_assignee_id": env.accounting.id, "review_due_on": yesterday}
    pending = await env.add_document(**saved)
    refused = await env.add_refused_export(http_status=422, **saved)
    server_error = await env.add_refused_export(http_status=503, **saved)
    approved = await env.add_document(status=DocumentStatus.APPROVED, **saved)
    data = await graphql(
        env,
        env.accounting,
        "query { documents { nodes { id reviewAssignment { pending overdue assignee { id } } } } }",
    )
    rows = {row["id"]: row["reviewAssignment"] for row in data["documents"]["nodes"]}
    assignee = {"id": str(env.accounting.id)}
    assert rows == {
        str(pending): {"pending": True, "overdue": True, "assignee": assignee},
        str(refused): {"pending": True, "overdue": True, "assignee": assignee},
        str(server_error): {"pending": False, "overdue": False, "assignee": assignee},
        str(approved): {"pending": False, "overdue": False, "assignee": assignee},
    }
