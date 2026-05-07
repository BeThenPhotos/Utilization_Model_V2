"""Importer for the monthly actuals workbook format (e.g. 'HAZ April 2026.xlsx').

Workbook shape (sheet 'Sheet1' or first sheet):

    Row 1: Job Title | Avg FTE's | Billable Hrs | Promo | Total Hours |
           Standard Hrs | Util % (Std.) | Util % (Total) | Util % (Avl) | Target %
    Rows 2..N-1: one row per role
    Row N:  'Total' row with overall totals across all roles

The month and year are not in the workbook; we attempt to parse them from
the file name (e.g. 'HAZ April 2026.xlsx' -> 2026-04). The UI provides a
fallback month/year picker if the filename can't be parsed.

Per-row data we capture:
    - Avg FTE's     -> actuals_headcount.headcount
    - Billable Hrs  -> actuals_role_billables.billable_hours

The 'Total' row's Billable Hrs goes to actuals_monthly_hours.

Promo hours and the various Util %/Target % columns are intentionally
ignored: utilization is recomputed by the engine and Promo (per the user)
is not tracked in the model.
"""

from __future__ import annotations

import calendar
import io
import re
from dataclasses import dataclass, field
from typing import Any

import openpyxl

from services import repository as repo


# Map common header variants to a canonical key.
HEADER_ALIASES: dict[str, str] = {
    "job title":           "title",
    "title":               "title",
    "ee title":            "title",
    "avg fte's":           "avg_fte",
    "avg ftes":            "avg_fte",
    "average fte":         "avg_fte",
    "avg fte":             "avg_fte",
    "billable hrs":        "billable_hrs",
    "billable hours":      "billable_hrs",
    "promo":               "promo_hrs",
    "promo hrs":           "promo_hrs",
    "promo hours":         "promo_hrs",
    "total hours":         "total_hours",
    "total hrs":           "total_hours",
    "standard hrs":        "standard_hrs",
    "standard hours":      "standard_hrs",
}

# Filename patterns we'll try to parse for period detection.
# Examples that should match: 'HAZ April 2026', 'GTA HAZ Apr 2026',
# 'TeamX 2026-04', 'Whatever_2026_04'.
_MONTH_NAMES = {name.lower(): i for i, name in enumerate(calendar.month_name) if name}
_MONTH_NAMES.update({name.lower(): i for i, name in enumerate(calendar.month_abbr) if name})


@dataclass
class RoleRow:
    title: str
    avg_fte: float
    billable_hrs: float
    promo_hrs: float
    total_hours: float
    standard_hrs: float


@dataclass
class ParsedActuals:
    detected_year: int | None
    detected_month: int | None
    source_titles: list[str]
    role_rows: list[RoleRow]
    total_billable_hrs: float
    total_avg_fte: float
    warnings: list[str] = field(default_factory=list)


@dataclass
class ActualsImportResult:
    rows_written_headcount: int
    rows_written_role_billables: int
    total_hours_written: float
    skipped_titles: list[str]


# ---------------------------------------------------------------------------
# Filename period detection
# ---------------------------------------------------------------------------


def parse_period_from_filename(filename: str) -> tuple[int | None, int | None]:
    """Best-effort year/month parse from a filename.

    Recognises:
        'HAZ April 2026.xlsx'        -> (2026, 4)
        'GTA Apr 2026.xlsx'          -> (2026, 4)
        'TeamX 2026-04 actuals.xlsx' -> (2026, 4)
        'Whatever_2026_04.xlsx'      -> (2026, 4)
    Returns (None, None) if it can't tell.
    """
    if not filename:
        return None, None
    stem = filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    stem = stem.rsplit(".", 1)[0]
    lower = stem.lower()

    # Pattern 1: YYYY-MM or YYYY_MM
    m = re.search(r"(20\d{2})[-_ ](\d{1,2})\b", lower)
    if m:
        y, mm = int(m.group(1)), int(m.group(2))
        if 1 <= mm <= 12:
            return y, mm

    # Pattern 2: month name + year (in either order)
    for name, idx in _MONTH_NAMES.items():
        # 'april 2026' or '2026 april'
        if re.search(rf"\b{re.escape(name)}\b\s+(20\d{{2}})", lower):
            mm = re.search(rf"\b{re.escape(name)}\b\s+(20\d{{2}})", lower)
            return int(mm.group(1)), idx
        if re.search(rf"(20\d{{2}})\s+\b{re.escape(name)}\b", lower):
            mm = re.search(rf"(20\d{{2}})\s+\b{re.escape(name)}\b", lower)
            return int(mm.group(1)), idx

    return None, None


# ---------------------------------------------------------------------------
# Workbook parsing
# ---------------------------------------------------------------------------


def _coerce_float(value: Any) -> float:
    if value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip().replace("%", "").replace(",", ""))
    except (TypeError, ValueError):
        return 0.0


