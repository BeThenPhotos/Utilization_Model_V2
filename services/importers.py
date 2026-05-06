"""CSV / Excel importers for budget and actuals.

The expected formats are deliberately simple so the user can author them
in Excel by hand:

- Monthly billable hours: two columns ``year, month, total_hours``.
- Headcount by role:      ``year, month, role_name, headcount``.

For both, ``year`` and ``month`` are integers (month 1-12). Extra
columns are tolerated and ignored. Role names must match the role
``name`` field; mismatches are reported back to the caller rather
than silently dropped.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from typing import Iterable

import pandas as pd

from services import repository as repo


@dataclass
class ImportResult:
    rows_imported: int
    warnings: list[str]
    unknown_roles: list[str]


def _read_table(file) -> pd.DataFrame:
    """Read a CSV or XLSX into a DataFrame; column names lower-cased."""
    name = getattr(file, "name", "")
    if name.lower().endswith((".xlsx", ".xls", ".xlsm")):
        df = pd.read_excel(file, engine="openpyxl")
    else:
        if hasattr(file, "read"):
            data = file.read()
            if isinstance(data, bytes):
                data = data.decode("utf-8-sig")
            df = pd.read_csv(io.StringIO(data))
        else:
            df = pd.read_csv(file)
    df.columns = [str(c).strip().lower().replace(" ", "_") for c in df.columns]
    return df


def _require_columns(df: pd.DataFrame, required: Iterable[str], where: str) -> None:
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise ValueError(
            f"{where}: missing required column(s) {missing}. Found: {list(df.columns)}"
        )


# ---------------------------------------------------------------------------
# Monthly billable hours
# ---------------------------------------------------------------------------


def import_monthly_hours(file, *, kind: str) -> ImportResult:
    """kind is 'budget' or 'actuals' -- writes to the matching table."""
    if kind not in {"budget", "actuals"}:
        raise ValueError("kind must be 'budget' or 'actuals'")
    df = _read_table(file)
    _require_columns(df, ["year", "month", "total_hours"], "Monthly hours import")

    rows: list[tuple[int, int, float]] = []
    warnings: list[str] = []
    for idx, r in df.iterrows():
        try:
            y, m, h = int(r["year"]), int(r["month"]), float(r["total_hours"])
        except (TypeError, ValueError) as exc:
            warnings.append(f"Row {idx + 2}: skipped ({exc})")
            continue
        if not (1 <= m <= 12):
            warnings.append(f"Row {idx + 2}: month={m} not in 1..12, skipped")
            continue
        rows.append((y, m, h))

    if kind == "budget":
        for y, m, h in rows:
            repo.upsert_budget_hours(y, m, h)
    else:
        for y, m, h in rows:
            repo.upsert_actuals_hours(y, m, h)

    return ImportResult(rows_imported=len(rows), warnings=warnings, unknown_roles=[])


# ---------------------------------------------------------------------------
# Per-role headcount
# ---------------------------------------------------------------------------


def import_headcount(file, *, kind: str) -> ImportResult:
    if kind not in {"budget", "actuals"}:
        raise ValueError("kind must be 'budget' or 'actuals'")
    df = _read_table(file)
    _require_columns(df, ["year", "month", "role_name", "headcount"], "Headcount import")

    role_lookup = {k.strip().lower(): v for k, v in repo.role_id_by_name().items()}
    rows: list[tuple[int, int, int, float]] = []
    warnings: list[str] = []
    unknown: set[str] = set()

    for idx, r in df.iterrows():
        try:
            y, m = int(r["year"]), int(r["month"])
            hc = float(r["headcount"])
            role_name = str(r["role_name"]).strip()
        except (TypeError, ValueError) as exc:
            warnings.append(f"Row {idx + 2}: skipped ({exc})")
            continue
        if not (1 <= m <= 12):
            warnings.append(f"Row {idx + 2}: month={m} not in 1..12, skipped")
            continue
        rid = role_lookup.get(role_name.lower())
        if rid is None:
            unknown.add(role_name)
            warnings.append(f"Row {idx + 2}: unknown role '{role_name}', skipped")
            continue
        rows.append((y, m, int(rid), hc))

    if kind == "budget":
        for y, m, rid, hc in rows:
            repo.upsert_budget_headcount(y, m, rid, hc)
    else:
        for y, m, rid, hc in rows:
            repo.upsert_actuals_headcount(y, m, rid, hc)

    return ImportResult(
        rows_imported=len(rows),
        warnings=warnings,
        unknown_roles=sorted(unknown),
    )


# ---------------------------------------------------------------------------
# Export helpers (used to provide downloadable templates)
# ---------------------------------------------------------------------------


def export_monthly_hours_template() -> bytes:
    df = pd.DataFrame({"year": [2026, 2026, 2026], "month": [1, 2, 3],
                       "total_hours": [3300.0, 3500.0, 3800.0]})
    return df.to_csv(index=False).encode()


def export_headcount_template() -> bytes:
    df = pd.DataFrame({
        "year": [2026, 2026, 2026, 2026],
        "month": [1, 1, 1, 1],
        "role_name": [
            "Project Manager",
            "Senior Project Technologist",
            "Project Technologist",
            "AutoCAD Tech",
        ],
        "headcount": [3.0, 3.0, 8.0, 1.0],
    })
    return df.to_csv(index=False).encode()
