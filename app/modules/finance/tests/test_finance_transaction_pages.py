from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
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
    currency: str = "EUR",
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
        "category": transaction.category,
    }
    data.update(changes)
    return data


def row_ids(html: str) -> list[str]:
    return [part.split('"', 1)[0] for part in html.split('id="transaction-')[1:]]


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

    html = client.get("/transactions?tab=list").text

    assert 'href="/transactions"' in html
    assert "theirs" not in html
    assert html.index(">newer<") < html.index(">older<")


def test_list_shows_one_amount_in_the_default_currency(
    client: TestClient, db: Session, ana: User
) -> None:
    make_transaction(db, ana, amount=Decimal(100), currency="USD")
    sign_in(client, ana)

    html = client.get("/transactions?tab=list").text

    # 100 USD is stored as 90 EUR, and the original currency is not shown.
    assert "-90.00" in html
    assert "USD" not in html


def test_each_row_has_edit_and_delete_buttons(
    client: TestClient, db: Session, ana: User
) -> None:
    transaction = make_transaction(db, ana)
    sign_in(client, ana)

    html = client.get("/transactions?tab=list").text

    assert f'hx-get="/transactions/{transaction.id}/edit"' in html
    assert f'hx-delete="/transactions/{transaction.id}"' in html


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

    first = client.get("/transactions?tab=list").text
    last = client.get("/transactions?tab=list&page=2").text
    past_the_end = client.get("/transactions?tab=list&page=9").text

    assert len(row_ids(first)) == 50
    assert "Page 1 of 2" in first
    assert len(row_ids(last)) == 1
    assert "Page 2 of 2" in last
    assert len(row_ids(past_the_end)) == 1
    assert 'src="/static/page-cache.js"' in first
    assert 'href="/settings" data-prefetch' in first
    assert (
        'href="/transactions?tab=list&sort=date&amp;dir=desc&page=2" data-prefetch'
        in first
    )


def test_edit_form_holds_the_saved_values_and_cancel_restores_the_row(
    client: TestClient, db: Session, ana: User
) -> None:
    transaction = make_transaction(db, ana, amount=Decimal("12.50"), category="food")
    sign_in(client, ana)

    form = client.get(f"/transactions/{transaction.id}/edit", headers=HTMX).text
    row = client.get(f"/transactions/{transaction.id}", headers=HTMX).text

    assert f'hx-post="/transactions/{transaction.id}"' in form
    assert 'name="category" type="text" value="food"' in form
    assert 'name="amount" value="12.50"' in form
    assert "Amount (EUR)" in form
    assert 'name="currency"' not in form
    assert f'id="transaction-{transaction.id}"' in row
    assert "<form" not in row


def test_category_in_the_edit_row_autocompletes_like_the_add_page(
    client: TestClient, db: Session, ana: User
) -> None:
    transaction = make_transaction(db, ana, kind="income", category="salary")
    sign_in(client, ana)

    form = client.get(f"/transactions/{transaction.id}/edit", headers=HTMX).text

    assert f'id="transaction-{transaction.id}-category"' in form
    assert f'id="transaction-{transaction.id}-category-suggestions"' in form
    assert 'hx-get="/transactions/suggest?kind=income"' in form


def test_suggestions_without_a_kind_cover_both_kinds(
    client: TestClient, db: Session, ana: User
) -> None:
    make_transaction(db, ana, category="sports")
    make_transaction(db, ana, kind="income", category="salary")
    sign_in(client, ana)

    html = client.get("/transactions/suggest?category=s").text

    assert "sports" in html and "salary" in html
    assert client.get("/transactions/suggest?kind=gift").status_code == 400


def test_saving_an_edit_updates_the_row(
    client: TestClient, db: Session, ana: User
) -> None:
    transaction = make_transaction(db, ana, amount=Decimal(100))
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


