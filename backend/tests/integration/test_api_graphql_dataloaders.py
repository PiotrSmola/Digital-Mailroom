"""Nesting is batched: the number of SQL statements does not grow with the page size."""

from datetime import timedelta
from typing import Final

from test_api_graphql_support import BASE_TIME, GqlEnv, field_state_row, gql_env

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
