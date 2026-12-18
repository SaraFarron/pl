"""Import the debt balances from the sarapl notebook into pl.

The notebook's `data` dict maps each month-end date ("28.07.2025") to that month's
figures. Only `debt` is read. It is null before 2024, or a dict of creditor -> the
amount still owed on that date. A creditor missing from a month has no value that
month. Nothing is filled in for it: no zero, no closing.

The notebook is read with `ast` and never run. Values may be sums of numbers, as in
the notebook; nothing else is evaluated. The currency is not in the notebook, so
--currency is required and is never guessed.
"""

import argparse
import ast
import json
import operator
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import SessionLocal
from app.modules.auth.models import User
from app.modules.finance import debts, service
from app.modules.finance.models import Debt, DebtBalance
from app.modules.finance.service import FinanceError

DATA_NAME = "data"
DEBT_KEY = "debt"
DATE_FORMAT = "%d.%m.%Y"
CENT = Decimal("0.01")
OPERATORS: dict[type[ast.operator], Callable[[Decimal, Decimal], Decimal]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}


class LegacyError(Exception):
    """The notebook does not have the expected shape. Nothing is imported."""


class Balance(NamedTuple):
    as_of: date
    creditor: str
    amount: Decimal


@dataclass
class Reading:
    balances: list[Balance] = field(default_factory=list)
    # Months whose debt is null or has no "debt" key. Nothing is imported for them.
    months_without_debts: int = 0
    # Values that cannot be stored as written, such as a negative balance. Left out.
    rejected: list[str] = field(default_factory=list)


@dataclass
class Plan:
    new_debts: list[str] = field(default_factory=list)
    new_balances: list[Balance] = field(default_factory=list)
    # Existing debts that get new balances, by lowercased creditor name.
    existing: dict[str, Debt] = field(default_factory=dict)
    unchanged: int = 0
    conflicts: list[str] = field(default_factory=list)


def read_notebook(path: Path) -> Reading:
    try:
        cells = json.loads(path.read_text(encoding="utf-8"))["cells"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise LegacyError(f"{path} is not a Jupyter notebook.") from exc
    definitions: list[ast.Dict] = []
    stores = 0
    for index, cell in enumerate(cells):
        if cell.get("cell_type") != "code":
            continue
        try:
            tree = ast.parse("".join(cell.get("source", [])))
        except SyntaxError as exc:
            raise LegacyError(f"Code cell {index} does not parse: {exc.msg}.") from exc
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id == DATA_NAME:
                if isinstance(node.ctx, ast.Store):
                    stores += 1
            if (
                isinstance(node, ast.Subscript)
                and isinstance(node.ctx, ast.Store)
                and isinstance(node.value, ast.Name)
                and node.value.id == DATA_NAME
            ):
                raise LegacyError(f"Code cell {index} changes `data` in place.")
        for statement in tree.body:
            if (
                isinstance(statement, ast.Assign)
                and any(
                    isinstance(target, ast.Name) and target.id == DATA_NAME
                    for target in statement.targets
                )
                and isinstance(statement.value, ast.Dict)
            ):
                definitions.append(statement.value)
    if stores != 1 or len(definitions) != 1:
        raise LegacyError(
            "Expected exactly one `data = {...}` literal in the notebook."
        )
    return _read_months(definitions[0])


def _read_months(node: ast.Dict) -> Reading:
    reading = Reading()
    months: set[date] = set()
    for key, value in _entries(node, "Keys of `data`").items():
        as_of = _parse_month(key)
        if as_of in months:
            raise LegacyError(f"{key} appears twice in `data`.")
        months.add(as_of)
        if as_of > service.today():
            reading.rejected.append(f"{key}: the date is in the future")
            continue
        if not isinstance(value, ast.Dict):
            raise LegacyError(f"{key} must map to a dict.")
        debt_node = _entries(value, f"Keys of {key}").get(DEBT_KEY)
        if debt_node is None or _is_null(debt_node):
            reading.months_without_debts += 1
            continue
        if not isinstance(debt_node, ast.Dict):
            raise LegacyError(f"{key}: `debt` must be null or a dict of balances.")
        _read_creditors(reading, as_of, debt_node)
    return reading


def _read_creditors(reading: Reading, as_of: date, node: ast.Dict) -> None:
    label = as_of.strftime(DATE_FORMAT)
    seen: set[str] = set()
    for raw_name, value in _entries(node, f"Creditors on {label}").items():
        name = debts.normalize_creditor(raw_name)
        if name.casefold() in seen:
            raise LegacyError(f"{label}: {name!r} appears twice.")
        seen.add(name.casefold())
        amount = _evaluate(value)
        problem = _problem(amount)
        if problem is None:
            reading.balances.append(Balance(as_of, name, amount))
        else:
            reading.rejected.append(f"{label} {name}: {amount}, {problem}")


def _problem(amount: Decimal) -> str | None:
    if amount < 0:
        return "negative. A debt balance cannot be below zero; check the source"
    if amount != amount.quantize(CENT):
        return "more than two decimal places"
    if amount > service.MAX_AMOUNT:
        return "too large"
    return None


def _entries(node: ast.Dict, what: str) -> dict[str, ast.expr]:
    entries: dict[str, ast.expr] = {}
    for key_node, value_node in zip(node.keys, node.values, strict=True):
        if not (isinstance(key_node, ast.Constant) and isinstance(key_node.value, str)):
            raise LegacyError(f"{what} must all be plain strings.")
        if key_node.value in entries:
            raise LegacyError(f"{what}: {key_node.value!r} appears twice.")
        entries[key_node.value] = value_node
    return entries


def _parse_month(key: str) -> date:
    try:
        return datetime.strptime(key, DATE_FORMAT).date()
    except ValueError:
        raise LegacyError(f"{key!r} in `data` is not a dd.mm.yyyy date.") from None


def _is_null(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


def _evaluate(node: ast.expr) -> Decimal:
    """A number, or a sum or product of numbers, as written in the source."""
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        # repr keeps the number as written: 67269.67 stays 67269.67 in Decimal.
        return Decimal(repr(node.value))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub | ast.UAdd):
        value = _evaluate(node.operand)
        return -value if isinstance(node.op, ast.USub) else value
    if isinstance(node, ast.BinOp) and type(node.op) in OPERATORS:
        left, right = _evaluate(node.left), _evaluate(node.right)
        try:
            return OPERATORS[type(node.op)](left, right)
        except ArithmeticError as exc:
            raise LegacyError(f"Cannot evaluate {ast.unparse(node)}.") from exc
    raise LegacyError(
        f"Only numbers and + - * / are allowed, found {ast.unparse(node)}."
    )


def build_plan(db: Session, user: User, currency: str, balances: list[Balance]) -> Plan:
    """Compare the notebook with the user's debts. Reads only; nothing is written."""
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
                    f"stored {current}, notebook {balance.amount}."
                )
    return plan


