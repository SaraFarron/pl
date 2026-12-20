import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.orm import Session

from app.core.i18n import gettext as _
from app.modules.auth.models import User
from app.modules.finance import analytics, fx
from app.modules.finance.models import Debt, DebtBalance, FinanceSettings, Transaction
from app.modules.finance.sorting import Sort

DEFAULT_CURRENCY = "EUR"
KINDS = ("income", "expense")
MAX_CATEGORY_LENGTH = 64
MAX_AMOUNT = Decimal("999999999999.99")
SUGGESTION_LIMIT = 8
RECENT_LIMIT = 10
TRANSACTIONS_PAGE_SIZE = 50
TRANSACTION_COLUMNS = {
    "date": Transaction.occurred_on,
    "category": Transaction.category,
    "amount": Transaction.amount,
}
TRANSACTION_SORT = Sort("date", descending=True)
CENT = Decimal("0.01")
# Rows per INSERT batch. Each batch is flushed; the commit comes once, at the end.
BATCH_SIZE = 500


class FinanceError(Exception):
    """Input that cannot be saved. The message is safe to show."""


def today() -> date:
    return datetime.now(UTC).date()


def normalize_category(raw: str) -> str:
    return " ".join(raw.split()).lower()


def parse_amount(raw: str, *, allow_zero: bool = False) -> Decimal:
    try:
        amount = Decimal(raw.strip())
    except InvalidOperation:
        raise FinanceError(_("Enter an amount, for example 12.50.")) from None
    minimum = _("of zero or more") if allow_zero else _("greater than zero")
    if not amount.is_finite() or amount < 0 or (amount == 0 and not allow_zero):
        raise FinanceError(_("Enter an amount {minimum}.", minimum=minimum))
    if amount != amount.quantize(CENT):
        raise FinanceError(_("Use at most two decimal places."))
    if amount > MAX_AMOUNT:
        raise FinanceError(_("That amount is too large."))
    return amount


DAY_FORMAT = "%d.%m.%Y"


def format_day(day: date) -> str:
    return day.strftime(DAY_FORMAT)


def read_day(raw: str) -> date:
    # Forms show and take dd.mm.yyyy. yyyy-mm-dd is still read, for CSV files.
    try:
        return datetime.strptime(raw, DAY_FORMAT).date()
    except ValueError:
        return date.fromisoformat(raw)


def parse_day(raw: str) -> date:
    try:
        day = read_day(raw)
    except ValueError:
        raise FinanceError(_("Enter a valid date.")) from None
    if day > today():
        raise FinanceError(_("The date cannot be in the future."))
    return day


def validate_currency(currency: str) -> str:
    if currency not in fx.CURRENCIES:
        raise FinanceError(_("Choose a currency from the list."))
    return currency


def _convert(amount: Decimal, rate: Decimal) -> Decimal:
    return (amount * rate).quantize(CENT, rounding=ROUND_HALF_UP)


def get_default_currency(db: Session, user: User) -> str:
    row = db.get(FinanceSettings, user.id)
    return row.default_currency if row is not None else DEFAULT_CURRENCY


def set_default_currency(db: Session, user: User, raw_currency: str) -> None:
    currency = validate_currency(raw_currency)
    previous = get_default_currency(db, user)
    if currency == previous:
        return
    rows = list(db.scalars(select(Transaction).where(Transaction.user_id == user.id)))
    balances = list(
        db.scalars(select(DebtBalance).where(DebtBalance.user_id == user.id))
    )
    debt_currencies = dict(
        db.execute(select(Debt.id, Debt.currency).where(Debt.user_id == user.id)).all()
    )
    # Fetch every rate before changing a row, so a failed fetch changes nothing.
    # Transactions are stored in the old default currency, so they convert from it.
    try:
        row_rates = fx.rates_for(
            ((row.occurred_on, previous) for row in rows), currency
        )
        balance_rates = fx.rates_for(
            ((balance.as_of, debt_currencies[balance.debt_id]) for balance in balances),
            currency,
        )
    except fx.FxError as exc:
        raise FinanceError(str(exc)) from exc
    for row in rows:
        row.amount = _convert(row.amount, row_rates[(row.occurred_on, previous)])
    for balance in balances:
        balance.rate = balance_rates[(balance.as_of, debt_currencies[balance.debt_id])]
        balance.amount_default = _convert(balance.amount, balance.rate)
    row_settings = db.get(FinanceSettings, user.id)
    if row_settings is None:
        db.add(FinanceSettings(user_id=user.id, default_currency=currency))
    else:
        row_settings.default_currency = currency
    db.commit()


