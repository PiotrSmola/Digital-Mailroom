"""GraphQL `stats(range)`: the maths, the Europe/Warsaw days, the scope and the range."""

from datetime import UTC, datetime, timedelta
from typing import Any, Final

import pytest
from test_api_graphql_support import GqlEnv, GqlUser, gql_env, invoice

from digital_mailroom.db.models import Department
from digital_mailroom.domain.document import DocType
from digital_mailroom.domain.status import DocumentStatus, Stage, StageOutcome

__all__ = ["gql_env"]

STATS: Final = """
query Stats($range: DateRange!) {
  stats(range: $range) {
    range { from to }
    received
    throughput { date received approved rejected failed }
    stageDurations { stage runs meanMs }
    failureRate { count total }
    manualReviewRate { count total }
    meanTimeToDecisionMs
  }
}
"""


def at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


async def stats(env: GqlEnv, user: GqlUser, first: str, last: str) -> dict[str, Any]:
    data = await env.query(user, STATS, {"range": {"from": first, "to": last}})
    result: dict[str, Any] = data["stats"]
    return result


def ms(value: int) -> timedelta:
    return timedelta(milliseconds=value)


async def seed(env: GqlEnv) -> None:
    """Documents of one small history (accounting unless noted; times UTC, Warsaw = +1 h)."""
    # A: received on the 20th, approved automatically 10 s later.
    a_at = at("2026-11-20T09:01:00")
    a = await env.add_document(status=DocumentStatus.APPROVED, final=invoice(), created_at=a_at)
    await env.add_runs(
        a.id,
        {"stage": Stage.TEXT, "started_at": a_at, "finished_at": a_at + ms(250)},
        {"stage": Stage.VALIDATE, "started_at": a_at + ms(9500), "finished_at": a_at + ms(10_000)},
    )
    # B: received on the 20th, waiting for a person.
    await env.add_document(status=DocumentStatus.NEEDS_REVIEW, created_at=at("2026-11-20T10:00:00"))
    # C: received on the 21st, rejected by a person an hour later.
    await env.add_document(
        status=DocumentStatus.REJECTED,
        created_at=at("2026-11-21T08:00:00"),
        reviewed_at=at("2026-11-21T09:00:00"),
        reviewer_id=env.accounting.id,
        rejection_reason="illegible",
    )
    # D: received on the 21st, approved by a person a day later (on the 22nd).
    d_at = at("2026-11-21T12:00:00")
    d = await env.add_document(
        status=DocumentStatus.APPROVED,
        final=invoice(),
        created_at=d_at,
        reviewed_at=d_at + timedelta(days=1),
        reviewer_id=env.accounting.id,
    )
    await env.add_runs(
        d.id, {"stage": Stage.TEXT, "started_at": d_at, "finished_at": d_at + ms(252)}
    )
    # E: received at 23:30 UTC on the 21st = the 22nd in Warsaw; classification failed
    # after a retry.
    e_at = at("2026-11-21T23:30:00")
    e = await env.add_document(
        status=DocumentStatus.FAILED, failed_stage=Stage.CLASSIFY, created_at=e_at
    )
    await env.add_runs(
        e.id,
        {"stage": Stage.TEXT, "started_at": e_at, "finished_at": e_at + ms(250)},
        {
            "stage": Stage.CLASSIFY,
            "outcome": StageOutcome.RETRY,
            "error_code": "llm_provider_unavailable",
            "started_at": at("2026-11-22T00:10:00"),
        },
        {
            "stage": Stage.CLASSIFY,
            "attempt": 2,
            "outcome": StageOutcome.FAILED,
            "error_code": "llm_provider_unavailable",
            "started_at": at("2026-11-22T01:00:00"),
        },
    )
    # H: received on the 22nd, approved automatically 2 s later and exported.
    h_at = at("2026-11-22T10:00:00")
    h = await env.add_document(status=DocumentStatus.EXPORTED, final=invoice(), created_at=h_at)
    await env.add_runs(
        h.id,
        {"stage": Stage.TEXT, "started_at": h_at, "finished_at": h_at + ms(251)},
        {"stage": Stage.VALIDATE, "started_at": h_at + ms(1500), "finished_at": h_at + ms(2000)},
        {"stage": Stage.EXPORT, "started_at": h_at + ms(3000), "finished_at": h_at + ms(3100)},
    )
    # F: received before the range (its runs and decision do not count).
    f_at = at("2026-11-19T22:59:00")  # 23:59 on the 19th in Warsaw
    f = await env.add_document(status=DocumentStatus.APPROVED, final=invoice(), created_at=f_at)
    await env.add_runs(
        f.id, {"stage": Stage.TEXT, "started_at": f_at, "finished_at": f_at + ms(9000)}
    )
    # G: another department (outside the accounting reviewer's scope).
    g_at = at("2026-11-20T11:00:00")
    g = await env.add_document(
        status=DocumentStatus.REJECTED,
        department=Department.TRAINEE_OFFICE,
        doc_type=DocType.TRAINEE_REQUEST,
        extracted=None,
        created_at=g_at,
        reviewed_at=g_at + timedelta(minutes=30),
        rejection_reason="other",
    )
    await env.add_runs(
        g.id, {"stage": Stage.TEXT, "started_at": g_at, "finished_at": g_at + ms(1000)}
    )


