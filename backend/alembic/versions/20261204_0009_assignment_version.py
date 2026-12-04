"""Give review assignments their own version and number the review journal per document.

- `documents.assignment_version`: the optimistic-concurrency counter of the assignment
  (assignee, due date). An assignment change bumps it and leaves `version` and
  `updated_at` alone.
- `review_changes.sequence`: entries numbered 1, 2, ... per document, the new primary key
  with `document_id`. `version` stays (the document's version after the action), but an
  assignment no longer bumps it, so it can repeat. Existing rows keep their order.
- Journal entries of assignments stored the assignee as one display text, with the id
  appended in parentheses when two users shared a name. They become the two paths the
  journal writes now: `assignee.display_name` and, where an id was given,
  `assignee.id`.

The downgrade is lossy by nature: 0008 keys the journal by `(document_id, version)`, which
cannot hold several entries of one version (assignments keep the version). Entries that
share a version are merged into one: the decision of that version if there is one (an
action other than `assign`; a decision bumps the version, so there is at most one), else
the newest entry, keeps its actor, action and time, and gets the `changes` of every merged
entry concatenated in journal order. No change is lost; who made each assignment and when
is. Upgrading again numbers the merged entries 1, 2, ... by version. The downgrade keeps
the `assignee.id` / `assignee.display_name` paths (the 0008 code shows them like any other
path); it does not rebuild the old "Name (id)" text.

Revision ID: 0009
Revises: 0008
"""

import json
import re
from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

_NAME_WITH_ID = re.compile(r"^(?P<name>.*) \((?P<id>[0-9a-f-]{36})\)$")


def _split(value: str | None) -> tuple[str | None, str | None]:
    if value is None:
        return None, None
    match = _NAME_WITH_ID.match(value)
    if match is None:
        return value, None
    return match["name"], match["id"]


def _assignee_changes(change: dict[str, Any]) -> list[dict[str, Any]]:
    before_name, before_id = _split(change.get("before"))
    after_name, after_id = _split(change.get("after"))
    result = []
    if before_id is not None or after_id is not None:
        result.append({"path": "assignee.id", "before": before_id, "after": after_id})
    if before_name != after_name:
        result.append({"path": "assignee.display_name", "before": before_name, "after": after_name})
    return result


def _merge_entries_sharing_a_version() -> None:
    """One entry per `(document_id, version)` for the 0008 key (module docstring)."""
    bind = op.get_bind()
    rows = bind.execute(
        sa.text(
            """
            SELECT document_id, version, sequence, action, changes FROM review_changes
            WHERE (document_id, version) IN (
                SELECT document_id, version FROM review_changes
                GROUP BY document_id, version HAVING count(*) > 1
            )
            ORDER BY document_id, version, sequence
            """
        )
    ).all()
    groups: dict[tuple[Any, int], list[Any]] = {}
    for row in rows:
        groups.setdefault((row.document_id, row.version), []).append(row)
    for (document_id, _version), entries in groups.items():
        decisions = [entry for entry in entries if entry.action != "assign"]
        keeper = decisions[0] if decisions else entries[-1]
        changes = [change for entry in entries for change in entry.changes]
        bind.execute(
            sa.text(
                "UPDATE review_changes SET changes = CAST(:changes AS jsonb) "
                "WHERE document_id = :document_id AND sequence = :sequence"
            ),
            {
                "changes": json.dumps(changes),
                "document_id": document_id,
                "sequence": keeper.sequence,
            },
        )
        bind.execute(
            sa.text(
                "DELETE FROM review_changes WHERE document_id = :document_id "
                "AND sequence = ANY(:others)"
            ),
            {
                "document_id": document_id,
                "others": [entry.sequence for entry in entries if entry is not keeper],
            },
        )


def upgrade() -> None:
    op.add_column(
        "documents",
        sa.Column("assignment_version", sa.Integer(), server_default=sa.text("1"), nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_documents_assignment_version_positive"), "documents", "assignment_version >= 1"
    )

    op.add_column("review_changes", sa.Column("sequence", sa.Integer(), nullable=True))
    op.execute(
        """
        UPDATE review_changes AS entry SET sequence = numbered.sequence
        FROM (
            SELECT document_id, version,
                   row_number() OVER (PARTITION BY document_id ORDER BY version) AS sequence
            FROM review_changes
        ) AS numbered
        WHERE entry.document_id = numbered.document_id AND entry.version = numbered.version
        """
    )
    op.alter_column("review_changes", "sequence", nullable=False)
    op.execute("ALTER TABLE review_changes DROP CONSTRAINT IF EXISTS review_changes_pkey")
    op.execute("ALTER TABLE review_changes DROP CONSTRAINT IF EXISTS pk_review_changes")
    op.create_primary_key(op.f("pk_review_changes"), "review_changes", ["document_id", "sequence"])

    bind = op.get_bind()
    rows = bind.execute(
        sa.text(
            "SELECT document_id, sequence, changes FROM review_changes "
            "WHERE jsonb_path_exists(changes, '$[*] ? (@.path == \"assignee\")')"
        )
    ).all()
    for row in rows:
        changes: list[dict[str, Any]] = []
        for change in row.changes:
            if change.get("path") == "assignee":
                changes.extend(_assignee_changes(change))
            else:
                changes.append(change)
        if changes != row.changes:
            bind.execute(
                sa.text(
                    "UPDATE review_changes SET changes = CAST(:changes AS jsonb) "
                    "WHERE document_id = :document_id AND sequence = :sequence"
                ),
                {
                    "changes": json.dumps(changes),
                    "document_id": row.document_id,
                    "sequence": row.sequence,
                },
            )


def downgrade() -> None:
    _merge_entries_sharing_a_version()
    op.drop_constraint(op.f("pk_review_changes"), "review_changes", type_="primary")
    # The name 0008 gave it (the naming convention of `db.models`).
    op.create_primary_key(op.f("pk_review_changes"), "review_changes", ["document_id", "version"])
    op.drop_column("review_changes", "sequence")

    op.drop_constraint(op.f("ck_documents_assignment_version_positive"), "documents", type_="check")
    op.drop_column("documents", "assignment_version")
