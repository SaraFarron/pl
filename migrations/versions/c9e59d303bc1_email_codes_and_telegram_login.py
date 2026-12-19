# module:auth
"""email codes and telegram login

Revision ID: c9e59d303bc1
Revises: af46a1b83f2e
Create Date: 2026-12-19 10:18:21.240366

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c9e59d303bc1"
down_revision: str | Sequence[str] | None = "9f4c2a7d1e53"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "email_codes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("purpose", sa.String(length=16), nullable=False),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.add_column(
        "users",
        sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True),
    )
    # Accounts that exist before this revision were never asked for a code. Treat them
    # as verified, or their password sign in would stop working.
    op.execute("UPDATE users SET email_verified_at = created_at")
    op.alter_column(
        "users", "email", existing_type=sa.String(length=254), nullable=True
    )


def downgrade() -> None:
    # Telegram accounts have no email, which the old schema cannot store.
    op.execute("DELETE FROM users WHERE email IS NULL")
    op.alter_column(
        "users", "email", existing_type=sa.String(length=254), nullable=False
    )
    op.drop_column("users", "email_verified_at")
    op.drop_table("email_codes")
