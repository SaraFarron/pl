import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import (
    APIRouter,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.i18n import format_amount, format_month
from app.core.i18n import gettext as _
from app.core.templates import templates
from app.modules.auth.deps import CurrentUser, DbSession, RequiredUser
from app.modules.auth.models import User
from app.modules.finance import (
    analytics,
    csv_import,
    debt_csv,
    debts,
    fx,
    service,
    sorting,
)
from app.modules.finance.debts import Plan
from app.modules.finance.models import Debt, Transaction
from app.modules.finance.service import FinanceError, NewEntry

router = APIRouter()

MONTH_FORMAT = "%m.%Y"

templates.env.filters["money"] = lambda value: format_amount(f"{value:,.2f}")
templates.env.filters["pct"] = lambda value: (
    "–" if value is None else format_amount(f"{value:.1f}%")
)
templates.env.filters["month"] = format_month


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
        "recent": service.recent_transactions(db, user),
    }


def _blank_form(kind: str, currency: str, day: date) -> EntryForm:
    values = {
        "amount": "",
        "currency": currency,
        "occurred_on": service.format_day(day),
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


def _added_message(
    category: str, entered: Decimal, currency: str, converted: Decimal, default: str
) -> str:
    message = _(
        "Added {category}: {amount} {currency}",
        category=category,
        amount=f"{entered:.2f}",
        currency=currency,
    )
    if currency != default:
        message += f" = {converted:.2f} {default}"
    return message


def _parse_month(raw: str | None) -> date | None:
    if raw is None:
        return None
    try:
        return datetime.strptime(raw, MONTH_FORMAT).date()
    except ValueError:
        return None


def _period(start: str | None, end: str | None, this_month: date) -> tuple[date, date]:
    default = (analytics.add_months(this_month, -11), this_month)
    first, last = _parse_month(start), _parse_month(end)
    if first is None or last is None or first > last:
        return default
    return first, last


def _presets(this_month: date, earliest: date) -> list[tuple[str, str, str]]:
    last = this_month.strftime(MONTH_FORMAT)

    def span(label: str, first: date) -> tuple[str, str, str]:
        return _(label), first.strftime(MONTH_FORMAT), last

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
    data = analytics.build_dashboard(entries, first, last, debts.debt_points(db, user))
    currency = service.get_default_currency(db, user)
    earliest = analytics.month_of(min((e.day for e in entries), default=this_month))
    chart_json = json.dumps(analytics.chart_payload(data, currency))
    return templates.TemplateResponse(
        request,
        "finance/dashboard.html",
        {
            "d": data,
            "currency": currency,
            "start": first.strftime(MONTH_FORMAT),
            "end": last.strftime(MONTH_FORMAT),
            "presets": _presets(this_month, earliest),
            # Escape "<" so no category name can close the script tag early.
            "chart_json": chart_json.replace("<", "\\u003c"),
        },
    )


@router.get("/add", response_model=None)
def add_redirect() -> RedirectResponse:
    # The add form is the first tab of the transactions page now.
    return RedirectResponse("/transactions", status_code=303)


def _add_tab(request: Request, db: Session, user: User) -> Response:
    context = _base_context(db, user)
    day = service.today()
    forms = {
        kind: _blank_form(kind, context["default_currency"], day)
        for kind in service.KINDS
    }
    return templates.TemplateResponse(
        request,
        "finance/transactions.html",
        {**context, "tab": "add", "forms": forms},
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
        raise HTTPException(status_code=400, detail=_("Unknown kind."))
    values = {
        "amount": amount,
        "currency": currency,
        "occurred_on": occurred_on,
        "category": category,
    }
    context = _base_context(db, user)
    try:
        entered = service.parse_amount(amount)
        transaction = service.add_transaction(
            db,
            user,
            kind=kind,
            amount=entered,
            currency=currency,
            occurred_on=service.parse_day(occurred_on),
            category=category,
        )
    except FinanceError as exc:
        form = EntryForm(kind=kind, values=values, error=str(exc))
    else:
        # Keep the currency and date, so several entries in a row need less typing.
        kept = {**values, "amount": "", "category": ""}
        message = _added_message(
            transaction.category,
            entered,
            currency,
            transaction.amount,
            context["default_currency"],
        )
        form = EntryForm(kind=kind, values=kept, message=message)
        context["recent"] = service.recent_transactions(db, user)
    return _entry_result(request, form, context)


@router.get("/transactions/suggest", response_class=HTMLResponse, response_model=None)
def suggest_categories(
    request: Request,
    db: DbSession,
    user: CurrentUser,
    kind: str = "",
    category: str = "",
) -> Response:
    if user is None:
        return _sign_in_required(request)
    if kind and kind not in service.KINDS:
        raise HTTPException(status_code=400, detail=_("Unknown kind."))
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


def _owned_transaction(db: Session, user: User, transaction_id: int) -> Transaction:
    transaction = service.get_transaction(db, user, transaction_id)
    if transaction is None:
        raise HTTPException(status_code=404)
    return transaction


def _transaction_row(
    request: Request, db: Session, user: User, transaction: Transaction
) -> Response:
    return templates.TemplateResponse(
        request,
        "finance/partials/transaction_row.html",
        {
            "transaction": transaction,
            "default_currency": service.get_default_currency(db, user),
        },
    )


def _transaction_edit(
    request: Request,
    db: Session,
    user: User,
    transaction: Transaction,
    values: dict[str, str],
    error: str | None = None,
) -> Response:
    return templates.TemplateResponse(
        request,
        "finance/partials/transaction_edit.html",
        {
            "transaction": transaction,
            "values": values,
            "error": error,
            "default_currency": service.get_default_currency(db, user),
        },
    )


def _filter_day(raw: str) -> date | None:
    # A filter that does not parse is left off, rather than refusing the page.
    try:
        return service.read_day(raw) if raw else None
    except ValueError:
        return None


def _filter_amount(raw: str) -> Decimal | None:
    try:
        return service.parse_amount(raw, allow_zero=True) if raw else None
    except FinanceError:
        return None


def _list_query(raw: Mapping[str, str | Sequence[str]]) -> str:
    """The list tab and the filters that are set, for the sort and page links."""
    return urlencode(
        {"tab": "list", **{key: value for key, value in raw.items() if value}},
        doseq=True,
    )


@router.get("/transactions", response_class=HTMLResponse, response_model=None)
def transactions_page(
    request: Request,
    db: DbSession,
    user: CurrentUser,
    tab: Annotated[str, Query()] = "add",
    page: Annotated[int, Query(ge=1)] = 1,
    start: Annotated[str, Query(alias="from")] = "",
    end: Annotated[str, Query(alias="to")] = "",
    category: Annotated[list[str] | None, Query()] = None,
    low: Annotated[str, Query(alias="min")] = "",
    high: Annotated[str, Query(alias="max")] = "",
    sort: Annotated[str, Query()] = "",
    direction: Annotated[str, Query(alias="dir")] = "",
) -> Response:
    if user is None:
        return RedirectResponse("/sign-in", status_code=303)
    if tab != "list":
        return _add_tab(request, db, user)
    names = [service.normalize_category(name) for name in category or []]
    chosen = [name for name in names if name]
    found = service.TransactionFilter(
        start=_filter_day(start),
        end=_filter_day(end),
        categories=tuple(chosen),
        low=_filter_amount(low),
        high=_filter_amount(high),
    )
    order = sorting.parse_sort(
        sort, direction, service.TRANSACTION_COLUMNS, service.TRANSACTION_SORT
    )
    result = service.transactions_page(db, user, page, found, order)
    raw = {"from": start, "to": end, "category": chosen, "min": low, "max": high}
    return templates.TemplateResponse(
        request,
        "finance/transactions.html",
        {
            "tab": "list",
            "transactions": result.rows,
            "page": result.page,
            "pages": result.pages,
            "count": result.count,
            "total": result.total,
            "default_currency": service.get_default_currency(db, user),
            "filters": raw,
            "filtered": any(raw.values()),
            "sort": order,
            # The tab and filters without the sort or page, to carry into the links.
            "query": _list_query(raw),
        },
    )


# The int convertor stops these from matching /transactions/import.
@router.get(
    "/transactions/{transaction_id:int}",
    response_class=HTMLResponse,
    response_model=None,
)
def transaction_row(
    transaction_id: int, request: Request, db: DbSession, user: CurrentUser
) -> Response:
    if user is None:
        return _sign_in_required(request)
    transaction = _owned_transaction(db, user, transaction_id)
    return _transaction_row(request, db, user, transaction)


@router.get(
    "/transactions/{transaction_id:int}/edit",
    response_class=HTMLResponse,
    response_model=None,
)
def transaction_edit_form(
    transaction_id: int, request: Request, db: DbSession, user: CurrentUser
) -> Response:
    if user is None:
        return _sign_in_required(request)
    transaction = _owned_transaction(db, user, transaction_id)
    values = {
        "kind": transaction.kind,
        "occurred_on": service.format_day(transaction.occurred_on),
        "amount": str(transaction.amount),
        "category": transaction.category,
    }
    return _transaction_edit(request, db, user, transaction, values)


@router.post(
    "/transactions/{transaction_id:int}",
    response_class=HTMLResponse,
    response_model=None,
)
def save_transaction(
    transaction_id: int,
    request: Request,
    db: DbSession,
    user: CurrentUser,
    kind: Annotated[str, Form()] = "",
    occurred_on: Annotated[str, Form()] = "",
    amount: Annotated[str, Form()] = "",
    category: Annotated[str, Form()] = "",
) -> Response:
    if user is None:
        return _sign_in_required(request)
    transaction = _owned_transaction(db, user, transaction_id)
    values = {
        "kind": kind,
        "occurred_on": occurred_on,
        "amount": amount,
        "category": category,
    }
    try:
        service.update_transaction(
            db,
            user,
            transaction,
            kind=kind,
            amount=service.parse_amount(amount),
            occurred_on=service.parse_day(occurred_on),
            category=category,
        )
    except FinanceError as exc:
        return _transaction_edit(request, db, user, transaction, values, str(exc))
    return _transaction_row(request, db, user, transaction)


def _import_preview(
    request: Request, rows: list[csv_import.ImportRow], error: str | None = None
) -> Response:
    return templates.TemplateResponse(
        request,
        "finance/partials/import_preview.html",
        {
            "rows": rows,
            "bad": sum(row.error is not None for row in rows),
            "duplicates": sum(row.duplicate for row in rows),
            "pages": max(1, math.ceil(len(rows) / csv_import.PAGE_SIZE)),
            "page_size": csv_import.PAGE_SIZE,
            "currencies": fx.CURRENCIES,
            "error": error,
        },
    )


@router.post(
    "/transactions/import/preview", response_class=HTMLResponse, response_model=None
)
def preview_import(
    request: Request,
    db: DbSession,
    user: CurrentUser,
    file: Annotated[UploadFile, File()],
) -> Response:
    if user is None:
        return _sign_in_required(request)
    try:
        content = file.file.read(csv_import.MAX_BYTES + 1)
        rows = [
            csv_import.ImportRow(values=values)
            for values in csv_import.read_rows(content)
        ]
    except FinanceError as exc:
        return _import_preview(request, [], error=str(exc))
    csv_import.check_rows(rows)
    try:
        csv_import.flag_duplicates(db, user, rows)
    except FinanceError as exc:
        return _import_preview(request, rows, error=str(exc))
    return _import_preview(request, rows)


@router.post("/transactions/import", response_class=HTMLResponse, response_model=None)
async def save_import(request: Request, db: DbSession, user: CurrentUser) -> Response:
    if user is None:
        return _sign_in_required(request)
    # Starlette allows 1000 form fields by default. A full import needs more.
    form = await request.form(max_fields=csv_import.MAX_FORM_FIELDS)
    try:
        rows = csv_import.rows_from_form(form)
    except FinanceError as exc:
        return _import_preview(request, [], error=str(exc))
    csv_import.check_rows(rows)
    try:
        csv_import.flag_duplicates(db, user, rows)
    except FinanceError as exc:
        return _import_preview(request, rows, error=str(exc))
    if any(row.error is not None for row in rows):
        return _import_preview(
            request, rows, error=_("Fix or skip the highlighted rows, then save again.")
        )
    entries = [row.entry for row in rows if row.entry is not None]
    if not entries:
        return _import_preview(
            request, rows, error=_("Nothing to save. Leave at least one row unskipped.")
        )
    try:
        await run_in_threadpool(service.add_entries, db, user, entries)
    except FinanceError as exc:
        return _import_preview(request, rows, error=str(exc))
    context = {**_base_context(db, user), "imported": len(entries), "oob": True}
    return templates.TemplateResponse(
        request, "finance/partials/import_done.html", context
    )


class EntryIn(BaseModel):
    occurred_on: str
    kind: str
    amount: str
    currency: str
    category: str


class BulkIn(BaseModel):
    entries: list[EntryIn] = Field(max_length=csv_import.MAX_ROWS)


@router.post("/api/transactions/bulk", status_code=201, response_model=None)
async def add_bulk(body: BulkIn, db: DbSession, user: RequiredUser) -> Response:
    """Save many entries. Each row takes the same fields as a CSV row.

    Every row is checked first, and a bad row returns 422 with its index (from 0)
    and nothing is saved. Rates are fetched once per currency, and the rows are
    written in batches.
    """
    errors: list[dict[str, object]] = []
    entries: list[NewEntry] = []
    for index, entry in enumerate(body.entries):
        try:
            entries.append(csv_import.to_entry(entry.model_dump()))
        except FinanceError as exc:
            errors.append({"row": index, "error": str(exc)})
    if errors:
        return JSONResponse({"errors": errors}, status_code=422)
    try:
        await run_in_threadpool(service.add_entries, db, user, entries)
    except FinanceError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=503)
    return JSONResponse({"saved": len(entries)}, status_code=201)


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
        message = _(
            "Default currency is now {currency}. Existing entries were converted.",
            currency=currency,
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
    return service.format_day(day) if day is not None else ""


def _optional_day(raw: str) -> date | None:
    return service.parse_day(raw) if raw else None


def _owned_debt(db: Session, user: User, debt_id: int) -> Debt:
    # Another user's debt is "not found", the same as a missing one.
    debt = debts.get_debt(db, user, debt_id)
    if debt is None:
        raise HTTPException(status_code=404)
    return debt


def _add_debt_page(
    request: Request,
    db: Session,
    user: User,
    *,
    form: dict[str, str] | None = None,
    error: str | None = None,
) -> Response:
    default = service.get_default_currency(db, user)
    today = service.format_day(service.today())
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
            "tab": "add",
            "default_currency": default,
            "currencies": fx.CURRENCIES,
            "form": form or blank,
            "error": error,
        },
    )


