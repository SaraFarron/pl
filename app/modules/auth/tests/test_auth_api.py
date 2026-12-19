from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import jwt
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import settings
from app.modules.auth import service


def sign_up(
    client: TestClient,
    latest_code: Callable[[], str],
    email: str = "ada@example.com",
) -> None:
    response = client.post(
        "/api/auth/signup", json={"email": email, "password": "hunter22"}
    )
    assert response.status_code == 201
    verified = client.post(
        "/api/auth/verify-email", json={"email": email, "code": latest_code()}
    )
    assert verified.status_code == 200


def sign_in(client: TestClient, email: str = "ada@example.com") -> dict[str, str]:
    response = client.post(
        "/api/auth/token", json={"email": email, "password": "hunter22"}
    )
    assert response.status_code == 200
    return response.json()


def test_sign_up_returns_the_user(client: TestClient) -> None:
    response = client.post(
        "/api/auth/signup", json={"email": "Ada@Example.com", "password": "hunter22"}
    )

    assert response.status_code == 201
    assert response.json()["email"] == "ada@example.com"
    assert "password_hash" not in response.json()


def test_sign_up_rejects_a_duplicate_email(
    client: TestClient, latest_code: Callable[[], str]
) -> None:
    sign_up(client, latest_code)

    response = client.post(
        "/api/auth/signup", json={"email": "ADA@example.com", "password": "hunter22"}
    )

    assert response.status_code == 409


def test_token_issues_an_access_and_a_refresh_token(
    client: TestClient, latest_code: Callable[[], str]
) -> None:
    sign_up(client, latest_code)

    tokens = sign_in(client)

    assert tokens["token_type"] == "bearer"
    assert tokens["expires_in"] == settings.auth_access_minutes * 60
    assert tokens["access_token"]
    assert tokens["refresh_token"]


def test_token_rejects_a_wrong_password(
    client: TestClient, latest_code: Callable[[], str]
) -> None:
    sign_up(client, latest_code)

    response = client.post(
        "/api/auth/token", json={"email": "ada@example.com", "password": "wrong-pass"}
    )

    assert response.status_code == 401


def test_refresh_rotates_and_the_old_refresh_token_is_rejected(
    client: TestClient, latest_code: Callable[[], str]
) -> None:
    sign_up(client, latest_code)
    first = sign_in(client)

    rotated = client.post(
        "/api/auth/refresh", json={"refresh_token": first["refresh_token"]}
    )
    replayed = client.post(
        "/api/auth/refresh", json={"refresh_token": first["refresh_token"]}
    )

    assert rotated.status_code == 200
    assert rotated.json()["refresh_token"] != first["refresh_token"]
    assert replayed.status_code == 401


def test_replayed_refresh_token_ends_the_newer_session_too(
    client: TestClient, latest_code: Callable[[], str]
) -> None:
    sign_up(client, latest_code)
    first = sign_in(client)
    rotated = client.post(
        "/api/auth/refresh", json={"refresh_token": first["refresh_token"]}
    ).json()

    client.post("/api/auth/refresh", json={"refresh_token": first["refresh_token"]})
    newer = client.post(
        "/api/auth/refresh", json={"refresh_token": rotated["refresh_token"]}
    )

    assert newer.status_code == 401


def test_sign_out_revokes_the_refresh_token(
    client: TestClient, latest_code: Callable[[], str]
) -> None:
    sign_up(client, latest_code)
    tokens = sign_in(client)

    response = client.post(
        "/api/auth/signout", json={"refresh_token": tokens["refresh_token"]}
    )
    refreshed = client.post(
        "/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
    )

    assert response.status_code == 204
    assert refreshed.status_code == 401


def test_me_returns_the_user_for_a_valid_bearer_token(
    client: TestClient, latest_code: Callable[[], str]
) -> None:
    sign_up(client, latest_code)
    tokens = sign_in(client)

    response = client.get(
        "/api/auth/me", headers={"Authorization": f"Bearer {tokens['access_token']}"}
    )

    assert response.status_code == 200
    assert response.json()["email"] == "ada@example.com"


def test_me_rejects_a_bad_bearer_token(client: TestClient) -> None:
    response = client.get(
        "/api/auth/me", headers={"Authorization": "Bearer not-a-token"}
    )

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_me_rejects_an_expired_bearer_token(
    client: TestClient, db: Session, latest_code: Callable[[], str]
) -> None:
    sign_up(client, latest_code)
    user = service.get_user_by_email(db, "ada@example.com")
    assert user is not None
    past = datetime.now(UTC) - timedelta(hours=1)
    expired = jwt.encode(
        {
            "sub": str(user.id),
            "typ": "access",
            "iat": past,
            "exp": past + timedelta(minutes=1),
        },
        settings.auth_jwt_secret,
        algorithm="HS256",
    )

    response = client.get(
        "/api/auth/me", headers={"Authorization": f"Bearer {expired}"}
    )

    assert response.status_code == 401


def test_me_rejects_anonymous_requests(client: TestClient) -> None:
    response = client.get("/api/auth/me")

    assert response.status_code == 401
