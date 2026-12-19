from collections.abc import Callable

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.modules.auth import service

HTMX = {"HX-Request": "true"}


def sign_up_form(
    client: TestClient,
    latest_code: Callable[[], str],
    email: str = "ada@example.com",
) -> None:
    response = client.post(
        "/sign-up",
        data={"email": email, "password": "hunter22", "name": "Ada"},
    )
    assert response.status_code == 200
    verify_form(client, latest_code, email)


def verify_form(
    client: TestClient, latest_code: Callable[[], str], email: str = "ada@example.com"
) -> None:
    response = client.post(
        "/verify-email",
        data={"email": email, "code": latest_code()},
        follow_redirects=False,
    )
    assert response.status_code == 303


def test_sign_in_page_renders_the_form(client: TestClient) -> None:
    response = client.get("/sign-in")

    assert response.status_code == 200
    assert 'name="password"' in response.text
    assert "Continue with GitHub" not in response.text
    assert 'href="/forgot-password"' in response.text


def test_sign_up_shows_the_code_form_and_sets_no_session(client: TestClient) -> None:
    response = client.post(
        "/sign-up",
        data={"email": "ada@example.com", "password": "hunter22", "name": "Ada"},
    )

    assert response.status_code == 200
    assert "6-digit code" in response.text
    assert "We sent a 6-digit code to ada@example.com." in response.text
    assert "session" not in response.cookies
    assert client.get("/account", follow_redirects=False).status_code == 303


def test_verifying_the_code_sets_a_session_cookie_and_the_account_page_uses_it(
    client: TestClient, latest_code: Callable[[], str]
) -> None:
    client.post(
        "/sign-up",
        data={"email": "ada@example.com", "password": "hunter22", "name": "Ada"},
    )

    response = client.post(
        "/verify-email",
        data={"email": "ada@example.com", "code": latest_code()},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/account"
    cookie = response.headers["set-cookie"]
    assert cookie.startswith("session=")
    assert "HttpOnly" in cookie
    assert "SameSite=lax" in cookie
    assert "Secure" in cookie

    account = client.get("/account")

    assert account.status_code == 200
    assert "ada@example.com" in account.text


def test_wrong_code_returns_an_error_fragment_for_htmx(
    client: TestClient, latest_code: Callable[[], str]
) -> None:
    client.post("/sign-up", data={"email": "ada@example.com", "password": "hunter22"})
    wrong = "000000" if latest_code() != "000000" else "111111"

    response = client.post(
        "/verify-email",
        data={"email": "ada@example.com", "code": wrong},
        headers=HTMX,
    )

    assert response.status_code == 200
    assert "wrong or has expired" in response.text
    assert "<html" not in response.text
    assert "session" not in response.cookies


def test_account_page_rejects_anonymous_requests(client: TestClient) -> None:
    response = client.get("/account", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/sign-in"


def test_duplicate_sign_up_returns_an_error_fragment_for_htmx(
    client: TestClient, latest_code: Callable[[], str]
) -> None:
    sign_up_form(client, latest_code)

    response = client.post(
        "/sign-up",
        data={"email": "ada@example.com", "password": "hunter22"},
        headers=HTMX,
    )

    assert response.status_code == 200
    assert "already exists" in response.text
    assert "<html" not in response.text


def test_duplicate_sign_up_returns_the_full_page_without_htmx(
    client: TestClient, latest_code: Callable[[], str]
) -> None:
    sign_up_form(client, latest_code)

    response = client.post(
        "/sign-up", data={"email": "ada@example.com", "password": "hunter22"}
    )

    assert response.status_code == 400
    assert "<html" in response.text
    assert "already exists" in response.text


def test_sign_in_success_redirects_htmx_with_the_session_cookie(
    client: TestClient, latest_code: Callable[[], str]
) -> None:
    sign_up_form(client, latest_code)
    client.cookies.clear()

    response = client.post(
        "/sign-in",
        data={"email": "ada@example.com", "password": "hunter22"},
        headers=HTMX,
    )

    assert response.status_code == 200
    assert response.headers["HX-Redirect"] == "/account"
    assert "session" in response.cookies
    assert client.get("/account").status_code == 200


def test_unverified_account_cannot_sign_in_and_gets_the_code_form(
    client: TestClient,
) -> None:
    client.post("/sign-up", data={"email": "ada@example.com", "password": "hunter22"})
    client.cookies.clear()

    response = client.post(
        "/sign-in",
        data={"email": "ada@example.com", "password": "hunter22"},
        headers=HTMX,
    )

    assert response.status_code == 200
    assert "Verify your email to finish signing in." in response.text
    assert "HX-Redirect" not in response.headers
    assert "session" not in response.cookies


def test_sign_in_wrong_password_returns_an_error_fragment(
    client: TestClient, latest_code: Callable[[], str]
) -> None:
    sign_up_form(client, latest_code)

    response = client.post(
        "/sign-in",
        data={"email": "ada@example.com", "password": "wrong-pass"},
        headers=HTMX,
    )

    assert response.status_code == 200
    assert "Invalid email or password." in response.text
    assert "<html" not in response.text


def test_sign_in_wrong_password_without_htmx_returns_401(
    client: TestClient, latest_code: Callable[[], str]
) -> None:
    sign_up_form(client, latest_code)

    response = client.post(
        "/sign-in", data={"email": "ada@example.com", "password": "wrong-pass"}
    )

    assert response.status_code == 401
    assert "<html" in response.text


def test_password_sign_in_fails_for_an_oauth_only_user(
    client: TestClient, db: Session
) -> None:
    service.link_oauth_identity(
        db,
        service.ProviderProfile(
            provider="google",
            provider_user_id="7",
            email="oauth@example.com",
            email_verified=True,
            name=None,
        ),
    )

    response = client.post(
        "/sign-in", data={"email": "oauth@example.com", "password": "hunter22"}
    )

    assert response.status_code == 401
    assert "Invalid email or password." in response.text


def test_sign_out_clears_the_session(
    client: TestClient, latest_code: Callable[[], str]
) -> None:
    sign_up_form(client, latest_code)

    response = client.post("/sign-out", follow_redirects=False)

    assert response.status_code == 303
    assert "session=" in response.headers["set-cookie"]
    assert client.get("/account", follow_redirects=False).status_code == 303


def test_nav_offers_sign_in_when_anonymous(client: TestClient) -> None:
    response = client.get("/partials/auth/nav")

    assert response.status_code == 200
    assert 'href="/sign-in"' in response.text
    assert "Sign out" not in response.text
    assert 'href="/account"' not in response.text


def test_nav_offers_sign_out_when_signed_in(
    client: TestClient, latest_code: Callable[[], str]
) -> None:
    sign_up_form(client, latest_code)

    response = client.get("/partials/auth/nav")

    assert response.status_code == 200
    assert "Sign out" in response.text
    assert 'href="/sign-in"' not in response.text
    assert 'href="/account"' in response.text
    # Sign-out is a full page load, so the preserved nav does not keep the old state.
    assert 'action="/sign-out" hx-boost="false"' in response.text


def test_every_page_loads_the_nav(client: TestClient) -> None:
    response = client.get("/")

    assert 'hx-get="/partials/auth/nav"' in response.text
    assert 'hx-preserve="true"' in response.text
