from fastapi.testclient import TestClient


def test_sign_in_page_is_english_by_default(client: TestClient) -> None:
    response = client.get("/sign-in")

    assert '<html lang="en"' in response.text
    assert "Sign in" in response.text


def test_sign_in_page_follows_the_browser_language(client: TestClient) -> None:
    response = client.get("/sign-in", headers={"Accept-Language": "ru-RU,ru;q=0.9"})

    assert '<html lang="ru"' in response.text
    assert "Войти" in response.text


def test_header_has_a_language_toggle_and_a_theme_button(client: TestClient) -> None:
    response = client.get("/sign-in", headers={"Accept-Language": "ru"})

    assert 'href="/lang/en?next=/sign-in"' in response.text
    assert 'href="/lang/ru?next=/sign-in"' in response.text
    assert 'aria-label="Сменить тему"' in response.text
    assert 'onclick="toggleTheme()"' in response.text


def test_toggle_switches_the_page_language(client: TestClient) -> None:
    client.get("/lang/ru?next=/sign-in")

    assert "Войти" in client.get("/sign-in").text


def test_bad_credentials_message_is_translated(client: TestClient) -> None:
    response = client.post(
        "/sign-in",
        data={"email": "nobody@example.com", "password": "wrong password"},
        headers={"Accept-Language": "ru", "HX-Request": "true"},
    )

    assert "Неверный email или пароль." in response.text
