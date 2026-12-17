import json
from dataclasses import dataclass
from datetime import date, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Form, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.core.templates import templates
from app.modules.auth.deps import CurrentUser, DbSession
from app.modules.auth.models import User
from app.modules.finance import analytics, fx, service
from app.modules.finance.models import Transaction
from app.modules.finance.service import FinanceError

router = APIRouter()

templates.env.filters["money"] = lambda value: f"{value:,.2f}"
templates.env.filters["pct"] = lambda value: "–" if value is None else f"{value:.1f}%"


@dataclass
class EntryForm:
    kind: str
    values: dict[str, str]
    error: str | None = None
    message: str | None = None


def _sign_in_required(request: Request) -> Response:
    if request.headers.get("HX-Request") == "true":
        return Response(status_code=401, headers={"HX-Redirect": "/sign-in"})
    return RedirectResponse("/sign-in", status_code=303)


def _base_context(db: Session, user: User) -> dict[str, Any]:
    return {
        "default_currency": service.get_default_currency(db, user),
        "currencies": fx.CURRENCIES,
        "today": service.today().isoformat(),
        "recent": service.recent_transactions(db, user),
    }


def _blank_form(kind: str, currency: str, day: date) -> EntryForm:
    values = {
        "amount": "",
        "currency": currency,
        "occurred_on": day.isoformat(),
        "category": "",
    }
    return EntryForm(kind=kind, values=values)


def _entry_result(
    request: Request, form: EntryForm, context: dict[str, Any]
) -> Response:
    return templates.TemplateResponse(
        request,
        "finance/partials/entry_result.html",
        {**context, "form": form, "oob": True},
    )


def _added_message(transaction: Transaction, default: str) -> str:
    message = (
        f"Added {transaction.category}: {transaction.amount} {transaction.currency}"
    )
    if transaction.currency != default:
        message += f" = {transaction.amount_default} {default}"
    return message


def _parse_month(raw: str | None) -> date | None:
    if raw is None:
        return None
    try:
        return datetime.strptime(raw, "%Y-%m").date()
    except ValueError:
        return None


def _period(start: str | None, end: str | None, this_month: date) -> tuple[date, date]:
    default = (analytics.add_months(this_month, -11), this_month)
    first, last = _parse_month(start), _parse_month(end)
    if first is None or last is None or first > last:
        return default
    return first, last


def _presets(this_month: date, earliest: date) -> list[tuple[str, str, str]]:
    last = this_month.strftime("%Y-%m")

    def span(label: str, first: date) -> tuple[str, str, str]:
        return label, first.strftime("%Y-%m"), last

    return [
        span("3 months", analytics.add_months(this_month, -2)),
        span("6 months", analytics.add_months(this_month, -5)),
        span("12 months", analytics.add_months(this_month, -11)),
        span("Year to date", date(this_month.year, 1, 1)),
        span("All time", earliest),
    ]


@router.get("/", response_class=HTMLResponse, response_model=None)
def dashboard(
    request: Request,
    db: DbSession,
    user: CurrentUser,
    start: Annotated[str | None, Query(alias="from")] = None,
    end: Annotated[str | None, Query(alias="to")] = None,
) -> Response:
    if user is None:
        return RedirectResponse("/sign-in", status_code=303)
    entries = service.list_entries(db, user)
    this_month = analytics.month_of(service.today())
    first, last = _period(start, end, this_month)
    data = analytics.build_dashboard(entries, first, last)
    currency = service.get_default_currency(db, user)
    earliest = analytics.month_of(min((e.day for e in entries), default=this_month))
    chart_json = json.dumps(analytics.chart_payload(data, currency))
    return templates.TemplateResponse(
        request,
        "finance/dashboard.html",
        {
            "d": data,
            "currency": currency,
            "start": first.strftime("%Y-%m"),
            "end": last.strftime("%Y-%m"),
            "presets": _presets(this_month, earliest),
            # Escape "<" so no category name can close the script tag early.
            "chart_json": chart_json.replace("<", "\\u003c"),
        },
    )


