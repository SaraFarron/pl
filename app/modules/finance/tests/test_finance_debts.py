from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.modules.auth.models import User
from app.modules.finance import analytics, debts, fx, service
from app.modules.finance.models import Debt, DebtBalance, Transaction
from app.modules.finance.service import FinanceError

JAN = date(2026, 1, 28)
FEB = date(2026, 2, 28)
MAR = date(2026, 3, 28)


def open_debt(
    db: Session,
    user: User,
    *,
    creditor: str = "alfa",
    amount: str = "100",
    as_of: date = JAN,
) -> Debt:
    # Rates in the test fixtures: 1 USD = 0.9 EUR on every day.
    return debts.create_debt(
        db,
        user,
        creditor=creditor,
        currency="USD",
        opened_on=None,
        as_of=as_of,
        amount=Decimal(amount),
    )


def test_a_new_debt_stores_the_amount_as_entered_and_converted(
    db: Session, ana: User
) -> None:
    debt = open_debt(db, ana)

    balance = debts.latest_balance(db, ana, debt)

    assert balance is not None
    assert balance.amount == Decimal("100")
    assert balance.rate == Decimal("0.9")
    assert balance.amount_default == Decimal("90.00")
    assert balance.source == "manual"


def test_payment_lowers_the_balance_and_is_not_a_transaction(
    db: Session, ana: User
) -> None:
    debt = open_debt(db, ana)

    row = debts.record_payment(db, ana, debt, as_of=FEB, paid=Decimal("30"))

    assert row.amount == Decimal("70")
    assert row.payment == Decimal("30")
    assert row.amount_default == Decimal("63.00")
    assert db.scalars(select(Transaction)).all() == []


def test_payment_cannot_exceed_what_is_still_owed(db: Session, ana: User) -> None:
    debt = open_debt(db, ana)

    with pytest.raises(FinanceError, match="still owed"):
        debts.record_payment(db, ana, debt, as_of=FEB, paid=Decimal("100.01"))
    assert len(debts.history(db, ana, debt)) == 1


def test_paying_off_the_full_balance_leaves_zero(db: Session, ana: User) -> None:
    debt = open_debt(db, ana)

    row = debts.record_payment(db, ana, debt, as_of=FEB, paid=Decimal("100"))

    assert row.amount == Decimal("0")


def test_a_new_record_must_be_dated_after_the_last_one(db: Session, ana: User) -> None:
    debt = open_debt(db, ana, as_of=FEB)

    with pytest.raises(FinanceError, match="after 28.02.2026"):
        debts.record_balance(db, ana, debt, as_of=JAN, amount=Decimal(5))
    with pytest.raises(FinanceError, match="after 28.02.2026"):
        debts.record_payment(db, ana, debt, as_of=FEB, paid=Decimal(5))


