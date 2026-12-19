"""Languages, message catalogs, and the language of the current request.

The English text is the message key, so a missing translation shows English.
Each language has a catalog in `app/locales/<lang>.json`, and each module adds
`app/modules/<name>/locales/<lang>.json`. A plural entry maps its English
singular to a list of forms, in the order `_plural_form` returns.
"""

import json
from contextvars import ContextVar
from datetime import date
from functools import lru_cache
from typing import Any

from app.core.config import APP_DIR

LANGUAGES = {"en": "English", "ru": "Русский"}
DEFAULT_LANGUAGE = "en"
COOKIE = "lang"
MONTHS_RU = [
    "янв.",
    "февр.",
    "мар.",
    "апр.",
    "мая",
    "июн.",
    "июл.",
    "авг.",
    "сент.",
    "окт.",
    "нояб.",
    "дек.",
]

# Set per request by the middleware in app/main.py. Worker threads see it too,
# because starlette copies the context into them.
current_language: ContextVar[str] = ContextVar(
    "current_language", default=DEFAULT_LANGUAGE
)


@lru_cache
def _catalog(lang: str) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    paths = [
        APP_DIR / "locales" / f"{lang}.json",
        *sorted(APP_DIR.glob(f"modules/*/locales/{lang}.json")),
    ]
    for path in paths:
        if path.exists():
            merged.update(json.loads(path.read_text(encoding="utf-8")))
    return merged


def gettext(message: str, **params: object) -> str:
    text = _catalog(current_language.get()).get(message)
    if not isinstance(text, str):
        text = message
    return text.format(**params) if params else text


def ngettext(singular: str, plural: str, count: int) -> str:
    """The word for `count`, without the number. The template prints the number."""
    lang = current_language.get()
    forms = _catalog(lang).get(singular)
    if isinstance(forms, list):
        return str(forms[_plural_form(lang, count)])
    return singular if count == 1 else plural


def _plural_form(lang: str, count: int) -> int:
    if lang == "ru":
        if count % 10 == 1 and count % 100 != 11:
            return 0
        if 2 <= count % 10 <= 4 and not 12 <= count % 100 <= 14:
            return 1
        return 2
    return 0 if count == 1 else 1


def _quality(params: str) -> float:
    key, _sep, value = params.strip().partition("=")
    if key != "q":
        return 1.0
    try:
        return float(value)
    except ValueError:
        return 0.0


def language_from_header(header: str) -> str:
    """The supported language the browser ranks highest in Accept-Language."""
    ranked: list[tuple[float, str]] = []
    for item in header.split(","):
        tag, _sep, params = item.partition(";")
        ranked.append((_quality(params), tag.strip().lower().split("-")[0]))
    for quality, code in sorted(ranked, key=lambda pair: pair[0], reverse=True):
        if quality > 0 and code in LANGUAGES:
            return code
    return DEFAULT_LANGUAGE


def resolve_language(cookie: str | None, header: str) -> str:
    """The language the user chose, else the browser's first supported language."""
    if cookie is not None and cookie in LANGUAGES:
        return cookie
    return language_from_header(header)


def format_amount(formatted: str) -> str:
    """Swap the separators of an English number ("1,234.50") for this language."""
    if current_language.get() != "ru":
        return formatted
    return formatted.replace(",", "\u00a0").replace(".", ",")


def format_month(day: date) -> str:
    if current_language.get() == "ru":
        return f"{MONTHS_RU[day.month - 1]} {day.year}"
    return day.strftime("%b %Y")