@dataclass(frozen=True)
class NewEntry:
    """A checked entry, ready to save. The category is already normalized."""

    kind: str
    amount: Decimal
    currency: str
    occurred_on: date
    category: str


def check_entry(
    *,
    kind: str,
    amount: Decimal,
    currency: str,
    occurred_on: date,
    category: str,
) -> NewEntry:
    if kind not in KINDS:
        raise FinanceError(_("Choose income or expense."))
    name = normalize_category(category)
    if not name:
        raise FinanceError(_("Enter a category."))
    if len(name) > MAX_CATEGORY_LENGTH:
        raise FinanceError(
            _("Keep the category under {limit} characters.", limit=MAX_CATEGORY_LENGTH)
        )
    return NewEntry(
        kind=kind,
        amount=amount,
        currency=validate_currency(currency),
        occurred_on=occurred_on,
        category=name,
    )


def converted_amounts(
    db: Session, user: User, entries: Sequence[NewEntry]
) -> list[Decimal]:
    """Each entry's amount in the default currency, at the rate for its date.

    Rates come in one request per currency. A failed request raises FinanceError.
    """
    default = get_default_currency(db, user)
    try:
        rates = fx.rates_for(
            ((entry.occurred_on, entry.currency) for entry in entries), default
        )
    except fx.FxError as exc:
        raise FinanceError(str(exc)) from exc
    return [
        _convert(entry.amount, rates[(entry.occurred_on, entry.currency)])
        for entry in entries
    ]


def add_entries(db: Session, user: User, entries: list[NewEntry]) -> list[Transaction]:
    """Save entries in batches, with one commit at the end.

    Rates are fetched first, in one request per currency. If a fetch fails,
    nothing is saved.
    """
    amounts = converted_amounts(db, user, entries)
    transactions = [
        Transaction(
            user_id=user.id,
            kind=entry.kind,
            occurred_on=entry.occurred_on,
            amount=amount,
            category=entry.category,
        )
        for entry, amount in zip(entries, amounts, strict=True)
    ]
    for start in range(0, len(transactions), BATCH_SIZE):
        db.add_all(transactions[start : start + BATCH_SIZE])
        db.flush()
    db.commit()
    return transactions


def already_saved(db: Session, user: User, entries: list[NewEntry]) -> list[bool]:
    """For each entry, whether the user already has the same one saved.

    An entry matches on its date, kind, converted amount and category. One query.
    """
    if not entries:
        return []
    amounts = converted_amounts(db, user, entries)
    days = [entry.occurred_on for entry in entries]
    saved = {
        tuple(row)
        for row in db.execute(
            select(
                Transaction.occurred_on,
                Transaction.kind,
                Transaction.amount,
                Transaction.category,
            ).where(
                Transaction.user_id == user.id,
                Transaction.occurred_on.between(min(days), max(days)),
            )
        )
    }
    return [
        (entry.occurred_on, entry.kind, amount, entry.category) in saved
        for entry, amount in zip(entries, amounts, strict=True)
    ]


def add_transaction(
    db: Session,
    user: User,
    *,
    kind: str,
    amount: Decimal,
    currency: str,
    occurred_on: date,
    category: str,
) -> Transaction:
    entry = check_entry(
        kind=kind,
        amount=amount,
        currency=currency,
        occurred_on=occurred_on,
        category=category,
    )
    [transaction] = add_entries(db, user, [entry])
    return transaction


def suggest_categories(db: Session, user: User, kind: str, typed: str) -> list[str]:
    """The user's own categories that start with what was typed, most used first.

    `kind` limits them to income or expense. An empty `kind` allows both. An empty
    prefix returns the most used categories.
    """
    prefix = normalize_category(typed)
    query = select(Transaction.category).where(Transaction.user_id == user.id)
    if kind:
        query = query.where(Transaction.kind == kind)
    if prefix:
        query = query.where(Transaction.category.startswith(prefix, autoescape=True))
    query = (
        query.group_by(Transaction.category)
        .order_by(func.count().desc(), Transaction.category)
        .limit(SUGGESTION_LIMIT)
    )
    return list(db.scalars(query))


