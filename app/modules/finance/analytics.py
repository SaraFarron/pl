from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, NamedTuple

from app.core.i18n import format_month

TOP_CATEGORIES = 10
OTHER = "Other"
NO_DATA = "nodata"  # a category that is left out of the category chart


class Entry(NamedTuple):
    day: date
    kind: str
    category: str
    amount: Decimal  # in the default currency


class DebtPoint(NamedTuple):
    day: date
    debt_id: int
    amount: Decimal  # the balance, in the default currency
    closed_on: date | None


def month_of(day: date) -> date:
    return day.replace(day=1)


def add_months(month: date, count: int) -> date:
    index = month.year * 12 + month.month - 1 + count
    return date(index // 12, index % 12 + 1, 1)


def month_range(first: date, last: date) -> list[date]:
    """The first day of every month from `first` to `last`, both inclusive."""
    count = (last.year - first.year) * 12 + last.month - first.month + 1
    return [add_months(first, step) for step in range(max(count, 0))]


def debt_by_month(points: Sequence[DebtPoint], months: Sequence[date]) -> list[Decimal]:
    """What was still owed at the end of each month: every open debt's latest balance.

    A debt counts until its closing date, so a debt closed in a month is left out from
    that month on. `points` must hold all of the user's balances, not only the months.
    """
    ordered = sorted(points, key=lambda point: point.day)
    latest: dict[int, DebtPoint] = {}
    totals: list[Decimal] = []
    seen = 0
    for month in months:
        end = add_months(month, 1)
        while seen < len(ordered) and ordered[seen].day < end:
            latest[ordered[seen].debt_id] = ordered[seen]
            seen += 1
        totals.append(
            sum(
                (
                    point.amount
                    for point in latest.values()
                    if point.closed_on is None or point.closed_on >= end
                ),
                Decimal(0),
            )
        )
    return totals


def _margin(profit: Decimal, income: Decimal) -> Decimal | None:
    return profit / income * 100 if income else None


def _change(previous: Decimal, current: Decimal) -> Decimal | None:
    return (current / previous - 1) * 100 if previous else None


@dataclass(frozen=True)
class MonthRow:
    month: date
    income: Decimal
    expenses: Decimal
    cumulative_profit: Decimal
    yoy_income: Decimal | None  # percent change against the same month last year
    debt: Decimal  # still owed at the end of the month

    @property
    def profit(self) -> Decimal:
        return self.income - self.expenses

    @property
    def margin(self) -> Decimal | None:
        return _margin(self.profit, self.income)


@dataclass(frozen=True)
class Dashboard:
    months: list[MonthRow]
    categories: list[tuple[str, Decimal]]

    @property
    def income(self) -> Decimal:
        return sum((row.income for row in self.months), Decimal(0))

    @property
    def expenses(self) -> Decimal:
        return sum((row.expenses for row in self.months), Decimal(0))

    @property
    def profit(self) -> Decimal:
        return self.income - self.expenses

    @property
    def margin(self) -> Decimal | None:
        return _margin(self.profit, self.income)

    @property
    def has_activity(self) -> bool:
        return any(row.income or row.expenses for row in self.months)


def build_dashboard(
    entries: Sequence[Entry],
    first: date,
    last: date,
    debt_points: Sequence[DebtPoint] = (),
) -> Dashboard:
    """Totals for the months from `first` to `last`, both inclusive.

    Year-over-year income reads the months before `first`, so `entries` must hold
    all of the user's entries, not only the ones in the period. `debt_points` must
    hold all of the user's debt balances for the same reason.
    """
    by_month: defaultdict[tuple[date, str], Decimal] = defaultdict(Decimal)
    for entry in entries:
        by_month[month_of(entry.day), entry.kind] += entry.amount

    periods = month_range(first, last)
    debt = debt_by_month(debt_points, periods)
    months: list[MonthRow] = []
    cumulative = Decimal(0)
    for month, owed in zip(periods, debt, strict=True):
        income = by_month[month, "income"]
        expenses = by_month[month, "expense"]
        cumulative += income - expenses
        previous_income = by_month[add_months(month, -12), "income"]
        months.append(
            MonthRow(
                month=month,
                income=income,
                expenses=expenses,
                cumulative_profit=cumulative,
                yoy_income=_change(previous_income, income),
                debt=owed,
            )
        )

    spent: defaultdict[str, Decimal] = defaultdict(Decimal)
    end = add_months(last, 1)
    for entry in entries:
        if entry.kind == "expense" and first <= entry.day < end:
            spent[entry.category] += entry.amount
    with_data = [(name, amount) for name, amount in spent.items() if name != NO_DATA]
    ranked = sorted(with_data, key=lambda item: item[1], reverse=True)
    categories = ranked[:TOP_CATEGORIES]
    rest = sum((amount for _, amount in ranked[TOP_CATEGORIES:]), Decimal(0))
    if rest:
        categories.append((OTHER, rest))
    return Dashboard(months=months, categories=categories)


def _number(value: Decimal | None) -> float | None:
    return None if value is None else float(value)


def chart_payload(dashboard: Dashboard, currency: str) -> dict[str, Any]:
    rows = dashboard.months
    return {
        "currency": currency,
        "labels": [format_month(row.month) for row in rows],
        "income": [_number(row.income) for row in rows],
        "expenses": [_number(row.expenses) for row in rows],
        "profit": [_number(row.profit) for row in rows],
        "margin": [_number(row.margin) for row in rows],
        "cumulative": [_number(row.cumulative_profit) for row in rows],
        "yoy": [_number(row.yoy_income) for row in rows],
        "debt": [_number(row.debt) for row in rows],
        "categories": {
            "labels": [name for name, _ in dashboard.categories],
            "values": [_number(amount) for _, amount in dashboard.categories],
        },
    }
