"""Read a CSV file of entries, check its rows, and rebuild rows from the form."""

import csv
import io
from collections.abc import Mapping
from dataclasses import dataclass

from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from app.core.i18n import gettext as _
from app.modules.auth.models import User
from app.modules.finance import service
from app.modules.finance.service import FinanceError, NewEntry

COLUMNS = ("occurred_on", "kind", "amount", "currency", "category")
MAX_BYTES = 1_000_000
MAX_ROWS = 2000
# The preview form posts one field per column per row, plus a skip box per row.
MAX_FORM_FIELDS = MAX_ROWS * (len(COLUMNS) + 1)
PAGE_SIZE = 25


@dataclass
class ImportRow:
    """One preview row: its editable `values`, and the `error` that blocks saving it."""

    values: dict[str, str]
    skipped: bool = False
    error: str | None = None
    # Set by check_rows for a row that is not skipped and has no error.
    entry: NewEntry | None = None
    # Set by flag_duplicates when the user already has this entry saved.
    duplicate: bool = False


def _normalized(cells: Mapping[str, str]) -> dict[str, str]:
    values = {name: value.strip() for name, value in cells.items()}
    values["kind"] = values["kind"].lower()
    values["currency"] = values["currency"].upper()
    return values


def read_table(content: bytes, columns: tuple[str, ...]) -> list[dict[str, str]]:
    """The rows under the header, with trimmed cells keyed by the named columns."""
    if len(content) > MAX_BYTES:
        raise FinanceError(_("That file is too large. Keep it under 1 MB."))
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise FinanceError(_("Save the file as UTF-8 text and try again.")) from None
    reader = csv.reader(io.StringIO(text, newline=""))
    table = [row for row in reader if any(cell.strip() for cell in row)]
    if not table:
        raise FinanceError(_("The file is empty."))
    header = [cell.strip().lower() for cell in table[0]]
    missing = [name for name in columns if name not in header]
    if missing:
        raise FinanceError(
            _(
                "The file needs the columns {columns}. Missing: {missing}.",
                columns=", ".join(columns),
                missing=", ".join(missing),
            )
        )
    body = table[1:]
    if not body:
        raise FinanceError(_("The file has no rows below the header."))
    if len(body) > MAX_ROWS:
        raise FinanceError(_("Import at most {limit} rows at a time.", limit=MAX_ROWS))
    positions = {name: header.index(name) for name in columns}
    return [
        {
            name: (row[positions[name]] if positions[name] < len(row) else "").strip()
            for name in columns
        }
        for row in body
    ]


def read_rows(content: bytes) -> list[dict[str, str]]:
    return [_normalized(row) for row in read_table(content, COLUMNS)]


def _texts(form: FormData, name: str) -> list[str]:
    return [value for value in form.getlist(name) if isinstance(value, str)]


def rows_from_form(form: FormData) -> list[ImportRow]:
    """Rebuild the preview rows. Each form column is a list, aligned by row."""
    columns = {name: _texts(form, name) for name in COLUMNS}
    skipped = set(_texts(form, "skip"))
    count = len(columns["occurred_on"])
    if any(len(values) != count for values in columns.values()):
        raise FinanceError(_("The preview is out of date. Upload the file again."))
    return [
        ImportRow(
            values=_normalized({name: columns[name][index] for name in COLUMNS}),
            skipped=str(index) in skipped,
        )
        for index in range(count)
    ]


def to_entry(values: Mapping[str, str]) -> NewEntry:
    """Check one row's fields with the same rules as the add form."""
    return service.check_entry(
        kind=values["kind"],
        amount=service.parse_amount(values["amount"]),
        currency=values["currency"],
        occurred_on=service.parse_day(values["occurred_on"]),
        category=values["category"],
    )


def check_rows(rows: list[ImportRow]) -> None:
    """Set each row's entry or error. Skipped rows are not checked."""
    for row in rows:
        row.entry = None
        row.error = None
        if row.skipped:
            continue
        try:
            row.entry = to_entry(row.values)
        except FinanceError as exc:
            row.error = str(exc)


def flag_duplicates(db: Session, user: User, rows: list[ImportRow]) -> None:
    """Mark the rows the user already has saved. Raises FinanceError if rates fail."""
    for row in rows:
        row.duplicate = False
    checked = [(row, row.entry) for row in rows if row.entry is not None]
    saved = service.already_saved(db, user, [entry for _row, entry in checked])
    for (row, _entry), duplicate in zip(checked, saved, strict=True):
        row.duplicate = duplicate
