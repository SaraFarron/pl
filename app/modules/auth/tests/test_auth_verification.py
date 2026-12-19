from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.modules.auth import mail
from app.modules.auth.models import EmailCode

EMAIL = "ada@example.com"
Outbox = list[tuple[str, str, str]]


def sign_up(client: TestClient, email: str = EMAIL) -> None:
    response = client.post(
        "/api/auth/signup", json={"email": email, "password": "hunter22"}
    )
    assert response.status_code == 201


def verify(client: TestClient, code: str, email: str = EMAIL) -> int:
    response = client.post(
        "/api/auth/verify-email", json={"email": email, "code": code}
    )
    return response.status_code


def wrong_code(correct: str) -> str:
    return "000000" if correct != "000000" else "111111"


def test_sign_up_emails_a_verification_code(client: TestClient, outbox: Outbox) -> None:
    sign_up(client)

    assert len(outbox) == 1
    to, subject, body = outbox[0]
    assert to == EMAIL
    assert subject == "Verify your email"
    assert "expires in 15 minutes" in body


def test_unverified_account_gets_no_tokens(client: TestClient) -> None:
    sign_up(client)

    response = client.post(
        "/api/auth/token", json={"email": EMAIL, "password": "hunter22"}
    )

    assert response.status_code == 403
    assert "Verify your email" in response.json()["detail"]


def test_correct_code_verifies_the_account_and_returns_tokens(
    client: TestClient, latest_code: Callable[[], str]
) -> None:
    sign_up(client)

    response = client.post(
        "/api/auth/verify-email", json={"email": EMAIL, "code": latest_code()}
    )

    assert response.status_code == 200
    assert response.json()["access_token"]
    assert response.json()["refresh_token"]
    token = client.post(
        "/api/auth/token", json={"email": EMAIL, "password": "hunter22"}
    )
    assert token.status_code == 200


def test_a_code_works_once(client: TestClient, latest_code: Callable[[], str]) -> None:
    sign_up(client)
    code = latest_code()

    assert verify(client, code) == 200
    assert verify(client, code) == 400


def test_wrong_code_is_refused(
    client: TestClient, latest_code: Callable[[], str]
) -> None:
    sign_up(client)

    assert verify(client, wrong_code(latest_code())) == 400


def test_five_wrong_guesses_burn_the_code(
    client: TestClient, latest_code: Callable[[], str]
) -> None:
    sign_up(client)
    code = latest_code()
    guesses = [
        g
        for g in ("000000", "111111", "222222", "333333", "444444", "555555")
        if g != code
    ][:5]

    for guess in guesses:
        assert verify(client, guess) == 400
    assert verify(client, code) == 400


def test_expired_code_is_refused(
    client: TestClient, db: Session, latest_code: Callable[[], str]
) -> None:
    sign_up(client)
    code = latest_code()
    stored = db.query(EmailCode).one()
    stored.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    db.commit()

    assert verify(client, code) == 400


def test_resend_replaces_the_old_code(
    client: TestClient, latest_code: Callable[[], str]
) -> None:
    sign_up(client)
    first = latest_code()

    response = client.post("/api/auth/verify-email/resend", json={"email": EMAIL})

    assert response.status_code == 202
    assert verify(client, first) == 400
    assert verify(client, latest_code()) == 200


def test_resend_sends_nothing_for_an_unknown_or_verified_email(
    client: TestClient, outbox: Outbox, latest_code: Callable[[], str]
) -> None:
    response = client.post(
        "/api/auth/verify-email/resend", json={"email": "nobody@example.com"}
    )
    assert response.status_code == 202
    assert outbox == []

    sign_up(client)
    verify(client, latest_code())
    sent = len(outbox)
    response = client.post("/api/auth/verify-email/resend", json={"email": EMAIL})

    assert response.status_code == 202
    assert len(outbox) == sent


def test_failed_delivery_keeps_the_account_and_a_retry_sends_a_code(
    client: TestClient,
    outbox: Outbox,
    latest_code: Callable[[], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(to: str, subject: str, body: str) -> None:
        raise OSError("connection refused")

    monkeypatch.setattr(mail, "send_email", broken)

    response = client.post(
        "/api/auth/signup", json={"email": EMAIL, "password": "hunter22"}
    )

    assert response.status_code == 503
    assert "could not send the code" in response.json()["detail"]

    monkeypatch.setattr(
        mail, "send_email", lambda to, subject, body: outbox.append((to, subject, body))
    )
    retry = client.post("/api/auth/verify-email/resend", json={"email": EMAIL})

    assert retry.status_code == 202
    assert verify(client, latest_code()) == 200


def test_sign_in_sends_an_unverified_user_to_the_code_form(
    client: TestClient,
) -> None:
    client.post("/sign-up", data={"email": EMAIL, "password": "hunter22"})
    client.cookies.clear()

    response = client.post("/sign-in", data={"email": EMAIL, "password": "hunter22"})

    assert response.status_code == 200
    assert "Verify your email to finish signing in." in response.text
    assert 'name="code"' in response.text
    assert "session" not in response.cookies


def test_verify_page_renders_the_form(client: TestClient) -> None:
    response = client.get("/verify-email")

    assert response.status_code == 200
    assert 'name="code"' in response.text
