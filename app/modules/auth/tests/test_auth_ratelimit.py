from collections.abc import Callable
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.modules.auth import ratelimit
from app.modules.auth.ratelimit import RateLimited, RateLimiter

EMAIL = "ada@example.com"


def make_account(client: TestClient, latest_code: Callable[[], str]) -> None:
    client.post("/api/auth/signup", json={"email": EMAIL, "password": "hunter22"})
    client.post("/api/auth/verify-email", json={"email": EMAIL, "code": latest_code()})


def test_password_guessing_is_stopped_per_email(
    client: TestClient, latest_code: Callable[[], str]
) -> None:
    make_account(client, latest_code)
    for _ in range(10):
        response = client.post(
            "/api/auth/token", json={"email": EMAIL, "password": "wrong-pass"}
        )
        assert response.status_code == 401

    blocked = client.post(
        "/api/auth/token", json={"email": EMAIL, "password": "hunter22"}
    )

    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) > 0


def test_a_browser_sign_in_shows_the_limit_as_an_error(
    client: TestClient, latest_code: Callable[[], str]
) -> None:
    make_account(client, latest_code)
    for _ in range(10):
        client.post(
            "/sign-in",
            data={"email": EMAIL, "password": "wrong-pass"},
            headers={"HX-Request": "true"},
        )

    response = client.post(
        "/sign-in",
        data={"email": EMAIL, "password": "hunter22"},
        headers={"HX-Request": "true"},
    )

    assert "Too many attempts" in response.text


def test_sign_in_is_limited_per_address_across_emails(client: TestClient) -> None:
    for n in range(30):
        response = client.post(
            "/api/auth/token",
            json={"email": f"user{n}@example.com", "password": "hunter22"},
        )
        assert response.status_code == 401

    response = client.post(
        "/api/auth/token", json={"email": "other@example.com", "password": "hunter22"}
    )

    assert response.status_code == 429


def test_sign_up_is_limited_per_address(client: TestClient) -> None:
    for n in range(10):
        response = client.post(
            "/api/auth/signup",
            json={"email": f"user{n}@example.com", "password": "hunter22"},
        )
        assert response.status_code == 201

    response = client.post(
        "/api/auth/signup", json={"email": "late@example.com", "password": "hunter22"}
    )

    assert response.status_code == 429


def test_the_forwarded_client_address_is_the_one_counted(client: TestClient) -> None:
    # Behind Caddy, every request comes from the proxy. Caddy appends the real client.
    for n in range(10):
        client.post(
            "/api/auth/signup",
            json={"email": f"a{n}@example.com", "password": "hunter22"},
            headers={"X-Forwarded-For": "203.0.113.7"},
        )

    blocked = client.post(
        "/api/auth/signup",
        json={"email": "late@example.com", "password": "hunter22"},
        headers={"X-Forwarded-For": "198.51.100.1, 203.0.113.7"},
    )
    other_client = client.post(
        "/api/auth/signup",
        json={"email": "other@example.com", "password": "hunter22"},
        headers={"X-Forwarded-For": "203.0.113.8"},
    )

    assert blocked.status_code == 429
    assert other_client.status_code == 201


def test_codes_are_limited_per_email(
    client: TestClient, latest_code: Callable[[], str]
) -> None:
    make_account(client, latest_code)
    for _ in range(5):
        response = client.post("/api/auth/password/forgot", json={"email": EMAIL})
        assert response.status_code == 202

    response = client.post("/api/auth/password/forgot", json={"email": EMAIL})

    assert response.status_code == 429


def test_the_window_slides(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [1000.0]
    monkeypatch.setattr(ratelimit, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    limiter = RateLimiter()

    limiter.hit("key", limit=2, window=60)
    limiter.hit("key", limit=2, window=60)
    with pytest.raises(RateLimited) as refused:
        limiter.hit("key", limit=2, window=60)
    assert refused.value.headers == {"Retry-After": "60"}

    clock[0] += 61
    limiter.hit("key", limit=2, window=60)