def test_edits_never_fetch_a_rate(
    client: TestClient, db: Session, ana: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    transaction = make_transaction(db, ana, amount=Decimal(100))
    sign_in(client, ana)

    def refuse_fetch(*args: object, **kwargs: object) -> None:
        raise AssertionError("an edit should not fetch a rate")

    # The rate service is down. Changing the date must still save.
    monkeypatch.setattr(fx, "rates_for", refuse_fetch)
    monkeypatch.setattr(fx, "get_rate", refuse_fetch)
    body = client.post(
        f"/transactions/{transaction.id}",
        data=edit_data(transaction, occurred_on="2026-01-29", category="travel"),
        headers=HTMX,
    ).text

    assert f'id="transaction-{transaction.id}"' in body
    db.refresh(transaction)
    assert transaction.occurred_on == date(2026, 1, 29)
    assert transaction.category == "travel"
    assert transaction.amount == Decimal("100.00")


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


def test_delete_removes_the_row(client: TestClient, db: Session, ana: User) -> None:
    transaction = make_transaction(db, ana)
    sign_in(client, ana)

    response = client.delete(f"/transactions/{transaction.id}", headers=HTMX)

    assert response.status_code == 200
    assert response.text == ""
    assert db.scalars(select(Transaction)).all() == []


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
    assert client.delete(f"/transactions/{theirs.id}", headers=HTMX).status_code == 404
    db.refresh(theirs)
    assert theirs.category == "food"


def test_filter_by_date_range(client: TestClient, db: Session, ana: User) -> None:
    make_transaction(db, ana, category="jan", occurred_on=date(2026, 1, 10))
    make_transaction(db, ana, category="feb", occurred_on=date(2026, 2, 10))
    make_transaction(db, ana, category="mar", occurred_on=date(2026, 3, 10))
    sign_in(client, ana)

    html = client.get("/transactions?tab=list&from=2026-02-01&to=2026-02-28").text

    assert len(row_ids(html)) == 1
    assert ">feb<" in html and ">jan<" not in html and ">mar<" not in html


def test_filter_by_categories_matches_any_of_the_chosen_names(
    client: TestClient, db: Session, ana: User
) -> None:
    make_transaction(db, ana, category="sports gear")
    make_transaction(db, ana, category="sports")
    make_transaction(db, ana, category="food")
    make_transaction(db, ana, category="travel")
    sign_in(client, ana)

    html = client.get("/transactions?tab=list&category=SPORTS&category=food").text

    # Exact names, so "sports gear" is left out. The chosen names come back as chips.
    assert len(row_ids(html)) == 2
    assert ">sports<" in html and ">food<" in html
    assert ">sports gear<" not in html and ">travel<" not in html
    assert 'chosen: ["sports", "food"]' in html


def test_category_chips_are_escaped_in_the_page(
    client: TestClient, db: Session, ana: User
) -> None:
    make_transaction(db, ana, category="a'b")
    sign_in(client, ana)

    html = client.get("/transactions?tab=list&category=a%27b").text

    assert 'chosen: ["a\'b"]' not in html
    assert "\\u0027" in html


def test_filter_by_amount_range(client: TestClient, db: Session, ana: User) -> None:
    make_transaction(db, ana, amount=Decimal(10), category="small")
    make_transaction(db, ana, amount=Decimal(50), category="middle")
    make_transaction(db, ana, amount=Decimal(100), category="large")
    sign_in(client, ana)

    html = client.get("/transactions?tab=list&min=20&max=60").text

    assert ">middle<" in html
    assert ">small<" not in html and ">large<" not in html


def test_total_and_count_cover_every_match_not_just_the_page(
    client: TestClient, db: Session, ana: User
) -> None:
    make_transaction(db, ana, amount=Decimal(10), category="a")
    make_transaction(db, ana, amount=Decimal(20), category="a")
    make_transaction(db, ana, amount=Decimal(500), category="b")
    sign_in(client, ana)

    html = client.get("/transactions?tab=list&category=a").text

    assert "2 entries" in html
    assert "Total: 30.00 EUR" in html


def test_no_matches_says_so(client: TestClient, db: Session, ana: User) -> None:
    make_transaction(db, ana, category="food")
    sign_in(client, ana)

    html = client.get("/transactions?tab=list&category=zzz").text

    assert "0 entries" in html
    assert "No entries match these filters." in html


def test_unparseable_filters_are_ignored(
    client: TestClient, db: Session, ana: User
) -> None:
    make_transaction(db, ana, category="food")
    sign_in(client, ana)

    html = client.get("/transactions?tab=list&min=abc&from=yesterday").text

    assert len(row_ids(html)) == 1


def test_pagination_keeps_the_filters(
    client: TestClient, db: Session, ana: User
) -> None:
    service.add_entries(
        db,
        ana,
        [
            NewEntry(
                kind="expense",
                amount=Decimal(1),
                currency="EUR",
                occurred_on=JAN - timedelta(days=offset),
                category="item",
            )
            for offset in range(51)
        ],
    )
    sign_in(client, ana)

    html = client.get("/transactions?tab=list&category=item").text

    assert (
        'href="/transactions?tab=list&amp;category=item&sort=date&amp;dir=desc&page=2"'
        in html
    )
    assert 'autocomplete="off"' in html
    assert 'hx-get="/transactions/suggest"' in html


def test_transactions_page_opens_on_the_add_tab(client: TestClient, ana: User) -> None:
    sign_in(client, ana)

    html = client.get("/transactions").text

    assert 'id="expense-card"' in html and 'id="income-card"' in html
    assert 'id="import-card"' in html
    assert "<table" not in html
    assert 'href="/transactions?tab=list" data-prefetch' in html


def test_add_page_moved_to_the_transactions_page(client: TestClient) -> None:
    response = client.get("/add", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/transactions"


def test_list_tab_is_marked_active(client: TestClient, db: Session, ana: User) -> None:
    make_transaction(db, ana)
    sign_in(client, ana)

    html = client.get("/transactions?tab=list").text

    assert 'href="/transactions?tab=list" data-prefetch class="tab tab-active"' in html
    assert "<table" in html


def test_list_sorts_by_amount_in_either_direction(
    client: TestClient, db: Session, ana: User
) -> None:
    small = make_transaction(db, ana, amount=Decimal(10))
    large = make_transaction(db, ana, amount=Decimal(30))
    middle = make_transaction(db, ana, amount=Decimal(20))
    sign_in(client, ana)

    ascending = client.get("/transactions?tab=list&sort=amount&dir=asc").text
    descending = client.get("/transactions?tab=list&sort=amount&dir=desc").text

    assert row_ids(ascending) == [str(small.id), str(middle.id), str(large.id)]
    assert row_ids(descending) == [str(large.id), str(middle.id), str(small.id)]


def test_list_sorts_by_category(client: TestClient, db: Session, ana: User) -> None:
    bravo = make_transaction(db, ana, category="bravo")
    alfa = make_transaction(db, ana, category="alfa")
    charlie = make_transaction(db, ana, category="charlie")
    sign_in(client, ana)

    ascending = client.get("/transactions?tab=list&sort=category&dir=asc").text
    descending = client.get("/transactions?tab=list&sort=category&dir=desc").text

    assert row_ids(ascending) == [str(alfa.id), str(bravo.id), str(charlie.id)]
    assert row_ids(descending) == [str(charlie.id), str(bravo.id), str(alfa.id)]


def test_sort_keeps_the_filters_and_pages_from_the_start(
    client: TestClient, db: Session, ana: User
) -> None:
    make_transaction(db, ana, amount=Decimal(10))
    sign_in(client, ana)

    html = client.get("/transactions?tab=list&min=5&sort=amount&dir=asc").text

    assert 'href="/transactions?tab=list&amp;min=5&sort=amount&amp;dir=desc"' in html
    assert '<input type="hidden" name="sort" value="amount">' in html
    assert '<input type="hidden" name="dir" value="asc">' in html


def test_unknown_sort_column_falls_back_to_newest_first(
    client: TestClient, db: Session, ana: User
) -> None:
    older = make_transaction(db, ana, occurred_on=date(2026, 1, 1))
    newer = make_transaction(db, ana, occurred_on=date(2026, 2, 1))
    sign_in(client, ana)

    html = client.get("/transactions?tab=list&sort=drop_table&dir=asc").text

    assert row_ids(html) == [str(newer.id), str(older.id)]
    assert 'aria-sort="descending"' in html
