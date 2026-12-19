"""Debts: what the user owes, kept as dated balances.

A debt is not income or expense. Nothing here writes a Transaction, so the dashboard,
categories and charts do not change when debts do.
"""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.i18n import gettext as _
from app.modules.auth.models import User
from app.modules.finance import fx, service
from app.modules.finance.models import Debt, DebtBalance
from app.modules.finance.service import FinanceError

MAX_CREDITOR_LENGTH = 120
SUGGESTION_LIMIT = 8
CENT = Decimal("0.01")
SOURCE_MANUAL = "manual"
SOURCE_LEGACY = "legacy-import"


def normalize_creditor(raw: str) -> str:
    name = " ".join(raw.split())
    if not name:
        raise FinanceError(_("Enter a creditor or a name for the debt."))
    if len(name) > MAX_CREDITOR_LENGTH:
        raise FinanceError(
            _("Keep the name under {limit} characters.", limit=MAX_CREDITOR_LENGTH)
        )
    return name


def suggest_creditors(db: Session, user: User, typed: str) -> list[str]:
    """The user's creditor names that start with what was typed, most used first."""
    prefix = " ".join(typed.split()).lower()
    query = select(Debt.creditor).where(Debt.user_id == user.id)
    if prefix:
        query = query.where(
            func.lower(Debt.creditor).startswith(prefix, autoescape=True)
        )
    query = (
        query.group_by(Debt.creditor)
        .order_by(func.count().desc(), Debt.creditor)
        .limit(SUGGESTION_LIMIT)
    )
    return list(db.scalars(query))


def price(
    db: Session, user: User, currency: str, day: date, amount: Decimal
) -> tuple[Decimal, Decimal]:
    """The rate on `day`, and the amount in the default currency, as stored."""
    default = service.get_default_currency(db, user)
    try:
        rate = fx.get_rate(day, currency, default)
    except fx.FxError as exc:
        raise FinanceError(str(exc)) from exc
    return rate, (amount * rate).quantize(CENT, rounding=ROUND_HALF_UP)


def list_debts(db: Session, user: User) -> list[tuple[Debt, DebtBalance | None]]:
    """Each of the user's debts with its latest balance, if it has one."""
    debts = list(
        db.scalars(
            select(Debt).where(Debt.user_id == user.id).order_by(Debt.creditor, Debt.id)
        )
    )
    latest: dict[int, DebtBalance] = {}
    balances = db.scalars(
        select(DebtBalance)
        .where(DebtBalance.user_id == user.id)
        .order_by(DebtBalance.as_of, DebtBalance.id)
    )
    for balance in balances:
        # Ordered by date, so the last row seen for a debt is its latest.
        latest[balance.debt_id] = balance
    return [(debt, latest.get(debt.id)) for debt in debts]


def owed_now(rows: list[tuple[Debt, DebtBalance | None]]) -> Decimal:
    """Still owed in the default currency: the latest balance of each open debt."""
    return sum(
        (
            balance.amount_default
            for debt, balance in rows
            if balance is not None and debt.closed_on is None
        ),
        Decimal(0),
    )


def get_debt(db: Session, user: User, debt_id: int) -> Debt | None:
    return db.scalar(select(Debt).where(Debt.id == debt_id, Debt.user_id == user.id))


def latest_balance(db: Session, user: User, debt: Debt) -> DebtBalance | None:
    return db.scalar(
        select(DebtBalance)
        .where(DebtBalance.user_id == user.id, DebtBalance.debt_id == debt.id)
        .order_by(DebtBalance.as_of.desc(), DebtBalance.id.desc())
        .limit(1)
    )


def history(db: Session, user: User, debt: Debt) -> list[DebtBalance]:
    """Every balance of the debt, newest first."""
    return list(
        db.scalars(
            select(DebtBalance)
            .where(DebtBalance.user_id == user.id, DebtBalance.debt_id == debt.id)
            .order_by(DebtBalance.as_of.desc(), DebtBalance.id.desc())
        )
    )


def create_debt(
    db: Session,
    user: User,
    *,
    creditor: str,
    currency: str,
    opened_on: date | None,
    as_of: date,
    amount: Decimal,
) -> Debt:
    name = normalize_creditor(creditor)
    currency = service.validate_currency(currency)
    rate, amount_default = price(db, user, currency, as_of, amount)
    debt = Debt(user_id=user.id, creditor=name, currency=currency, opened_on=opened_on)
    db.add(debt)
    db.flush()
    db.add(
        DebtBalance(
            user_id=user.id,
            debt_id=debt.id,
            as_of=as_of,
            amount=amount,
            rate=rate,
            amount_default=amount_default,
            source=SOURCE_MANUAL,
        )
    )
    db.commit()
    db.refresh(debt)
    return debt


def update_debt(
    db: Session,
    user: User,
    debt: Debt,
    *,
    creditor: str,
    opened_on: date | None,
    closed_on: date | None,
) -> None:
    """Change the name and dates. Balances stay as they are; the currency is fixed."""
    if opened_on and closed_on and closed_on < opened_on:
        raise FinanceError(_("The closing date cannot be before the opening date."))
    debt.creditor = normalize_creditor(creditor)
    debt.opened_on = opened_on
    debt.closed_on = closed_on
    db.commit()


def delete_debt(db: Session, user: User, debt: Debt) -> None:
    db.execute(
        delete(DebtBalance).where(
            DebtBalance.user_id == user.id, DebtBalance.debt_id == debt.id
        )
    )
    db.delete(debt)
    db.commit()


def record_balance(
    db: Session, user: User, debt: Debt, *, as_of: date, amount: Decimal
) -> DebtBalance:
    _require_later_than_latest(db, user, debt, as_of)
    return _add_row(db, user, debt, as_of=as_of, amount=amount)


def record_payment(
    db: Session, user: User, debt: Debt, *, as_of: date, paid: Decimal
) -> DebtBalance:
    """Lower the latest balance by `paid`. Not an expense: no Transaction is written."""
    latest = latest_balance(db, user, debt)
    if latest is None:
        raise FinanceError(_("Record a balance before a payment."))
    _require_later_than_latest(db, user, debt, as_of)
    if paid > latest.amount:
        raise FinanceError(
            _(
                "The payment is more than the {amount} {currency} still owed.",
                amount=latest.amount,
                currency=debt.currency,
            )
        )
    return _add_row(
        db, user, debt, as_of=as_of, amount=latest.amount - paid, payment=paid
    )


def _require_later_than_latest(
    db: Session, user: User, debt: Debt, as_of: date
) -> None:
    # Entries form one chain, so a new row always comes after the last one.
    latest = latest_balance(db, user, debt)
    if latest is not None and as_of <= latest.as_of:
        raise FinanceError(
            _(
                "Use a date after {day}, the last record.",
                day=f"{latest.as_of:%d.%m.%Y}",
            )
        )


def _add_row(
    db: Session,
    user: User,
    debt: Debt,
    *,
    as_of: date,
    amount: Decimal,
    payment: Decimal | None = None,
) -> DebtBalance:
    rate, amount_default = price(db, user, debt.currency, as_of, amount)
    row = DebtBalance(
        user_id=user.id,
        debt_id=debt.id,
        as_of=as_of,
        amount=amount,
        rate=rate,
        amount_default=amount_default,
        payment=payment,
        source=SOURCE_MANUAL,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row
