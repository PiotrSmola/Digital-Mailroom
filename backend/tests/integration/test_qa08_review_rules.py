"""Acceptance tests for the review rules of the 08 review round (contract `docs/api` 1.3).

- D1: the supplier-account history decides auto-approval (`new_supplier_account` passes,
  `bank_account_changed` fails); every approved invoice, automatic or by a person, makes
  history (trust on first use); the seller is its NIP;
- D3: an assignment bumps `assignmentVersion` only; a repeated one writes nothing; a stale one
  is a 409 `assignment_version_conflict`;
- D4: a pending review assigned to X refuses the decisions of other reviewers
  (`review_assigned_elsewhere`) and offers them no action;
- D5: reclassifying into another department clears the assignee and the due date;
- the review journal: `sequence` 1..n without gaps, paging, the assignee paths;
- migration 0009: downgrade to 0008 and upgrade again keeps the journal.
"""

import asyncio
import json
import random
import uuid
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import asyncpg
import pytest
from sqlalchemy import select, update
from test_api_rest_support import (
    REFERENCE_DATE,
    SELLER_NIP,
    ApiUser,
    RestEnv,
    invoice,
    invoice_input,
    rest_env,
)

from digital_mailroom.config import Settings
from digital_mailroom.db.models import Department, Document, ReviewChange, User, UserRole
from digital_mailroom.domain.document import FindingTarget
from digital_mailroom.domain.rules.bank_account import generate_nrb
from digital_mailroom.domain.rules.nip import generate_nip, is_valid_nip
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.messaging.messages import DocumentEvent
from digital_mailroom.messaging.topology import EVENTS_EXCHANGE
from digital_mailroom.pipeline.contracts import (
    Advance,
    DocumentSnapshot,
    StageContext,
    StageResult,
)
from digital_mailroom.pipeline.runner import DatabaseLookups
from digital_mailroom.pipeline.stages.validate import ValidateStage

ACCOUNT_A = "62248980712084818733301700"
ACCOUNT_B = "61109010140000071219812874"
ACCOUNT_C = generate_nrb(random.Random(8))
OTHER_NIP = generate_nip(random.Random(11))
THIRD_NIP = generate_nip(random.Random(12))
ACCOUNT_CODES = ("bank_account_changed", "new_supplier_account")


@pytest.fixture
async def env(migrated_database: Settings, tmp_path: Path) -> AsyncIterator[RestEnv]:
    async with rest_env(migrated_database, tmp_path) as environment:
        yield environment


# ------------------------------------------------------------------------ helpers


def url(document_id: uuid.UUID | str, action: str) -> str:
    return f"/api/documents/{document_id}/{action}"


def priced(account: str | None, nip: str = SELLER_NIP, **changes: Any) -> dict[str, Any]:
    """A valid invoice of seller `nip` paying to `account`."""
    data = invoice(payment={"bank_account": account, "form": "6"}, **changes)
    data["seller"] = {**data["seller"], "nip": nip}
    return data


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


async def listed_actions(env: RestEnv, user: ApiUser) -> dict[str, list[str]]:
    data = await graphql(env, user, "query { documents { nodes { id availableActions } } }")
    return {row["id"]: row["availableActions"] for row in data["documents"]["nodes"]}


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


async def journal(env: RestEnv, document_id: uuid.UUID) -> list[ReviewChange]:
    async with env.factory() as session:
        return list(
            await session.scalars(
                select(ReviewChange)
                .where(ReviewChange.document_id == document_id)
                .order_by(ReviewChange.sequence)
            )
        )


async def events(env: RestEnv) -> list[DocumentEvent]:
    return [
        DocumentEvent.model_validate(row.payload)
        for row in await env.outbox()
        if row.exchange == EVENTS_EXCHANGE
    ]


async def stage_outcome(env: RestEnv, data: Mapping[str, Any]) -> tuple[uuid.UUID, StageResult]:
    """Run the real `validate` stage (database lookups) on a new EXTRACTED XML invoice."""
    document_id = await env.add_document(
        status=DocumentStatus.EXTRACTED, extracted=dict(data), department=None
    )
    document = await env.document(document_id)
    context = StageContext(
        stage=Stage.VALIDATE,
        attempt=1,
        correlation_id=uuid.uuid4(),
        settings=env.settings,
        lookups=DatabaseLookups(env.factory),
    )
    return document_id, await ValidateStage()(context, DocumentSnapshot.from_model(document))


def account_findings(result: StageResult) -> list[tuple[str, bool]]:
    assert isinstance(result, Advance), result
    return [(item.code, item.passed) for item in result.findings if item.code in ACCOUNT_CODES]


async def human_approves(env: RestEnv, data: Mapping[str, Any]) -> uuid.UUID:
    """A person approves an invoice as extracted (the history the account check uses)."""
    document_id = await env.add_document(extracted=dict(data))
    response = await env.http.post(
        url(document_id, "approve"), json={"version": 1}, headers=env.accounting.headers
    )
    assert response.status_code == 200, response.text
    return document_id


