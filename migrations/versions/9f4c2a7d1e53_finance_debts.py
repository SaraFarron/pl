# module:finance
"""finance debts

Revision ID: 9f4c2a7d1e53
Revises: 3c8d5f1e7a42
Create Date: 2026-12-18 15:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "9f4c2a7d1e53"
down_revision: str | Sequence[str] | None = "3c8d5f1e7a42"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "finance_debts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("creditor", sa.String(length=120), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("opened_on", sa.Date(), nullable=True),
        sa.Column("closed_on", sa.Date(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_finance_debts_user_id", "finance_debts", ["user_id"], unique=False
    )
    op.create_table(
        "finance_debt_balances",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("debt_id", sa.Integer(), nullable=False),
        sa.Column("as_of", sa.Date(), nullable=False),
        sa.Column("amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("rate", sa.Numeric(precision=18, scale=8), nullable=False),
        sa.Column("amount_default", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("payment", sa.Numeric(precision=14, scale=2), nullable=True),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["debt_id"], ["finance_debts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "debt_id", "as_of", name="uq_finance_debt_balances_debt_as_of"
        ),
    )
    op.create_index(
        "ix_finance_debt_balances_user_as_of",
        "finance_debt_balances",
        ["user_id", "as_of"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_finance_debt_balances_user_as_of", table_name="finance_debt_balances"
    )
    op.drop_table("finance_debt_balances")
    op.drop_index("ix_finance_debts_user_id", table_name="finance_debts")
    op.drop_table("finance_debts")
