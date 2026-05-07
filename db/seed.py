"""Sample-data seeding.

Runs once on first launch (when the roles table is empty). Two paths:

1. If ``samples/GTA HAZ 2026 Staff Budget Utilization.xlsx`` (or any
   ``.xlsx`` in ``samples/``) is present, the seeder parses it via
   ``services.personnel_importer`` and uses it as the initial budget.
   Roles + settings are written, then the workbook is applied.
2. Otherwise the seeder falls back to a fictional ~25-FTE team with
   12 months of synthetic budget and two months of synthetic actuals.

Either way the dashboard renders meaningfully on first open.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from db.schema import connect, init_schema, is_empty


# Pool name constants -- must match what the engine and UI expect.
POOL_MGMT = "Management"
POOL_PM = "Project Management"
POOL_FIELD = "Field Staff"
POOL_SUPPORT = "Support"

# Pool display order for the dashboard (left -> right in each cluster),
# matching the user's hand-drawn sketch.
POOL_ORDER = [POOL_SUPPORT, POOL_FIELD, POOL_PM, POOL_MGMT]

# Target horizon defaults (12 months starting Jan of the current year).
_DEFAULT_HORIZON_YEAR = date.today().year


# ---------------------------------------------------------------------------
# Role definitions (order matters: drives display_order)
# ---------------------------------------------------------------------------

# (name, primary_pool, primary_pct, secondary_pool, secondary_pct, secondary_share)
ROLES: list[tuple[str, str, float, str | None, float | None, float]] = [
    ("Director",                     POOL_MGMT,    0.25, None,        None, 0.0),
    ("Operations Manager",           POOL_MGMT,    0.45, None,        None, 0.0),
    ("Senior Client Manager",        POOL_MGMT,    0.25, None,        None, 0.0),
    ("Team Leader",                  POOL_MGMT,    0.50, POOL_PM,     0.70, 0.5),
    ("Senior Project Manager",       POOL_PM,      0.65, None,        None, 0.0),
    ("Project Manager",              POOL_PM,      0.70, None,        None, 0.0),
    ("Project Coordinator",          POOL_PM,      0.75, POOL_FIELD,  0.80, 0.5),
    ("Senior Project Technologist",  POOL_FIELD,   0.80, None,        None, 0.0),
    ("Project Technologist",         POOL_FIELD,   0.80, None,        None, 0.0),
    ("AutoCAD Tech",                 POOL_SUPPORT, 0.80, None,        None, 0.0),
    ("Admin / Support",              POOL_SUPPORT, 0.20, None,        None, 0.0),
]


# Sample monthly headcount per role for the seed year. ~25 FTE total.
SEED_HEADCOUNT: dict[str, float] = {
    "Director":                    1.0,
    "Operations Manager":          1.0,
    "Team Leader":                 2.0,
    "Senior Project Manager":      2.0,
    "Project Manager":             3.0,
    "Project Coordinator":         2.0,
    "Senior Project Technologist": 3.0,
    "Project Technologist":        8.0,
    "AutoCAD Tech":                1.0,
    "Admin / Support":             2.0,
}

# Mild seasonality for monthly billable budget. Dec dips, Jul-Sep peak.
SEED_BUDGET_BILLABLES: list[float] = [
    3300, 3500, 3800,   # Jan-Mar
    4000, 4200, 4300,   # Apr-Jun
    4400, 4350, 4200,   # Jul-Sep
    3900, 3600, 3100,   # Oct-Dec
]

# Two months of actuals (slightly above budget, to make the demand
# factor non-trivial once the third month lands).
SEED_ACTUALS_BILLABLES: list[tuple[int, float]] = [
    (1, 3450),  # Jan: ~+4.5%
    (2, 3680),  # Feb: ~+5.1%
]


# Default settings written on first run.
DEFAULT_SETTINGS: dict[str, object] = {
    "billable_split": {
        # Must sum to exactly 1.0 (hard-validated in the Settings page).
        POOL_FIELD: 0.55,
        POOL_PM:    0.20,
        POOL_MGMT:  0.10,
        POOL_SUPPORT: 0.15,
    },
    "ramp_curve": [0.40, 0.70, 0.90, 1.00],
    "std_hrs_per_week": 37.5,
    "over_target_threshold": 1.10,
    "near_target_band": 0.05,
    "horizon_start_year":  _DEFAULT_HORIZON_YEAR,
    "horizon_start_month": 1,
    "horizon_months":      12,
    # When True, forecast months use the latest completed month's actuals
    # headcount per role as the baseline (instead of budget headcount).
    # Hires/departures/promotions whose effective date falls on or before
    # the latest actuals month are skipped to avoid double-counting --
    # they're already absorbed into the actuals number.
    "auto_carry_forward_actuals": False,
}


# ---------------------------------------------------------------------------
# Seeding
# ---------------------------------------------------------------------------


def seed_roles(conn) -> dict[str, int]:
    """Insert role rows. Returns name -> role_id mapping."""
    name_to_id: dict[str, int] = {}
    for order, (name, p_pool, p_pct, s_pool, s_pct, s_share) in enumerate(ROLES, start=1):
        cur = conn.execute(
            """
            INSERT INTO roles
                (name, primary_pool, primary_target_pct,
                 secondary_pool, secondary_target_pct, secondary_share, display_order)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (name, p_pool, p_pct, s_pool, s_pct, s_share, order),
        )
        name_to_id[name] = cur.lastrowid
    return name_to_id


