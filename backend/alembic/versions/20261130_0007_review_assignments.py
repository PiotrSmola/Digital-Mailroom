"""Add review assignees and due dates to documents."""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("documents", sa.Column("review_assignee_id", sa.Uuid(), nullable=True))
    op.add_column("documents", sa.Column("review_due_on", sa.Date(), nullable=True))
    op.create_foreign_key(
        "fk_documents_review_assignee_id_users",
        "documents",
        "users",
        ["review_assignee_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_documents_review_assignee_id", "documents", ["review_assignee_id"])
    op.create_index("ix_documents_review_due_on", "documents", ["review_due_on"])


def downgrade() -> None:
    op.drop_index("ix_documents_review_due_on", table_name="documents")
    op.drop_index("ix_documents_review_assignee_id", table_name="documents")
    op.drop_constraint("fk_documents_review_assignee_id_users", "documents", type_="foreignkey")
    op.drop_column("documents", "review_due_on")
    op.drop_column("documents", "review_assignee_id")
