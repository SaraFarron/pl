from datetime import date, timedelta
from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.modules.auth.deps import SESSION_COOKIE
from app.modules.auth.models import User
from app.modules.auth.service import create_session_token
from app.modules.finance import csv_import, service
from app.modules.finance.models import Transaction
from app.modules.finance.service import FinanceError, NewEntry

HTMX = {"HX-Request": "true"}
HEADER = "occurred_on,kind,amount,currency,category\n"


def sign_in(client: TestClient, user: User) -> None:
    client.cookies.set(SESSION_COOKIE, create_session_token(user))


def upload(client: TestClient, content: str) -> str:
    files = {"file": ("budget.csv", content.encode("utf-8"), "text/csv")}
    return client.post("/transactions/import/preview", files=files, headers=HTMX).text


def save(client: TestClient, form: dict[str, list[str]]) -> str:
    return client.post("/transactions/import", data=form, headers=HTMX).text


def test_csv_must_have_every_column() -> None:
    content = b"occurred_on,kind,amount,currency\n2025-03-02,expense,1,EUR\n"

    with pytest.raises(FinanceError, match="Missing: category"):
        csv_import.read_rows(content)


def test_csv_text_is_trimmed_and_codes_are_normalized() -> None:
    content = (
        "\ufeffoccurred_on, kind ,amount,currency,category\n"
        " 2025-03-02 , Expense ,12.50, usd ,Food\n"
    ).encode()

    rows = csv_import.read_rows(content)

    assert rows == [
        {
            "occurred_on": "2025-03-02",
            "kind": "expense",
            "amount": "12.50",
            "currency": "USD",
            "category": "Food",
        }
    ]


def test_csv_over_the_row_limit_is_refused() -> None:
    body = "".join(
        "2025-03-02,expense,1,EUR,food\n" for _ in range(csv_import.MAX_ROWS + 1)
    )

    with pytest.raises(FinanceError, match="at most"):
        csv_import.read_rows((HEADER + body).encode())


def test_add_page_has_a_drop_area_for_csv_files(client: TestClient, ana: User) -> None:
    sign_in(client, ana)

    html = client.get("/transactions").text

    assert 'hx-post="/transactions/import/preview"' in html
    assert 'type="file"' in html


def test_import_needs_a_signed_in_user(client: TestClient) -> None:
    response = client.post(
        "/transactions/import/preview",
        files={"file": ("budget.csv", HEADER.encode(), "text/csv")},
        headers=HTMX,
    )

    assert response.status_code == 401
    assert response.headers["HX-Redirect"] == "/sign-in"


def test_preview_shows_each_row_as_editable_fields(
    client: TestClient, db: Session, ana: User
) -> None:
    sign_in(client, ana)

    body = upload(client, HEADER + "2025-03-02,expense,12.50,USD,Food\n")

    assert 'name="occurred_on" value="2025-03-02"' in body
    assert 'name="amount" value="12.50"' in body
    assert 'name="category" value="Food"' in body
    assert db.scalars(select(Transaction)).all() == []


def test_preview_flags_rows_that_cannot_be_saved(
    client: TestClient, db: Session, ana: User
) -> None:
    sign_in(client, ana)

    body = upload(client, HEADER + "2025-03-02,expense,abc,EUR,food\n")

    assert 'name="amount" value="abc"' in body
    assert "Enter an amount, for example 12.50." in body
    assert db.scalars(select(Transaction)).all() == []


def test_preview_is_paginated(client: TestClient, db: Session, ana: User) -> None:
    sign_in(client, ana)
    rows = "".join(
        f"2025-01-{day % 28 + 1:02d},expense,1,EUR,food\n" for day in range(60)
    )

    body = upload(client, HEADER + rows)

    assert 'Page <span x-text="page"></span> of 3' in body
    assert 'x-show="page === 3"' in body


def test_save_adds_every_row_that_is_not_skipped(
    client: TestClient, db: Session, ana: User
) -> None:
    sign_in(client, ana)
    form = {
        "occurred_on": ["2025-03-02", "2025-03-03"],
        "kind": ["expense", "income"],
        "amount": ["12.50", "100"],
        "currency": ["USD", "EUR"],
        "category": ["Food", "Salary"],
        "skip": ["1"],
    }

    body = save(client, form)

    assert "Imported 1 entry." in body
    assert 'hx-swap-oob="true"' in body
    stored = db.scalars(select(Transaction)).all()
    assert [(t.user_id, t.category, t.amount) for t in stored] == [
        (ana.id, "food", Decimal("11.25"))
    ]


def test_save_refuses_the_whole_import_when_a_row_has_a_problem(
    client: TestClient, db: Session, ana: User
) -> None:
    sign_in(client, ana)
    form = {
        "occurred_on": ["2025-03-02", "nope"],
        "kind": ["expense", "expense"],
        "amount": ["1", "1"],
        "currency": ["EUR", "EUR"],
        "category": ["food", "food"],
    }

    body = save(client, form)

    assert "Fix or skip the highlighted rows, then save again." in body
    assert "Enter a valid date." in body
    assert db.scalars(select(Transaction)).all() == []


def test_save_with_every_row_skipped_saves_nothing(
    client: TestClient, db: Session, ana: User
) -> None:
    sign_in(client, ana)
    form = {
        "occurred_on": ["2025-03-02"],
        "kind": ["expense"],
        "amount": ["1"],
        "currency": ["EUR"],
        "category": ["food"],
        "skip": ["0"],
    }

    body = save(client, form)

    assert "Nothing to save." in body
    assert db.scalars(select(Transaction)).all() == []


