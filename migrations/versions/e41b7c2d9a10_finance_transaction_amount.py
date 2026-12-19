# module:finance
"""finance transactions keep only the default-currency amount

Revision ID: e41b7c2d9a10
Revises: c9e59d303bc1
Create Date: 2026-12-19 10:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e41b7c2d9a10"
down_revision: str | Sequence[str] | None = "c9e59d303bc1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # The converted amount is kept as `amount`. The entered amount, its currency,
    # and the rate are dropped, so each transaction is in the default currency only.
    op.drop_column("finance_transactions", "amount")
    op.drop_column("finance_transactions", "currency")
    op.drop_column("finance_transactions", "rate")
    op.alter_column("finance_transactions", "amount_default", new_column_name="amount")


def downgrade() -> None:
    raise NotImplementedError(
        "The entered amounts and currencies were dropped, so this cannot be undone."
    )
