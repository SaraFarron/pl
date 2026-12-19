import hashlib
import hmac
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import settings
from app.modules.auth.models import OAuthAccount, User

BOT_TOKEN = "123456:test-bot-token"
BOT_USERNAME = "ada_login_bot"


@pytest.fixture
def telegram_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "telegram_bot_token", BOT_TOKEN)
    monkeypatch.setattr(settings, "telegram_bot_username", BOT_USERNAME)


def signed(auth_date: datetime | None = None, **fields: str) -> dict[str, str]:
    """Return callback params signed the way Telegram signs them."""
    params = {
        "id": "42",
        "first_name": "Ada",
        "username": "ada",
        "auth_date": str(int((auth_date or datetime.now(UTC)).timestamp())),
        **fields,
    }
    check_string = "\n".join(f"{key}={params[key]}" for key in sorted(params))
    secret = hashlib.sha256(BOT_TOKEN.encode()).digest()
    params["hash"] = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    return params


def test_telegram_is_offered_only_when_configured(client: TestClient) -> None:
    assert "data-telegram-login" not in client.get("/sign-in").text


def test_the_sign_in_page_offers_the_login_widget(
    client: TestClient, telegram_enabled: None
) -> None:
    response = client.get("/sign-in")

    assert f'data-telegram-login="{BOT_USERNAME}"' in response.text
    assert 'data-auth-url="https://testserver/auth/telegram/callback"' in response.text


def test_a_signed_login_creates_an_account_and_sets_the_session(
    client: TestClient, db: Session, telegram_enabled: None
) -> None:
    response = client.get(
        "/auth/telegram/callback", params=signed(), follow_redirects=False
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/account"
    assert "session=" in response.headers["set-cookie"]
    user = db.query(User).one()
    assert user.email is None
    assert user.name == "Ada"
    assert user.email_verified_at is None
    assert db.query(OAuthAccount).one().provider == "telegram"


def test_the_same_telegram_user_gets_the_same_account(
    client: TestClient, db: Session, telegram_enabled: None
) -> None:
    client.get("/auth/telegram/callback", params=signed())
    client.get("/auth/telegram/callback", params=signed())

    assert db.query(User).count() == 1


def test_a_changed_field_fails_the_signature(
    client: TestClient, db: Session, telegram_enabled: None
) -> None:
    params = signed()
    params["id"] = "43"

    response = client.get("/auth/telegram/callback", params=params)

    assert response.status_code == 400
    assert "did not verify" in response.text
    assert db.query(User).count() == 0


def test_a_login_signed_with_another_token_is_refused(
    client: TestClient, telegram_enabled: None
) -> None:
    secret = hashlib.sha256(b"999:someone-else").digest()
    params = signed()
    check_string = "\n".join(
        f"{key}={params[key]}" for key in sorted(params) if key != "hash"
    )
    params["hash"] = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()

    response = client.get("/auth/telegram/callback", params=params)

    assert response.status_code == 400


def test_an_old_login_is_refused(client: TestClient, telegram_enabled: None) -> None:
    old = datetime.now(UTC) - timedelta(days=2)

    response = client.get("/auth/telegram/callback", params=signed(auth_date=old))

    assert response.status_code == 400
    assert "expired" in response.text


def test_callback_is_not_found_when_telegram_is_not_configured(
    client: TestClient,
) -> None:
    response = client.get("/auth/telegram/callback", params=signed())

    assert response.status_code == 404
