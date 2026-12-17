from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_time_partial_is_a_fragment() -> None:
    response = client.get("/partials/time")

    assert response.status_code == 200
    assert "Server time:" in response.text
    assert "<html" not in response.text