def test_history_is_kept_newest_first_and_each_row_keeps_its_own_rate(
    db: Session,
    ana: User,
    fake_rates: dict[tuple[str, str], Decimal],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    debt = open_debt(db, ana)
    debts.record_payment(db, ana, debt, as_of=FEB, paid=Decimal(10))
    # Only the rate for a new date changes. The fixture restores the table.
    monkeypatch.setitem(fake_rates, ("USD", "EUR"), Decimal("0.5"))

    debts.record_balance(db, ana, debt, as_of=MAR, amount=Decimal(80))

    history = debts.history(db, ana, debt)
    assert [row.as_of for row in history] == [MAR, FEB, JAN]
    # Earlier rows keep the rate of their own date, so the new rate does not move them.
    assert [row.amount_default for row in history] == [
        Decimal("40.00"),
        Decimal("81.00"),
        Decimal("90.00"),
    ]


def test_debts_do_not_change_income_expenses_or_categories(
    db: Session, ana: User
) -> None:
    service.add_transaction(
        db,
        ana,
        kind="income",
        amount=Decimal(500),
        currency="EUR",
        occurred_on=JAN,
        category="salary",
    )
    service.add_transaction(
        db,
        ana,
        kind="expense",
        amount=Decimal(120),
        currency="EUR",
        occurred_on=JAN,
        category="food",
    )
    first, last = date(2026, 1, 1), date(2026, 3, 1)
    dashboard_before = analytics.build_dashboard(
        service.list_entries(db, ana), first, last
    )
    categories_before = service.suggest_categories(db, ana, "expense", "")

    debt = open_debt(db, ana)
    debts.record_payment(db, ana, debt, as_of=FEB, paid=Decimal(40))

    assert (
        analytics.build_dashboard(service.list_entries(db, ana), first, last)
        == dashboard_before
    )
    assert service.suggest_categories(db, ana, "expense", "") == categories_before
    assert len(db.scalars(select(Transaction)).all()) == 2


def test_changing_the_default_currency_reprices_debt_balances(
    db: Session, ana: User
) -> None:
    debt = open_debt(db, ana, amount="100")

    service.set_default_currency(db, ana, "USD")

    balance = debts.latest_balance(db, ana, debt)
    assert balance is not None
    assert balance.rate == Decimal(1)
    assert balance.amount_default == Decimal("100.00")


def test_failed_currency_change_leaves_debt_balances_alone(
    db: Session, ana: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    debt = open_debt(db, ana, amount="100")

    def down(*args: object) -> Decimal:
        raise fx.FxError("offline")

    monkeypatch.setattr(fx, "get_rate", down)

    with pytest.raises(FinanceError):
        service.set_default_currency(db, ana, "GBP")
    balance = debts.latest_balance(db, ana, debt)
    assert balance is not None
    assert balance.amount_default == Decimal("90.00")


def test_debts_are_listed_and_fetched_per_user(
    db: Session, ana: User, ben: User
) -> None:
    mine = open_debt(db, ana, creditor="mine")
    theirs = open_debt(db, ben, creditor="theirs")

    listed = debts.debts_page(db, ana, 1, debts.DebtFilter(), debts.DEFAULT_SORT)
    assert [debt.creditor for debt, _ in listed.rows] == ["mine"]
    assert debts.get_debt(db, ana, theirs.id) is None
    assert debts.latest_balance(db, ana, theirs) is None
    assert debts.get_debt(db, ben, mine.id) is None


def test_owed_total_counts_open_debts_at_their_latest_balance(
    db: Session, ana: User
) -> None:
    open_debt(db, ana, creditor="open", amount="100")
    closed = open_debt(db, ana, creditor="closed", amount="50")
    debts.update_debt(db, ana, closed, creditor="closed", opened_on=None, closed_on=FEB)

    assert debts.owed_now(db, ana) == Decimal("90.00")


def test_closing_a_debt_leaves_its_balances_unchanged(db: Session, ana: User) -> None:
    debt = open_debt(db, ana)

    debts.update_debt(db, ana, debt, creditor="alfa", opened_on=None, closed_on=FEB)

    assert debt.closed_on == FEB
    assert len(debts.history(db, ana, debt)) == 1


def test_a_debt_cannot_close_before_it_opens(db: Session, ana: User) -> None:
    debt = open_debt(db, ana)

    with pytest.raises(FinanceError, match="before the opening date"):
        debts.update_debt(db, ana, debt, creditor="alfa", opened_on=FEB, closed_on=JAN)


def test_delete_removes_the_debt_and_its_history_only(
    db: Session, ana: User, ben: User
) -> None:
    gone = open_debt(db, ana)
    debts.record_payment(db, ana, gone, as_of=FEB, paid=Decimal(10))
    kept = open_debt(db, ben, creditor="other")

    debts.delete_debt(db, ana, gone)

    assert db.scalars(select(Debt.id)).all() == [kept.id]
    assert [row.debt_id for row in db.scalars(select(DebtBalance))] == [kept.id]


def test_the_database_allows_one_balance_per_debt_per_date(
    db: Session, ana: User
) -> None:
    debt = open_debt(db, ana)
    db.add(
        DebtBalance(
            user_id=ana.id,
            debt_id=debt.id,
            as_of=JAN,
            amount=Decimal(1),
            rate=Decimal(1),
            amount_default=Decimal(1),
            source="manual",
        )
    )

    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
