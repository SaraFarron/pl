from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from xml.etree import ElementTree

import httpx

from app.core.config import settings
from app.core.i18n import gettext as _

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
CBR_DAILY_URL = "https://www.cbr.ru/scripts/XML_daily.asp"
CBR_DYNAMIC_URL = "https://www.cbr.ru/scripts/XML_dynamic.asp"
RATE_STEP = Decimal("0.00000001")
# A series starts this many days early. A day with no publication, such as a
# weekend or holiday, then gets the last rate published before it.
SEED_DAYS = 14

_cache: dict[tuple[date, str, str], Decimal] = {}
# CBR's id for each currency code, from its daily feed. Downloaded once.
_cbr_ids: dict[str, str] = {}


class FxError(Exception):
    """A rate that cannot be fetched. The message is safe to show."""


def get_rate(day: date, currency: str, default: str) -> Decimal:
    """Return how many units of `default` one unit of `currency` is worth on `day`."""
    return rates_for([(day, currency)], default)[(day, currency)]


def rates_for(
    pairs: Iterable[tuple[date, str]], default: str
) -> dict[tuple[date, str], Decimal]:
    """Rates for many (day, currency) pairs, one request per currency."""
    rates: dict[tuple[date, str], Decimal] = {}
    missing: defaultdict[str, set[date]] = defaultdict(set)
    for day, currency in pairs:
        if currency == default:
            rates[(day, currency)] = Decimal(1)
        elif (day, currency, default) in _cache:
            rates[(day, currency)] = _cache[(day, currency, default)]
        else:
            missing[currency].add(day)
    for currency, days in missing.items():
        series = _series(sorted(days), currency, default)
        for day, rate in series.items():
            _cache[(day, currency, default)] = rate
            rates[(day, currency)] = rate
    return rates


def _series(days: list[date], currency: str, default: str) -> dict[date, Decimal]:
    """Rates for each of `days`, which are sorted and not empty."""
    if RUB not in (currency, default):
        return _ecb_series(days, currency, default)
    ids = _cbr_codes(days[-1])
    if all(code in ids or code == RUB for code in (currency, default)):
        numerator = _cbr_series(days, currency)
        denominator = _cbr_series(days, default)
        return {
            day: (numerator[day] / denominator[day]).quantize(RATE_STEP) for day in days
        }
    # CBR lacks this currency. Go through EUR, one leg from each source.
    first_leg = _series(days, currency, BRIDGE)
    second_leg = _series(days, BRIDGE, default)
    return {day: (first_leg[day] * second_leg[day]).quantize(RATE_STEP) for day in days}


def _ecb_series(days: list[date], currency: str, default: str) -> dict[date, Decimal]:
    label = f"{currency} to {default}"
    first, last = days[0] - timedelta(days=SEED_DAYS), days[-1]
    url = f"{settings.finance_fx_url.rstrip('/')}/{first}..{last}"
    try:
        response = httpx.get(
            url, params={"base": currency, "symbols": default}, timeout=10
        )
        response.raise_for_status()
        published = {
            date.fromisoformat(day): Decimal(str(values[default])).quantize(RATE_STEP)
            for day, values in response.json()["rates"].items()
        }
    except (httpx.HTTPError, ValueError, KeyError, TypeError, InvalidOperation) as exc:
        raise FxError(
            _("Could not get the {label} rate. Try again later.", label=label)
        ) from exc
    return _latest_before(days, published, label)


def _cbr_series(days: list[date], code: str) -> dict[date, Decimal]:
    """RUB per unit of `code` for each of `days`. RUB itself is always 1."""
    if code == RUB:
        return {day: Decimal(1) for day in days}
    first, last = days[0] - timedelta(days=SEED_DAYS), days[-1]
    params = {
        "date_req1": _cbr_day(first),
        "date_req2": _cbr_day(last),
        "VAL_NM_RQ": _cbr_codes(last)[code],
    }
    try:
        response = httpx.get(CBR_DYNAMIC_URL, params=params, timeout=10)
        response.raise_for_status()
        published: dict[date, Decimal] = {}
        root = ElementTree.fromstring(response.content)
        for record in root.iter("Record"):
            day = datetime.strptime(record.get("Date") or "", "%d.%m.%Y").date()
            nominal = Decimal(record.findtext("Nominal") or "")
            value = Decimal((record.findtext("Value") or "").replace(",", "."))
            published[day] = value / nominal
    except (
        httpx.HTTPError,
        ElementTree.ParseError,
        InvalidOperation,
        ValueError,
    ) as exc:
        raise FxError(
            _("Could not get the {label} rate. Try again later.", label=code)
        ) from exc
    return _latest_before(days, published, code)


def _cbr_codes(day: date) -> dict[str, str]:
    """CBR's currency codes mapped to its ids, from the daily feed. Fetched once."""
    if not _cbr_ids:
        try:
            response = httpx.get(
                CBR_DAILY_URL, params={"date_req": _cbr_day(day)}, timeout=10
            )
            response.raise_for_status()
            root = ElementTree.fromstring(response.content)
            for valute in root.iter("Valute"):
                _cbr_ids[valute.findtext("CharCode") or ""] = valute.get("ID") or ""
        except (httpx.HTTPError, ElementTree.ParseError, ValueError) as exc:
            raise FxError(_("Could not get the RUB rate. Try again later.")) from exc
    return _cbr_ids


def _cbr_day(day: date) -> str:
    return day.strftime("%d/%m/%Y")


def _latest_before(
    days: list[date], published: dict[date, Decimal], label: str
) -> dict[date, Decimal]:
    """Give each day the rate published on or before it."""
    known = sorted(published)
    rates: dict[date, Decimal] = {}
    for day in days:
        index = bisect_right(known, day) - 1
        if index < 0:
            raise FxError(
                _("Could not get the {label} rate. Try again later.", label=label)
            )
        rates[day] = published[known[index]]
    return rates
