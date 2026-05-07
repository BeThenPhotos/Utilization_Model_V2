"""Sample-data seeding.

Runs once on first launch (when the roles table is empty). Two paths:

1. If ``samples/*.xlsx`` is present, the seeder parses it via
   ``services.personnel_importer`` and uses it as the initial budget.
   Roles + settings are written, then the workbook is applied. Used
   for local dev with real data.
2. Otherwise the seeder falls back to a fictional ~41-FTE team with
   12 months of synthetic budget and four months of synthetic actuals
   that include enough variance to exercise every feature out of the
   box: rolling demand factor (active after 3 completed actuals
   months), suggested pool billable splits (per-role billable hours
   captured), and auto carry-forward (one role's April actuals
   diverges from budget so the toggle has something visible to do).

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


# Baseline monthly headcount per role. Constant across all months;
# events (hires/departures/promotions) are layered on top by the engine.
# Total: 41 FTE -- realistic mid-size engineering consulting team.
SEED_BASELINE_HEADCOUNT: dict[str, float] = {
    "Director":                    1.0,
    "Operations Manager":          2.0,
    "Senior Client Manager":       1.0,
    "Team Leader":                 3.0,
    "Senior Project Manager":      3.0,
    "Project Manager":             5.0,
    "Project Coordinator":         7.0,
    "Senior Project Technologist": 2.0,
    "Project Technologist":       12.0,
    "AutoCAD Tech":                2.0,
    "Admin / Support":             3.0,
}
# Total = 41 FTE

# Monthly billable budget with mild seasonality (winter dip, late-spring
# and summer peak). Roughly comparable to what a 41-FTE team of this
# composition would target.
SEED_BUDGET_BILLABLES: list[float] = [
    4000, 3900, 4100,   # Jan-Mar  (slow start of year)
    4200, 4400, 4600,   # Apr-Jun  (ramping into busy season)
    4800, 4700, 4500,   # Jul-Sep  (peak)
    4300, 4000, 3500,   # Oct-Dec  (winding down, Dec dip)
]

# Four months of actuals (Jan-Apr) consistently above budget so the
# rolling 3-month demand factor activates with a visible value (~1.05x).
SEED_ACTUALS_BILLABLES: list[tuple[int, float]] = [
    (1, 4138),  # Jan: ~+3.5% over budget
    (2, 4027),  # Feb: ~+3.3%
    (3, 4347),  # Mar: ~+6.0%
    (4, 4492),  # Apr: ~+6.9%
]
# Demand factor (last 3 months: Feb/Mar/Apr) =
#   mean(4027/3900, 4347/4100, 4492/4200) = ~1.054x

# Mid-year hires / arrivals -- spread across the year so the headcount
# chart shows movement and the hiring-signal panel has something to
# point at.
SEED_HIRES: list[tuple[str, int, float, str, bool, str]] = [
    # (role_name, start_month, fte, name, is_planned, notes)
    ("Project Coordinator",  2, 1.0, "Planned PC arrival",       True,
     "Seasonal capacity for spring fieldwork"),
    ("Project Technologist", 4, 1.0, "Planned Project Tech",     True,
     "Backfill for projected workload growth"),
    ("Team Leader",          5, 1.0, "Internal transfer",        False,
     "Existing employee transitioning to team-lead role"),
    ("Project Manager",      7, 1.0, "Planned PM hire",          True,
     "Mid-year capacity for new client engagements"),
]

# Per-month per-role headcount overrides for actuals. Most months mirror
# the baseline + planned events, but April includes an unplanned extra
# Project Technologist -- this divergence is what makes the auto
# carry-forward toggle produce a visible different result. Without an
# override entry, the actuals headcount for that month/role is computed
# from baseline + active events.
SEED_ACTUALS_HEADCOUNT_OVERRIDES: dict[int, dict[str, float]] = {
    4: {
        "Project Technologist": 14.0,   # baseline 12 + planned hire 1 + 1 unplanned
    },
}

# Per-role per-month billable hours captured in actuals_role_billables.
# Drives the "Suggested pool billable split" feature on the Settings page.
# Values chosen so the suggested split lands near Field 52% / PM 30% /
# Mgmt 9% / Support 9% -- noticeably different from the default split
# (Field 55 / PM 20 / Mgmt 10 / Support 15) so the suggestion is useful.
SEED_ACTUALS_ROLE_BILLABLES: dict[int, dict[str, float]] = {
    1: {  # January
        "Director":                    26,
        "Operations Manager":         175,
        "Senior Client Manager":       28,
        "Team Leader":                285,
        "Senior Project Manager":     290,
        "Project Manager":            380,
        "Project Coordinator":        770,
        "Senior Project Technologist":280,
        "Project Technologist":      1450,
        "AutoCAD Tech":               210,
        "Admin / Support":            175,
    },
    2: {  # February
        "Director":                    24,
        "Operations Manager":         170,
        "Senior Client Manager":       26,
        "Team Leader":                275,
        "Senior Project Manager":     280,
        "Project Manager":            370,
        "Project Coordinator":        830,   # Feb PC hire active
        "Senior Project Technologist":272,
        "Project Technologist":      1395,
        "AutoCAD Tech":               205,
        "Admin / Support":            170,
    },
    3: {  # March
        "Director":                    32,
        "Operations Manager":         190,
        "Senior Client Manager":       34,
        "Team Leader":                305,
        "Senior Project Manager":     310,
        "Project Manager":            400,
        "Project Coordinator":        890,
        "Senior Project Technologist":292,
        "Project Technologist":      1500,
        "AutoCAD Tech":               220,
        "Admin / Support":            185,
    },
    4: {  # April
        "Director":                    34,
        "Operations Manager":         200,
        "Senior Client Manager":       36,
        "Team Leader":                320,
        "Senior Project Manager":     320,
        "Project Manager":            420,
        "Project Coordinator":        920,
        "Senior Project Technologist":300,
        "Project Technologist":      1620,   # Apr 14 techs (12 + planned hire + unplanned)
        "AutoCAD Tech":               230,
        "Admin / Support":            195,
    },
}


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
    """Constant baseline headcount per role for every month + monthly totals."""
    year = _DEFAULT_HORIZON_YEAR
    for month_idx, hours in enumerate(SEED_BUDGET_BILLABLES, start=1):
        conn.execute(
            "INSERT INTO budget_monthly_hours (year, month, total_hours) VALUES (?, ?, ?)",
            (year, month_idx, float(hours)),
        )
        for role_name, hc in SEED_BASELINE_HEADCOUNT.items():
            conn.execute(
                """
                INSERT INTO budget_headcount (year, month, role_id, headcount)
                VALUES (?, ?, ?, ?)
                """,
                (year, month_idx, name_to_id[role_name], float(hc)),
            )


def _expected_headcount_for_month(month_idx: int) -> dict[str, float]:
    """Compute the cumulative headcount expected for an actuals month,
    starting from the baseline and applying any hires that have started by
    that month. Used to populate actuals_headcount so the engine sees a
    consistent picture (apart from the deliberate April override).
    """
    hc = dict(SEED_BASELINE_HEADCOUNT)
    for role_name, start_month, fte, _name, _planned, _notes in SEED_HIRES:
        if month_idx >= start_month:
            hc[role_name] = hc.get(role_name, 0.0) + float(fte)
    return hc


def seed_actuals(conn, name_to_id: dict[str, int]) -> None:
    """Four months of actuals with per-role billables and one Apr divergence."""
    year = _DEFAULT_HORIZON_YEAR
    for month_idx, hours in SEED_ACTUALS_BILLABLES:
        # Monthly total billable hours
        conn.execute(
            "INSERT INTO actuals_monthly_hours (year, month, total_hours) VALUES (?, ?, ?)",
            (year, month_idx, float(hours)),
        )
        # Per-role headcount: cumulative from baseline + hires that have
        # started by this month, then apply any explicit override.
        hc_for_month = _expected_headcount_for_month(month_idx)
        for role_name, override in SEED_ACTUALS_HEADCOUNT_OVERRIDES.get(month_idx, {}).items():
            hc_for_month[role_name] = float(override)
        for role_name, hc in hc_for_month.items():
            conn.execute(
                """
                INSERT INTO actuals_headcount (year, month, role_id, headcount)
                VALUES (?, ?, ?, ?)
                """,
                (year, month_idx, name_to_id[role_name], float(hc)),
            )
        # Per-role billable hours (drives the Suggested pool split feature)
        for role_name, billable in SEED_ACTUALS_ROLE_BILLABLES[month_idx].items():
            conn.execute(
                """
                INSERT INTO actuals_role_billables (year, month, role_id, billable_hours)
                VALUES (?, ?, ?, ?)
                """,
                (year, month_idx, name_to_id[role_name], float(billable)),
            )


def seed_planned_hires(conn, name_to_id: dict[str, int]) -> None:
    """Mid-year hires / arrivals defined by SEED_HIRES."""
    year = _DEFAULT_HORIZON_YEAR
    for role_name, start_month, fte, name, is_planned, notes in SEED_HIRES:
        conn.execute(
            """INSERT INTO hires (role_id, start_year, start_month, fte, name, is_planned, notes)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (name_to_id[role_name], year, start_month, float(fte), name,
             1 if is_planned else 0, notes),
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