def test_a_failed_rate_saves_no_entry(db: Session, ana: User) -> None:
    entries = [
        NewEntry("expense", Decimal("5"), "USD", date(2025, 3, 2), "food"),
        NewEntry("expense", Decimal("5"), "CHF", date(2025, 3, 2), "food"),
    ]

    with pytest.raises(FinanceError, match="CHF to EUR"):
        service.add_entries(db, ana, entries)

    assert db.scalars(select(Transaction)).all() == []


def test_preview_flags_rows_the_user_already_has(
    client: TestClient, db: Session, ana: User
) -> None:
    service.add_transaction(
        db,
        ana,
        kind="expense",
        amount=Decimal("12.50"),
        currency="EUR",
        occurred_on=date(2025, 3, 2),
        category="food",
    )
    sign_in(client, ana)

    body = upload(
        client,
        HEADER
        + "2025-03-02,expense,12.50,EUR,Food\n2025-03-03,expense,12.50,EUR,food\n",
    )

    assert "1 already in your data" in body
    assert body.count("Already in your data") == 1


def test_duplicates_compare_the_converted_amount(
    client: TestClient, db: Session, ana: User
) -> None:
    # 100 USD is saved as 90 EUR, so a 90 EUR row in the file is the same entry.
    service.add_transaction(
        db,
        ana,
        kind="expense",
        amount=Decimal("100"),
        currency="USD",
        occurred_on=date(2025, 3, 2),
        category="food",
    )
    sign_in(client, ana)

    body = upload(client, HEADER + "2025-03-02,expense,100,USD,food\n")

    assert "1 already in your data" in body


def test_duplicates_only_count_the_callers_own_entries(
    client: TestClient, db: Session, ana: User, ben: User
) -> None:
    service.add_transaction(
        db,
        ben,
        kind="expense",
        amount=Decimal("12.50"),
        currency="EUR",
        occurred_on=date(2025, 3, 2),
        category="food",
    )
    sign_in(client, ana)

    body = upload(client, HEADER + "2025-03-02,expense,12.50,EUR,food\n")

    assert "in your data" not in body


def test_flagging_duplicates_is_one_query_however_many_rows(
    db: Session, ana: User, engine: Engine
) -> None:
    entries = [
        service.NewEntry("expense", Decimal(amount), "EUR", date(2025, 3, 1), "food")
        for amount in range(1, 41)
    ]
    # Load the user first. The fixture's commit expired it, and that read is not ours.
    assert ana.id
    statements: list[str] = []

    def record(conn: object, cursor: object, statement: str, *args: object) -> None:
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        service.already_saved(db, ana, entries)
    finally:
        event.remove(engine, "before_cursor_execute", record)

    selects = [
        s
        for s in statements
        if s.lstrip().upper().startswith("SELECT") and "finance_transactions" in s
    ]
    assert len(selects) == 1


def test_saving_many_rows_fetches_each_currency_once(
    db: Session, ana: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    requests: list[str] = []
    answer = httpx.get

    def counting(url: str, **kwargs: object) -> httpx.Response:
        requests.append(url)
        return answer(url, **kwargs)

    monkeypatch.setattr(httpx, "get", counting)
    entries = [
        service.NewEntry(
            "expense", Decimal(5), "USD", date(2025, 3, 1) + timedelta(i), "food"
        )
        for i in range(40)
    ]

    service.add_entries(db, ana, entries)

    assert len(requests) == 1
    assert len(db.scalars(select(Transaction)).all()) == 40


def test_entries_are_saved_in_batches(
    db: Session, ana: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "BATCH_SIZE", 7)
    entries = [
        service.NewEntry("expense", Decimal(5), "EUR", date(2025, 3, 1), f"cat{i}")
        for i in range(20)
    ]

    service.add_entries(db, ana, entries)

    assert len(db.scalars(select(Transaction)).all()) == 20


ROW = {
    "occurred_on": "2025-03-02",
    "kind": "expense",
    "amount": "12.50",
    "currency": "EUR",
    "category": "food",
}


def test_bulk_endpoint_saves_every_row(
    client: TestClient, db: Session, ana: User
) -> None:
    sign_in(client, ana)

    response = client.post(
        "/api/transactions/bulk",
        json={"entries": [ROW, {**ROW, "occurred_on": "2025-03-03"}]},
    )

    assert response.status_code == 201
    assert response.json() == {"saved": 2}
    assert len(db.scalars(select(Transaction)).all()) == 2


def test_bulk_endpoint_saves_nothing_when_a_row_is_invalid(
    client: TestClient, db: Session, ana: User
) -> None:
    sign_in(client, ana)

    response = client.post(
        "/api/transactions/bulk", json={"entries": [ROW, {**ROW, "amount": "x"}]}
    )

    assert response.status_code == 422
    assert response.json() == {
        "errors": [{"row": 1, "error": "Enter an amount, for example 12.50."}]
    }
    assert db.scalars(select(Transaction)).all() == []


def test_bulk_endpoint_needs_a_signed_in_user(client: TestClient) -> None:
    response = client.post("/api/transactions/bulk", json={"entries": [ROW]})

    assert response.status_code == 401
