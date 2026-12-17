from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Date, DateTime, ForeignKey, Index, Numeric, String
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
