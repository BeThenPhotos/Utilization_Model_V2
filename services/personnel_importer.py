"""Importer for the 'Personnel' workbook format.

Workbook shape (sheet 'Personnel'):

    Row 1: Rpt. Unit Name | EE Title | EE Status Code | Hire Status Code |
           Hr/Week | Jan-YYYY | Feb-YYYY | ... | Dec-YYYY | FY-YYYY
    Rows 2..N: one row per person. The monthly cells are utilization
        percentages (e.g. 0.8 = 80%); a non-blank, non-zero cell means the
        person is on the team that month.
    Then a blank row, then a row labeled 'Billable Hours - All Staff'
        with the total budgeted billable hours per month.

Per the user, the utilization values themselves are ignored; we only treat
each cell as a presence flag.

Conversion rules (default):
    * Each row = 1.0 FTE.
    * The first non-null/non-zero month is the person's start month.
    * If start month == January (or earlier than the budget year),
      the person counts in the budget_headcount baseline for every active
      month.
    * If start month > January, the person is added as a `hires` event
      so the ramp curve applies.
    * Trailing blanks after a run of active months => `departures` event
      (end_month = last active month).
    * The bottom 'Billable Hours - All Staff' row is read into
      budget_monthly_hours.
"""

from __future__ import annotations

import calendar
import io
import re
from dataclasses import dataclass, field
from typing import Any

import openpyxl

from services import repository as repo


SHEET_NAME = "Personnel"
BILLABLE_TOTALS_LABEL_RE = re.compile(r"billable\s*hours.*all\s*staff", re.IGNORECASE)
MONTH_HEADER_RE = re.compile(r"^([A-Za-z]{3,9})[- ](\d{4})$")
MONTH_NAME_TO_INDEX = {name.lower(): i for i, name in enumerate(calendar.month_abbr) if name}
MONTH_NAME_TO_INDEX.update({name.lower(): i for i, name in enumerate(calendar.month_name) if name})


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class PersonRow:
    """One row from the Personnel sheet."""
    title: str
    hire_status: str | None
    monthly_active: dict[int, bool]   # 1..12 -> active that month?
    start_month: int | None           # first active month (1..12) or None
    end_month: int | None             # last active month (1..12) or None
    name: str | None = None           # not present in this format; reserved


@dataclass
class ParsedWorkbook:
    """Output of parse_workbook() before any DB writes."""
    year: int
    unit_name: str
    source_titles: list[str]                            # unique titles, sorted
    title_counts: dict[str, int]                        # how many rows of each
    person_rows: list[PersonRow]
    monthly_billables: dict[int, float]                 # 1..12 -> hours
    warnings: list[str] = field(default_factory=list)


@dataclass
class ImportPreview:
    """Summary of what apply_import would do."""
    baseline_headcount_by_role: dict[str, int]          # active in start month
    monthly_total_headcount: dict[int, int]             # 1..12 -> total HC
    n_hires: int
    n_departures: int
    total_annual_billables: float
    unmapped_titles: list[str]                          # titles with no mapping


@dataclass
class ImportResult:
    rows_written_headcount: int
    rows_written_hours: int
    n_hires_inserted: int
    n_departures_inserted: int
    warnings: list[str]


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def _is_active(value: Any) -> bool:
    """A cell is 'active' if it contains a numeric, non-zero value."""
    if value is None:
        return False
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return False
        try:
            v = float(s)
        except ValueError:
            return False
        return v > 0
    if isinstance(value, (int, float)):
        return float(value) > 0
    return False


def _parse_month_header(cell_value: Any) -> tuple[int, int] | None:
    """Parse 'Jan-2026' -> (2026, 1). Returns None if not a month header."""
    if cell_value is None:
        return None
    if hasattr(cell_value, "year") and hasattr(cell_value, "month"):
        # Excel date object
        return int(cell_value.year), int(cell_value.month)
    s = str(cell_value).strip()
    m = MONTH_HEADER_RE.match(s)
    if not m:
        return None
    name, year = m.group(1).lower(), int(m.group(2))
    if name not in MONTH_NAME_TO_INDEX:
        return None
    return year, MONTH_NAME_TO_INDEX[name]