def seed_settings(conn) -> None:
    for key, value in DEFAULT_SETTINGS.items():
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
            (key, json.dumps(value)),
        )


def seed_budget(conn, name_to_id: dict[str, int]) -> None:
    year = _DEFAULT_HORIZON_YEAR
    for month_idx, hours in enumerate(SEED_BUDGET_BILLABLES, start=1):
        conn.execute(
            "INSERT INTO budget_monthly_hours (year, month, total_hours) VALUES (?, ?, ?)",
            (year, month_idx, float(hours)),
        )
        for role_name, hc in SEED_HEADCOUNT.items():
            conn.execute(
                """
                INSERT INTO budget_headcount (year, month, role_id, headcount)
                VALUES (?, ?, ?, ?)
                """,
                (year, month_idx, name_to_id[role_name], float(hc)),
            )


def seed_actuals(conn, name_to_id: dict[str, int]) -> None:
    year = _DEFAULT_HORIZON_YEAR
    for month_idx, hours in SEED_ACTUALS_BILLABLES:
        conn.execute(
            "INSERT INTO actuals_monthly_hours (year, month, total_hours) VALUES (?, ?, ?)",
            (year, month_idx, float(hours)),
        )
        # Actuals headcount = budget headcount for these months (no surprises).
        for role_name, hc in SEED_HEADCOUNT.items():
            conn.execute(
                """
                INSERT INTO actuals_headcount (year, month, role_id, headcount)
                VALUES (?, ?, ?, ?)
                """,
                (year, month_idx, name_to_id[role_name], float(hc)),
            )


def seed_planned_hires(conn, name_to_id: dict[str, int]) -> None:
    """Two planned hires mid-year so the ramp curve has something to chew on."""
    year = _DEFAULT_HORIZON_YEAR
    conn.execute(
        """INSERT INTO hires (role_id, start_year, start_month, fte, name, is_planned, notes)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (name_to_id["Project Technologist"], year, 4, 1.0, "Planned Project Tech", 1,
         "Seasonal capacity"),
    )
    conn.execute(
        """INSERT INTO hires (role_id, start_year, start_month, fte, name, is_planned, notes)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (name_to_id["Project Manager"], year, 7, 1.0, "Planned PM", 1,
         "Backfill for projected workload growth"),
    )


def _find_sample_workbook() -> Path | None:
    """Look for any .xlsx file in the project's samples/ folder."""
    samples = Path(__file__).resolve().parent.parent / "samples"
    if not samples.exists():
        return None
    candidates = sorted(samples.glob("*.xlsx"))
    return candidates[0] if candidates else None


def _seed_from_workbook(workbook_path: Path) -> str:
    """Roles + settings + workbook import. Returns the path used (for logging)."""
    # Local import to avoid a circular dep at module load time
    from services.personnel_importer import apply_import, parse_workbook, suggest_mappings

    with connect() as conn:
        seed_roles(conn)
        seed_settings(conn)
    parsed = parse_workbook(str(workbook_path))
    mappings = suggest_mappings(parsed)
    # If the detected horizon year differs from the workbook year, sync it
    if parsed.year:
        from services import repository as repo
        repo.set_setting("horizon_start_year", parsed.year)
        repo.set_setting("horizon_start_month", 1)
        repo.set_setting("horizon_months", 12)
    apply_import(parsed, mappings)
    return str(workbook_path)


def _seed_fictional() -> None:
    """Original synthetic seed -- used when no sample workbook is present."""
    with connect() as conn:
        name_to_id = seed_roles(conn)
        seed_settings(conn)
        seed_budget(conn, name_to_id)
        seed_actuals(conn, name_to_id)
        seed_planned_hires(conn, name_to_id)


def seed_if_empty() -> bool:
    """Initialize schema and seed sample data if the DB is fresh.

    Returns True if seeding ran, False if DB already contained data.
    """
    init_schema()
    if not is_empty():
        return False
    workbook = _find_sample_workbook()
    if workbook is not None:
        _seed_from_workbook(workbook)
    else:
        _seed_fictional()
    return True


if __name__ == "__main__":
    seeded = seed_if_empty()
    print("Seeded sample data." if seeded else "Database already populated; skipped seeding.")