def parse_workbook(file_or_path, *, filename: str | None = None) -> ParsedActuals:
    """Parse the monthly actuals workbook into structured data."""
    if hasattr(file_or_path, "read"):
        wb = openpyxl.load_workbook(io.BytesIO(file_or_path.read()), data_only=True)
        if filename is None:
            filename = getattr(file_or_path, "name", None)
    else:
        wb = openpyxl.load_workbook(file_or_path, data_only=True)
        if filename is None:
            filename = str(file_or_path)
    ws = wb[wb.sheetnames[0]]

    # ---- Header row -- map columns by alias ------------------------------
    header = [c.value for c in ws[1]]
    col_index: dict[str, int] = {}
    for i, val in enumerate(header):
        if val is None:
            continue
        key = HEADER_ALIASES.get(str(val).strip().lower())
        if key:
            col_index.setdefault(key, i)

    if "title" not in col_index:
        raise ValueError("Could not find 'Job Title' column in the header row.")
    if "avg_fte" not in col_index:
        raise ValueError("Could not find 'Avg FTE's' column.")
    if "billable_hrs" not in col_index:
        raise ValueError("Could not find 'Billable Hrs' column.")

    title_col   = col_index["title"]
    fte_col     = col_index["avg_fte"]
    bill_col    = col_index["billable_hrs"]
    promo_col   = col_index.get("promo_hrs")
    total_col   = col_index.get("total_hours")
    std_col     = col_index.get("standard_hrs")

    role_rows: list[RoleRow] = []
    total_billable = 0.0
    total_fte = 0.0
    captured_total = False
    warnings: list[str] = []

    for row in ws.iter_rows(min_row=2, values_only=True):
        if row is None or all(c is None for c in row):
            continue
        title_val = row[title_col] if title_col < len(row) else None
        if title_val is None:
            continue
        title = str(title_val).strip()
        if not title:
            continue

        # The 'Total' footer row supplies the month-level totals
        if title.lower() in {"total", "totals", "grand total"}:
            total_billable = _coerce_float(row[bill_col]) if bill_col < len(row) else 0.0
            total_fte = _coerce_float(row[fte_col]) if fte_col < len(row) else 0.0
            captured_total = True
            continue

        avg_fte = _coerce_float(row[fte_col]) if fte_col < len(row) else 0.0
        billable = _coerce_float(row[bill_col]) if bill_col < len(row) else 0.0
        promo = _coerce_float(row[promo_col]) if promo_col is not None and promo_col < len(row) else 0.0
        total_hrs = _coerce_float(row[total_col]) if total_col is not None and total_col < len(row) else 0.0
        std_hrs = _coerce_float(row[std_col]) if std_col is not None and std_col < len(row) else 0.0

        role_rows.append(RoleRow(
            title=title, avg_fte=avg_fte, billable_hrs=billable,
            promo_hrs=promo, total_hours=total_hrs, standard_hrs=std_hrs,
        ))

    if not captured_total:
        # Fall back to summing the role rows
        total_billable = sum(r.billable_hrs for r in role_rows)
        total_fte = sum(r.avg_fte for r in role_rows)
        warnings.append(
            "No 'Total' row found in the workbook -- monthly total billables "
            "computed by summing role rows."
        )

    detected_year, detected_month = parse_period_from_filename(filename or "")

    source_titles = sorted({r.title for r in role_rows})

    return ParsedActuals(
        detected_year=detected_year,
        detected_month=detected_month,
        source_titles=source_titles,
        role_rows=role_rows,
        total_billable_hrs=total_billable,
        total_avg_fte=total_fte,
        warnings=warnings,
    )


# ---------------------------------------------------------------------------
# Default mappings (same regex set as the personnel workbook importer)
# ---------------------------------------------------------------------------


DEFAULT_MAPPING_RULES: list[tuple[str, str]] = [
    (r"^dir\b|director",                      "Director"),
    (r"operations\s+manager",                 "Operations Manager"),
    (r"senior\s+client\s+manager",            "Senior Client Manager"),
    (r"team\s+leader",                        "Team Leader"),
    (r"senior\s+project\s+manager",           "Senior Project Manager"),
    (r"project\s+manager",                    "Project Manager"),
    (r"project\s+coordinator",                "Project Coordinator"),
    (r"senior\s+project\s+technologist",      "Senior Project Technologist"),
    (r"project\s+tech",                       "Project Technologist"),
    (r"autocad",                              "AutoCAD Tech"),
    (r"project\s+assistant|admin",            "Admin / Support"),
]


def suggest_mappings(parsed: ParsedActuals) -> dict[str, str | None]:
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
# Apply
# ---------------------------------------------------------------------------


def apply_import(parsed: ParsedActuals, mappings: dict[str, str | None],
                 year: int, month: int) -> ActualsImportResult:
    """Replace actuals for (year, month) with the workbook's contents.

    REPLACE semantics: deletes all actuals_monthly_hours, actuals_headcount,
    and actuals_role_billables rows for the given month, then writes fresh.
    """
    role_lookup = repo.role_id_by_name()

    unknown_targets = [
        target for target in mappings.values()
        if target and target not in role_lookup
    ]
    if unknown_targets:
        raise ValueError(
            f"These mapped role names don't exist in the schema: "
            f"{sorted(set(unknown_targets))}. "
            "Add them on the People & Staffing page first."
        )

    # Wipe everything for the month
    repo.delete_actuals_for_month(year, month)

    # Total monthly hours
    repo.upsert_actuals_hours(year, month, float(parsed.total_billable_hrs))

    # Per-role headcount + per-role billables
    skipped: list[str] = []
    rows_hc = 0
    rows_billables = 0
    for r in parsed.role_rows:
        target = mappings.get(r.title)
        if not target:
            skipped.append(r.title)
            continue
        rid = role_lookup[target]
        repo.upsert_actuals_headcount(year, month, rid, float(r.avg_fte))
        rows_hc += 1
        repo.upsert_actuals_role_billables(year, month, rid, float(r.billable_hrs))
        rows_billables += 1

    return ActualsImportResult(
        rows_written_headcount=rows_hc,
        rows_written_role_billables=rows_billables,
        total_hours_written=float(parsed.total_billable_hrs),
        skipped_titles=skipped,
    )