def _debt_context(
    db: Session, user: User, debt: Debt, **overrides: Any
) -> dict[str, Any]:
    today = service.format_day(service.today())
    context: dict[str, Any] = {
        "debt": debt,
        "default_currency": service.get_default_currency(db, user),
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
def debts_page(
    request: Request,
    db: DbSession,
    user: CurrentUser,
    tab: Annotated[str, Query()] = "add",
    page: Annotated[int, Query(ge=1)] = 1,
    start: Annotated[str, Query(alias="from")] = "",
    end: Annotated[str, Query(alias="to")] = "",
    creditor: Annotated[list[str] | None, Query()] = None,
    low: Annotated[str, Query(alias="min")] = "",
    high: Annotated[str, Query(alias="max")] = "",
    sort: Annotated[str, Query()] = "",
    direction: Annotated[str, Query(alias="dir")] = "",
) -> Response:
    if user is None:
        return RedirectResponse("/sign-in", status_code=303)
    if tab != "list":
        return _add_debt_page(request, db, user)
    chosen = [name.strip() for name in creditor or [] if name.strip()]
    found = debts.DebtFilter(
        start=_filter_day(start),
        end=_filter_day(end),
        creditors=tuple(chosen),
        low=_filter_amount(low),
        high=_filter_amount(high),
    )
    order = sorting.parse_sort(sort, direction, debts.SORT_COLUMNS, debts.DEFAULT_SORT)
    result = debts.debts_page(db, user, page, found, order)
    raw = {"from": start, "to": end, "creditor": chosen, "min": low, "max": high}
    return templates.TemplateResponse(
        request,
        "finance/debts.html",
        {
            "tab": "list",
            "default_currency": service.get_default_currency(db, user),
            "owed": debts.owed_now(db, user),
            "rows": result.rows,
            "page": result.page,
            "pages": result.pages,
            "count": result.count,
            "total": result.total,
            "filters": raw,
            "filtered": any(raw.values()),
            "sort": order,
            "query": _list_query(raw),
        },
    )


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
        return _add_debt_page(request, db, user, form=form, error=str(exc))
    return RedirectResponse(f"/debts/{debt.id}", status_code=303)


@router.get("/debts/suggest", response_class=HTMLResponse, response_model=None)
def suggest_creditors(
    request: Request, db: DbSession, user: CurrentUser, creditor: str = ""
) -> Response:
    # Before /debts/{debt_id}, which would otherwise match "suggest".
    if user is None:
        return _sign_in_required(request)
    names = debts.suggest_creditors(db, user, creditor)
    return templates.TemplateResponse(
        request, "finance/partials/suggestions.html", {"names": names}
    )


def _debt_import_preview(
    request: Request,
    rows: list[debt_csv.BalanceRow],
    plans: list[tuple[str, Plan]],
    *,
    content: str = "",
    error: str | None = None,
) -> Response:
    return templates.TemplateResponse(
        request,
        "finance/partials/debt_import_preview.html",
        {
            "rows": rows,
            "bad": sum(row.error is not None for row in rows),
            "new_debts": [
                f"{name} ({currency})"
                for currency, plan in plans
                for name in plan.new_debts
            ],
            "to_import": _pending(plans),
            "unchanged": sum(plan.unchanged for _currency, plan in plans),
            "conflicts": [line for _currency, plan in plans for line in plan.conflicts],
            "content": content,
            "error": error,
        },
    )


def _pending(plans: list[tuple[str, Plan]]) -> int:
    return sum(len(plan.new_balances) for _currency, plan in plans)


@router.post("/debts/import/preview", response_class=HTMLResponse, response_model=None)
def preview_debt_import(
    request: Request,
    db: DbSession,
    user: CurrentUser,
    file: Annotated[UploadFile, File()],
) -> Response:
    # Before /debts/{debt_id}, which would otherwise match "import".
    if user is None:
        return _sign_in_required(request)
    try:
        content = file.file.read(csv_import.MAX_BYTES + 1)
        rows = [
            debt_csv.BalanceRow(values=values) for values in debt_csv.read_rows(content)
        ]
    except FinanceError as exc:
        return _debt_import_preview(request, [], [], error=str(exc))
    debt_csv.check_rows(rows)
    plans = debt_csv.plan_rows(db, user, rows)
    # The file is kept as text in the save form, so saving checks the same rows again.
    return _debt_import_preview(
        request, rows, plans, content=content.decode("utf-8-sig")
    )


@router.post("/debts/import", response_class=HTMLResponse, response_model=None)
def save_debt_import(
    request: Request,
    db: DbSession,
    user: CurrentUser,
    content: Annotated[str, Form()] = "",
) -> Response:
    if user is None:
        return _sign_in_required(request)
    try:
        rows = [
            debt_csv.BalanceRow(values=values)
            for values in debt_csv.read_rows(content.encode("utf-8"))
        ]
    except FinanceError as exc:
        return _debt_import_preview(request, [], [], error=str(exc))
    debt_csv.check_rows(rows)
    plans = debt_csv.plan_rows(db, user, rows)
    if any(row.error is not None for row in rows):
        return _debt_import_preview(
            request, rows, plans, error=_("Fix the file, then upload it again.")
        )
    if any(plan.conflicts for _currency, plan in plans):
        return _debt_import_preview(
            request,
            rows,
            plans,
            error=_("Resolve the conflicts before importing."),
        )
    if _pending(plans) == 0:
        return _debt_import_preview(
            request,
            rows,
            plans,
            error=_("Nothing to save. Every balance in the file is already saved."),
        )
    try:
        debts.apply_plans(db, user, plans, debts.SOURCE_CSV)
    except FinanceError as exc:
        return _debt_import_preview(request, rows, plans, error=str(exc))
    # The list tab shows the new balances.
    return Response(status_code=200, headers={"HX-Redirect": "/debts?tab=list"})


def _debt_row(request: Request, db: Session, user: User, debt: Debt) -> Response:
    return templates.TemplateResponse(
        request,
        "finance/partials/debt_row.html",
        {"debt": debt, "latest": debts.latest_balance(db, user, debt)},
    )


def _debt_edit(
    request: Request,
    debt: Debt,
    values: dict[str, str],
    error: str | None = None,
) -> Response:
    return templates.TemplateResponse(
        request,
        "finance/partials/debt_edit.html",
        {"debt": debt, "values": values, "error": error},
    )


@router.get("/debts/{debt_id}/row", response_class=HTMLResponse, response_model=None)
def debt_row(
    debt_id: int, request: Request, db: DbSession, user: CurrentUser
) -> Response:
    if user is None:
        return _sign_in_required(request)
    return _debt_row(request, db, user, _owned_debt(db, user, debt_id))


@router.get(
    "/debts/{debt_id}/row/edit", response_class=HTMLResponse, response_model=None
)
def debt_edit_form(
    debt_id: int, request: Request, db: DbSession, user: CurrentUser
) -> Response:
    if user is None:
        return _sign_in_required(request)
    debt = _owned_debt(db, user, debt_id)
    values = {
        "creditor": debt.creditor,
        "opened_on": _iso(debt.opened_on),
        "closed_on": _iso(debt.closed_on),
    }
    return _debt_edit(request, debt, values)


@router.post("/debts/{debt_id}/row", response_class=HTMLResponse, response_model=None)
def save_debt_row(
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
    values = {"creditor": creditor, "opened_on": opened_on, "closed_on": closed_on}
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
        return _debt_edit(request, debt, values, str(exc))
    return _debt_row(request, db, user, debt)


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
        context = _debt_context(db, user, debt, message=_("Saved."))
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
        context = _debt_context(db, user, debt, message=_("Balance recorded."))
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
        context = _debt_context(db, user, debt, message=_("Payment recorded."))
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
    # An empty swap removes the row from the list. The debt page navigates itself.
    return HTMLResponse("")
