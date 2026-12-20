"""Read a CSV of debt balances, check its rows, and plan the import.

One row is one balance: the date it was owed, the creditor, what was still owed, and
the currency. Rows match the user's debts by creditor and currency, as the notebook
import does. A creditor with no debt in that currency makes a new debt. A creditor
missing from a later date of the file was paid off by then, so it gets a zero there.
"""

from dataclasses import dataclass
from datetime import date

from sqlalchemy.orm import Session

from app.core.i18n import gettext as _
from app.modules.auth.models import User
from app.modules.finance import csv_import, debts, service
from app.modules.finance.debts import Balance, Plan
from app.modules.finance.service import FinanceError

COLUMNS = ("as_of", "creditor", "amount", "currency")


@dataclass
class BalanceRow:
    values: dict[str, str]
    error: str | None = None
    # Set by check_rows for a row with no error.
    currency: str = ""
    balance: Balance | None = None


def read_rows(content: bytes) -> list[dict[str, str]]:
    return csv_import.read_table(content, COLUMNS)


def check_rows(rows: list[BalanceRow]) -> None:
    """Set each row's balance or error. The same debt and date may appear only once."""
    seen: set[tuple[str, str, date]] = set()
    for row in rows:
        row.error = None
        row.currency = ""
        row.balance = None
        try:
            currency = service.validate_currency(row.values["currency"].upper())
            creditor = debts.normalize_creditor(row.values["creditor"])
            as_of = service.parse_day(row.values["as_of"])
            amount = service.parse_amount(row.values["amount"], allow_zero=True)
        except FinanceError as exc:
            row.error = str(exc)
            continue
        key = (currency, creditor.casefold(), as_of)
        if key in seen:
            row.error = _("This debt and date are already in the file.")
            continue
        seen.add(key)
        row.currency = currency
        row.balance = Balance(as_of, creditor, amount)


def plan_rows(
    db: Session, user: User, rows: list[BalanceRow]
) -> list[tuple[str, Plan]]:
    """One plan per currency, in the order the currencies first appear. Reads only."""
    by_currency: dict[str, list[Balance]] = {}
    for row in rows:
        if row.balance is not None:
            by_currency.setdefault(row.currency, []).append(row.balance)
    return [
        (
            currency,
            debts.build_plan(db, user, currency, debts.with_closings(balances)),
        )
        for currency, balances in by_currency.items()
    ]
