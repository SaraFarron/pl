import re
from collections.abc import Callable, Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.db import Base, get_db
from app.main import app
from app.modules.auth import (
    mail,
    models,  # noqa: F401  # registers the tables on Base.metadata
)
from app.modules.auth.ratelimit import limiter

Outbox = list[tuple[str, str, str]]  # (to, subject, body)


@pytest.fixture(autouse=True)
def outbox(monkeypatch: pytest.MonkeyPatch) -> Outbox:
    # No test sends real email. Every message lands here instead.
    sent: Outbox = []
    monkeypatch.setattr(
        mail, "send_email", lambda to, subject, body: sent.append((to, subject, body))
    )
    return sent


@pytest.fixture(autouse=True)
def fresh_rate_limits() -> None:
    limiter.reset()


@pytest.fixture
def latest_code(outbox: Outbox) -> Callable[[], str]:
    def latest() -> str:
        match = re.search(r"\b(\d{6})\b", outbox[-1][2])
        assert match is not None
        return match.group(1)

    return latest


@pytest.fixture
def engine() -> Iterator[Engine]:
    # One in-memory database per test. StaticPool keeps it alive across connections.
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine)


@pytest.fixture
def db(session_factory: sessionmaker[Session]) -> Iterator[Session]:
    with session_factory() as session:
        yield session


@pytest.fixture
def client(session_factory: sessionmaker[Session]) -> Iterator[TestClient]:
    def override_get_db() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    # https base URL, so the Secure session cookie is stored and sent back.
    yield TestClient(app, base_url="https://testserver")
    app.dependency_overrides.clear()