@router.get("/add", response_class=HTMLResponse, response_model=None)
def add_page(request: Request, db: DbSession, user: CurrentUser) -> Response:
    if user is None:
        return RedirectResponse("/sign-in", status_code=303)
    context = _base_context(db, user)
    day = service.today()
    forms = {
        kind: _blank_form(kind, context["default_currency"], day)
        for kind in service.KINDS
    }
    return templates.TemplateResponse(
        request, "finance/add.html", {**context, "forms": forms}
    )


@router.post("/transactions", response_class=HTMLResponse, response_model=None)
def add_transaction(
    request: Request,
    db: DbSession,
    user: CurrentUser,
    kind: Annotated[str, Form()],
    amount: Annotated[str, Form()] = "",
    currency: Annotated[str, Form()] = "",
    occurred_on: Annotated[str, Form()] = "",
    category: Annotated[str, Form()] = "",
) -> Response:
    if user is None:
        return _sign_in_required(request)
    if kind not in service.KINDS:
        raise HTTPException(status_code=400, detail="Unknown kind.")
    values = {
        "amount": amount,
        "currency": currency,
        "occurred_on": occurred_on,
        "category": category,
    }
    context = _base_context(db, user)
    try:
        transaction = service.add_transaction(
            db,
            user,
            kind=kind,
            amount=service.parse_amount(amount),
            currency=currency,
            occurred_on=service.parse_day(occurred_on),
            category=category,
        )
    except FinanceError as exc:
        form = EntryForm(kind=kind, values=values, error=str(exc))
    else:
        # Keep the currency and date, so several entries in a row need less typing.
        kept = {**values, "amount": "", "category": ""}
        message = _added_message(transaction, context["default_currency"])
        form = EntryForm(kind=kind, values=kept, message=message)
        context["recent"] = service.recent_transactions(db, user)
    return _entry_result(request, form, context)


@router.get("/transactions/suggest", response_class=HTMLResponse, response_model=None)
def suggest_categories(
    request: Request,
    db: DbSession,
    user: CurrentUser,
    kind: str,
    category: str = "",
) -> Response:
    if user is None:
        return _sign_in_required(request)
    if kind not in service.KINDS:
        raise HTTPException(status_code=400, detail="Unknown kind.")
    names = service.suggest_categories(db, user, kind, category)
    return templates.TemplateResponse(
        request, "finance/partials/suggestions.html", {"names": names}
    )


@router.delete("/transactions/{transaction_id}", response_class=HTMLResponse)
def delete_transaction(
    transaction_id: int, request: Request, db: DbSession, user: CurrentUser
) -> Response:
    if user is None:
        return _sign_in_required(request)
    if not service.delete_transaction(db, user, transaction_id):
        raise HTTPException(status_code=404)
    # An empty swap removes the row from the list.
    return HTMLResponse("")


@router.get("/settings", response_class=HTMLResponse, response_model=None)
def settings_page(request: Request, db: DbSession, user: CurrentUser) -> Response:
    if user is None:
        return RedirectResponse("/sign-in", status_code=303)
    return templates.TemplateResponse(
        request,
        "finance/settings.html",
        {
            "currencies": fx.CURRENCIES,
            "default_currency": service.get_default_currency(db, user),
        },
    )


@router.post("/settings", response_class=HTMLResponse, response_model=None)
def save_settings(
    request: Request,
    db: DbSession,
    user: CurrentUser,
    currency: Annotated[str, Form()],
) -> Response:
    if user is None:
        return _sign_in_required(request)
    error: str | None = None
    message: str | None = None
    try:
        service.set_default_currency(db, user, currency)
    except FinanceError as exc:
        error = str(exc)
    else:
        message = (
            f"Default currency is now {currency}. Existing entries were converted."
        )
    return templates.TemplateResponse(
        request,
        "finance/partials/settings_form.html",
        {
            "currencies": fx.CURRENCIES,
            "default_currency": service.get_default_currency(db, user),
            "error": error,
            "message": message,
        },
    )
