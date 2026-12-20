"""Debts: what the user owes, kept as dated balances.

A debt is not income or expense. Nothing here writes a Transaction, so the dashboard,
categories and charts do not change when debts do.
"""

import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, NamedTuple

from sqlalchemy import ColumnElement, Select, and_, delete, func, select
from sqlalchemy.orm import Session

from app.core.i18n import gettext as _
from app.modules.auth.models import User
from app.modules.finance import analytics, fx, service
from app.modules.finance.models import Debt, DebtBalance
from app.modules.finance.service import FinanceError
from app.modules.finance.sorting import Sort

MAX_CREDITOR_LENGTH = 120
SUGGESTION_LIMIT = 8
CENT = Decimal("0.01")
SOURCE_MANUAL = "manual"
SOURCE_LEGACY = "legacy-import"
SOURCE_CSV = "csv-import"
DEFAULT_SORT = Sort("creditor")


class Balance(NamedTuple):
    as_of: date
    creditor: str
    amount: Decimal


@dataclass
class Plan:
    new_debts: list[str] = field(default_factory=list)
    new_balances: list[Balance] = field(default_factory=list)
    # Existing debts that get new balances, by lowercased creditor name.
    existing: dict[str, Debt] = field(default_factory=dict)
    unchanged: int = 0
    conflicts: list[str] = field(default_factory=list)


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


DEBTS_PAGE_SIZE = 50
# The SQL value each sort column orders by. Creditors sort without case.
SORT_COLUMNS: dict[str, Any] = {
    "creditor": func.lower(Debt.creditor),
    "currency": Debt.currency,
    "balance": DebtBalance.amount,
    "default": DebtBalance.amount_default,
    "as_of": DebtBalance.as_of,
    "status": Debt.closed_on.is_not(None),
}


@dataclass(frozen=True)
class DebtFilter:
    """Which debts the list shows. An empty field does not filter.

    The dates and amounts are those of each debt's latest balance.
    """

    start: date | None = None
    end: date | None = None
    # Any of these creditors. Each is matched without case and spacing.
    creditors: tuple[str, ...] = ()
    low: Decimal | None = None
    high: Decimal | None = None


@dataclass(frozen=True)
class DebtsPage:
    # Each debt with its latest balance, if it has one.
    rows: list[tuple[Debt, DebtBalance | None]]
    # The page shown: the last one if the requested page is past the end.
    page: int
    pages: int
    # Every debt that matches the filter, not only this page.
    count: int
    total: Decimal


def _creditor_key(raw: str) -> str:
    return " ".join(raw.split()).lower()


def _latest_ids(user: User) -> Select[tuple[int]]:
    """The id of each debt's latest balance: the last by date, then by id."""
    ranked = (
        select(
            DebtBalance.id.label("balance_id"),
            func.row_number()
            .over(
                partition_by=DebtBalance.debt_id,
                order_by=(DebtBalance.as_of.desc(), DebtBalance.id.desc()),
            )
            .label("rank"),
        )
        .where(DebtBalance.user_id == user.id)
        .subquery()
    )
    return select(ranked.c.balance_id).where(ranked.c.rank == 1)


def _latest_on(user: User) -> ColumnElement[bool]:
    """Joins each debt to its latest balance. A debt with no balance still matches."""
    return and_(Debt.id == DebtBalance.debt_id, DebtBalance.id.in_(_latest_ids(user)))


def _matching(user: User, found: DebtFilter) -> list[ColumnElement[bool]]:
    clauses: list[ColumnElement[bool]] = [Debt.user_id == user.id]
    if found.start is not None:
        clauses.append(DebtBalance.as_of >= found.start)
    if found.end is not None:
        clauses.append(DebtBalance.as_of <= found.end)
    names = {_creditor_key(name) for name in found.creditors} - {""}
    if names:
        clauses.append(func.lower(Debt.creditor).in_(sorted(names)))
    if found.low is not None:
        clauses.append(DebtBalance.amount_default >= found.low)
    if found.high is not None:
        clauses.append(DebtBalance.amount_default <= found.high)
    return clauses


def debts_page(
    db: Session, user: User, page: int, found: DebtFilter, order: Sort
) -> DebtsPage:
    """One page of the user's matching debts in `order`, and the total they owe.

    Debts with no value for the sort column come last in either direction.
    """
    clauses = _matching(user, found)
    count, total = db.execute(
        select(
            func.count(Debt.id),
            func.coalesce(func.sum(DebtBalance.amount_default), 0),
        )
        .select_from(Debt)
        .outerjoin(DebtBalance, _latest_on(user))
        .where(*clauses)
    ).one()
    pages = max(1, math.ceil(count / DEBTS_PAGE_SIZE))
    page = min(page, pages)
    column = SORT_COLUMNS[order.column]
    ordering = (column.desc() if order.descending else column.asc()).nulls_last()
    rows = db.execute(
        select(Debt, DebtBalance)
        .select_from(Debt)
        .outerjoin(DebtBalance, _latest_on(user))
        .where(*clauses)
        .order_by(ordering, Debt.id.desc())
        .offset((page - 1) * DEBTS_PAGE_SIZE)
        .limit(DEBTS_PAGE_SIZE)
    ).all()
    return DebtsPage(
        rows=[(debt, balance) for debt, balance in rows],
        page=page,
        pages=pages,
        count=count,
        total=total,
    )


