"""Store absent document data as SQL NULL so invoice lookups can fall back."""

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("UPDATE documents SET final = NULL WHERE final = 'null'::jsonb")
    op.execute("UPDATE documents SET extracted = NULL WHERE extracted = 'null'::jsonb")


def downgrade() -> None:
    """Both forms represented absent data before this revision."""
