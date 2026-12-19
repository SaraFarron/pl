from datetime import date, timedelta
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.auth.models import User
from app.modules.finance import fx, service
from app.modules.finance.models import Transaction


def add(
    db: Session,
    user: User,
    *,
    kind: str = "expense",
    amount: str = "10",
    currency: str = "EUR",
    category: str = "food",
    day: date | None = None,
) -> Transaction:
    return service.add_transaction(
        db,
        user,
        kind=kind,
        amount=Decimal(amount),
        currency=currency,
        occurred_on=day or date(2026, 12, 1),
        category=category,
    )


def test_parse_amount_accepts_cents_and_rejects_the_rest() -> None:
    assert service.parse_amount("12.5") == Decimal("12.5")
    for raw in ["0", "-3", "1.005", "abc", "NaN", "Infinity", "10000000000000"]:
        with pytest.raises(service.FinanceError):
            service.parse_amount(raw)


def test_parse_day_reads_dotted_and_iso_and_rejects_bad_and_future_dates() -> None:
    assert service.parse_day("02.01.2026") == date(2026, 1, 2)
    assert service.parse_day("2026-01-02") == date(2026, 1, 2)
    for raw in ["2026/01/02", "31.02.2026", "01.13.2026", "abc"]:
        with pytest.raises(service.FinanceError):
            service.parse_day(raw)
    tomorrow = service.today() + timedelta(days=1)
    with pytest.raises(service.FinanceError):
        service.parse_day(service.format_day(tomorrow))


def test_format_day_is_dotted_day_first() -> None:
    assert service.format_day(date(2026, 1, 2)) == "02.01.2026"
    assert service.read_day(service.format_day(date(2026, 1, 2))) == date(2026, 1, 2)


def test_categories_are_stored_lowercase_and_single_spaced() -> None:
    assert service.normalize_category("  Eating   OUT ") == "eating out"


def test_entry_in_another_currency_is_converted_to_the_default(
    db: Session, ana: User
) -> None:
    transaction = add(db, ana, amount="100", currency="USD")

    # Only the converted amount is kept: 100 USD at the 0.9 test rate.
    assert transaction.amount == Decimal("90.00")


def test_entry_in_the_default_currency_is_not_converted(db: Session, ana: User) -> None:
    transaction = add(db, ana, amount="12.34")

    assert transaction.amount == Decimal("12.34")


def test_unsupported_currency_is_refused(db: Session, ana: User) -> None:
    with pytest.raises(service.FinanceError):
        add(db, ana, currency="XXX")


def test_rub_entry_converts_through_the_bank_of_russia(db: Session, ana: User) -> None:
    transaction = add(db, ana, amount="8960", currency="RUB")

    # CBR gives 90 RUB per EUR, so 8960 RUB is 99.56 EUR.
    assert transaction.amount == Decimal("99.56")


def test_changing_the_default_to_rub_converts_existing_entries(
    db: Session, ana: User
) -> None:
    add(db, ana, amount="10", currency="EUR")

    service.set_default_currency(db, ana, "RUB")

    assert db.scalar(select(Transaction.amount)) == Decimal("900.00")


def test_failed_rate_fetch_saves_nothing(
    db: Session, ana: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down(*args: object, **kwargs: object) -> httpx.Response:
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(httpx, "get", down)

    with pytest.raises(service.FinanceError):
        add(db, ana, currency="USD")
    assert db.scalars(select(Transaction)).all() == []


def test_suggestions_match_the_prefix_for_one_kind_and_one_user(
    db: Session, ana: User, ben: User
) -> None:
    add(db, ana, category="sports")
    add(db, ana, category="sports")
    add(db, ana, category="spa")
    add(db, ana, kind="income", category="salary")
    add(db, ben, category="sports gear")

    assert service.suggest_categories(db, ana, "expense", "sp") == ["sports", "spa"]
    assert service.suggest_categories(db, ana, "income", "sp") == []
    assert service.suggest_categories(db, ana, "expense", "") == ["sports", "spa"]


def test_suggestions_escape_like_wildcards(db: Session, ana: User) -> None:
    add(db, ana, category="100% fun")
    add(db, ana, category="1000 ideas")

    # Unescaped, "100%" would also match "1000 ideas", and "_" would match "1".
    assert service.suggest_categories(db, ana, "expense", "100%") == ["100% fun"]
    assert service.suggest_categories(db, ana, "expense", "_") == []


def test_changing_the_default_currency_converts_existing_entries(
    db: Session, ana: User
) -> None:
    add(db, ana, amount="100", currency="USD")  # 90 EUR today
    add(db, ana, amount="50", currency="EUR")

    service.set_default_currency(db, ana, "USD")

    assert service.get_default_currency(db, ana) == "USD"
    converted = sorted(db.scalars(select(Transaction.amount)).all())
    # The stored EUR amounts convert to USD at the 1.1 test rate: 90 and 50.
    assert converted == [Decimal("55.00"), Decimal("99.00")]


def test_failed_currency_change_keeps_the_old_default(
    db: Session, ana: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    add(db, ana, amount="100", currency="USD")

    def down(*args: object, **kwargs: object) -> dict[tuple[date, str], Decimal]:
        raise fx.FxError("offline")

    monkeypatch.setattr(fx, "rates_for", down)

    with pytest.raises(service.FinanceError):
        service.set_default_currency(db, ana, "GBP")
    assert service.get_default_currency(db, ana) == service.DEFAULT_CURRENCY
    assert db.scalar(select(Transaction.amount)) == Decimal("90.00")


def test_delete_only_touches_the_owners_entries(
    db: Session, ana: User, ben: User
) -> None:
    mine = add(db, ana)
    theirs = add(db, ben)

    assert service.delete_transaction(db, ana, theirs.id) is False
    assert service.delete_transaction(db, ana, mine.id) is True
    assert [t.id for t in db.scalars(select(Transaction))] == [theirs.id]
