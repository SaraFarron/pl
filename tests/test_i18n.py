import json
import re
from collections.abc import Iterator
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.core.config import APP_DIR
from app.core.i18n import (
    current_language,
    format_amount,
    format_month,
    gettext,
    language_from_header,
    ngettext,
    resolve_language,
)
from app.main import app


@pytest.fixture
def russian() -> Iterator[None]:
    token = current_language.set("ru")
    yield
    current_language.reset(token)


def test_browser_language_follows_quality() -> None:
    assert language_from_header("ru-RU,ru;q=0.9,en;q=0.8") == "ru"
    assert language_from_header("de-DE,en;q=0.7,ru;q=0.8") == "ru"
    assert language_from_header("fr, en;q=0.5") == "en"
    assert language_from_header("ru;q=0, en;q=0.1") == "en"
    assert language_from_header("") == "en"


def test_saved_choice_beats_the_browser() -> None:
    assert resolve_language("en", "ru-RU") == "en"
    assert resolve_language("xx", "ru-RU") == "ru"
    assert resolve_language(None, "ru") == "ru"


def test_gettext_translates_and_fills_placeholders(russian: None) -> None:
    assert gettext("Save") == "Сохранить"
    assert gettext("Enter an amount {minimum}.", minimum="x") == "Введите сумму x."
    assert gettext("Not in the catalog {n}", n=1) == "Not in the catalog 1"


def test_plural_forms_in_russian(russian: None) -> None:
    forms = {
        count: ngettext("row", "rows", count) for count in [1, 2, 5, 11, 21, 22, 112]
    }
    assert forms == {
        1: "строка",
        2: "строки",
        5: "строк",
        11: "строк",
        21: "строка",
        22: "строки",
        112: "строк",
    }


def test_plural_forms_in_english() -> None:
    assert ngettext("row", "rows", 1) == "row"
    assert ngettext("row", "rows", 0) == "rows"


def test_numbers_and_months_follow_the_language(russian: None) -> None:
    assert format_amount("1,234.50") == "1 234,50"
    assert format_month(date(2026, 3, 1)) == "мар. 2026"
    assert format_amount("1,234.50") != "1,234.50"


def test_english_numbers_and_months_are_unchanged() -> None:
    assert format_amount("1,234.50") == "1,234.50"
    assert format_month(date(2026, 3, 1)) == "Mar 2026"


def test_language_route_sets_cookie_and_redirects() -> None:
    client = TestClient(app)
    response = client.get("/lang/ru?next=/add%3Fx%3D1", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/add?x=1"
    assert "lang=ru" in response.headers["set-cookie"]


def test_language_route_refuses_outside_redirects() -> None:
    client = TestClient(app)
    response = client.get("/lang/ru?next=//example.com", follow_redirects=False)

    assert response.headers["location"] == "/"


def test_language_route_ignores_unknown_codes() -> None:
    client = TestClient(app)
    response = client.get("/lang/de", follow_redirects=False)

    assert "set-cookie" not in response.headers


def test_fragment_follows_browser_then_cookie() -> None:
    client = TestClient(app)
    assert (
        "Серверное время:"
        in client.get(
            "/partials/time", headers={"Accept-Language": "ru-RU,ru;q=0.9"}
        ).text
    )
    client.cookies.set("lang", "en")
    assert (
        "Server time:"
        in client.get(
            "/partials/time", headers={"Accept-Language": "ru-RU,ru;q=0.9"}
        ).text
    )


def test_every_template_and_python_message_has_a_russian_translation() -> None:
    catalog: dict[str, object] = {}
    for path in [
        APP_DIR / "locales" / "ru.json",
        *APP_DIR.glob("modules/*/locales/ru.json"),
    ]:
        catalog.update(json.loads(path.read_text(encoding="utf-8")))

    pattern = re.compile(r"""(?<!\w)(?:_|ngettext)\(\s*(["'])(.*?)\1""")
    sources = [
        path
        for path in [*APP_DIR.rglob("*.html"), *APP_DIR.rglob("*.py")]
        if "tests" not in path.parts and "locales" not in path.parts
    ]
    missing = {
        key
        for path in sources
        for _quote, key in pattern.findall(path.read_text(encoding="utf-8"))
        if key not in catalog
    }

    assert missing == set()
