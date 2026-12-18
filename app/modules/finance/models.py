from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Date,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.modules.auth.models import utcnow


class FinanceSettings(Base):
    __tablename__ = "finance_settings"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    default_currency: Mapped[str] = mapped_column(String(3))


class Transaction(Base):
    __tablename__ = "finance_transactions"
    __table_args__ = (
        Index(
            "ix_finance_transactions_user_kind_category", "user_id", "kind", "category"
        ),
        Index("ix_finance_transactions_user_occurred_on", "user_id", "occurred_on"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    # "income" or "expense". The service checks the value before it is stored.
    kind: Mapped[str] = mapped_column(String(8))
    occurred_on: Mapped[date] = mapped_column(Date)
    # The amount as entered, in `currency`.
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    currency: Mapped[str] = mapped_column(String(3))
    # Units of the default currency per unit of `currency`, on `occurred_on`.
    rate: Mapped[Decimal] = mapped_column(Numeric(18, 8))
    # The amount in the default currency. Stored, so old totals do not move with rates.
    amount_default: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    category: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class Debt(Base):
    """Money the user owes. Not income or expense: no Transaction is written for it."""

    __tablename__ = "finance_debts"
    __table_args__ = (Index("ix_finance_debts_user_id", "user_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    # Who the money is owed to, or a name for the debt.
    creditor: Mapped[str] = mapped_column(String(120))
    # Fixed at creation. Every balance of this debt is in this currency.
    currency: Mapped[str] = mapped_column(String(3))
    # Entered by the user. Nothing sets these from the balances.
    opened_on: Mapped[date | None] = mapped_column(Date)
    closed_on: Mapped[date | None] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class DebtBalance(Base):
    """What a debt was on one date. The history of a debt is its rows, in date order."""

    __tablename__ = "finance_debt_balances"
    __table_args__ = (
        UniqueConstraint(
            "debt_id", "as_of", name="uq_finance_debt_balances_debt_as_of"
        ),
        Index("ix_finance_debt_balances_user_as_of", "user_id", "as_of"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    debt_id: Mapped[int] = mapped_column(
        ForeignKey("finance_debts.id", ondelete="CASCADE")
    )
    # The date the balance was true on. A debt has at most one row per date.
    as_of: Mapped[date] = mapped_column(Date)
    # Still owed on `as_of`, in the debt's currency, as entered.
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    # Units of the default currency per unit of the debt's currency, on `as_of`.
    rate: Mapped[Decimal] = mapped_column(Numeric(18, 8))
    # `amount` in the default currency. Stored, so old values do not move with rates.
    amount_default: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    # Paid since the previous row. Set only on payments. NULL on a plain balance.
    payment: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    # "manual" for entries in the app, "legacy-import" for the notebook import.
    source: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
