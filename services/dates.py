"""Date utilities: month iteration, weeks-in-month, current-month helpers.

We deliberately avoid dateutil so the only third-party deps remain
streamlit, pandas, plotly, openpyxl. Standard library is enough.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date
from typing import Iterator, List


MONTH_NAMES = [
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
]


@dataclass(frozen=True)
class YearMonth:
    """Lightweight (year, month) pair with arithmetic and formatting helpers."""

    year: int
    month: int  # 1..12

    def label(self) -> str:
        return f"{MONTH_NAMES[self.month - 1]} {self.year}"

    def short_label(self) -> str:
        return f"{MONTH_NAMES[self.month - 1]} '{str(self.year)[-2:]}"

    def add_months(self, n: int) -> "YearMonth":
        idx = (self.year * 12 + (self.month - 1)) + n
        return YearMonth(idx // 12, (idx % 12) + 1)

    def to_date(self) -> date:
        return date(self.year, self.month, 1)

    def __lt__(self, other: "YearMonth") -> bool:
        return (self.year, self.month) < (other.year, other.month)

    def __le__(self, other: "YearMonth") -> bool:
        return (self.year, self.month) <= (other.year, other.month)

    def as_tuple(self) -> tuple[int, int]:
        return (self.year, self.month)


def current_year_month() -> YearMonth:
    today = date.today()
    return YearMonth(today.year, today.month)


def iter_months(start: YearMonth, n_months: int) -> Iterator[YearMonth]:
    """Yield n_months YearMonth values starting at start."""
    for i in range(n_months):
        yield start.add_months(i)


def horizon(start: YearMonth, n_months: int) -> List[YearMonth]:
    return list(iter_months(start, n_months))


def weeks_in_month(year: int, month: int) -> float:
    """Calendar days in the month divided by 7. Used for available-hours math.

    We use day-count / 7 (not iso-week count) because billable hours are
    proportional to working days, not calendar weeks. A 30-day month yields
    ~4.286 weeks; a 31-day month ~4.429.
    """
    _, days = calendar.monthrange(year, month)
    return days / 7.0


def is_completed_month(ym: YearMonth, today: YearMonth | None = None) -> bool:
    """A month is 'completed' if it ended before the current month."""
    today = today or current_year_month()
    return ym < today