def parse_workbook(file_or_path) -> ParsedWorkbook:
    """Parse a Personnel workbook into structured data without DB writes."""
    if hasattr(file_or_path, "read"):
        wb = openpyxl.load_workbook(io.BytesIO(file_or_path.read()), data_only=True)
    else:
        wb = openpyxl.load_workbook(file_or_path, data_only=True)
    if SHEET_NAME not in wb.sheetnames:
        # Fall back to the first sheet if naming differs
        ws = wb[wb.sheetnames[0]]
    else:
        ws = wb[SHEET_NAME]

    warnings: list[str] = []

    # ---- Header row: locate the month columns ------------------------------
    header = [c.value for c in ws[1]]
    title_col = unit_col = status_col = hire_status_col = hr_week_col = None
    month_cols: dict[int, int] = {}   # month (1..12) -> column index (0-based)
    detected_year: int | None = None
    for i, val in enumerate(header):
        if val is None:
            continue
        s = str(val).strip().lower()
        if s in {"ee title", "title"}:
            title_col = i
        elif s in {"rpt. unit name", "rpt unit name", "unit", "report unit"}:
            unit_col = i
        elif s in {"ee status code", "ee status", "status code"}:
            status_col = i
        elif s in {"hire status code", "hire status"}:
            hire_status_col = i
        elif s in {"hr/week", "hours/week", "hours per week"}:
            hr_week_col = i
        else:
            parsed = _parse_month_header(val)
            if parsed is not None:
                year, month = parsed
                detected_year = year
                month_cols[month] = i

    if title_col is None:
        raise ValueError("Could not find 'EE Title' column in the header row.")
    if not month_cols:
        raise ValueError(
            "Could not find any monthly columns (e.g. 'Jan-2026'). "
            "Check the header row formatting."
        )
    if detected_year is None:
        raise ValueError("Could not detect a year from the monthly column headers.")

    # ---- Walk each row ----------------------------------------------------
    person_rows: list[PersonRow] = []
    monthly_billables: dict[int, float] = {}
    unit_name = ""

    for row in ws.iter_rows(min_row=2, values_only=True):
        if row is None or all(c is None for c in row):
            continue

        # Detect the totals row by scanning the first few non-numeric cells
        # for the 'Billable Hours - All Staff' label. The label can land in
        # column 0 (e.g. 'Rpt. Unit Name' column) or in the title column,
        # depending on how the source spreadsheet is laid out.
        is_totals = False
        for c in row[: max((title_col or 0) + 1, 4)]:
            if c is not None and not isinstance(c, (int, float)) \
               and BILLABLE_TOTALS_LABEL_RE.search(str(c)):
                is_totals = True
                break
        if is_totals:
            for m, col in month_cols.items():
                if col < len(row) and isinstance(row[col], (int, float)):
                    monthly_billables[m] = float(row[col])
            continue

        title_val = row[title_col] if title_col < len(row) else None
        if title_val is None or not str(title_val).strip():
            continue

        # Otherwise it's a person row
        title = str(title_val).strip()
        if unit_col is not None and unit_col < len(row) and row[unit_col]:
            unit_name = str(row[unit_col]).strip()
        hire_status = None
        if hire_status_col is not None and hire_status_col < len(row):
            hs = row[hire_status_col]
            hire_status = str(hs).strip() if hs is not None else None

        active = {m: _is_active(row[col] if col < len(row) else None)
                  for m, col in month_cols.items()}
        active_months = sorted([m for m, on in active.items() if on])
        start_month = active_months[0] if active_months else None
        end_month = active_months[-1] if active_months else None

        person_rows.append(PersonRow(
            title=title, hire_status=hire_status, monthly_active=active,
            start_month=start_month, end_month=end_month,
        ))

    if not monthly_billables:
        warnings.append(
            "Couldn't find a 'Billable Hours - All Staff' totals row. "
            "Budget monthly hours will be left blank; you can fill them in manually."
        )

    # Title summary
    title_counts: dict[str, int] = {}
    for p in person_rows:
        title_counts[p.title] = title_counts.get(p.title, 0) + 1
    source_titles = sorted(title_counts.keys())

    return ParsedWorkbook(
        year=detected_year, unit_name=unit_name,
        source_titles=source_titles, title_counts=title_counts,
        person_rows=person_rows, monthly_billables=monthly_billables,
        warnings=warnings,
    )


# ---------------------------------------------------------------------------
# Default mapping suggestions
# ---------------------------------------------------------------------------


# Each tuple = (regex matched against lowercased source title, suggested role name).
# Order matters -- first match wins.
DEFAULT_MAPPING_RULES: list[tuple[str, str]] = [
    (r"^dir\b|director",                      "Director"),
    (r"operations\s+manager",                 "Operations Manager"),
    (r"senior\s+client\s+manager",            "Senior Client Manager"),
    (r"team\s+leader",                        "Team Leader"),
    (r"senior\s+project\s+manager",           "Senior Project Manager"),
    # Project Manager I, II, III all default to Project Manager
    (r"project\s+manager",                    "Project Manager"),
    (r"project\s+coordinator",                "Project Coordinator"),
    (r"senior\s+project\s+technologist",      "Senior Project Technologist"),
    (r"project\s+tech",                       "Project Technologist"),
    (r"autocad",                              "AutoCAD Tech"),
    (r"project\s+assistant|admin",            "Admin / Support"),
]


def suggest_mappings(parsed: ParsedWorkbook) -> dict[str, str | None]:
    """Suggest a schema role name for each source title.

    Returns: { source_title: schema_role_name_or_None }
    Unmatched titles get None and must be mapped manually by the user.
    """
    out: dict[str, str | None] = {}
    for title in parsed.source_titles:
        lower = title.lower()
        match: str | None = None
        for pattern, role_name in DEFAULT_MAPPING_RULES:
            if re.search(pattern, lower):
                match = role_name
                break
        out[title] = match
    return out


