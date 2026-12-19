from collections.abc import Callable

from fastapi.testclient import TestClient

EMAIL = "ada@example.com"
Outbox = list[tuple[str, str, str]]


def make_account(client: TestClient, latest_code: Callable[[], str]) -> None:
    client.post("/api/auth/signup", json={"email": EMAIL, "password": "hunter22"})
    client.post("/api/auth/verify-email", json={"email": EMAIL, "code": latest_code()})


def request_reset(client: TestClient, email: str = EMAIL) -> int:
    return client.post("/api/auth/password/forgot", json={"email": email}).status_code


def reset(client: TestClient, code: str, password: str = "new-pass-99") -> int:
    return client.post(
        "/api/auth/password/reset",
        json={"email": EMAIL, "code": code, "password": password},
    ).status_code


def test_forgot_password_emails_a_reset_code(
    client: TestClient, outbox: Outbox, latest_code: Callable[[], str]
) -> None:
    make_account(client, latest_code)
    outbox.clear()

    assert request_reset(client) == 202

    assert len(outbox) == 1
    assert outbox[0][0] == EMAIL
    assert outbox[0][1] == "Reset your password"


def test_forgot_password_sends_nothing_for_an_unknown_email(
    client: TestClient, outbox: Outbox
) -> None:
    assert request_reset(client, "nobody@example.com") == 202

    assert outbox == []


def test_reset_sets_a_new_password_and_ends_existing_sessions(
    client: TestClient, latest_code: Callable[[], str]
) -> None:
    make_account(client, latest_code)
    tokens = client.post(
        "/api/auth/token", json={"email": EMAIL, "password": "hunter22"}
    ).json()
    request_reset(client)

    assert reset(client, latest_code()) == 200

    refreshed = client.post(
        "/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
    )
    old = client.post("/api/auth/token", json={"email": EMAIL, "password": "hunter22"})
    new = client.post(
        "/api/auth/token", json={"email": EMAIL, "password": "new-pass-99"}
    )
    assert refreshed.status_code == 401
    assert old.status_code == 401
    assert new.status_code == 200


def test_reset_verifies_an_account_that_never_verified(
    client: TestClient, latest_code: Callable[[], str]
) -> None:
    client.post("/api/auth/signup", json={"email": EMAIL, "password": "hunter22"})
    request_reset(client)

    assert reset(client, latest_code()) == 200

    token = client.post(
        "/api/auth/token", json={"email": EMAIL, "password": "new-pass-99"}
    )
    assert token.status_code == 200


def test_wrong_reset_code_is_refused(
    client: TestClient, latest_code: Callable[[], str]
) -> None:
    make_account(client, latest_code)
    request_reset(client)
    correct = latest_code()
    wrong = "000000" if correct != "000000" else "111111"

    assert reset(client, wrong) == 400


def test_a_verification_code_cannot_reset_a_password(
    client: TestClient, latest_code: Callable[[], str]
) -> None:
    # The unverified account has a verification code. The reset code is sent last.
    client.post("/api/auth/signup", json={"email": EMAIL, "password": "hunter22"})
    verification = latest_code()
    request_reset(client)

    assert reset(client, verification) == 400


def test_a_reset_code_cannot_verify_an_account(
    client: TestClient, latest_code: Callable[[], str]
) -> None:
    client.post("/api/auth/signup", json={"email": EMAIL, "password": "hunter22"})
    request_reset(client)

    response = client.post(
        "/api/auth/verify-email", json={"email": EMAIL, "code": latest_code()}
    )

    assert response.status_code == 400


def test_short_password_is_refused_without_using_the_code(
    client: TestClient, latest_code: Callable[[], str]
) -> None:
    make_account(client, latest_code)
    request_reset(client)
    code = latest_code()

    assert reset(client, code, password="short") == 400
    assert reset(client, code) == 200


def test_reset_form_signs_the_user_in(
    client: TestClient, latest_code: Callable[[], str]
) -> None:
    make_account(client, latest_code)
    client.cookies.clear()
    response = client.post(
        "/forgot-password",
        data={"email": EMAIL},
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert "If an account exists for this email" in response.text

    reset_page = client.post(
        "/reset-password",
        data={"email": EMAIL, "code": latest_code(), "password": "new-pass-99"},
        follow_redirects=False,
    )

    assert reset_page.status_code == 303
    assert reset_page.headers["location"] == "/account"
    assert "session=" in reset_page.headers["set-cookie"]


def test_reset_page_renders_the_form(client: TestClient) -> None:
    response = client.get("/reset-password")

    assert response.status_code == 200
    assert 'name="password"' in response.text
    assert 'name="code"' in response.text


def test_forgot_password_page_renders_the_form(client: TestClient) -> None:
    response = client.get("/forgot-password")

    assert response.status_code == 200
    assert 'name="email"' in response.text
