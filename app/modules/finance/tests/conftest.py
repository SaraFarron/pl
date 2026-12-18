from collections.abc import Iterator
from datetime import date, datetime, timedelta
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
# CBR's internal ids. The daily feed lists them, and the dynamic feed needs one.
CBR_IDS: dict[str, str] = {"USD": "R01235", "EUR": "R01239", "GBP": "R01035"}


def _days(first: date, last: date) -> list[date]:
    return [first + timedelta(days=offset) for offset in range((last - first).days + 1)]


def cbr_xml(values: dict[str, str]) -> bytes:
    items = "".join(
        f'<Valute ID="{CBR_IDS[code]}"><CharCode>{code}</CharCode><Nominal>1</Nominal>'
        f"<Name>Валюта</Name><Value>{value}</Value></Valute>"
        for code, value in values.items()
    )
    xml = f'<?xml version="1.0" encoding="windows-1251"?><ValCurs>{items}</ValCurs>'
    return xml.encode("windows-1251")


def cbr_dynamic_xml(code: str, first: date, last: date) -> bytes:
    # CBR publishes on working days only, so a weekend needs the rate before it.
    records = "".join(
        f'<Record Date="{day:%d.%m.%Y}" Id="{CBR_IDS[code]}"><Nominal>1</Nominal>'
        f"<Value>{CBR_RUB[code]}</Value></Record>"
        for day in _days(first, last)
        if day.weekday() < 5
    )
    xml = (
        '<?xml version="1.0" encoding="windows-1251"?>'
        f'<ValCurs ID="{CBR_IDS[code]}">{records}</ValCurs>'
    )
    return xml.encode("windows-1251")


def ecb_range_body(url: str, params: dict[str, str]) -> dict[str, object]:
    # A range request, like Frankfurter's: {"rates": {day: {symbol: rate}}}.
    first, last = (
        date.fromisoformat(part) for part in url.rsplit("/", 1)[1].split("..")
    )
    symbol = params["symbols"]
    rate = float(RATES[params["base"], symbol])
    return {
        "rates": {
            day.isoformat(): {symbol: rate}
            for day in _days(first, last)
            if day.weekday() < 5
        }
    }


@pytest.fixture(autouse=True)
def fake_rates(monkeypatch: pytest.MonkeyPatch) -> dict[tuple[str, str], Decimal]:
    # Keep the test caches empty, and never reach the rate APIs.
    monkeypatch.setattr(fx, "_cache", {})
    monkeypatch.setattr(fx, "_cbr_ids", {})

    def get(url: str, params: dict[str, str], timeout: float) -> httpx.Response:
        request = httpx.Request("GET", url)
        if url == fx.CBR_DAILY_URL:
            return httpx.Response(200, content=cbr_xml(CBR_RUB), request=request)
        if url == fx.CBR_DYNAMIC_URL:
            code = next(
                c for c, cbr_id in CBR_IDS.items() if cbr_id == params["VAL_NM_RQ"]
            )
            first = datetime.strptime(params["date_req1"], "%d/%m/%Y").date()
            last = datetime.strptime(params["date_req2"], "%d/%m/%Y").date()
            content = cbr_dynamic_xml(code, first, last)
            return httpx.Response(200, content=content, request=request)
        return httpx.Response(200, json=ecb_range_body(url, params), request=request)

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
