import math
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.i18n import gettext as _
from app.modules.auth.models import User
from app.modules.finance import analytics, fx
from app.modules.finance.models import Debt, DebtBalance, FinanceSettings, Transaction

DEFAULT_CURRENCY = "EUR"
KINDS = ("income", "expense")
MAX_CATEGORY_LENGTH = 64
MAX_AMOUNT = Decimal("999999999999.99")
SUGGESTION_LIMIT = 8
RECENT_LIMIT = 10
TRANSACTIONS_PAGE_SIZE = 50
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


def parse_day(raw: str) -> date:
    try:
        day = date.fromisoformat(raw)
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
    if currency == get_default_currency(db, user):
        return
    rows = list(db.scalars(select(Transaction).where(Transaction.user_id == user.id)))
    balances = list(
        db.scalars(select(DebtBalance).where(DebtBalance.user_id == user.id))
    )
    debt_currencies = dict(
        db.execute(select(Debt.id, Debt.currency).where(Debt.user_id == user.id)).all()
    )
    # Fetch every rate before changing a row, so a failed fetch changes nothing.
    try:
        row_rates = fx.rates_for(
            ((row.occurred_on, row.currency) for row in rows), currency
        )
        balance_rates = fx.rates_for(
            ((balance.as_of, debt_currencies[balance.debt_id]) for balance in balances),
            currency,
        )
    except fx.FxError as exc:
        raise FinanceError(str(exc)) from exc
    for row in rows:
        row.rate = row_rates[(row.occurred_on, row.currency)]
        row.amount_default = _convert(row.amount, row.rate)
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


def add_entries(db: Session, user: User, entries: list[NewEntry]) -> list[Transaction]:
    """Save entries in batches, with one commit at the end.

    Rates are fetched first, in one request per currency. If a fetch fails,
    nothing is saved.
    """
    default = get_default_currency(db, user)
    try:
        rates = fx.rates_for(
            ((entry.occurred_on, entry.currency) for entry in entries), default
        )
    except fx.FxError as exc:
        raise FinanceError(str(exc)) from exc
    transactions = [
        Transaction(
            user_id=user.id,
            kind=entry.kind,
            occurred_on=entry.occurred_on,
            amount=entry.amount,
            currency=entry.currency,
            rate=rates[(entry.occurred_on, entry.currency)],
            amount_default=_convert(
                entry.amount, rates[(entry.occurred_on, entry.currency)]
            ),
            category=entry.category,
        )
        for entry in entries
    ]
    for start in range(0, len(transactions), BATCH_SIZE):
        db.add_all(transactions[start : start + BATCH_SIZE])
        db.flush()
    db.commit()
    return transactions


EntryKey = tuple[date, str, Decimal, str, str]


def entry_key(entry: NewEntry) -> EntryKey:
    return (entry.occurred_on, entry.kind, entry.amount, entry.currency, entry.category)


def saved_keys(db: Session, user: User, entries: list[NewEntry]) -> set[EntryKey]:
    """Which of `entries` the user already has saved. One query for all."""
    if not entries:
        return set()
    days = [entry.occurred_on for entry in entries]
    saved = db.execute(
        select(
            Transaction.occurred_on,
            Transaction.kind,
            Transaction.amount,
            Transaction.currency,
            Transaction.category,
        ).where(
            Transaction.user_id == user.id,
            Transaction.occurred_on.between(min(days), max(days)),
        )
    )
    existing = {
        (d, kind, amount, currency, category)
        for d, kind, amount, currency, category in saved
    }
    return existing & {entry_key(entry) for entry in entries}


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
    """The user's own categories of this kind that start with what was typed.

    The most used come first. An empty prefix returns the most used categories.
    """
    prefix = normalize_category(typed)
    query = select(Transaction.category).where(
        Transaction.user_id == user.id, Transaction.kind == kind
    )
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
            Transaction.amount_default,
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


def transactions_page(
    db: Session, user: User, page: int
) -> tuple[list[Transaction], int, int]:
    """One page of the user's transactions, newest first.

    Returns the rows, the page shown (the last one if `page` is past the end),
    and the page count.
    """
    total = db.scalar(
        select(func.count(Transaction.id)).where(Transaction.user_id == user.id)
    )
    pages = max(1, math.ceil((total or 0) / TRANSACTIONS_PAGE_SIZE))
    page = min(page, pages)
    query = (
        select(Transaction)
        .where(Transaction.user_id == user.id)
        .order_by(Transaction.occurred_on.desc(), Transaction.id.desc())
        .offset((page - 1) * TRANSACTIONS_PAGE_SIZE)
        .limit(TRANSACTIONS_PAGE_SIZE)
    )
    return list(db.scalars(query)), page, pages


def update_transaction(
    db: Session,
    user: User,
    transaction: Transaction,
    *,
    kind: str,
    amount: Decimal,
    currency: str,
    occurred_on: date,
    category: str,
) -> Transaction:
    """Change a saved transaction.

    Its rate is fetched again only if the date or currency changes. Checks and
    fetches come before the first change, so a refused edit changes nothing.
    """
    entry = check_entry(
        kind=kind,
        amount=amount,
        currency=currency,
        occurred_on=occurred_on,
        category=category,
    )
    rate = transaction.rate
    if (entry.occurred_on, entry.currency) != (
        transaction.occurred_on,
        transaction.currency,
    ):
        try:
            rates = fx.rates_for(
                [(entry.occurred_on, entry.currency)], get_default_currency(db, user)
            )
        except fx.FxError as exc:
            raise FinanceError(str(exc)) from exc
        rate = rates[(entry.occurred_on, entry.currency)]
    transaction.kind = entry.kind
    transaction.occurred_on = entry.occurred_on
    transaction.amount = entry.amount
    transaction.currency = entry.currency
    transaction.rate = rate
    transaction.amount_default = _convert(entry.amount, rate)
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