def owed_now(db: Session, user: User) -> Decimal:
    """Still owed in the default currency: the latest balance of each open debt.

    Not filtered by the list, so it always covers every open debt.
    """
    owed = db.scalar(
        select(func.coalesce(func.sum(DebtBalance.amount_default), 0))
        .select_from(Debt)
        .join(DebtBalance, _latest_on(user))
        .where(Debt.user_id == user.id, Debt.closed_on.is_(None))
    )
    return owed or Decimal(0)


def debt_points(db: Session, user: User) -> list[analytics.DebtPoint]:
    """Every balance of the user's debts in the default currency, with closing dates."""
    rows = db.execute(
        select(
            DebtBalance.as_of,
            DebtBalance.debt_id,
            DebtBalance.amount_default,
            Debt.closed_on,
        )
        .join(Debt, Debt.id == DebtBalance.debt_id)
        .where(DebtBalance.user_id == user.id)
    )
    return [analytics.DebtPoint(*row) for row in rows]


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


def with_closings(balances: Sequence[Balance]) -> list[Balance]:
    """The balances, plus a zero for each creditor missing from a later date.

    A file lists every debt still owed on each of its dates. A creditor absent from a
    date after its first row was paid off by then. The caller passes one currency.
    """
    names: dict[str, str] = {}
    first: dict[str, date] = {}
    present: set[tuple[str, date]] = set()
    for balance in balances:
        key = balance.creditor.casefold()
        names.setdefault(key, balance.creditor)
        first[key] = min(first.get(key, balance.as_of), balance.as_of)
        present.add((key, balance.as_of))
    dates = sorted({balance.as_of for balance in balances})
    closings = [
        Balance(as_of, names[key], Decimal(0))
        for as_of in dates
        for key in names
        if first[key] < as_of and (key, as_of) not in present
    ]
    return [*balances, *closings]


def build_plan(db: Session, user: User, currency: str, balances: list[Balance]) -> Plan:
    """Compare balances in one currency with the user's debts. Reads only."""
    plan = Plan()
    matches: defaultdict[str, list[Debt]] = defaultdict(list)
    for debt in db.scalars(
        select(Debt).where(Debt.user_id == user.id, Debt.currency == currency)
    ):
        matches[debt.creditor.casefold()].append(debt)
    stored = {
        (debt_id, as_of): amount
        for debt_id, as_of, amount in db.execute(
            select(DebtBalance.debt_id, DebtBalance.as_of, DebtBalance.amount).where(
                DebtBalance.user_id == user.id
            )
        ).all()
    }
    new_names: set[str] = set()
    ambiguous: set[str] = set()
    for balance in balances:
        key = balance.creditor.casefold()
        found = matches.get(key, [])
        if len(found) > 1:
            if key not in ambiguous:
                ambiguous.add(key)
                plan.conflicts.append(
                    f"{balance.creditor}: {len(found)} debts in {currency}. "
                    "Merge or rename them first."
                )
        elif not found:
            if key not in new_names:
                new_names.add(key)
                plan.new_debts.append(balance.creditor)
            plan.new_balances.append(balance)
        else:
            plan.existing[key] = found[0]
            current = stored.get((found[0].id, balance.as_of))
            if current is None:
                plan.new_balances.append(balance)
            elif current == balance.amount:
                plan.unchanged += 1
            else:
                plan.conflicts.append(
                    f"{balance.creditor} on {balance.as_of:%d.%m.%Y}: "
                    f"stored {current}, import {balance.amount}."
                )
    return plan


def apply_plans(
    db: Session, user: User, plans: Sequence[tuple[str, Plan]], source: str
) -> int:
    """Write each currency's plan in one commit. A failed rate fetch writes nothing."""
    for _currency, plan in plans:
        if plan.conflicts:
            raise FinanceError(_("Resolve the conflicts before importing."))
    # Price every balance before writing, so a failed rate fetch changes nothing.
    priced = [
        (
            currency,
            plan,
            balance,
            *price(db, user, currency, balance.as_of, balance.amount),
        )
        for currency, plan in plans
        for balance in plan.new_balances
    ]
    created: dict[tuple[str, str], Debt] = {}
    for currency, plan in plans:
        for name in plan.new_debts:
            debt = Debt(user_id=user.id, creditor=name, currency=currency)
            db.add(debt)
            created[currency, name.casefold()] = debt
    db.flush()
    for currency, plan, balance, rate, amount_default in priced:
        key = balance.creditor.casefold()
        debt = plan.existing[key] if key in plan.existing else created[currency, key]
        db.add(
            DebtBalance(
                user_id=user.id,
                debt_id=debt.id,
                as_of=balance.as_of,
                amount=balance.amount,
                rate=rate,
                amount_default=amount_default,
                source=source,
            )
        )
    db.commit()
    return len(priced)