async def validated(env: RestEnv, data: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The account findings `POST /validate` shows for `data` (on a fresh review)."""
    document_id = await env.add_document()
    response = await env.http.post(
        url(document_id, "validate"),
        json={"data": invoice_input(data)},
        headers=env.accounting.headers,
    )
    assert response.status_code == 200, response.text
    findings: list[dict[str, Any]] = [
        item for item in response.json()["findings"] if item["code"] in ACCOUNT_CODES
    ]
    return findings


# ---------------------------------------------------------------------------- D1


async def test_a_correct_invoice_of_a_new_seller_is_approved_on_an_empty_database(
    env: RestEnv,
) -> None:
    document_id, result = await stage_outcome(env, priced(ACCOUNT_A))

    assert isinstance(result, Advance)
    assert result.status is DocumentStatus.APPROVED
    assert account_findings(result) == [("new_supplier_account", True)]
    [info] = [item for item in result.findings if item.code == "new_supplier_account"]
    assert info.field == "payment.bank_account" and info.params == {"account": ACCOUNT_A}
    assert all(item.passed for item in result.findings)
    assert document_id is not None


async def test_an_invoice_without_an_account_has_no_account_finding(env: RestEnv) -> None:
    _, result = await stage_outcome(env, invoice(payment={"bank_account": None, "form": None}))

    assert isinstance(result, Advance) and result.status is DocumentStatus.APPROVED
    assert account_findings(result) == []


async def test_after_a_human_approval_the_same_account_is_approved_and_another_is_not(
    env: RestEnv,
) -> None:
    await human_approves(env, priced(ACCOUNT_A, number="FV/HUMAN/1"))

    _, same = await stage_outcome(env, priced(ACCOUNT_A, number="FV/NEXT/1"))
    _, other = await stage_outcome(env, priced(ACCOUNT_B, number="FV/NEXT/2"))

    assert isinstance(same, Advance) and same.status is DocumentStatus.APPROVED
    assert account_findings(same) == []
    assert isinstance(other, Advance) and other.status is DocumentStatus.NEEDS_REVIEW
    assert account_findings(other) == [("bank_account_changed", False)]
    [changed] = [item for item in other.findings if item.code == "bank_account_changed"]
    assert changed.field == "payment.bank_account"
    assert changed.params == {"account": ACCOUNT_B, "known_accounts": ACCOUNT_A}
    # The changed account is the only reason: nothing else failed.
    assert [
        item.code for item in other.findings if not item.passed and item.code != "field_state"
    ] == ["bank_account_changed"]


async def test_an_automatic_approval_is_account_history(env: RestEnv) -> None:
    """Trust on first use: an auto-approved first invoice makes the account known, so a
    changed account of the same NIP goes to review."""
    first_id, first = await stage_outcome(env, priced(ACCOUNT_A, number="FV/AUTO/1"))
    assert isinstance(first, Advance) and first.status is DocumentStatus.APPROVED
    # What the runner writes: approved, `final` set, nobody reviewed it.
    async with env.factory() as session, session.begin():
        await session.execute(
            update(Document)
            .where(Document.id == first_id)
            .values(status=DocumentStatus.APPROVED, final=priced(ACCOUNT_A, number="FV/AUTO/1"))
        )
    assert (await env.document(first_id)).reviewed_at is None

    _, same = await stage_outcome(env, priced(ACCOUNT_A, number="FV/AUTO/2"))
    _, second = await stage_outcome(env, priced(ACCOUNT_B, number="FV/AUTO/3"))

    assert isinstance(same, Advance) and same.status is DocumentStatus.APPROVED
    assert account_findings(same) == []
    assert isinstance(second, Advance) and second.status is DocumentStatus.NEEDS_REVIEW
    assert account_findings(second) == [("bank_account_changed", False)]
    assert await validated(env, priced(ACCOUNT_B, number="FV/AUTO/4")) == [
        {
            "code": "bank_account_changed",
            "kind": None,
            "field": "payment.bankAccount",
            "passed": False,
            "params": {"account": ACCOUNT_B, "known_accounts": ACCOUNT_A},
            "stage": "validate",
        }
    ]


@pytest.mark.parametrize(
    ("status", "reviewed", "counts"),
    [
        (DocumentStatus.APPROVED, True, True),
        (DocumentStatus.EXPORTED, True, True),
        (DocumentStatus.APPROVED, False, True),
        (DocumentStatus.EXPORTED, False, True),
        (DocumentStatus.REJECTED, True, False),
        (DocumentStatus.NEEDS_REVIEW, True, False),
        (DocumentStatus.FAILED, True, False),
    ],
)
async def test_only_an_approved_or_exported_invoice_is_history(
    env: RestEnv, status: DocumentStatus, reviewed: bool, counts: bool
) -> None:
    await env.add_document(
        status=status,
        failed_stage=Stage.EXPORT if status is DocumentStatus.FAILED else None,
        final=priced(ACCOUNT_A, number="FV/PRIOR/1"),
        reviewed_at=datetime(2026, 11, 1, tzinfo=UTC) if reviewed else None,
    )

    findings = await validated(env, priced(ACCOUNT_B, number="FV/CURRENT/1"))

    assert [item["code"] for item in findings] == [
        "bank_account_changed" if counts else "new_supplier_account"
    ]


async def test_the_corrected_account_of_a_human_approval_is_the_history(env: RestEnv) -> None:
    document_id = await env.add_document(extracted=priced(ACCOUNT_A, number="FV/FIX/1"))
    corrected = await env.http.post(
        url(document_id, "approve"),
        json={"version": 1, "data": invoice_input(priced(ACCOUNT_B, number="FV/FIX/1"))},
        headers=env.accounting.headers,
    )
    assert corrected.status_code == 200, corrected.text

    assert await validated(env, priced(ACCOUNT_B, number="FV/FIX/2")) == []
    [changed] = await validated(env, priced(ACCOUNT_A, number="FV/FIX/3"))
    assert changed["code"] == "bank_account_changed"
    assert changed["params"] == {"account": ACCOUNT_A, "known_accounts": ACCOUNT_B}


async def test_every_account_a_person_approved_stays_known(env: RestEnv) -> None:
    await human_approves(env, priced(ACCOUNT_A, number="FV/MANY/1"))
    await human_approves(env, priced(ACCOUNT_B, number="FV/MANY/2"))

    assert await validated(env, priced(ACCOUNT_A, number="FV/MANY/3")) == []
    assert await validated(env, priced(ACCOUNT_B, number="FV/MANY/4")) == []
    [changed] = await validated(env, priced(ACCOUNT_C, number="FV/MANY/5"))
    assert changed["params"] == {
        "account": ACCOUNT_C,
        "known_accounts": ",".join(sorted((ACCOUNT_A, ACCOUNT_B))),
    }


async def test_the_seller_is_its_nip_not_its_name(env: RestEnv) -> None:
    await human_approves(env, priced(ACCOUNT_A, number="FV/NAME/1"))
    renamed = priced(ACCOUNT_B, number="FV/NAME/2")
    renamed["seller"] = {**renamed["seller"], "name": "Dostawca Polska S.A. (dawniej Sp. z o.o.)"}

    [changed] = await validated(env, renamed)

    assert changed["code"] == "bank_account_changed"


async def test_two_sellers_sharing_an_account_have_separate_histories(env: RestEnv) -> None:
    await human_approves(env, priced(ACCOUNT_A, number="FV/X/1"))  # seller X owns A

    # Seller Y has no history of its own, but X's account (and X's name) are known under
    # another NIP: it goes to review.
    _, y_first = await stage_outcome(env, priced(ACCOUNT_A, OTHER_NIP, number="FV/Y/1"))
    assert isinstance(y_first, Advance) and y_first.status is DocumentStatus.NEEDS_REVIEW
    assert account_findings(y_first) == [("new_supplier_account", True)]
    [shared] = [item for item in y_first.findings if item.code == "bank_account_other_seller"]
    assert shared.params == {"account": ACCOUNT_A, "known_nips": SELLER_NIP}

    # Y gets its own account approved by a person.
    await human_approves(env, priced(ACCOUNT_C, OTHER_NIP, number="FV/Y/2"))
    # Now X's account is unknown for Y ...
    [for_y] = await validated(env, priced(ACCOUNT_A, OTHER_NIP, number="FV/Y/3"))
    assert for_y["code"] == "bank_account_changed"
    assert for_y["params"] == {"account": ACCOUNT_A, "known_accounts": ACCOUNT_C}
    # ... and Y's history does not touch X (account A still fine, C is a change).
    assert await validated(env, priced(ACCOUNT_A, number="FV/X/2")) == []
    [for_x] = await validated(env, priced(ACCOUNT_C, number="FV/X/3"))
    assert for_x["params"] == {"account": ACCOUNT_C, "known_accounts": ACCOUNT_A}
    # A third seller is still new to the account history.
    third = await validated(env, priced(ACCOUNT_A, THIRD_NIP, number="FV/Z/1"))
    assert [item["code"] for item in third] == ["new_supplier_account"]


FORMATTED_NIPS = [
    f"PL{SELLER_NIP}",
    "PL 526-025-02-74",
    "526-025-02-74",
    "526 025 02 74",
    "526.025.02.74",
    f" {SELLER_NIP}",
]


@pytest.mark.parametrize("nip", FORMATTED_NIPS)
async def test_a_formatted_nip_cannot_reach_the_history_it_is_refused_at_the_door(
    env: RestEnv, nip: str
) -> None:
    """The `Invoice` model takes digits only, so `PL5260250274` or `526-025-02-74` is never
    compared with the history: the review API refuses it and the stage fails the document."""
    document_id = await env.add_document()
    data = invoice_input(priced(ACCOUNT_A))
    data["seller"]["nip"] = nip

    for action, body in (("validate", {"data": data}), ("approve", {"version": 1, "data": data})):
        refused = await env.http.post(
            url(document_id, action), json=body, headers=env.accounting.headers
        )
        assert refused.status_code == 422, (action, refused.text)
        assert refused.json()["code"] == "invalid_document_data"
    assert (await env.document(document_id)).status is DocumentStatus.NEEDS_REVIEW

    bad = priced(ACCOUNT_A)
    bad["seller"] = {**bad["seller"], "nip": nip}
    _, result = await stage_outcome(env, bad)
    assert not isinstance(result, Advance)
    assert getattr(result, "error_code", None) == "invalid_stage_input"


async def test_a_nip_with_a_wrong_checksum_gets_no_account_finding(env: RestEnv) -> None:
    wrong = "5260250275"
    assert not is_valid_nip(wrong)
    findings = await validated(env, priced(ACCOUNT_B, wrong, number="FV/BAD/2"))

    assert findings == []


async def test_an_account_with_a_wrong_checksum_gets_no_account_finding(env: RestEnv) -> None:
    await human_approves(env, priced(ACCOUNT_A, number="FV/NRB/1"))
    document_id = await env.add_document()
    data = invoice_input(priced(ACCOUNT_B[:-1] + "0", number="FV/NRB/2"))

    response = await env.http.post(
        url(document_id, "validate"), json={"data": data}, headers=env.accounting.headers
    )

    assert response.status_code == 200, response.text
    assert [f["code"] for f in response.json()["findings"] if f["code"] in ACCOUNT_CODES] == []


async def test_approve_stores_the_same_account_findings_validate_showed(env: RestEnv) -> None:
    await human_approves(env, priced(ACCOUNT_A, number="FV/STORE/1"))
    document_id = await env.add_document()
    data = priced(ACCOUNT_B, number="FV/STORE/2")

    shown = await validated(env, data)
    approved = await env.http.post(
        url(document_id, "approve"),
        json={"version": 1, "data": invoice_input(data)},
        headers=env.accounting.headers,
    )

    assert approved.status_code == 200, approved.text
    stored = [
        row
        for row in await env.findings(document_id, FindingTarget.FINAL)
        if row.code in ACCOUNT_CODES
    ]
    assert (
        [(row.code, row.passed) for row in stored]
        == [(item["code"], item["passed"]) for item in shown]
        == [("bank_account_changed", False)]
    )


# ---------------------------------------------------------------------------- D3


async def test_assignment_changes_bump_only_the_assignment_version(env: RestEnv) -> None:
    colleague = await env.add_user(UserRole.REVIEWER, Department.ACCOUNTING)
    document_id = await env.add_document(version=5)
    start = await env.document(document_id)
    steps = [
        (env.admin, env.accounting, "2026-12-10"),
        (env.admin, env.accounting, "2026-12-11"),  # the due date alone
        (env.admin, colleague, "2026-12-11"),  # the assignee alone
        (env.admin, None, None),  # released
    ]

    for number, (actor, assignee, due) in enumerate(steps, start=1):
        response = await assign(
            env, actor, document_id, assignee, assignment_version=number, due_on=due
        )
        assert response.status_code == 200, response.text
        assert response.json()["version"] == 5
        assert response.json()["assignmentVersion"] == number + 1
        row = await env.document(document_id)
        assert (row.version, row.assignment_version) == (5, number + 1)
        assert row.updated_at == start.updated_at

    sent = await events(env)
    assert [(e.version, e.assignment_version, e.status) for e in sent] == [
        (5, number, DocumentStatus.NEEDS_REVIEW) for number in (2, 3, 4, 5)
    ]
    data = await graphql(
        env,
        env.admin,
        "query V($id: ID!) { document(id: $id) { version assignmentVersion updatedAt } }",
        id=str(document_id),
    )
    assert (data["document"]["version"], data["document"]["assignmentVersion"]) == (5, 5)


async def test_a_decision_bumps_the_version_and_keeps_the_assignment_version(
    env: RestEnv,
) -> None:
    document_id = await env.add_document()
    assert (await assign(env, env.admin, document_id, env.accounting)).status_code == 200

    approved = await env.http.post(
        url(document_id, "approve"), json={"version": 1}, headers=env.accounting.headers
    )

    assert approved.status_code == 200, approved.text
    assert (approved.json()["version"], approved.json()["assignmentVersion"]) == (2, 2)


async def test_the_documents_version_plays_no_part_in_an_assignment(env: RestEnv) -> None:
    document_id = await env.add_document(version=9)

    response = await env.http.post(
        url(document_id, "assignment"),
        json={"assignmentVersion": 1, "assigneeId": str(env.accounting.id), "dueOn": None},
        headers=env.admin.headers,
    )
    assert response.status_code == 200, response.text
    # The pre-1.3 body (`version`) is no longer accepted.
    legacy = await env.http.post(
        url(document_id, "assignment"),
        json={"version": 9, "assigneeId": str(env.accounting.id), "dueOn": None},
        headers=env.admin.headers,
    )
    assert legacy.status_code == 422 and legacy.json()["code"] == "invalid_request"


async def test_repeating_an_assignment_writes_nothing_at_all(env: RestEnv) -> None:
    document_id = await env.add_document()
    first = await assign(env, env.admin, document_id, env.accounting, due_on="2026-12-10")
    assert first.status_code == 200, first.text
    before = await env.document(document_id)
    outbox_size = len(await env.outbox())

    for _ in range(3):
        again = await assign(
            env, env.admin, document_id, env.accounting, assignment_version=2, due_on="2026-12-10"
        )
        assert again.status_code == 200, again.text
        assert (again.json()["version"], again.json()["assignmentVersion"]) == (1, 2)
        # The reviewer repeating their own claim is a no-op too.
        mine = await assign(
            env,
            env.accounting,
            document_id,
            env.accounting,
            assignment_version=2,
            due_on="2026-12-10",
        )
        assert mine.status_code == 200, mine.text
        assert mine.json()["assignmentVersion"] == 2

    after = await env.document(document_id)
    assert (after.version, after.assignment_version, after.updated_at) == (
        before.version,
        2,
        before.updated_at,
    )
    assert len(await env.outbox()) == outbox_size
    assert len(await journal(env, document_id)) == 1


async def test_clearing_an_already_empty_assignment_writes_nothing(env: RestEnv) -> None:
    document_id = await env.add_document()

    response = await assign(env, env.admin, document_id, None)

    assert response.status_code == 200, response.text
    assert response.json()["assignmentVersion"] == 1
    assert await env.outbox() == []
    assert await journal(env, document_id) == []


async def test_a_stale_assignment_version_is_a_conflict_with_the_current_one(
    env: RestEnv,
) -> None:
    document_id = await env.add_document()
    assert (await assign(env, env.admin, document_id, env.accounting)).status_code == 200
    assert (
        await assign(env, env.admin, document_id, None, assignment_version=2)
    ).status_code == 200
    before = await env.document(document_id)

    for stale in (1, 2, 4, 99):  # older, the one before, and ones from the future
        conflict = await assign(
            env, env.admin, document_id, env.accounting, assignment_version=stale
        )
        assert conflict.status_code == 409, (stale, conflict.text)
        assert conflict.json() == {
            "code": "assignment_version_conflict",
            "details": {"assignmentVersion": 3},
        }
    # A no-op with a stale version is still a conflict (the check comes first).
    repeated = await assign(env, env.admin, document_id, None, assignment_version=1)
    assert repeated.status_code == 409
    after = await env.document(document_id)
    assert (after.assignment_version, after.review_assignee_id) == (3, None)
    assert after.updated_at == before.updated_at
    assert len(await journal(env, document_id)) == 2


async def test_concurrent_assignments_on_one_version_have_one_winner(env: RestEnv) -> None:
    document_id = await env.add_document()

    answers = await asyncio.gather(
        *(
            assign(
                env,
                env.admin,
                document_id,
                env.accounting,
                assignment_version=1,
                due_on=f"2026-12-{day:02d}",
            )
            for day in range(1, 9)
        )
    )

    codes = sorted(answer.status_code for answer in answers)
    assert codes == [200] + [409] * 7, [a.text for a in answers]
    for answer in answers:
        if answer.status_code == 409:
            assert answer.json() == {
                "code": "assignment_version_conflict",
                "details": {"assignmentVersion": 2},
            }
    assert (await env.document(document_id)).assignment_version == 2
    [entry] = await journal(env, document_id)
    assert entry.sequence == 1


# ---------------------------------------------------------------------------- D4

DECISIONS: list[tuple[str, dict[str, Any]]] = [
    ("approve", {"version": 1}),
    ("approve", {"version": 1, "data": invoice_input()}),
    ("reject", {"version": 1, "reason": "duplicate"}),
    ("reclassify", {"version": 1, "docType": "trainee_request"}),
    ("retry", {"version": 1}),
]


@pytest.mark.parametrize(("action", "body"), DECISIONS)
async def test_another_reviewer_of_the_department_is_refused_every_decision(
    env: RestEnv, action: str, body: dict[str, Any]
) -> None:
    reviewer_b = await env.add_user(UserRole.REVIEWER, Department.ACCOUNTING)
    document_id = await env.add_document(review_assignee_id=env.accounting.id)

    refused = await env.http.post(url(document_id, action), json=body, headers=reviewer_b.headers)

    assert (refused.status_code, refused.json()) == (403, {"code": "review_assigned_elsewhere"})
    row = await env.document(document_id)
    assert (row.status, row.version, row.assignment_version) == (
        DocumentStatus.NEEDS_REVIEW,
        1,
        1,
    )
    assert await env.outbox() == []
    assert await journal(env, document_id) == []


async def test_the_other_reviewer_sees_no_actions_but_may_validate(env: RestEnv) -> None:
    reviewer_b = await env.add_user(UserRole.REVIEWER, Department.ACCOUNTING)
    document_id = await env.add_document(review_assignee_id=env.accounting.id)
    free_id = await env.add_document()

    assert await actions_of(env, reviewer_b, document_id) == []
    queue = await listed_actions(env, reviewer_b)
    assert queue[str(document_id)] == []
    assert queue[str(free_id)] != []  # an unassigned review stays open to B
    checked = await env.http.post(
        url(document_id, "validate"),
        json={"data": invoice_input()},
        headers=reviewer_b.headers,
    )
    assert checked.status_code == 200, checked.text
    assert await env.outbox() == []


@pytest.mark.parametrize("who", ["assignee", "admin"])
@pytest.mark.parametrize(("action", "body"), DECISIONS[:4])
async def test_the_assignee_and_admins_can_act(
    env: RestEnv, who: str, action: str, body: dict[str, Any]
) -> None:
    document_id = await env.add_document(review_assignee_id=env.accounting.id)
    actor = env.accounting if who == "assignee" else env.admin
    assert await actions_of(env, actor, document_id) != []

    response = await env.http.post(url(document_id, action), json=body, headers=actor.headers)

    assert response.status_code in (200, 202), response.text


async def test_a_refused_export_assigned_elsewhere_is_retried_by_its_assignee_only(
    env: RestEnv,
) -> None:
    reviewer_b = await env.add_user(UserRole.REVIEWER, Department.ACCOUNTING)
    document_id = await env.add_refused_export(review_assignee_id=env.accounting.id)

    refused = await env.http.post(
        url(document_id, "retry"), json={"version": 1}, headers=reviewer_b.headers
    )
    assert (refused.status_code, refused.json()) == (403, {"code": "review_assigned_elsewhere"})
    assert await actions_of(env, reviewer_b, document_id) == []
    own = await env.http.post(
        url(document_id, "retry"), json={"version": 1}, headers=env.accounting.headers
    )
    assert own.status_code == 202, own.text


async def test_when_the_assignee_loses_visibility_the_other_reviewer_can_act(
    env: RestEnv,
) -> None:
    reviewer_b = await env.add_user(UserRole.REVIEWER, Department.ACCOUNTING)
    document_id = await env.add_document(review_assignee_id=env.accounting.id)
    assert await actions_of(env, reviewer_b, document_id) == []

    async with env.factory() as session, session.begin():
        await session.execute(
            update(User)
            .where(User.id == env.accounting.id)
            .values(department=Department.TRAINEE_OFFICE)
        )

    assert "approve" in await actions_of(env, reviewer_b, document_id)
    assert "approve" in (await listed_actions(env, reviewer_b))[str(document_id)]
    approved = await env.http.post(
        url(document_id, "approve"), json={"version": 1}, headers=reviewer_b.headers
    )
    assert approved.status_code == 200, approved.text


async def test_a_review_assigned_to_an_admin_is_closed_to_reviewers_too(env: RestEnv) -> None:
    document_id = await env.add_document(review_assignee_id=env.admin.id)

    assert await actions_of(env, env.accounting, document_id) == []
    refused = await env.http.post(
        url(document_id, "reject"),
        json={"version": 1, "reason": "duplicate"},
        headers=env.accounting.headers,
    )
    assert (refused.status_code, refused.json()["code"]) == (403, "review_assigned_elsewhere")
    assert await actions_of(env, env.admin, document_id) != []


async def test_releasing_a_review_reopens_it_for_the_other_reviewer(env: RestEnv) -> None:
    reviewer_b = await env.add_user(UserRole.REVIEWER, Department.ACCOUNTING)
    document_id = await env.add_document()
    assert (await assign(env, env.accounting, document_id, env.accounting)).status_code == 200
    assert await actions_of(env, reviewer_b, document_id) == []

    assert (
        await assign(env, env.accounting, document_id, None, assignment_version=2)
    ).status_code == 200

    assert await actions_of(env, reviewer_b, document_id) != []


# ---------------------------------------------------------------------------- D5


async def test_reclassifying_into_another_department_clears_the_assignment(env: RestEnv) -> None:
    document_id = await env.add_document(
        review_assignee_id=env.accounting.id, review_due_on=REFERENCE_DATE + timedelta(days=3)
    )

    response = await env.http.post(
        url(document_id, "reclassify"),
        json={"version": 1, "docType": "customer_email"},
        headers=env.accounting.headers,
    )

    assert response.status_code == 202, response.text
    body = response.json()
    assert (body["version"], body["assignmentVersion"], body["department"]) == (
        2,
        2,
        "customer_service",
    )
    row = await env.document(document_id)
    assert (row.review_assignee_id, row.review_due_on) == (None, None)
    assert (row.version, row.assignment_version) == (2, 2)
    [event] = await events(env)
    assert (event.version, event.assignment_version) == (2, 2)
    [entry] = await journal(env, document_id)
    assert entry.action == "reclassify" and entry.sequence == 1
    paths = {change["path"]: change for change in entry.changes}
    assert paths["assignee.id"] == {
        "path": "assignee.id",
        "before": str(env.accounting.id),
        "after": None,
    }
    assert paths["assignee.display_name"]["after"] is None
    assert paths["due_on"] == {
        "path": "due_on",
        "before": (REFERENCE_DATE + timedelta(days=3)).isoformat(),
        "after": None,
    }
    assert paths["department"]["after"] == "customer_service"


async def test_reclassifying_clears_a_due_date_that_has_no_assignee(env: RestEnv) -> None:
    document_id = await env.add_document()
    set_due = await assign(env, env.admin, document_id, None, due_on="2026-12-10")
    assert set_due.status_code == 200, set_due.text
    assert (await env.document(document_id)).review_due_on is not None

    response = await env.http.post(
        url(document_id, "reclassify"),
        json={"version": 1, "docType": "trainee_request"},
        headers=env.admin.headers,
    )

    assert response.status_code == 202, response.text
    row = await env.document(document_id)
    assert (row.review_assignee_id, row.review_due_on) == (None, None)
    assert row.assignment_version == 3


async def test_the_reclassifier_may_be_the_assignee_who_then_loses_the_document(
    env: RestEnv,
) -> None:
    document_id = await env.add_document(
        review_assignee_id=env.accounting.id, review_due_on=REFERENCE_DATE
    )

    response = await env.http.post(
        url(document_id, "reclassify"),
        json={"version": 1, "docType": "trainee_request"},
        headers=env.accounting.headers,
    )

    assert response.status_code == 202, response.text
    gone = await env.http.post(
        url(document_id, "assignment"),
        json={"assignmentVersion": 2, "assigneeId": None, "dueOn": None},
        headers=env.accounting.headers,
    )
    assert gone.status_code == 404  # the document left the reviewer's department
    row = await env.document(document_id)
    assert (row.review_assignee_id, row.review_due_on, row.assignment_version) == (None, None, 2)


async def test_reclassifying_between_two_other_departments_clears_it_as_well(
    env: RestEnv,
) -> None:
    document_id = await env.add_document(
        doc_type="trainee_request",
        department=Department.TRAINEE_OFFICE,
        review_assignee_id=env.trainee.id,
        review_due_on=REFERENCE_DATE,
        extracted={},
    )

    response = await env.http.post(
        url(document_id, "reclassify"),
        json={"version": 1, "docType": "customer_email"},
        headers=env.trainee.headers,
    )

    assert response.status_code == 202, response.text
    row = await env.document(document_id)
    assert row.department is Department.CUSTOMER_SERVICE
    assert (row.review_assignee_id, row.review_due_on) == (None, None)
    assert row.assignment_version == 2


# ------------------------------------------------------------------------ journal


async def history_page(
    env: RestEnv, user: ApiUser, document_id: uuid.UUID, before: int | None
) -> dict[str, Any]:
    data = await graphql(
        env,
        user,
        """
        query History($id: ID!, $before: Int) {
          reviewHistory(documentId: $id, beforeSequence: $before) {
            entries { sequence version action changes { path before after } }
            nextBeforeSequence
          }
        }
        """,
        id=str(document_id),
        before=before,
    )
    page: dict[str, Any] = data["reviewHistory"]
    return page


async def test_the_journal_is_numbered_one_to_n_without_gaps(env: RestEnv) -> None:
    colleague = await env.add_user(UserRole.REVIEWER, Department.ACCOUNTING)
    document_id = await env.add_document()
    other_document = await env.add_document()
    assert (await assign(env, env.admin, other_document, env.accounting)).status_code == 200
    steps = [
        (env.admin, env.accounting, "2026-12-10"),
        (env.admin, colleague, "2026-12-10"),
        (env.admin, colleague, "2026-12-12"),
        (env.admin, None, None),
        (env.accounting, env.accounting, None),
    ]
    for number, (actor, assignee, due) in enumerate(steps, start=1):
        response = await assign(
            env, actor, document_id, assignee, assignment_version=number, due_on=due
        )
        assert response.status_code == 200, response.text
    same = await env.http.post(
        url(document_id, "reclassify"),
        json={"version": 1, "docType": "invoice"},
        headers=env.accounting.headers,
    )
    assert same.status_code == 202, same.text

    entries = await journal(env, document_id)

    assert [entry.sequence for entry in entries] == list(range(1, len(entries) + 1))
    assert len(entries) == len(steps) + 1
    assert [entry.action for entry in entries] == ["assign"] * len(steps) + ["reclassify"]
    versions = [entry.version for entry in entries]
    assert versions == sorted(versions)
    # Another document's journal is numbered on its own.
    assert [e.sequence for e in await journal(env, other_document)] == [1]


async def test_concurrent_writers_leave_no_gap_in_the_journal(env: RestEnv) -> None:
    document_id = await env.add_document()
    workers = 6

    async def claim(day: int) -> None:
        # Optimistic loop: re-read the version after a conflict, like a panel would.
        while True:
            current = (await env.document(document_id)).assignment_version
            response = await assign(
                env,
                env.admin,
                document_id,
                env.accounting,
                assignment_version=current,
                due_on=f"2026-12-{day:02d}",
            )
            if response.status_code == 200:
                return
            assert response.status_code == 409, response.text

    await asyncio.gather(*(claim(day) for day in range(1, workers + 1)))

    entries = await journal(env, document_id)
    assert [entry.sequence for entry in entries] == list(range(1, workers + 1))
    assert (await env.document(document_id)).assignment_version == workers + 1


async def test_before_sequence_paging_is_consistent(env: RestEnv) -> None:
    document_id = await env.add_document()
    total = 47
    for number in range(total):
        response = await assign(
            env,
            env.admin,
            document_id,
            env.accounting,
            assignment_version=number + 1,
            due_on=(REFERENCE_DATE + timedelta(days=number)).isoformat(),
        )
        assert response.status_code == 200, response.text

    seen: list[int] = []
    before: int | None = None
    pages = 0
    while True:
        page = await history_page(env, env.admin, document_id, before)
        sequences = [entry["sequence"] for entry in page["entries"]]
        assert sequences, "an empty page that still has a successor"
        assert sequences == sorted(sequences, reverse=True)
        if before is not None:
            assert all(sequence < before for sequence in sequences)
        seen += sequences
        pages += 1
        before = page["nextBeforeSequence"]
        if before is None:
            break
        assert before == sequences[-1], "the next page must start right after this one"
        assert pages < 10
    assert seen == list(range(total, 0, -1))
    assert pages >= 2
    # The same page twice, and an anchor beyond the end, give the same answer.
    assert await history_page(env, env.admin, document_id, 30) == await history_page(
        env, env.admin, document_id, 30
    )
    assert (await history_page(env, env.admin, document_id, total + 100))["entries"][0][
        "sequence"
    ] == total
    assert (await history_page(env, env.admin, document_id, 1))["entries"] == []


async def test_assignee_changes_are_journaled_as_id_and_display_name_paths(
    env: RestEnv,
) -> None:
    document_id = await env.add_document()
    assert (
        await assign(env, env.admin, document_id, env.accounting, due_on="2026-12-10")
    ).status_code == 200
    assert (
        await assign(env, env.admin, document_id, None, assignment_version=2)
    ).status_code == 200

    stored = await journal(env, document_id)
    claim_paths = {change["path"]: change for change in stored[0].changes}
    assert set(claim_paths) == {"assignee.id", "assignee.display_name", "due_on"}
    assert claim_paths["assignee.id"] == {
        "path": "assignee.id",
        "before": None,
        "after": str(env.accounting.id),
    }
    assert claim_paths["assignee.display_name"]["after"] == "reviewer accounting"
    release_paths = {change["path"]: change for change in stored[1].changes}
    assert set(release_paths) == {"assignee.id", "assignee.display_name", "due_on"}
    assert release_paths["assignee.id"]["before"] == str(env.accounting.id)
    assert release_paths["assignee.id"]["after"] is None
    assert not any(change["path"] == "assignee" for entry in stored for change in entry.changes), (
        "the old single `assignee` path must not be written"
    )

    page = await history_page(env, env.admin, document_id, None)
    api_paths = [{change["path"] for change in entry["changes"]} for entry in page["entries"]]
    assert api_paths == [{"assignee.id", "assignee.displayName", "dueOn"}] * 2


# ------------------------------------------------------------------------ migration


async def _connect(settings: Settings) -> asyncpg.Connection:
    return await asyncpg.connect(
        host=settings.postgres_host,
        port=settings.postgres_port,
        user=settings.postgres_user,
        password=settings.postgres_password.get_secret_value(),
        database=settings.postgres_db,
    )


async def _document_id(connection: asyncpg.Connection, digit: str) -> uuid.UUID:
    value = await connection.fetchval(
        """
        INSERT INTO documents
        (id, sha256, original_filename, stored_path, content_type, size_bytes, reference_date)
        VALUES (gen_random_uuid(), repeat($1, 64), 'a.pdf', 'a.pdf', 'application/pdf', 1,
                DATE '2026-11-23')
        RETURNING id
        """,
        digit,
    )
    assert isinstance(value, uuid.UUID)
    return value


async def _journal_rows(connection: asyncpg.Connection) -> list[tuple[Any, ...]]:
    rows = await connection.fetch(
        "SELECT document_id::text, sequence, version, action, changes "
        "FROM review_changes ORDER BY document_id, sequence"
    )
    return [
        (r[0], r[1], r[2], r[3], json.loads(r[4]) if isinstance(r[4], str) else r[4]) for r in rows
    ]


async def test_downgrade_to_0008_and_upgrade_again_keeps_the_journal(
    migrated_database: Settings,
    alembic: Any,
) -> None:
    connection = await _connect(migrated_database)
    try:
        first = await _document_id(connection, "a")
        second = await _document_id(connection, "b")
        # The shape the code writes at head: one version per human decision.
        for document, kinds in ((first, ("approve",)), (second, ("reject",))):
            for version, action in enumerate(kinds, start=2):
                await connection.execute(
                    """
                    INSERT INTO review_changes
                    (document_id, sequence, version, actor_id, actor_name, action, changes)
                    VALUES ($1, 1, $2, gen_random_uuid(), 'Anna Nowak', $3, $4::jsonb)
                    """,
                    document,
                    version,
                    action,
                    json.dumps([{"path": "status", "before": "NEEDS_REVIEW", "after": "APPROVED"}]),
                )
        before = await _journal_rows(connection)
        assert [row[1] for row in before] == [1, 1]

        down = alembic(migrated_database, "downgrade", "0008")
        assert down.returncode == 0, down.stderr
        columns = {
            row[0]
            for row in await connection.fetch(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'review_changes'"
            )
        }
        assert "sequence" not in columns
        up = alembic(migrated_database, "upgrade", "head")
        assert up.returncode == 0, up.stderr

        assert await _journal_rows(connection) == before
        check = alembic(migrated_database, "check")
        assert check.returncode == 0, check.stdout + check.stderr
    finally:
        await connection.close()


async def test_downgrade_and_upgrade_renumbers_a_longer_journal_in_order(
    migrated_database: Settings, alembic: Any
) -> None:
    """Decisions each have their own version, so a journal of several of them (as a document
    that was retried, failed and reviewed again has) keeps its order and its numbers."""
    connection = await _connect(migrated_database)
    try:
        document = await _document_id(connection, "c")
        for sequence, (version, action) in enumerate(
            ((2, "reclassify"), (4, "reject"), (7, "retry"), (9, "approve")), start=1
        ):
            await connection.execute(
                """
                INSERT INTO review_changes
                (document_id, sequence, version, actor_id, actor_name, action, changes)
                VALUES ($1, $2, $3, gen_random_uuid(), 'Anna Nowak', $4, '[]'::jsonb)
                """,
                document,
                sequence,
                version,
                action,
            )
        before = await _journal_rows(connection)

        assert alembic(migrated_database, "downgrade", "0008").returncode == 0
        assert alembic(migrated_database, "upgrade", "head").returncode == 0

        after = await _journal_rows(connection)
        assert after == before
        assert [row[1] for row in after] == [1, 2, 3, 4]
    finally:
        await connection.close()


async def test_downgrade_and_upgrade_keeps_assignment_entries_that_share_a_version(
    migrated_database: Settings, alembic: Any
) -> None:
    """The 0008 key holds one entry per version, so the 0009 downgrade merges entries that
    share a version (assignments keep it) into the decision of that version, or the newest
    entry: one entry per version afterwards, with every change kept in journal order."""
    connection = await _connect(migrated_database)
    try:
        document = await _document_id(connection, "d")

        def change(day: int) -> dict[str, Any]:
            return {"path": "due_on", "before": None, "after": f"2026-12-0{day}"}

        entries: tuple[tuple[int, str, list[dict[str, Any]]], ...] = (
            (1, "assign", [change(1)]),
            (1, "assign", [change(2)]),
            (2, "approve", [{"path": "status", "before": "NEEDS_REVIEW", "after": "APPROVED"}]),
            (2, "assign", [change(3)]),
            (2, "assign", []),
        )
        for sequence, (version, action, changes) in enumerate(entries, start=1):
            await connection.execute(
                """
                INSERT INTO review_changes
                (document_id, sequence, version, actor_id, actor_name, action, changes)
                VALUES ($1, $2, $3, gen_random_uuid(), 'Anna Nowak', $4, $5::jsonb)
                """,
                document,
                sequence,
                version,
                action,
                json.dumps(changes),
            )

        assert alembic(migrated_database, "downgrade", "0008").returncode == 0
        assert alembic(migrated_database, "upgrade", "head").returncode == 0

        assert await _journal_rows(connection) == [
            (str(document), 1, 1, "assign", [change(1), change(2)]),
            (
                str(document),
                2,
                2,
                "approve",
                [
                    {"path": "status", "before": "NEEDS_REVIEW", "after": "APPROVED"},
                    change(3),
                ],
            ),
        ]
    finally:
        await connection.close()
