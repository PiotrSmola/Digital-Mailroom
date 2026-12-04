"""Nesting is batched: the number of SQL statements does not grow with the page size."""

from datetime import timedelta
from typing import Final

from test_api_graphql_support import BASE_TIME, GqlEnv, field_state_row, gql_env

from digital_mailroom.db.models import Department
from digital_mailroom.domain.document import FieldState
from digital_mailroom.domain.status import DocumentStatus, Stage

__all__ = ["gql_env"]

NESTED: Final = """
query {
  documents(page: { first: 100 }) {
    nodes {
      id
      uploadedBy { id displayName }
      findings { code }
      fieldStates { path state findings { code } }
      finalFindings { code }
      finalFieldStates { path }
      stageRuns { id stage durationMs }
      failure { at attempts }
      review { decision reviewer { id } correctedFields }
      availableActions
      summary { totalGross }
    }
    totalCount
    statusCounts { status count }
    pageInfo { hasNextPage }
  }
  failedDocuments { nodes { id stageRuns { id } } }
}
"""


async def add_rich_documents(env: GqlEnv, count: int) -> None:
    for index in range(count):
        status = DocumentStatus.FAILED if index % 2 else DocumentStatus.APPROVED
        document = await env.add_document(
            status=status,
            uploaded_by=env.accounting.id,
            reviewer_id=env.admin.id if status is DocumentStatus.APPROVED else None,
            reviewed_at=BASE_TIME if status is DocumentStatus.APPROVED else None,
        )
        await env.add_results(
            document.id,
            {"code": "totals", "passed": False, "kind": "net_mismatch", "field": "total_net"},
            field_state_row("total_net", FieldState.RULE_FAILED),
        )
        await env.add_runs(
            document.id,
            {"stage": Stage.TEXT},
            {"stage": Stage.CLASSIFY, "started_at": BASE_TIME + timedelta(seconds=1)},
        )


async def statements_for_query(env: GqlEnv) -> list[str]:
    with env.count_statements() as statements:
        data = await env.query(env.admin, NESTED)
    assert data["documents"]["nodes"]
    return statements


async def test_statement_count_is_independent_of_the_number_of_documents(
    gql_env: GqlEnv,
) -> None:
    await add_rich_documents(gql_env, 2)
    small = await statements_for_query(gql_env)

    await add_rich_documents(gql_env, 10)
    large = await statements_for_query(gql_env)

    assert len(large) == len(small)
    # The user (auth), one page per list (2), totalCount, statusCounts, and one batch per
    # nested kind (users, findings, stage runs; the second list's runs may be one more).
    assert len(large) <= 9, large


ASSIGNMENTS: Final = """
query {
  documents(page: { first: 100 }) {
    nodes { id availableActions reviewAssignment { assignee { id } assigneeOptions { id } } }
  }
}
"""


async def add_pending_reviews(env: GqlEnv, count: int) -> None:
    for index in range(count):
        department = Department.ACCOUNTING if index % 2 else Department.TRAINEE_OFFICE
        await env.add_document(
            department=department,
            review_assignee_id=env.accounting.id if index % 3 == 0 else None,
        )
    # A document without a department: its options are its uploader (and admins).
    await env.add_document(department=None, doc_type=None, uploaded_by=env.accounting.id)


async def test_assignee_options_are_batched(gql_env: GqlEnv) -> None:
    await add_pending_reviews(gql_env, 2)
    with gql_env.count_statements() as small:
        data = await gql_env.query(gql_env.admin, ASSIGNMENTS)
    assert all(node["reviewAssignment"]["assigneeOptions"] for node in data["documents"]["nodes"])

    await add_pending_reviews(gql_env, 30)
    with gql_env.count_statements() as large:
        data = await gql_env.query(gql_env.admin, ASSIGNMENTS)

    assert len(data["documents"]["nodes"]) == 34
    assert len(large) == len(small), large
    options = {
        tuple(option["id"] for option in node["reviewAssignment"]["assigneeOptions"])
        for node in data["documents"]["nodes"]
    }
    admin, accounting, trainee = (
        str(gql_env.admin.id),
        str(gql_env.accounting.id),
        str(gql_env.trainee_office.id),
    )
    # Per department (or uploader), admins included, in the order of display names.
    assert {frozenset(ids) for ids in options} == {
        frozenset({admin, accounting}),
        frozenset({admin, trainee}),
    }
