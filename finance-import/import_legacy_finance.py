"""Import monthly aggregates prepared from sarapl/main.ipynb into pl finance."""

import argparse
import csv
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from sqlalchemy import select

from app.core.db import SessionLocal
from app.modules.auth.models import User
from app.modules.finance import fx, service
from app.modules.finance.models import Transaction

CENT = Decimal("0.01")
ROWS_PATH = Path(__file__).with_name("transactions.csv")


def load_rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as source:
        rows = list(csv.DictReader(source))
    required = {"occurred_on", "kind", "amount", "currency", "category"}
    if not rows or not required.issubset(rows[0]):
        raise ValueError(f"{path} is empty or missing columns: {sorted(required)}")
    for row in rows:
        date.fromisoformat(row["occurred_on"])
        amount = Decimal(row["amount"])
        if amount <= 0 or amount != amount.quantize(CENT):
            raise ValueError(f"Invalid amount in {row!r}")
        if row["kind"] not in service.KINDS:
            raise ValueError(f"Invalid transaction kind in {row!r}")
        if row["currency"] not in fx.CURRENCIES:
            raise ValueError(f"Unsupported currency in {row!r}")
        if not row["category"] or len(row["category"]) > service.MAX_CATEGORY_LENGTH:
            raise ValueError(f"Invalid category in {row!r}")
    return rows


def row_key(row: Transaction | dict[str, str]) -> tuple[object, ...]:
    if isinstance(row, Transaction):
        return (
            row.occurred_on,
            row.kind,
            row.amount,
            row.currency,
            row.category,
        )
    return (
        date.fromisoformat(row["occurred_on"]),
        row["kind"],
        Decimal(row["amount"]),
        row["currency"],
        service.normalize_category(row["category"]),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--email",
        required=True,
        help="Email of the pl account that owns the imported data",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write new records. Without this flag, only show the planned import.",
    )
    args = parser.parse_args()
    rows = load_rows(ROWS_PATH)

    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == args.email))
        if user is None:
            parser.error(f"No pl account found for {args.email!r}")
        if not user.is_active:
            parser.error("The selected pl account is inactive")

        existing = list(
            db.scalars(select(Transaction).where(Transaction.user_id == user.id))
        )
        known = {row_key(row) for row in existing}
        pending = [row for row in rows if row_key(row) not in known]
        default_currency = service.get_default_currency(db, user)
        print(f"Account: {user.email}")
        print(f"Target default currency: {default_currency}")
        print(f"Source monthly rows: {len(rows)}")
        print(f"Already present (exact match): {len(rows) - len(pending)}")
        print(f"To import: {len(pending)}")
        if not args.apply:
            print("Dry run only. Add --apply to import these rows.")
            return

        inserted: list[Transaction] = []
        for row in pending:
            amount = Decimal(row["amount"])
            occurred_on = date.fromisoformat(row["occurred_on"])
            currency = row["currency"]
            rate = fx.get_rate(occurred_on, currency, default_currency)
            amount_default = (amount * rate).quantize(CENT, rounding=ROUND_HALF_UP)
            inserted.append(
                Transaction(
                    user_id=user.id,
                    kind=row["kind"],
                    occurred_on=occurred_on,
                    amount=amount,
                    currency=currency,
                    rate=rate,
                    amount_default=amount_default,
                    category=service.normalize_category(row["category"]),
                )
            )
        db.add_all(inserted)
        db.commit()
        print(f"Imported: {len(inserted)}")


if __name__ == "__main__":
    main()
