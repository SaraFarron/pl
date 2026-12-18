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
from app.modules.finance import analytics, debts, fx, service
from app.modules.finance.models import Debt, Transaction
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


def _iso(day: date | None) -> str:
    return day.isoformat() if day is not None else ""


def _optional_day(raw: str) -> date | None:
    return service.parse_day(raw) if raw else None


def _owned_debt(db: Session, user: User, debt_id: int) -> Debt:
    # Another user's debt is "not found", the same as a missing one.
    debt = debts.get_debt(db, user, debt_id)
    if debt is None:
        raise HTTPException(status_code=404)
    return debt


def _debts_page(
    request: Request,
    db: Session,
    user: User,
    *,
    form: dict[str, str] | None = None,
    error: str | None = None,
) -> Response:
    default = service.get_default_currency(db, user)
    today = service.today().isoformat()
    rows = debts.list_debts(db, user)
    blank = {
        "creditor": "",
        "currency": default,
        "opened_on": "",
        "as_of": today,
        "amount": "",
    }
    return templates.TemplateResponse(
        request,
        "finance/debts.html",
        {
            "default_currency": default,
            "currencies": fx.CURRENCIES,
            "rows": rows,
            "owed": debts.owed_now(rows),
            "today": today,
            "form": form or blank,
            "error": error,
        },
    )


def _debt_context(
    db: Session, user: User, debt: Debt, **overrides: Any
) -> dict[str, Any]:
    today = service.today().isoformat()
    context: dict[str, Any] = {
        "debt": debt,
        "default_currency": service.get_default_currency(db, user),
        "today": today,
        "history": debts.history(db, user, debt),
        "details": {
            "creditor": debt.creditor,
            "opened_on": _iso(debt.opened_on),
            "closed_on": _iso(debt.closed_on),
        },
        "balance": {"as_of": today, "amount": ""},
        "payment": {"as_of": today, "paid": ""},
        "error": None,
        "message": None,
    }
    return {**context, **overrides}


@router.get("/debts", response_class=HTMLResponse, response_model=None)
def debts_page(request: Request, db: DbSession, user: CurrentUser) -> Response:
    if user is None:
        return RedirectResponse("/sign-in", status_code=303)
    return _debts_page(request, db, user)


@router.post("/debts", response_class=HTMLResponse, response_model=None)
def create_debt(
    request: Request,
    db: DbSession,
    user: CurrentUser,
    creditor: Annotated[str, Form()] = "",
    currency: Annotated[str, Form()] = "",
    opened_on: Annotated[str, Form()] = "",
    as_of: Annotated[str, Form()] = "",
    amount: Annotated[str, Form()] = "",
) -> Response:
    if user is None:
        return _sign_in_required(request)
    form = {
        "creditor": creditor,
        "currency": currency,
        "opened_on": opened_on,
        "as_of": as_of,
        "amount": amount,
    }
    try:
        debt = debts.create_debt(
            db,
            user,
            creditor=creditor,
            currency=currency,
            opened_on=_optional_day(opened_on),
            as_of=service.parse_day(as_of),
            amount=service.parse_amount(amount, allow_zero=True),
        )
    except FinanceError as exc:
        return _debts_page(request, db, user, form=form, error=str(exc))
    return RedirectResponse(f"/debts/{debt.id}", status_code=303)


@router.get("/debts/{debt_id}", response_class=HTMLResponse, response_model=None)
def debt_page(
    debt_id: int, request: Request, db: DbSession, user: CurrentUser
) -> Response:
    if user is None:
        return RedirectResponse("/sign-in", status_code=303)
    debt = _owned_debt(db, user, debt_id)
    return templates.TemplateResponse(
        request, "finance/debt.html", _debt_context(db, user, debt)
    )


@router.post("/debts/{debt_id}", response_class=HTMLResponse, response_model=None)
def edit_debt(
    debt_id: int,
    request: Request,
    db: DbSession,
    user: CurrentUser,
    creditor: Annotated[str, Form()] = "",
    opened_on: Annotated[str, Form()] = "",
    closed_on: Annotated[str, Form()] = "",
) -> Response:
    if user is None:
        return _sign_in_required(request)
    debt = _owned_debt(db, user, debt_id)
    details = {"creditor": creditor, "opened_on": opened_on, "closed_on": closed_on}
    try:
        debts.update_debt(
            db,
            user,
            debt,
            creditor=creditor,
            opened_on=_optional_day(opened_on),
            closed_on=_optional_day(closed_on),
        )
    except FinanceError as exc:
        context = _debt_context(db, user, debt, details=details, error=str(exc))
    else:
        context = _debt_context(db, user, debt, message="Saved.")
    return templates.TemplateResponse(
        request, "finance/partials/debt_details.html", context
    )


@router.post(
    "/debts/{debt_id}/balances", response_class=HTMLResponse, response_model=None
)
def add_balance(
    debt_id: int,
    request: Request,
    db: DbSession,
    user: CurrentUser,
    as_of: Annotated[str, Form()] = "",
    amount: Annotated[str, Form()] = "",
) -> Response:
    if user is None:
        return _sign_in_required(request)
    debt = _owned_debt(db, user, debt_id)
    balance = {"as_of": as_of, "amount": amount}
    try:
        debts.record_balance(
            db,
            user,
            debt,
            as_of=service.parse_day(as_of),
            amount=service.parse_amount(amount, allow_zero=True),
        )
    except FinanceError as exc:
        context = _debt_context(db, user, debt, balance=balance, error=str(exc))
    else:
        context = _debt_context(db, user, debt, message="Balance recorded.")
    return templates.TemplateResponse(
        request, "finance/partials/debt_panel.html", context
    )


@router.post(
    "/debts/{debt_id}/payments", response_class=HTMLResponse, response_model=None
)
def add_payment(
    debt_id: int,
    request: Request,
    db: DbSession,
    user: CurrentUser,
    as_of: Annotated[str, Form()] = "",
    paid: Annotated[str, Form()] = "",
) -> Response:
    if user is None:
        return _sign_in_required(request)
    debt = _owned_debt(db, user, debt_id)
    payment = {"as_of": as_of, "paid": paid}
    try:
        debts.record_payment(
            db,
            user,
            debt,
            as_of=service.parse_day(as_of),
            paid=service.parse_amount(paid),
        )
    except FinanceError as exc:
        context = _debt_context(db, user, debt, payment=payment, error=str(exc))
    else:
        context = _debt_context(db, user, debt, message="Payment recorded.")
    return templates.TemplateResponse(
        request, "finance/partials/debt_panel.html", context
    )


@router.delete("/debts/{debt_id}", response_class=HTMLResponse)
def delete_debt(
    debt_id: int, request: Request, db: DbSession, user: CurrentUser
) -> Response:
    if user is None:
        return _sign_in_required(request)
    debts.delete_debt(db, user, _owned_debt(db, user, debt_id))
    return Response(status_code=200, headers={"HX-Redirect": "/debts"})
