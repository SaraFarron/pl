from datetime import date
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.auth.deps import SESSION_COOKIE
from app.modules.auth.models import User
from app.modules.auth.service import create_session_token
from app.modules.finance import service
from app.modules.finance.models import Transaction

HTMX = {"HX-Request": "true"}


def sign_in(client: TestClient, user: User) -> None:
    client.cookies.set(SESSION_COOKIE, create_session_token(user))


def add_via_form(client: TestClient, **fields: str) -> str:
    form = {"kind": "expense", "amount": "20", "currency": "EUR", "category": "food"}
    form.update(fields)
    form.setdefault("occurred_on", service.today().isoformat())
    return client.post("/transactions", data=form, headers=HTMX).text


def test_anonymous_pages_redirect_to_sign_in(client: TestClient) -> None:
    for path in ["/", "/transactions", "/settings"]:
        response = client.get(path, follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == "/sign-in"


def test_anonymous_htmx_requests_redirect_with_hx_header(client: TestClient) -> None:
    response = client.post("/transactions", data={"kind": "expense"}, headers=HTMX)

    assert response.status_code == 401
    assert response.headers["HX-Redirect"] == "/sign-in"


def test_add_tab_has_an_income_and_an_expense_form(
    client: TestClient, ana: User
) -> None:
    sign_in(client, ana)

    html = client.get("/transactions").text

    assert 'hx-post="/transactions"' in html
    assert 'id="expense-card"' in html and 'id="income-card"' in html
    assert 'hx-get="/transactions/suggest?kind=income"' in html


def test_adding_an_entry_returns_the_form_and_updates_the_recent_list(
    client: TestClient, db: Session, ana: User
) -> None:
    sign_in(client, ana)

    body = add_via_form(client, amount="100", currency="USD", category="Sports")

    assert 'id="expense-card"' in body
    assert 'hx-swap-oob="true"' in body
    assert "Added sports: 100.00 USD = 90.00 EUR" in body
    stored = db.scalars(select(Transaction)).one()
    assert stored.user_id == ana.id
    assert stored.amount == Decimal("90.00")


def test_entry_date_is_typed_day_first(
    client: TestClient, db: Session, ana: User
) -> None:
    sign_in(client, ana)

    html = client.get("/transactions").text
    body = add_via_form(client, occurred_on="05.01.2026")

    assert 'type="text" name="occurred_on"' in html
    assert 'placeholder="dd.mm.yyyy"' in html
    assert "Enter a valid date." not in body
    assert db.scalars(select(Transaction)).one().occurred_on == date(2026, 1, 5)


def test_invalid_entry_is_refused_with_a_message(
    client: TestClient, db: Session, ana: User
) -> None:
    sign_in(client, ana)

    body = add_via_form(client, amount="-5")

    assert "Enter an amount greater than zero." in body
    assert db.scalars(select(Transaction)).all() == []


def test_suggestions_endpoint_only_returns_the_callers_categories(
    client: TestClient, db: Session, ana: User, ben: User
) -> None:
    sign_in(client, ana)
    add_via_form(client, category="sports")
    service.add_transaction(
        db,
        ben,
        kind="expense",
        amount=Decimal(5),
        currency="EUR",
        occurred_on=date(2026, 1, 1),
        category="spa",
    )

    body = client.get(
        "/transactions/suggest?kind=expense&category=sp", headers=HTMX
    ).text

    assert 'data-value="sports"' in body
    assert "spa" not in body


def test_user_cannot_delete_another_users_entry(
    client: TestClient, db: Session, ana: User, ben: User
) -> None:
    theirs = service.add_transaction(
        db,
        ben,
        kind="expense",
        amount=Decimal(5),
        currency="EUR",
        occurred_on=date(2026, 1, 1),
        category="spa",
    )
    sign_in(client, ana)

    response = client.delete(f"/transactions/{theirs.id}", headers=HTMX)

    assert response.status_code == 404
    assert db.get(Transaction, theirs.id) is not None


def test_owner_can_delete_their_entry(
    client: TestClient, db: Session, ana: User
) -> None:
    sign_in(client, ana)
    add_via_form(client, category="food")
    entry = db.scalars(select(Transaction)).one()

    response = client.delete(f"/transactions/{entry.id}", headers=HTMX)

    assert response.status_code == 200
    assert response.text == ""
    assert db.scalars(select(Transaction)).all() == []


def test_dashboard_shows_only_the_callers_data(
    client: TestClient, db: Session, ana: User, ben: User
) -> None:
    service.add_transaction(
        db,
        ben,
        kind="expense",
        amount=Decimal(999),
        currency="EUR",
        occurred_on=service.today(),
        category="ben-secret",
    )
    sign_in(client, ana)
    add_via_form(client, category="groceries")

    html = client.get("/").text

    assert "Expenses by category" in html
    assert "groceries" in html
    assert "ben-secret" not in html


def test_dashboard_period_falls_back_on_bad_input(
    client: TestClient, ana: User
) -> None:
    sign_in(client, ana)

    response = client.get("/?from=nonsense&to=2020-01")

    assert response.status_code == 200
    assert 'name="from"' in response.text


def test_dashboard_period_is_shown_month_first_as_mm_yyyy(
    client: TestClient, ana: User
) -> None:
    sign_in(client, ana)

    html = client.get("/?from=03.2025&to=02.2026").text

    assert 'name="from" value="03.2025"' in html
    assert 'name="to" value="02.2026"' in html


def test_settings_change_converts_and_reports(
    client: TestClient, db: Session, ana: User
) -> None:
    sign_in(client, ana)
    add_via_form(client, amount="100", currency="USD", category="food")

    body = client.post("/settings", data={"currency": "USD"}, headers=HTMX).text

    assert "Default currency is now USD" in body
    assert service.get_default_currency(db, ana) == "USD"
    # The stored 90 EUR converts back to USD at the 1.1 test rate.
    assert db.scalars(select(Transaction.amount)).one() == Decimal("99.00")


def test_settings_refuse_unknown_currency(
    client: TestClient, db: Session, ana: User
) -> None:
    sign_in(client, ana)

    body = client.post("/settings", data={"currency": "XXX"}, headers=HTMX).text

    assert "Choose a currency from the list." in body
    assert service.get_default_currency(db, ana) == service.DEFAULT_CURRENCY