async def test_stats_maths_for_a_reviewer(gql_env: GqlEnv) -> None:
    await seed(gql_env)

    result = await stats(gql_env, gql_env.accounting, "2026-11-20", "2026-11-22")

    assert result["range"] == {"from": "2026-11-20", "to": "2026-11-22"}
    assert result["received"] == 6
    assert result["throughput"] == [
        {"date": "2026-11-20", "received": 2, "approved": 1, "rejected": 0, "failed": 0},
        {"date": "2026-11-21", "received": 2, "approved": 0, "rejected": 1, "failed": 0},
        {"date": "2026-11-22", "received": 2, "approved": 2, "rejected": 0, "failed": 1},
    ]
    assert result["stageDurations"] == [
        # (250 + 252 + 250 + 251) / 4 = 250.75
        {"stage": "text", "runs": 4, "meanMs": 251},
        {"stage": "classify", "runs": 0, "meanMs": None},
        {"stage": "extract", "runs": 0, "meanMs": None},
        {"stage": "validate", "runs": 2, "meanMs": 500},
        {"stage": "export", "runs": 1, "meanMs": 100},
    ]
    assert result["failureRate"] == {"count": 1, "total": 6}
    # Left automatic processing: A, B, C, D, H; a person was needed for B, C, D.
    assert result["manualReviewRate"] == {"count": 3, "total": 5}
    # A 10 s, C 1 h, D 24 h, H 2 s.
    assert result["meanTimeToDecisionMs"] == round((10_000 + 3_600_000 + 86_400_000 + 2_000) / 4)


async def test_stats_for_an_admin_include_every_department(gql_env: GqlEnv) -> None:
    await seed(gql_env)

    result = await stats(gql_env, gql_env.admin, "2026-11-20", "2026-11-22")

    assert result["received"] == 7
    assert result["throughput"][0]["rejected"] == 1  # G, rejected on the 20th
    assert result["stageDurations"][0]["runs"] == 5


async def test_stats_of_an_empty_scope(gql_env: GqlEnv) -> None:
    await seed(gql_env)

    result = await stats(gql_env, gql_env.trainee_office, "2026-11-01", "2026-11-03")

    assert result["received"] == 0
    assert [day["date"] for day in result["throughput"]] == [
        "2026-11-01",
        "2026-11-02",
        "2026-11-03",
    ]
    assert all(day["received"] == 0 for day in result["throughput"])
    assert result["failureRate"] == {"count": 0, "total": 0}
    assert result["manualReviewRate"] == {"count": 0, "total": 0}
    assert result["meanTimeToDecisionMs"] is None
    assert [entry["meanMs"] for entry in result["stageDurations"]] == [None] * 5


async def test_the_previous_warsaw_day_is_outside_the_range(gql_env: GqlEnv) -> None:
    await seed(gql_env)

    result = await stats(gql_env, gql_env.accounting, "2026-11-19", "2026-11-19")

    assert result["received"] == 1  # F only
    assert result["stageDurations"][0] == {"stage": "text", "runs": 1, "meanMs": 9000}


async def test_a_decision_in_progress_is_not_counted(gql_env: GqlEnv) -> None:
    await gql_env.add_document(
        status=DocumentStatus.EXTRACTED, created_at=at("2026-11-20T09:00:00")
    )
    result = await stats(gql_env, gql_env.admin, "2026-11-20", "2026-11-20")
    assert result["meanTimeToDecisionMs"] is None
    assert result["manualReviewRate"] == {"count": 0, "total": 0}


@pytest.mark.parametrize(
    ("first", "last"),
    [("2026-11-22", "2026-11-21"), ("2025-01-01", "2026-01-03")],
)
async def test_invalid_date_range(gql_env: GqlEnv, first: str, last: str) -> None:
    errors = await gql_env.errors(gql_env.admin, STATS, {"range": {"from": first, "to": last}})
    assert errors[0]["extensions"]["code"] == "invalid_date_range"


async def test_the_longest_range_is_366_days_after_from(gql_env: GqlEnv) -> None:
    result = await stats(gql_env, gql_env.admin, "2025-01-01", "2026-01-02")
    assert len(result["throughput"]) == 367


@pytest.mark.parametrize("day", ["0001-01-01", "9999-12-31"])
async def test_stats_supports_the_calendar_boundaries(gql_env: GqlEnv, day: str) -> None:
    result = await stats(gql_env, gql_env.admin, day, day)
    assert [row["date"] for row in result["throughput"]] == [day]


async def test_a_malformed_date_is_invalid_request(gql_env: GqlEnv) -> None:
    errors = await gql_env.errors(
        gql_env.admin, STATS, {"range": {"from": "2026-11-20T00:00", "to": "2026-11-21"}}
    )
    assert errors[0]["extensions"]["code"] == "invalid_request"
