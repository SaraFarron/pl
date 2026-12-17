from collections.abc import Iterator
from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.db import Base, get_db
from app.main import app
from app.modules.auth import models as auth_models  # noqa: F401  # registers the tables
from app.modules.auth import service as auth_service
from app.modules.auth.models import User
from app.modules.finance import fx
from app.modules.finance import models as finance_models  # noqa: F401  # registers the tables

PASSWORD = "correct horse battery"
# Units of the second currency per unit of the first, on any day.
RATES: dict[tuple[str, str], Decimal] = {
    ("USD", "EUR"): Decimal("0.9"),
    ("EUR", "USD"): Decimal("1.1"),
    ("GBP", "EUR"): Decimal("1.2"),
    ("EUR", "GBP"): Decimal("0.8"),
    ("ILS", "EUR"): Decimal("0.25"),
    ("EUR", "ILS"): Decimal("4"),
}
# CBR's RUB value per unit for each currency on any day. ILS is missing, as on CBR.
CBR_RUB: dict[str, str] = {"USD": "80,0000", "EUR": "90,0000", "GBP": "100,0000"}


def cbr_xml(values: dict[str, str]) -> bytes:
    items = "".join(
        f"<Valute><CharCode>{code}</CharCode><Nominal>1</Nominal>"
        f"<Name>Валюта</Name><Value>{value}</Value></Valute>"
        for code, value in values.items()
    )
    xml = f'<?xml version="1.0" encoding="windows-1251"?><ValCurs>{items}</ValCurs>'
    return xml.encode("windows-1251")


@pytest.fixture(autouse=True)
def fake_rates(monkeypatch: pytest.MonkeyPatch) -> dict[tuple[str, str], Decimal]:
    # Keep the test caches empty, and never reach the rate APIs.
    monkeypatch.setattr(fx, "_cache", {})
    monkeypatch.setattr(fx, "_cbr_cache", {})

    def get(url: str, params: dict[str, str], timeout: float) -> httpx.Response:
        request = httpx.Request("GET", url)
        if url == fx.CBR_URL:
            return httpx.Response(200, content=cbr_xml(CBR_RUB), request=request)
        rate = RATES[params["base"], params["symbols"]]
        body = {"rates": {params["symbols"]: float(rate)}}
        return httpx.Response(200, json=body, request=request)

    monkeypatch.setattr(httpx, "get", get)
    return RATES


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
def ana(db: Session) -> User:
    return auth_service.sign_up(db, "ana@example.com", PASSWORD, "Ana")


@pytest.fixture
def ben(db: Session) -> User:
    return auth_service.sign_up(db, "ben@example.com", PASSWORD, "Ben")


@pytest.fixture
def client(session_factory: sessionmaker[Session]) -> Iterator[TestClient]:
    def override_get_db() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    # https base URL, so the Secure session cookie is stored and sent back.
    yield TestClient(app, base_url="https://testserver")
    app.dependency_overrides.clear()
