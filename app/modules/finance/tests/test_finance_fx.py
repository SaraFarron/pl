from datetime import date
from decimal import Decimal

import httpx
import pytest

from app.modules.finance import fx


def _response(status: int, body: object) -> httpx.Response:
    return httpx.Response(
        status, json=body, request=httpx.Request("GET", "https://rates")
    )


def test_fetch_rate_reads_the_rate_for_the_day(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, str]]] = []

    def get(url: str, params: dict[str, str], timeout: float) -> httpx.Response:
        calls.append((url, params))
        return _response(200, {"rates": {"EUR": 0.921234567}})

    monkeypatch.setattr(httpx, "get", get)

    rate = fx.fetch_rate(date(2026, 12, 10), "USD", "EUR")

    assert rate == Decimal("0.92123457")
    url, params = calls[0]
    assert url.endswith("/2026-12-10")
    assert params == {"base": "USD", "symbols": "EUR"}


@pytest.mark.parametrize(
    "response",
    [_response(500, {}), _response(200, {"rates": {}}), _response(200, ["nope"])],
)
def test_fetch_rate_failures_raise_fx_error(
    monkeypatch: pytest.MonkeyPatch, response: httpx.Response
) -> None:
    monkeypatch.setattr(httpx, "get", lambda *args, **kwargs: response)

    with pytest.raises(fx.FxError):
        fx.fetch_rate(date(2026, 12, 10), "USD", "EUR")


def test_same_currency_needs_no_rate(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: object) -> Decimal:
        raise AssertionError("no rate fetch expected")

    monkeypatch.setattr(fx, "fetch_rate", fail)

    assert fx.get_rate(date(2026, 12, 10), "EUR", "EUR") == Decimal(1)


def test_rub_pairs_use_the_bank_of_russia_daily_feed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # windows-1251 text and comma decimals, with a nominal of 100 for JPY.
    feed = (
        '<?xml version="1.0" encoding="windows-1251"?><ValCurs Date="17.12.2026">'
        "<Valute><CharCode>USD</CharCode><Nominal>1</Nominal><Name>Доллар США</Name>"
        "<Value>80,5000</Value></Valute>"
        "<Valute><CharCode>JPY</CharCode><Nominal>100</Nominal><Name>Иена</Name>"
        "<Value>51,7609</Value></Valute>"
        "<Valute><CharCode>EUR</CharCode><Nominal>1</Nominal><Value>90,0000</Value></Valute>"
        "</ValCurs>"
    ).encode("windows-1251")
    urls: list[str] = []

    def get(url: str, params: dict[str, str], timeout: float) -> httpx.Response:
        urls.append(params["date_req"])
        return httpx.Response(200, content=feed, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", get)
    day = date(2026, 12, 17)

    assert fx.get_rate(day, "USD", "RUB") == Decimal("80.5")
    assert fx.get_rate(day, "JPY", "RUB") == Decimal("0.51760900")
    assert fx.get_rate(day, "RUB", "EUR") == Decimal("0.01111111")
    # One feed download serves every RUB pair on the day.
    assert urls == ["17/12/2026"]


def test_currency_missing_at_cbr_bridges_through_eur() -> None:
    # ILS is not on CBR: ILS -> EUR from the ECB feed, then EUR -> RUB from CBR.
    assert fx.get_rate(date(2026, 12, 17), "ILS", "RUB") == Decimal("22.5")


def test_cbr_outage_is_an_fx_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(httpx, "get", lambda *args, **kwargs: _response(503, {}))

    with pytest.raises(fx.FxError):
        fx.get_rate(date(2026, 12, 17), "USD", "RUB")
