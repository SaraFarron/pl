from datetime import date
from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.auth.deps import SESSION_COOKIE
from app.modules.auth.models import User
from app.modules.auth.service import create_session_token
from app.modules.finance import debt_csv, debts
from app.modules.finance.models import Debt, DebtBalance
from app.modules.finance.service import FinanceError

HTMX = {"HX-Request": "true"}
HEADER = "as_of,creditor,amount,currency\n"
JAN = date(2026, 1, 28)


def sign_in(client: TestClient, user: User) -> None:
    client.cookies.set(SESSION_COOKIE, create_session_token(user))


def upload(client: TestClient, content: str) -> str:
    files = {"file": ("debts.csv", content.encode("utf-8"), "text/csv")}
    return client.post("/debts/import/preview", files=files, headers=HTMX).text


def save(client: TestClient, content: str) -> httpx.Response:
    return client.post("/debts/import", data={"content": content}, headers=HTMX)


def count(db: Session, model: type[Debt] | type[DebtBalance]) -> int:
    return len(db.scalars(select(model)).all())


def test_debt_csv_needs_the_debt_columns() -> None:
    with pytest.raises(FinanceError, match="Missing: creditor"):
        debt_csv.read_rows(b"as_of,amount,currency\n2024-01-28,1,USD\n")


def test_the_transactions_import_rejects_a_debts_file(
    client: TestClient, ana: User
) -> None:
    sign_in(client, ana)
    files = {"file": ("debts.csv", (HEADER + "2024-01-28,alfa,1,USD\n").encode())}

    text = client.post("/transactions/import/preview", files=files, headers=HTMX).text

    assert "Missing: occurred_on, kind, category." in text


def test_rows_with_a_bad_value_or_a_repeat_are_flagged() -> None:
    content = (
        HEADER + "2024-01-28,alfa,100,usd\n"
        "2024-01-28,ALFA ,50,USD\n"
        "2024-02-28,alfa,-5,USD\n"
        "2024-03-28,alfa,1.234,USD\n"
        "2099-01-01,alfa,1,USD\n"
        "2024-04-28,alfa,1,XXX\n"
    ).encode()
    rows = [
        debt_csv.BalanceRow(values=values) for values in debt_csv.read_rows(content)
    ]

    debt_csv.check_rows(rows)

    assert [row.error for row in rows] == [
        None,
        "This debt and date are already in the file.",
        "Enter an amount of zero or more.",
        "Use at most two decimal places.",
        "The date cannot be in the future.",
        "Choose a currency from the list.",
    ]
    assert rows[0].currency == "USD"
    assert rows[0].balance == debts.Balance(date(2024, 1, 28), "alfa", Decimal(100))


def test_preview_lists_the_new_debts_and_offers_to_save(
    client: TestClient, ana: User, db: Session
) -> None:
    sign_in(client, ana)

    text = upload(client, HEADER + "2024-01-28,alfa,100,USD\n2024-01-28,tinek,50,GBP\n")

    assert "alfa (USD), tinek (GBP)" in text
    assert 'name="content"' in text
    assert count(db, DebtBalance) == 0


def test_saving_creates_the_debts_and_balances_once(
    client: TestClient, ana: User, db: Session
) -> None:
    sign_in(client, ana)
    content = HEADER + "2024-01-28,alfa,100,USD\n2024-01-28,tinek,50,GBP\n"

    response = save(client, content)

    assert response.status_code == 200
    assert response.headers["HX-Redirect"] == "/debts?tab=list"
    created = db.scalars(select(Debt).order_by(Debt.creditor)).all()
    assert [(debt.creditor, debt.currency) for debt in created] == [
        ("alfa", "USD"),
        ("tinek", "GBP"),
    ]
    balances = db.scalars(select(DebtBalance)).all()
    assert sorted(balance.amount for balance in balances) == [
        Decimal("50.00"),
        Decimal("100.00"),
    ]
    assert {balance.source for balance in balances} == {"csv-import"}

    again = save(client, content)

    assert "Nothing to save" in again.text
    assert count(db, DebtBalance) == 2


def test_a_later_file_adds_only_the_balances_that_are_new(
    client: TestClient, ana: User, db: Session
) -> None:
    sign_in(client, ana)
    save(client, HEADER + "2024-01-28,alfa,100,USD\n")

    response = save(
        client, HEADER + "2024-01-28,alfa,100,USD\n2024-02-28,alfa,80,USD\n"
    )

    assert response.headers["HX-Redirect"] == "/debts?tab=list"
    assert count(db, DebtBalance) == 2


def test_a_bad_row_blocks_the_whole_save(
    client: TestClient, ana: User, db: Session
) -> None:
    sign_in(client, ana)

    response = save(
        client, HEADER + "2024-01-28,alfa,-5,USD\n2024-01-28,tinek,50,GBP\n"
    )

    assert "HX-Redirect" not in response.headers
    assert "Fix the file, then upload it again." in response.text
    assert "Enter an amount of zero or more." in response.text
    assert count(db, Debt) == 0


def test_a_different_amount_on_a_saved_date_is_a_conflict(
    client: TestClient, ana: User, db: Session
) -> None:
    debts.create_debt(
        db,
        ana,
        creditor="alfa",
        currency="USD",
        opened_on=None,
        as_of=JAN,
        amount=Decimal(100),
    )
    sign_in(client, ana)

    response = save(client, HEADER + "2026-01-28,alfa,120,USD\n")

    assert "HX-Redirect" not in response.headers
    assert "alfa on 28.01.2026: stored 100.00, import 120" in response.text
    assert count(db, DebtBalance) == 1


def test_the_debts_page_has_the_upload(client: TestClient, ana: User) -> None:
    sign_in(client, ana)

    text = client.get("/debts").text

    assert 'id="debts-import"' in text
    assert 'hx-post="/debts/import/preview"' in text


def test_a_creditor_missing_from_a_later_date_gets_a_zero_there() -> None:
    balances = [
        debts.Balance(date(2026, 1, 28), "alfa", Decimal(100)),
        debts.Balance(date(2026, 2, 28), "Tinek", Decimal(50)),
        debts.Balance(date(2026, 3, 28), "alfa", Decimal(80)),
    ]

    closings = debts.with_closings(balances)[len(balances) :]

    assert closings == [
        debts.Balance(date(2026, 2, 28), "alfa", Decimal(0)),
        debts.Balance(date(2026, 3, 28), "Tinek", Decimal(0)),
    ]


def test_a_debt_missing_from_the_latest_file_is_closed_at_zero(
    client: TestClient, ana: User, db: Session
) -> None:
    sign_in(client, ana)

    save(
        client,
        HEADER
        + "2026-01-28,alfa,100,USD\n2026-01-28,tinek,50,USD\n"
        + "2026-02-28,tinek,40,USD\n",
    )

    alfa = db.scalar(select(Debt).where(Debt.creditor == "alfa"))
    tinek = db.scalar(select(Debt).where(Debt.creditor == "tinek"))
    assert alfa is not None
    assert tinek is not None
    alfa_latest = debts.latest_balance(db, ana, alfa)
    tinek_latest = debts.latest_balance(db, ana, tinek)
    assert alfa_latest is not None
    assert tinek_latest is not None
    assert alfa_latest.amount == Decimal(0)
    assert tinek_latest.amount == Decimal(40)
