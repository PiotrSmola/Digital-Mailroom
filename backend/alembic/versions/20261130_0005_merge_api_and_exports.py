"""Merge the API and accounting migrations.

Revision ID: 0005
Revises: 0003, 0004
"""

revision = "0005"
down_revision = ("0003", "0004")
branch_labels = None
depends_on = None


def upgrade() -> None:
    """The preceding migrations already created both schemas."""


def downgrade() -> None:
    """Keep both parent revisions at the merge boundary."""
