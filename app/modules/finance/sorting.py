"""Sort order for the list tab of a finance page. Each page names its own columns."""

from collections.abc import Collection
from dataclasses import dataclass
from typing import Self
from urllib.parse import urlencode


@dataclass(frozen=True)
class Sort:
    column: str
    descending: bool = False

    def toggled(self, column: str) -> Self:
        """The sort a header link for `column` sets. The active column flips."""
        return type(self)(
            column, descending=column == self.column and not self.descending
        )

    def query(self) -> str:
        return urlencode(
            {"sort": self.column, "dir": "desc" if self.descending else "asc"}
        )


def parse_sort(
    column: str, direction: str, columns: Collection[str], default: Sort
) -> Sort:
    """The sort the query names. An unknown column gets the default."""
    if column not in columns:
        return default
    return Sort(column, descending=direction == "desc")
