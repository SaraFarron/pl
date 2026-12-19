from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.modules.auth.deps import SESSION_COOKIE
from app.modules.auth.models import User
from app.modules.auth.service import create_session_token
from app.modules.finance import fx, service
from app.modules.finance.models import Transaction
from app.modules.finance.service import NewEntry

HTMX = {"HX-Request": "true"}
JAN = date(2026, 1, 28)


def sign_in(client: TestClient, user: User) -> None:
    client.cookies.set(SESSION_COOKIE, create_session_token(user))


def make_transaction(
    db: Session,
    user: User,
    *,
    kind: str = "expense",
    amount: Decimal = Decimal(100),
    currency: str = "USD",
    occurred_on: date = JAN,
    category: str = "food",
) -> Transaction:
    return service.add_transaction(
        db,
        user,
        kind=kind,
        amount=amount,
        currency=currency,
        occurred_on=occurred_on,
        category=category,
    )


def edit_data(transaction: Transaction, **changes: str) -> dict[str, str]:
    """The form the edit row posts, holding the transaction's values unless changed."""
    data = {
        "kind": transaction.kind,
        "occurred_on": transaction.occurred_on.isoformat(),
        "amount": str(transaction.amount),
        "currency": transaction.currency,
        "category": transaction.category,
    }
    data.update(changes)
    return data


def test_transaction_pages_refuse_anonymous_users(client: TestClient) -> None:
    response = client.get("/transactions", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/sign-in"

    response = client.get("/transactions/1/edit", headers=HTMX)
    assert response.status_code == 401
    assert response.headers["HX-Redirect"] == "/sign-in"

    response = client.post("/transactions/1", data={"kind": "expense"}, headers=HTMX)
    assert response.status_code == 401


def test_list_shows_only_the_callers_transactions_newest_first(
    client: TestClient, db: Session, ana: User, ben: User
) -> None:
    make_transaction(db, ana, category="older", occurred_on=date(2026, 1, 1))
    make_transaction(db, ana, category="newer", occurred_on=date(2026, 2, 1))
    make_transaction(db, ben, category="theirs")
    sign_in(client, ana)

    html = client.get("/transactions").text

    assert 'href="/transactions"' in html
    assert "theirs" not in html
    assert html.index(">newer<") < html.index(">older<")


def test_list_pages_fifty_rows(client: TestClient, db: Session, ana: User) -> None:
    # EUR is the default currency, so saving these needs no rate request.
    service.add_entries(
        db,
        ana,
        [
            NewEntry(
                kind="expense",
                amount=Decimal(1),
                currency="EUR",
                occurred_on=JAN - timedelta(days=offset),
                category=f"item {offset}",
            )
            for offset in range(51)
        ],
    )
    sign_in(client, ana)

    first = client.get("/transactions").text
    last = client.get("/transactions?page=2").text
    past_the_end = client.get("/transactions?page=9").text

    assert first.count('id="transaction-') == 50
    assert "Page 1 of 2" in first
    assert last.count('id="transaction-') == 1
    assert "Page 2 of 2" in last
    assert past_the_end.count('id="transaction-') == 1


def test_edit_form_holds_the_saved_values_and_cancel_restores_the_row(
    client: TestClient, db: Session, ana: User
) -> None:
    transaction = make_transaction(db, ana, amount=Decimal("12.50"), category="food")
    sign_in(client, ana)

    form = client.get(f"/transactions/{transaction.id}/edit", headers=HTMX).text
    row = client.get(f"/transactions/{transaction.id}", headers=HTMX).text

    assert f'hx-post="/transactions/{transaction.id}"' in form
    assert f'hx-delete="/transactions/{transaction.id}"' in form
    assert 'name="category" value="food"' in form
    assert 'name="amount" value="12.50"' in form
    assert f'id="transaction-{transaction.id}"' in row
    assert "<form" not in row


def test_saving_an_edit_updates_the_row_and_its_converted_amount(
    client: TestClient, db: Session, ana: User
) -> None:
    transaction = make_transaction(db, ana, amount=Decimal(100), currency="USD")
    sign_in(client, ana)

    body = client.post(
        f"/transactions/{transaction.id}",
        data=edit_data(transaction, amount="50", category="  Sports  "),
        headers=HTMX,
    ).text

    assert f'id="transaction-{transaction.id}"' in body
    assert "<form" not in body
    db.refresh(transaction)
    assert transaction.amount == Decimal("50.00")
    assert transaction.category == "sports"
    # The USD rate is 0.9 in the test fixture, so 50 USD is 45 EUR.
    assert transaction.amount_default == Decimal("45.00")


def test_changing_the_date_or_currency_fetches_that_rate(
    client: TestClient, db: Session, ana: User
) -> None:
    transaction = make_transaction(db, ana, amount=Decimal(50), currency="USD")
    sign_in(client, ana)

    client.post(
        f"/transactions/{transaction.id}",
        data=edit_data(transaction, currency="GBP", occurred_on="2026-01-29"),
        headers=HTMX,
    )

    db.refresh(transaction)
    assert transaction.currency == "GBP"
    assert transaction.occurred_on == date(2026, 1, 29)
    # The GBP rate is 1.2 in the test fixture, so 50 GBP is 60 EUR.
    assert transaction.rate == Decimal("1.2")
    assert transaction.amount_default == Decimal("60.00")


def test_edits_that_keep_the_date_and_currency_keep_the_stored_rate(
    client: TestClient, db: Session, ana: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    transaction = make_transaction(db, ana, amount=Decimal(100), currency="USD")
    sign_in(client, ana)

    def refuse_fetch(*args: object, **kwargs: object) -> None:
        raise AssertionError("the rate should not be fetched again")

    # The rate service is down, so any fetch would fail the edit.
    monkeypatch.setattr(fx, "rates_for", refuse_fetch)
    body = client.post(
        f"/transactions/{transaction.id}",
        data=edit_data(transaction, amount="40", category="travel"),
        headers=HTMX,
    ).text

    assert f'id="transaction-{transaction.id}"' in body
    db.refresh(transaction)
    assert transaction.category == "travel"
    assert transaction.amount_default == Decimal("36.00")


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"amount": "-5"}, "Enter an amount greater than zero."),
        ({"occurred_on": "2999-01-01"}, "The date cannot be in the future."),
        ({"category": "  "}, "Enter a category."),
    ],
)
def test_invalid_edit_keeps_the_form_open_and_changes_nothing(
    client: TestClient,
    db: Session,
    ana: User,
    changes: dict[str, str],
    message: str,
) -> None:
    transaction = make_transaction(db, ana, amount=Decimal(100))
    sign_in(client, ana)

    body = client.post(
        f"/transactions/{transaction.id}",
        data=edit_data(transaction, **changes),
        headers=HTMX,
    ).text

    assert message in body
    assert f'hx-post="/transactions/{transaction.id}"' in body
    db.refresh(transaction)
    assert transaction.amount == Decimal("100.00")
    assert transaction.category == "food"


def test_other_users_transactions_are_not_found(
    client: TestClient, db: Session, ana: User, ben: User
) -> None:
    theirs = make_transaction(db, ben)
    sign_in(client, ana)

    assert client.get(f"/transactions/{theirs.id}", headers=HTMX).status_code == 404
    assert (
        client.get(f"/transactions/{theirs.id}/edit", headers=HTMX).status_code == 404
    )
    response = client.post(
        f"/transactions/{theirs.id}",
        data=edit_data(theirs, category="mine"),
        headers=HTMX,
    )
    assert response.status_code == 404
    db.refresh(theirs)
    assert theirs.category == "food"