def apply_plan(db: Session, user: User, plan: Plan, currency: str) -> int:
    if plan.conflicts:
        raise LegacyError("Resolve the conflicts before importing.")
    # Price every balance before writing, so a failed rate fetch changes nothing.
    priced = [
        (balance, *debts.price(db, user, currency, balance.as_of, balance.amount))
        for balance in plan.new_balances
    ]
    created: dict[str, Debt] = {}
    for name in plan.new_debts:
        debt = Debt(user_id=user.id, creditor=name, currency=currency)
        db.add(debt)
        created[name.casefold()] = debt
    db.flush()
    for balance, rate, amount_default in priced:
        key = balance.creditor.casefold()
        debt = plan.existing[key] if key in plan.existing else created[key]
        db.add(
            DebtBalance(
                user_id=user.id,
                debt_id=debt.id,
                as_of=balance.as_of,
                amount=balance.amount,
                rate=rate,
                amount_default=amount_default,
                source=debts.SOURCE_LEGACY,
            )
        )
    db.commit()
    return len(priced)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--email", required=True, help="Email of the pl account that owns the debts"
    )
    parser.add_argument(
        "--source", required=True, type=Path, help="Path to the notebook, main.ipynb"
    )
    parser.add_argument(
        "--currency",
        required=True,
        help="Currency of the notebook amounts. The notebook does not name one.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write new balances. Without this flag, only show the planned import.",
    )
    args = parser.parse_args()
    try:
        reading = read_notebook(args.source)
        currency = service.validate_currency(args.currency)
    except (LegacyError, FinanceError) as exc:
        parser.error(str(exc))

    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == args.email))
        if user is None:
            parser.error(f"No pl account found for {args.email!r}")
        if not user.is_active:
            parser.error("The selected pl account is inactive")

        plan = build_plan(db, user, currency, reading.balances)
        print(f"Account: {user.email}")
        print(f"Debt currency: {currency}")
        print(f"Balances in the notebook: {len(reading.balances)}")
        print(f"Months with no debt data, not imported: {reading.months_without_debts}")
        print(f"Already present (exact match): {plan.unchanged}")
        print(f"New debts: {', '.join(plan.new_debts) or 'none'}")
        print(f"To import: {len(plan.new_balances)}")
        for line in reading.rejected:
            print(f"Rejected, not imported: {line}")
        for line in plan.conflicts:
            print(f"Conflict: {line}")
        if plan.conflicts:
            parser.exit(1, "Nothing imported. Resolve the conflicts first.\n")
        if not args.apply:
            print("Dry run only. Add --apply to import these balances.")
            return
        try:
            count = apply_plan(db, user, plan, currency)
        except (LegacyError, FinanceError) as exc:
            parser.error(str(exc))
        print(f"Imported balances: {count}")


if __name__ == "__main__":
    main()
