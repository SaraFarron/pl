from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest

from app.modules.finance import fx


def _response(status: int, body: object) -> httpx.Response:
    return httpx.Response(
        status, json=body, request=httpx.Request("GET", "https://rates")
    )


def _days(first: date, count: int) -> list[date]:
    return [first + timedelta(days=offset) for offset in range(count)]


@pytest.fixture
def requests_made(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    # Records each URL, and answers with the fake rate feeds from conftest.
    made: list[str] = []
    answer = httpx.get

    def counting(url: str, **kwargs: Any) -> httpx.Response:
        made.append(url)
        return answer(url, **kwargs)

    monkeypatch.setattr(httpx, "get", counting)
    return made


def test_a_range_of_days_costs_one_request_per_currency(
    requests_made: list[str],
) -> None:
    days = _days(date(2026, 11, 1), 60)

    rates = fx.rates_for(((day, "USD") for day in days), "EUR")

    assert len(requests_made) == 1
    # The request starts 14 days early, so the first day has a rate to carry.
    assert requests_made[0].endswith("/2026-10-18..2026-12-30")
    assert rates[(days[0], "USD")] == Decimal("0.9")
    assert rates[(days[-1], "USD")] == Decimal("0.9")


@pytest.mark.parametrize(
    "response",
    [_response(500, {}), _response(200, {"rates": {}}), _response(200, ["nope"])],
)
def test_rate_failures_raise_fx_error(
    monkeypatch: pytest.MonkeyPatch, response: httpx.Response
) -> None:
    monkeypatch.setattr(httpx, "get", lambda *args, **kwargs: response)

    with pytest.raises(fx.FxError):
        fx.get_rate(date(2026, 12, 10), "USD", "EUR")


def test_same_currency_needs_no_request(requests_made: list[str]) -> None:
    assert fx.get_rate(date(2026, 12, 10), "EUR", "EUR") == Decimal(1)
    assert requests_made == []


def test_rub_pairs_use_the_bank_of_russia_feed(requests_made: list[str]) -> None:
    day = date(2026, 12, 14)

    assert fx.get_rate(day, "USD", "RUB") == Decimal("80")
    assert fx.get_rate(day, "RUB", "EUR") == Decimal("0.01111111")
    # One download of the daily feed for the ids, then one dynamic feed per currency.
    assert requests_made.count(fx.CBR_DAILY_URL) == 1
    assert requests_made.count(fx.CBR_DYNAMIC_URL) == 2


def test_rub_pairs_over_many_days_need_one_feed_per_currency(
    requests_made: list[str],
) -> None:
    rates = fx.rates_for(((day, "USD") for day in _days(date(2026, 11, 1), 40)), "RUB")

    assert requests_made.count(fx.CBR_DYNAMIC_URL) == 1
    assert rates[(date(2026, 11, 7), "USD")] == Decimal("80")


def test_currency_missing_at_cbr_bridges_through_eur() -> None:
    # ILS is not on CBR: ILS -> EUR from the ECB feed, then EUR -> RUB from CBR.
    assert fx.get_rate(date(2026, 12, 17), "ILS", "RUB") == Decimal("22.5")


def test_a_day_without_a_publication_takes_the_last_one_before_it() -> None:
    published = {date(2026, 12, 11): Decimal(1), date(2026, 12, 14): Decimal(2)}

    rates = fx._latest_before(
        [date(2026, 12, 12), date(2026, 12, 14)], published, "USD to EUR"
    )

    assert rates == {date(2026, 12, 12): Decimal(1), date(2026, 12, 14): Decimal(2)}


def test_no_publication_before_a_day_is_an_fx_error() -> None:
    with pytest.raises(fx.FxError):
        fx._latest_before([date(2026, 12, 1)], {date(2026, 12, 14): Decimal(2)}, "X")


def test_cbr_outage_is_an_fx_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(httpx, "get", lambda *args, **kwargs: _response(503, {}))

    with pytest.raises(fx.FxError):
        fx.get_rate(date(2026, 12, 17), "USD", "RUB")