def list_entries(db: Session, user: User) -> list[analytics.Entry]:
    rows = db.execute(
        select(
            Transaction.occurred_on,
            Transaction.kind,
            Transaction.category,
            Transaction.amount,
        ).where(Transaction.user_id == user.id)
    )
    return [analytics.Entry(*row) for row in rows]


def recent_transactions(db: Session, user: User) -> list[Transaction]:
    query = (
        select(Transaction)
        .where(Transaction.user_id == user.id)
        .order_by(Transaction.occurred_on.desc(), Transaction.id.desc())
        .limit(RECENT_LIMIT)
    )
    return list(db.scalars(query))


def get_transaction(db: Session, user: User, transaction_id: int) -> Transaction | None:
    return db.scalar(
        select(Transaction).where(
            Transaction.id == transaction_id, Transaction.user_id == user.id
        )
    )


@dataclass(frozen=True)
class TransactionFilter:
    """Which transactions the page lists. An empty field does not filter."""

    start: date | None = None
    end: date | None = None
    # Any of these categories. Each is matched exactly, after normalizing it.
    categories: tuple[str, ...] = ()
    low: Decimal | None = None
    high: Decimal | None = None


@dataclass(frozen=True)
class TransactionsPage:
    rows: list[Transaction]
    # The page shown: the last one if the requested page is past the end.
    page: int
    pages: int
    # Every transaction that matches the filter, not only this page.
    count: int
    total: Decimal


def _matching(user: User, found: TransactionFilter) -> list[ColumnElement[bool]]:
    clauses: list[ColumnElement[bool]] = [Transaction.user_id == user.id]
    if found.start is not None:
        clauses.append(Transaction.occurred_on >= found.start)
    if found.end is not None:
        clauses.append(Transaction.occurred_on <= found.end)
    names = {normalize_category(name) for name in found.categories} - {""}
    if names:
        clauses.append(Transaction.category.in_(sorted(names)))
    if found.low is not None:
        clauses.append(Transaction.amount >= found.low)
    if found.high is not None:
        clauses.append(Transaction.amount <= found.high)
    return clauses


def transactions_page(
    db: Session, user: User, page: int, found: TransactionFilter, order: Sort
) -> TransactionsPage:
    """One page of the user's matching transactions in `order`, and their total.

    Ties keep the newest first, so pages do not shuffle between requests.
    """
    clauses = _matching(user, found)
    column = TRANSACTION_COLUMNS[order.column]
    ordering = column.desc() if order.descending else column.asc()
    count, total = db.execute(
        select(
            func.count(Transaction.id), func.coalesce(func.sum(Transaction.amount), 0)
        ).where(*clauses)
    ).one()
    pages = max(1, math.ceil(count / TRANSACTIONS_PAGE_SIZE))
    page = min(page, pages)
    query = (
        select(Transaction)
        .where(*clauses)
        .order_by(ordering, Transaction.id.desc())
        .offset((page - 1) * TRANSACTIONS_PAGE_SIZE)
        .limit(TRANSACTIONS_PAGE_SIZE)
    )
    return TransactionsPage(
        rows=list(db.scalars(query)),
        page=page,
        pages=pages,
        count=count,
        total=total,
    )


def update_transaction(
    db: Session,
    user: User,
    transaction: Transaction,
    *,
    kind: str,
    amount: Decimal,
    occurred_on: date,
    category: str,
) -> Transaction:
    """Change a saved transaction. The amount is in the default currency.

    Nothing is fetched, so an edit works while the rate service is down.
    """
    entry = check_entry(
        kind=kind,
        amount=amount,
        currency=get_default_currency(db, user),
        occurred_on=occurred_on,
        category=category,
    )
    transaction.kind = entry.kind
    transaction.occurred_on = entry.occurred_on
    transaction.amount = entry.amount
    transaction.category = entry.category
    db.commit()
    return transaction


def delete_transaction(db: Session, user: User, transaction_id: int) -> bool:
    transaction = db.scalar(
        select(Transaction).where(
            Transaction.id == transaction_id, Transaction.user_id == user.id
        )
    )
    if transaction is None:
        return False
    db.delete(transaction)
    db.commit()
    return True
