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
    # Several entries may share a version now: keep the newest per version.
    op.execute(
        """
        DELETE FROM review_changes AS entry
        USING review_changes AS newer
        WHERE entry.document_id = newer.document_id
          AND entry.version = newer.version
          AND entry.sequence < newer.sequence
        """
    )
    op.drop_constraint(op.f("pk_review_changes"), "review_changes", type_="primary")
    op.create_primary_key("review_changes_pkey", "review_changes", ["document_id", "version"])
    op.drop_column("review_changes", "sequence")

    op.drop_constraint(op.f("ck_documents_assignment_version_positive"), "documents", type_="check")
    op.drop_column("documents", "assignment_version")
