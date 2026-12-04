"""api contract: uploader, page count, finding target, login failures, list indexes

- `documents.uploaded_by` (FK users, SET NULL) for the reviewer scope rule, and
  `documents.page_count` for the page previews.
- `validation_results.target` (`extracted` | `final`) so the findings about approved
  data live next to the pipeline's; the index gains the column.
- `login_failures` for the sign-in rate limit.
- Indexes: a reviewer's inbox (department, status, created_at), a reviewer's own uploads
  without a department, and the `duplicate` rule's lookup on
  `coalesce(final, extracted)` (seller NIP, number).

Idempotent: every object is created only when it is missing. Databases migrated from a
linear history of an earlier branch (0002 -> 0003 -> 0003_trainees -> 0004) already
have all of it, but are stamped `0004`, whose ancestors in today's graph do not include
0003, so the merge 0005 runs this migration a second time
(`tests/integration/test_migrations.py`).

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-28 00:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INVOICE_DATA = "coalesce(final, extracted)"


def _columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def _indexes(table: str) -> set[str | None]:
    return {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(table)}


def _constraints(table: str) -> set[str | None]:
    inspector = sa.inspect(op.get_bind())
    names = {check["name"] for check in inspector.get_check_constraints(table)}
    return names | {key["name"] for key in inspector.get_foreign_keys(table)}


def _has_table(table: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(table)


def upgrade() -> None:
    documents = _columns("documents")
    if "uploaded_by" not in documents:
        op.add_column("documents", sa.Column("uploaded_by", sa.Uuid(), nullable=True))
    if "page_count" not in documents:
        op.add_column("documents", sa.Column("page_count", sa.Integer(), nullable=True))
    constraints = _constraints("documents")
    if "fk_documents_uploaded_by_users" not in constraints:
        op.create_foreign_key(
            op.f("fk_documents_uploaded_by_users"),
            "documents",
            "users",
            ["uploaded_by"],
            ["id"],
            ondelete="SET NULL",
        )
    if "ck_documents_page_count_not_negative" not in constraints:
        op.create_check_constraint(
            op.f("ck_documents_page_count_not_negative"), "documents", "page_count >= 0"
        )
    indexes = _indexes("documents")
    if "ix_documents_department_status_created_at" not in indexes:
        op.create_index(
            "ix_documents_department_status_created_at",
            "documents",
            ["department", "status", "created_at"],
        )
    if "ix_documents_uploaded_by_no_department" not in indexes:
        op.create_index(
            "ix_documents_uploaded_by_no_department",
            "documents",
            ["uploaded_by"],
            postgresql_where=sa.text("department IS NULL"),
        )
    if "ix_documents_invoice_duplicate_key" not in indexes:
        op.create_index(
            "ix_documents_invoice_duplicate_key",
            "documents",
            [
                sa.text(f"({_INVOICE_DATA} -> 'seller' ->> 'nip')"),
                sa.text(f"({_INVOICE_DATA} ->> 'number')"),
            ],
        )

    if "target" not in _columns("validation_results"):
        op.add_column(
            "validation_results",
            sa.Column(
                "target",
                sa.Enum(
                    "extracted",
                    "final",
                    name="target",
                    native_enum=False,
                    create_constraint=True,
                    length=32,
                ),
                server_default="extracted",
                nullable=False,
            ),
        )
    indexes = _indexes("validation_results")
    if "ix_validation_results_document_id_stage" in indexes:
        op.drop_index("ix_validation_results_document_id_stage", table_name="validation_results")
    if "ix_validation_results_document_id_target_stage" not in indexes:
        op.create_index(
            "ix_validation_results_document_id_target_stage",
            "validation_results",
            ["document_id", "target", "stage"],
        )

    if not _has_table("login_failures"):
        op.create_table(
            "login_failures",
            sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
            sa.Column("email", sa.String(length=320), nullable=False),
            sa.Column("address", sa.String(length=64), nullable=False),
            sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("id", name=op.f("pk_login_failures")),
        )
    indexes = _indexes("login_failures")
    for name, columns in (
        ("ix_login_failures_email_attempted_at", ["email", "attempted_at"]),
        ("ix_login_failures_address_attempted_at", ["address", "attempted_at"]),
        ("ix_login_failures_attempted_at", ["attempted_at"]),
    ):
        if name not in indexes:
            op.create_index(name, "login_failures", columns)


def downgrade() -> None:
    op.drop_table("login_failures")

    op.drop_index("ix_validation_results_document_id_target_stage", table_name="validation_results")
    op.create_index(
        "ix_validation_results_document_id_stage", "validation_results", ["document_id", "stage"]
    )
    # Drops the column's CHECK constraint with it.
    op.drop_column("validation_results", "target")

    op.drop_index("ix_documents_invoice_duplicate_key", table_name="documents")
    op.drop_index("ix_documents_uploaded_by_no_department", table_name="documents")
    op.drop_index("ix_documents_department_status_created_at", table_name="documents")
    op.drop_constraint(op.f("ck_documents_page_count_not_negative"), "documents", type_="check")
    op.drop_constraint(op.f("fk_documents_uploaded_by_users"), "documents", type_="foreignkey")
    op.drop_column("documents", "page_count")
    op.drop_column("documents", "uploaded_by")
