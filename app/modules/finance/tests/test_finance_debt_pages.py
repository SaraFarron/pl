from datetime import date
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.auth.deps import SESSION_COOKIE
from app.modules.auth.models import User
from app.modules.auth.service import create_session_token
from app.modules.finance import debts
from app.modules.finance.models import Debt, DebtBalance, Transaction

HTMX = {"HX-Request": "true"}
JAN = date(2026, 1, 28)


def sign_in(client: TestClient, user: User) -> None:
    client.cookies.set(SESSION_COOKIE, create_session_token(user))


def make_debt(db: Session, user: User, creditor: str = "alfa") -> Debt:
    return debts.create_debt(
        db,
        user,
        creditor=creditor,
        currency="USD",
        opened_on=None,
        as_of=JAN,
        amount=Decimal(100),
    )


def test_debt_pages_redirect_anonymous_users(client: TestClient) -> None:
    response = client.get("/debts", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/sign-in"

    response = client.get("/debts/1", follow_redirects=False)
    assert response.status_code == 303

    response = client.post("/debts/1/payments", data={"paid": "1"}, headers=HTMX)
    assert response.status_code == 401
    assert response.headers["HX-Redirect"] == "/sign-in"


def test_creating_a_debt_opens_its_page(
    client: TestClient, db: Session, ana: User
) -> None:
    sign_in(client, ana)

    response = client.post(
        "/debts",
        data={
            "creditor": "alfa",
            "currency": "USD",
            "amount": "100",
            "as_of": "2026-01-28",
            "opened_on": "",
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    page = client.get(response.headers["location"]).text
    assert "alfa" in page
    assert "Record a payment" in page
    debt = db.scalars(select(Debt)).one()
    assert debt.user_id == ana.id
    assert response.headers["location"] == f"/debts/{debt.id}"


def test_invalid_debt_is_refused_with_a_message(
    client: TestClient, db: Session, ana: User
) -> None:
    sign_in(client, ana)

    response = client.post(
        "/debts",
        data={
            "creditor": "alfa",
            "currency": "USD",
            "amount": "-5",
            "as_of": "2026-01-28",
        },
    )

    assert response.status_code == 200
    assert "Enter an amount of zero or more." in response.text
    assert db.scalars(select(Debt)).all() == []


def test_zero_is_an_accepted_balance_but_not_a_payment(
    client: TestClient, db: Session, ana: User
) -> None:
    sign_in(client, ana)
    debt = make_debt(db, ana)

    response = client.post(
        f"/debts/{debt.id}/payments",
        data={"as_of": "2026-02-28", "paid": "0"},
        headers=HTMX,
    )

    assert "Enter an amount greater than zero." in response.text
    assert len(debts.history(db, ana, debt)) == 1


def test_balance_and_payment_show_in_the_history(
    client: TestClient, db: Session, ana: User
) -> None:
    sign_in(client, ana)
    debt = make_debt(db, ana)

    response = client.post(
        f"/debts/{debt.id}/payments",
        data={"as_of": "2026-02-28", "paid": "30"},
        headers=HTMX,
    )

    assert 'id="debt-panel"' in response.text
    assert "Payment recorded." in response.text
    assert "2026-02-28" in response.text
    assert "70.00" in response.text
    assert db.scalars(select(Transaction)).all() == []


def test_overpayment_is_refused_and_the_history_is_unchanged(
    client: TestClient, db: Session, ana: User
) -> None:
    sign_in(client, ana)
    debt = make_debt(db, ana)

    response = client.post(
        f"/debts/{debt.id}/payments",
        data={"as_of": "2026-02-28", "paid": "500"},
        headers=HTMX,
    )

    assert "still owed" in response.text
    assert len(db.scalars(select(DebtBalance)).all()) == 1


def test_new_balance_is_recorded_from_the_panel(
    client: TestClient, db: Session, ana: User
) -> None:
    sign_in(client, ana)
    debt = make_debt(db, ana)

    response = client.post(
        f"/debts/{debt.id}/balances",
        data={"as_of": "2026-03-28", "amount": "65"},
        headers=HTMX,
    )

    assert "Balance recorded." in response.text
    latest = debts.latest_balance(db, ana, debt)
    assert latest is not None
    assert latest.amount == Decimal("65")
    assert latest.source == "manual"


def test_editing_refuses_a_closing_date_before_the_opening_date(
    client: TestClient, db: Session, ana: User
) -> None:
    sign_in(client, ana)
    debt = make_debt(db, ana)

    response = client.post(
        f"/debts/{debt.id}",
        data={
            "creditor": "alfa",
            "opened_on": "2026-02-01",
            "closed_on": "2026-01-01",
        },
        headers=HTMX,
    )

    assert 'id="debt-details"' in response.text
    assert "cannot be before the opening date" in response.text
    db.expire_all()
    stored = db.get(Debt, debt.id)
    assert stored is not None
    assert stored.closed_on is None


def test_delete_removes_the_debt_and_its_history(
    client: TestClient, db: Session, ana: User
) -> None:
    sign_in(client, ana)
    debt = make_debt(db, ana)

    response = client.delete(f"/debts/{debt.id}", headers=HTMX)

    assert response.status_code == 200
    assert response.text == ""
    assert db.scalars(select(Debt)).all() == []
    assert db.scalars(select(DebtBalance)).all() == []


def test_debt_page_sends_the_browser_to_the_list_after_delete(
    client: TestClient, db: Session, ana: User
) -> None:
    sign_in(client, ana)
    debt = make_debt(db, ana)

    html = client.get(f"/debts/{debt.id}").text

    assert f'hx-delete="/debts/{debt.id}"' in html
    assert "window.location.href = '/debts?tab=list'" in html


def test_another_users_debt_is_not_found_on_any_route(
    client: TestClient, db: Session, ana: User, ben: User
) -> None:
    theirs = make_debt(db, ben, creditor="ben-secret")
    sign_in(client, ana)

    assert client.get(f"/debts/{theirs.id}").status_code == 404
    assert (
        client.post(
            f"/debts/{theirs.id}/payments",
            data={"as_of": "2026-02-28", "paid": "1"},
            headers=HTMX,
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/debts/{theirs.id}/balances",
            data={"as_of": "2026-02-28", "amount": "1"},
            headers=HTMX,
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/debts/{theirs.id}",
            data={"creditor": "hacked"},
            headers=HTMX,
        ).status_code
        == 404
    )
    assert client.delete(f"/debts/{theirs.id}", headers=HTMX).status_code == 404

    db.expire_all()
    stored = db.get(Debt, theirs.id)
    assert stored is not None
    assert stored.creditor == "ben-secret"
    assert len(db.scalars(select(DebtBalance)).all()) == 1


def test_the_list_shows_only_the_callers_debts(
    client: TestClient, db: Session, ana: User, ben: User
) -> None:
    make_debt(db, ben, creditor="ben-secret")
    make_debt(db, ana, creditor="ana-debt")
    sign_in(client, ana)

    html = client.get("/debts?tab=list").text

    assert "ana-debt" in html
    assert "ben-secret" not in html


def test_debts_leave_the_dashboard_unchanged(
    client: TestClient, db: Session, ana: User
) -> None:
    sign_in(client, ana)
    before = client.get("/").text
    debt = make_debt(db, ana, creditor="hidden-debt")
    client.post(
        f"/debts/{debt.id}/payments",
        data={"as_of": "2026-02-28", "paid": "10"},
        headers=HTMX,
    )

    after = client.get("/").text

    assert "hidden-debt" not in after
    assert before == after
    assert db.scalars(select(Transaction)).all() == []


def test_creditor_suggestions_match_the_prefix_most_used_first(
    client: TestClient, db: Session, ana: User, ben: User
) -> None:
    make_debt(db, ana, creditor="alpha")
    make_debt(db, ana, creditor="alfa")
    make_debt(db, ana, creditor="alfa")
    make_debt(db, ben, creditor="alder")
    sign_in(client, ana)

    html = client.get("/debts/suggest?creditor=AL").text

    assert html.index(">alfa<") < html.index(">alpha<")
    assert "alder" not in html


def test_creditor_suggestions_refuse_anonymous_users(client: TestClient) -> None:
    response = client.get("/debts/suggest?creditor=a", headers=HTMX)

    assert response.status_code == 401
    assert response.headers["HX-Redirect"] == "/sign-in"


def test_debts_page_autocompletes_the_creditor(client: TestClient, ana: User) -> None:
    sign_in(client, ana)

    html = client.get("/debts").text

    assert 'hx-get="/debts/suggest"' in html


def test_debts_page_opens_on_the_add_tab(client: TestClient, ana: User) -> None:
    sign_in(client, ana)

    html = client.get("/debts").text

    assert 'action="/debts"' in html
    assert "<table" not in html
    assert 'href="/debts?tab=list" data-prefetch' in html


def test_debts_list_sorts_by_balance_and_puts_unbalanced_debts_last(
    client: TestClient, db: Session, ana: User
) -> None:
    make_debt(db, ana, creditor="alfa")
    debts.create_debt(
        db,
        ana,
        creditor="bravo",
        currency="USD",
        opened_on=None,
        as_of=JAN,
        amount=Decimal(10),
    )
    db.add(Debt(user_id=ana.id, creditor="charlie", currency="USD"))
    db.commit()
    sign_in(client, ana)

    ascending = client.get("/debts?tab=list&sort=balance&dir=asc").text
    descending = client.get("/debts?tab=list&sort=balance&dir=desc").text

    assert ascending.index(">bravo<") < ascending.index(">alfa<")
    assert ascending.index(">alfa<") < ascending.index(">charlie<")
    assert descending.index(">alfa<") < descending.index(">bravo<")
    assert descending.index(">bravo<") < descending.index(">charlie<")
    assert 'aria-sort="ascending"' in ascending


def row_ids(html: str) -> list[str]:
    return [part.split('"', 1)[0] for part in html.split('id="debt-')[1:]]


def test_debt_list_filters_by_creditor_without_case(
    client: TestClient, db: Session, ana: User
) -> None:
    make_debt(db, ana, creditor="Alfa")
    make_debt(db, ana, creditor="Bravo")
    sign_in(client, ana)

    html = client.get("/debts?tab=list&creditor=  alfa ").text

    assert ">Alfa<" in html
    assert ">Bravo<" not in html


def test_debt_list_filters_by_latest_balance_date_and_amount(
    client: TestClient, db: Session, ana: User
) -> None:
    early = make_debt(db, ana, creditor="early")
    late = debts.create_debt(
        db,
        ana,
        creditor="late",
        currency="USD",
        opened_on=None,
        as_of=date(2026, 3, 1),
        amount=Decimal(10),
    )
    sign_in(client, ana)

    by_day = client.get("/debts?tab=list&from=01.03.2026").text
    by_amount = client.get("/debts?tab=list&max=50").text

    assert row_ids(by_day) == [str(late.id)]
    assert row_ids(by_amount) == [str(late.id)]
    assert str(early.id) not in row_ids(by_amount)


def test_debt_list_says_so_when_filters_match_nothing(
    client: TestClient, db: Session, ana: User
) -> None:
    make_debt(db, ana)
    sign_in(client, ana)

    html = client.get("/debts?tab=list&creditor=nobody").text

    assert "No debts match these filters." in html


def test_debt_list_pages_fifty_and_totals_every_match(
    client: TestClient, db: Session, ana: User
) -> None:
    for index in range(51):
        make_debt(db, ana, creditor=f"debt {index:02}")
    sign_in(client, ana)

    first = client.get("/debts?tab=list").text
    last = client.get("/debts?tab=list&page=2").text

    assert len(row_ids(first)) == 50
    assert "Page 1 of 2" in first
    assert len(row_ids(last)) == 1
    assert "51 debts" in first
    assert (
        'href="/debts?tab=list&sort=creditor&amp;dir=asc&page=2" data-prefetch' in first
    )


def test_debt_list_keeps_filters_and_sort_across_pages(
    client: TestClient, db: Session, ana: User
) -> None:
    for index in range(51):
        make_debt(db, ana, creditor=f"debt {index:02}")
    sign_in(client, ana)

    html = client.get(
        "/debts?tab=list&from=01.01.2026&sort=balance&dir=desc&page=2"
    ).text

    assert "Page 2 of 2" in html
    assert (
        'href="/debts?tab=list&amp;from=01.01.2026&sort=balance&amp;dir=desc&page=1"'
        in html
    )


def test_row_edit_saves_the_creditor_and_dates_in_place(
    client: TestClient, db: Session, ana: User
) -> None:
    debt = make_debt(db, ana, creditor="alfa")
    sign_in(client, ana)

    form = client.get(f"/debts/{debt.id}/row/edit", headers=HTMX).text
    row = client.post(
        f"/debts/{debt.id}/row",
        data={"creditor": "omega", "opened_on": "01.01.2026", "closed_on": ""},
        headers=HTMX,
    ).text

    assert f'hx-post="/debts/{debt.id}/row"' in form
    assert f'id="debt-{debt.id}"' in row and ">omega<" in row
    db.refresh(debt)
    assert debt.creditor == "omega"
    assert debt.opened_on == date(2026, 1, 1)


def test_row_edit_refuses_a_closing_date_before_the_opening_date(
    client: TestClient, db: Session, ana: User
) -> None:
    debt = make_debt(db, ana)
    sign_in(client, ana)

    response = client.post(
        f"/debts/{debt.id}/row",
        data={"creditor": "alfa", "opened_on": "10.02.2026", "closed_on": "01.01.2026"},
        headers=HTMX,
    )

    assert "cannot be before the opening date" in response.text
    assert f'hx-post="/debts/{debt.id}/row"' in response.text
    db.refresh(debt)
    assert debt.opened_on is None


def test_row_delete_removes_only_that_debt(
    client: TestClient, db: Session, ana: User
) -> None:
    kept = make_debt(db, ana, creditor="kept")
    gone = make_debt(db, ana, creditor="gone")
    sign_in(client, ana)

    response = client.delete(f"/debts/{gone.id}", headers=HTMX)

    assert response.text == ""
    assert [debt.id for debt in db.scalars(select(Debt))] == [kept.id]


def test_row_routes_refuse_another_users_debt(
    client: TestClient, db: Session, ana: User, ben: User
) -> None:
    theirs = make_debt(db, ben, creditor="ben")
    sign_in(client, ana)
    data = {"creditor": "mine", "opened_on": "", "closed_on": ""}

    assert client.get(f"/debts/{theirs.id}/row", headers=HTMX).status_code == 404
    assert client.get(f"/debts/{theirs.id}/row/edit", headers=HTMX).status_code == 404
    assert (
        client.post(f"/debts/{theirs.id}/row", data=data, headers=HTMX).status_code
        == 404
    )
    assert client.delete(f"/debts/{theirs.id}", headers=HTMX).status_code == 404


def test_row_routes_redirect_anonymous_users(client: TestClient) -> None:
    response = client.get("/debts/1/row", headers=HTMX)

    assert response.status_code == 401
    assert response.headers["HX-Redirect"] == "/sign-in"
