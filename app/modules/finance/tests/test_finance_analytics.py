from datetime import date
from decimal import Decimal

from app.modules.finance import analytics
from app.modules.finance.analytics import Entry


def entry(day: date, kind: str, category: str, amount: str) -> Entry:
    return Entry(day, kind, category, Decimal(amount))


def test_add_months_wraps_the_year() -> None:
    assert analytics.add_months(date(2026, 12, 1), 1) == date(2027, 1, 1)
    assert analytics.add_months(date(2026, 1, 1), -12) == date(2025, 1, 1)


def test_month_range_is_inclusive_and_empty_when_reversed() -> None:
    assert analytics.month_range(date(2026, 11, 1), date(2027, 1, 1)) == [
        date(2026, 11, 1),
        date(2026, 12, 1),
        date(2027, 1, 1),
    ]
    assert analytics.month_range(date(2027, 1, 1), date(2026, 11, 1)) == []


def test_monthly_totals_and_cumulative_profit() -> None:
    entries = [
        entry(date(2026, 1, 3), "income", "salary", "1000"),
        entry(date(2026, 1, 9), "expense", "food", "400"),
        entry(date(2026, 2, 1), "income", "salary", "1000"),
        entry(date(2026, 2, 5), "expense", "food", "1500"),
    ]

    dashboard = analytics.build_dashboard(entries, date(2026, 1, 1), date(2026, 2, 1))

    assert [row.profit for row in dashboard.months] == [Decimal(600), Decimal(-500)]
    assert [row.cumulative_profit for row in dashboard.months] == [
        Decimal(600),
        Decimal(100),
    ]
    assert dashboard.income == Decimal(2000)
    assert dashboard.expenses == Decimal(1900)
    assert dashboard.margin == Decimal(5)


def test_margin_is_none_without_income() -> None:
    entries = [entry(date(2026, 1, 9), "expense", "food", "400")]

    dashboard = analytics.build_dashboard(entries, date(2026, 1, 1), date(2026, 1, 1))

    assert dashboard.months[0].margin is None
    assert dashboard.margin is None
    assert dashboard.has_activity


def test_year_over_year_reads_months_before_the_period() -> None:
    entries = [
        entry(date(2025, 3, 2), "income", "salary", "1000"),
        entry(date(2026, 3, 2), "income", "salary", "1500"),
    ]

    dashboard = analytics.build_dashboard(entries, date(2026, 2, 1), date(2026, 3, 1))

    assert dashboard.months[0].yoy_income is None
    assert dashboard.months[1].yoy_income == Decimal(50)


def test_categories_keep_top_ten_and_fold_the_rest_into_other() -> None:
    entries = [
        entry(date(2026, 1, day), "expense", f"cat{day}", str(day * 10))
        for day in range(1, 13)
    ]

    dashboard = analytics.build_dashboard(entries, date(2026, 1, 1), date(2026, 1, 1))

    names = [name for name, _ in dashboard.categories]
    assert names == [f"cat{day}" for day in range(12, 2, -1)] + [analytics.OTHER]
    assert dashboard.categories[-1][1] == Decimal(30)


def test_nodata_category_is_left_out() -> None:
    entries = [
        entry(date(2026, 1, 1), "expense", "nodata", "900"),
        entry(date(2026, 1, 2), "expense", "food", "400"),
    ]

    dashboard = analytics.build_dashboard(entries, date(2026, 1, 1), date(2026, 1, 1))

    assert dashboard.categories == [("food", Decimal(400))]


def test_chart_payload_uses_null_for_missing_values() -> None:
    entries = [entry(date(2026, 1, 9), "expense", "food", "400")]
    dashboard = analytics.build_dashboard(entries, date(2026, 1, 1), date(2026, 1, 1))

    payload = analytics.chart_payload(dashboard, "EUR")

    assert payload["labels"] == ["Jan 2026"]
    assert payload["margin"] == [None]
    assert payload["yoy"] == [None]
    assert payload["expenses"] == [400.0]
    assert payload["categories"] == {"labels": ["food"], "values": [400.0]}


def test_debt_by_month_keeps_each_debts_latest_balance_until_it_closes() -> None:
    points = [
        analytics.DebtPoint(date(2026, 1, 28), 1, Decimal(100), None),
        analytics.DebtPoint(date(2026, 2, 28), 1, Decimal(60), date(2026, 3, 5)),
        analytics.DebtPoint(date(2026, 2, 28), 2, Decimal(40), None),
        analytics.DebtPoint(date(2026, 3, 28), 2, Decimal(10), None),
    ]
    months = [date(2026, 1, 1), date(2026, 2, 1), date(2026, 3, 1), date(2026, 4, 1)]

    totals = analytics.debt_by_month(points, months)

    assert totals == [Decimal(100), Decimal(100), Decimal(10), Decimal(10)]


def test_dashboard_and_chart_carry_the_debt_per_month() -> None:
    points = [analytics.DebtPoint(date(2026, 1, 9), 1, Decimal(300), None)]

    dashboard = analytics.build_dashboard(
        [], date(2026, 1, 1), date(2026, 2, 1), points
    )
    payload = analytics.chart_payload(dashboard, "RUB")

    assert [row.debt for row in dashboard.months] == [Decimal(300), Decimal(300)]
    assert payload["debt"] == [300.0, 300.0]
