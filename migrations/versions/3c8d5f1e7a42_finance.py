# module:finance
"""finance

Revision ID: 3c8d5f1e7a42
Revises: af46a1b83f2e
Create Date: 2026-12-17 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "3c8d5f1e7a42"
down_revision: str | Sequence[str] | None = "af46a1b83f2e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "finance_settings",
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("default_currency", sa.String(length=3), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id"),
    )
    op.create_table(
        "finance_transactions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("occurred_on", sa.Date(), nullable=False),
        sa.Column("amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("rate", sa.Numeric(precision=18, scale=8), nullable=False),
        sa.Column("amount_default", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("category", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_finance_transactions_user_kind_category",
        "finance_transactions",
        ["user_id", "kind", "category"],
        unique=False,
    )
    op.create_index(
        "ix_finance_transactions_user_occurred_on",
        "finance_transactions",
        ["user_id", "occurred_on"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_finance_transactions_user_occurred_on", table_name="finance_transactions"
    )
    op.drop_index(
        "ix_finance_transactions_user_kind_category", table_name="finance_transactions"
    )
    op.drop_table("finance_transactions")
    op.drop_table("finance_settings")
