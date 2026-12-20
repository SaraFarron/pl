"""The query string of a list tab. Every list page reads it the same way.

A page names its own chip parameter: `category` for transactions, `creditor` for
debts. The filters, sort and page are shared.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import Query, Request

from app.modules.finance import service, sorting
from app.modules.finance.listing import Page
from app.modules.finance.service import FinanceError
from app.modules.finance.sorting import Sort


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


@dataclass(frozen=True)
class ListQuery:
    tab: str
    page: int
    # The filters as typed, keyed by the query parameter: from, to, the chip, min, max.
    filters: dict[str, str | list[str]]
    start: date | None
    end: date | None
    names: list[str]
    low: Decimal | None
    high: Decimal | None
    sort: str
    direction: str

    @property
    def filtered(self) -> bool:
        return any(self.filters.values())

    @property
    def query(self) -> str:
        """The tab and the filters that are set, for the sort and page links."""
        return urlencode(
            {
                "tab": "list",
                **{key: value for key, value in self.filters.items() if value},
            },
            doseq=True,
        )

    def order(self, columns: Mapping[str, Any], default: Sort) -> Sort:
        return sorting.parse_sort(self.sort, self.direction, columns, default)


def _collapse_spaces(raw: str) -> str:
    return " ".join(raw.split())


def list_query(
    chip: str, normalize: Callable[[str], str] = _collapse_spaces
) -> Callable[..., ListQuery]:
    """A dependency that reads a list query. `chip` names the parameter that takes
    names, and `normalize` puts each name in the form the page filters by.
    """

    def read(
        request: Request,
        tab: Annotated[str, Query()] = "add",
        page: Annotated[int, Query(ge=1)] = 1,
        start: Annotated[str, Query(alias="from")] = "",
        end: Annotated[str, Query(alias="to")] = "",
        low: Annotated[str, Query(alias="min")] = "",
        high: Annotated[str, Query(alias="max")] = "",
        sort: Annotated[str, Query()] = "",
        direction: Annotated[str, Query(alias="dir")] = "",
    ) -> ListQuery:
        names = [normalize(name) for name in request.query_params.getlist(chip)]
        names = [name for name in names if name]
        return ListQuery(
            tab=tab,
            page=page,
            filters={
                "from": start,
                "to": end,
                chip: names,
                "min": low,
                "max": high,
            },
            start=_filter_day(start),
            end=_filter_day(end),
            names=names,
            low=_filter_amount(low),
            high=_filter_amount(high),
            sort=sort,
            direction=direction,
        )

    return read


def list_context(params: ListQuery, order: Sort, result: Page[Any]) -> dict[str, Any]:
    """The template context every list tab shares: its rows, totals and query."""
    return {
        "rows": result.rows,
        "page": result.page,
        "pages": result.pages,
        "count": result.count,
        "total": result.total,
        "filters": params.filters,
        "filtered": params.filtered,
        "sort": order,
        "query": params.query,
    }