# ---------------------------------------------------------------------------
# Preview & Apply
# ---------------------------------------------------------------------------


def build_preview(parsed: ParsedWorkbook,
                  mappings: dict[str, str | None]) -> ImportPreview:
    """Compute summary stats without touching the DB."""
    year = parsed.year
    monthly_total: dict[int, int] = {m: 0 for m in range(1, 13)}
    role_baseline: dict[str, int] = {}
    n_hires = 0
    n_departures = 0
    unmapped = sorted({t for t in parsed.source_titles if not mappings.get(t)})

    for p in parsed.person_rows:
        role = mappings.get(p.title)
        if not role:
            continue
        for m, on in p.monthly_active.items():
            if on:
                monthly_total[m] = monthly_total.get(m, 0) + 1
        if p.start_month == 1:
            role_baseline[role] = role_baseline.get(role, 0) + 1
        elif p.start_month is not None and p.start_month > 1:
            n_hires += 1
        # Trailing blanks after activity => departure
        if p.start_month is not None and p.end_month is not None and p.end_month < 12:
            n_departures += 1

    return ImportPreview(
        baseline_headcount_by_role=role_baseline,
        monthly_total_headcount=monthly_total,
        n_hires=n_hires,
        n_departures=n_departures,
        total_annual_billables=sum(parsed.monthly_billables.values()),
        unmapped_titles=unmapped,
    )


def apply_import(parsed: ParsedWorkbook,
                 mappings: dict[str, str | None]) -> ImportResult:
    """Replace budget data for parsed.year with the workbook's contents.

    REPLACE semantics: deletes all budget_headcount, budget_monthly_hours,
    hires, and departures rows for the imported year, then writes fresh.
    """
    year = parsed.year
    role_lookup = repo.role_id_by_name()
    warnings: list[str] = []

    # Validate mappings up front -- do not write anything if invalid.
    unknown_targets = [
        target for target in mappings.values()
        if target and target not in role_lookup
    ]
    if unknown_targets:
        raise ValueError(
            f"These mapped role names don't exist in the schema: {sorted(set(unknown_targets))}. "
            "Add them on the People & Staffing page first."
        )

    # ---- Wipe existing data for this year ---------------------------------
    from db.schema import connect
    with connect() as conn:
        conn.execute("DELETE FROM budget_headcount WHERE year = ?", (year,))
        conn.execute("DELETE FROM budget_monthly_hours WHERE year = ?", (year,))
        conn.execute("DELETE FROM hires WHERE start_year = ?", (year,))
        conn.execute("DELETE FROM departures WHERE end_year = ?", (year,))

    # ---- Compute baseline headcount per role per month --------------------
    # Baseline = people whose start_month == 1, counted as 1 FTE for every
    # month they remain active. People starting after January are tracked
    # via the hires table (so the ramp curve applies).
    baseline_per_role_per_month: dict[tuple[int, int], float] = {}  # (role_id, month) -> hc
    n_hires = 0
    n_departures = 0

    for p in parsed.person_rows:
        target_role = mappings.get(p.title)
        if not target_role or p.start_month is None:
            continue
        role_id = role_lookup[target_role]

        if p.start_month == 1:
            # Baseline person: count for each active month
            for m, on in p.monthly_active.items():
                if on:
                    key = (role_id, m)
                    baseline_per_role_per_month[key] = baseline_per_role_per_month.get(key, 0.0) + 1.0
            # Departure if leaves before December
            if p.end_month is not None and p.end_month < 12:
                repo.add_departure(
                    role_id=role_id, end_year=year, end_month=p.end_month, fte=1.0,
                    name=None,
                    notes=f"Imported (departed mid-year, source title: {p.title})",
                )
                n_departures += 1
        else:
            # Mid-year arrival: hire event (ramp applies)
            repo.add_hire(
                role_id=role_id, start_year=year, start_month=p.start_month,
                fte=1.0, name=None,
                is_planned=(p.hire_status or "").lower() == "new_hire",
                notes=f"Imported (source title: {p.title}, status: {p.hire_status or 'unknown'})",
            )
            n_hires += 1
            if p.end_month is not None and p.end_month < 12:
                repo.add_departure(
                    role_id=role_id, end_year=year, end_month=p.end_month, fte=1.0,
                    name=None,
                    notes=f"Imported (mid-year arrival/departure, source title: {p.title})",
                )
                n_departures += 1

    # Write baseline headcount (for every role that has any baseline HC)
    rows_hc = 0
    for (role_id, month), hc in baseline_per_role_per_month.items():
        repo.upsert_budget_headcount(year, month, role_id, hc)
        rows_hc += 1

    # ---- Monthly billable hours -------------------------------------------
    rows_hours = 0
    for m, hrs in parsed.monthly_billables.items():
        repo.upsert_budget_hours(year, m, hrs)
        rows_hours += 1

    return ImportResult(
        rows_written_headcount=rows_hc,
        rows_written_hours=rows_hours,
        n_hires_inserted=n_hires,
        n_departures_inserted=n_departures,
        warnings=warnings + parsed.warnings,
    )
