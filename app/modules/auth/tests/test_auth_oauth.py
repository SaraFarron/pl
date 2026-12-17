import pytest
from fastapi.testclient import TestClient

from app.modules.auth import service


@pytest.fixture
def github_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    # The tests make no provider calls, so GitHub is switched on by name only.
    monkeypatch.setattr(service, "enabled_providers", lambda: ["github"])


def test_unknown_provider_login_is_not_found(client: TestClient) -> None:
    response = client.get("/auth/oauth/twitter/login", follow_redirects=False)

    assert response.status_code == 404


def test_disabled_provider_callback_is_not_found(client: TestClient) -> None:
    response = client.get("/auth/oauth/github/callback?code=abc&state=xyz")

    assert response.status_code == 404


def test_callback_without_the_state_cookie_is_refused(
    client: TestClient, github_enabled: None
) -> None:
    response = client.get("/auth/oauth/github/callback?code=abc&state=xyz")

    assert response.status_code == 400
    assert "expired" in response.text


def test_callback_with_a_provider_error_is_refused(
    client: TestClient, github_enabled: None
) -> None:
    response = client.get("/auth/oauth/github/callback?error=access_denied")

    assert response.status_code == 400
    assert "cancelled" in response.text
