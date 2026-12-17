from datetime import date
from decimal import Decimal, InvalidOperation
from xml.etree import ElementTree

import httpx

from app.core.config import settings

# The currencies the rate sources publish, plus RUB. The ECB has no RUB, so RUB
# pairs come from the Bank of Russia (CBR), which covers most of these too.
CURRENCIES: tuple[str, ...] = (
    "AUD",
    "BRL",
    "CAD",
    "CHF",
    "CNY",
    "CZK",
    "DKK",
    "EUR",
    "GBP",
    "HKD",
    "HUF",
    "IDR",
    "ILS",
    "INR",
    "ISK",
    "JPY",
    "KRW",
    "MXN",
    "MYR",
    "NOK",
    "NZD",
    "PHP",
    "PLN",
    "RON",
    "RUB",
    "SEK",
    "SGD",
    "THB",
    "TRY",
    "USD",
    "ZAR",
)
RUB = "RUB"
BRIDGE = "EUR"  # Published by both sources. Used when CBR lacks the other currency.
CBR_URL = "https://www.cbr.ru/scripts/XML_daily.asp"
RATE_STEP = Decimal("0.00000001")

_cache: dict[tuple[date, str, str], Decimal] = {}
# Rates from CBR for one day: currency code -> RUB per unit, with RUB itself at 1.
_cbr_cache: dict[date, dict[str, Decimal]] = {}


class FxError(Exception):
    """A rate that cannot be fetched. The message is safe to show."""


def get_rate(day: date, currency: str, default: str) -> Decimal:
    """Return how many units of `default` one unit of `currency` is worth on `day`."""
    if currency == default:
        return Decimal(1)
    key = (day, currency, default)
    if key not in _cache:
        _cache[key] = fetch_rate(day, currency, default)
    return _cache[key]


def fetch_rate(day: date, currency: str, default: str) -> Decimal:
    if RUB not in (currency, default):
        return _ecb_rate(day, currency, default)
    table = _cbr_table(day)
    if currency in table and default in table:
        return (table[currency] / table[default]).quantize(RATE_STEP)
    # CBR lacks this currency. Go through EUR, one leg from each source.
    return (get_rate(day, currency, BRIDGE) * get_rate(day, BRIDGE, default)).quantize(
        RATE_STEP
    )


def _ecb_rate(day: date, currency: str, default: str) -> Decimal:
    url = f"{settings.finance_fx_url.rstrip('/')}/{day.isoformat()}"
    try:
        response = httpx.get(
            url, params={"base": currency, "symbols": default}, timeout=10
        )
        response.raise_for_status()
        rate = response.json()["rates"][default]
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise FxError(
            f"Could not get the {currency} to {default} rate. Try again later."
        ) from exc
    return Decimal(str(rate)).quantize(RATE_STEP)


def _cbr_table(day: date) -> dict[str, Decimal]:
    if day not in _cbr_cache:
        try:
            response = httpx.get(
                CBR_URL, params={"date_req": day.strftime("%d/%m/%Y")}, timeout=10
            )
            response.raise_for_status()
            # The feed is windows-1251 XML. ElementTree reads the declared encoding.
            root = ElementTree.fromstring(response.content)
            table = {RUB: Decimal(1)}
            for valute in root.iter("Valute"):
                nominal = Decimal(valute.findtext("Nominal") or "")
                value = Decimal((valute.findtext("Value") or "").replace(",", "."))
                table[valute.findtext("CharCode") or ""] = value / nominal
        except (
            httpx.HTTPError,
            ElementTree.ParseError,
            InvalidOperation,
            ValueError,
        ) as exc:
            raise FxError("Could not get the RUB rate. Try again later.") from exc
        _cbr_cache[day] = table
    return _cbr_cache[day]
