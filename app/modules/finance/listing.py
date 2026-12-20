"""Paging shared by the list tabs. Each page builds its own query."""

import math
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from app.modules.finance.sorting import Sort

PAGE_SIZE = 50


@dataclass(frozen=True)
class Page[T]:
    rows: list[T]
    # The page shown: the last one if the requested page is past the end.
    page: int
    pages: int
    # Every row that matches, not only this page.
    count: int
    total: Decimal


def bounds(count: int, page: int) -> tuple[int, int]:
    """The page to show and the page count for `count` matching rows."""
    pages = max(1, math.ceil(count / PAGE_SIZE))
    return min(page, pages), pages


def offset(page: int) -> int:
    return (page - 1) * PAGE_SIZE


def ordering(column: Any, order: Sort) -> Any:
    """The column in the sort's direction. Rows with no value come last."""
    return (column.desc() if order.descending else column.asc()).nulls_last()
