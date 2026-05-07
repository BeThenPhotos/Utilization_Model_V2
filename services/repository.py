"""Thin CRUD layer over the SQLite tables.

Pages and the engine talk to this module rather than running raw SQL.
Functions return dicts or pandas DataFrames so they're directly
consumable by Streamlit components and the calculation engine.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

import pandas as pd

from db.schema import connect


# ---------------------------------------------------------------------------
# Roles
# ---------------------------------------------------------------------------


def list_roles() -> pd.DataFrame:
    with connect() as conn:
        df = pd.read_sql_query(
            """SELECT role_id, name, primary_pool, primary_target_pct,
                      secondary_pool, secondary_target_pct, secondary_share, display_order
               FROM roles ORDER BY display_order, name""",
            conn,
        )
    return df


def role_id_by_name() -> dict[str, int]:
    df = list_roles()
    return dict(zip(df["name"], df["role_id"]))


def update_role_targets(role_id: int, primary_pct: float,
                        secondary_pct: float | None) -> None:
    with connect() as conn:
        conn.execute(
            """UPDATE roles
               SET primary_target_pct = ?, secondary_target_pct = ?
               WHERE role_id = ?""",
            (primary_pct, secondary_pct, role_id),
        )


# ---------------------------------------------------------------------------
# Settings (key/value JSON)
# ---------------------------------------------------------------------------


def get_setting(key: str, default: Any = None) -> Any:
    with connect() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if row is None:
        return default
    return json.loads(row["value"])


def set_setting(key: str, value: Any) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
            (key, json.dumps(value)),
        )


def all_settings() -> dict[str, Any]:
    with connect() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    return {r["key"]: json.loads(r["value"]) for r in rows}


# ---------------------------------------------------------------------------
# Budget
# ---------------------------------------------------------------------------


def list_budget_hours() -> pd.DataFrame:
    with connect() as conn:
        return pd.read_sql_query(
            "SELECT year, month, total_hours FROM budget_monthly_hours ORDER BY year, month",
            conn,
        )


def upsert_budget_hours(year: int, month: int, total_hours: float) -> None:
    with connect() as conn:
        conn.execute(
            """INSERT INTO budget_monthly_hours (year, month, total_hours)
               VALUES (?, ?, ?)
               ON CONFLICT(year, month) DO UPDATE SET total_hours = excluded.total_hours""",
            (year, month, total_hours),
        )


def list_budget_headcount() -> pd.DataFrame:
    with connect() as conn:
        return pd.read_sql_query(
            """SELECT bh.year, bh.month, bh.role_id, r.name AS role_name, bh.headcount
               FROM budget_headcount bh JOIN roles r ON r.role_id = bh.role_id
               ORDER BY bh.year, bh.month, r.display_order""",
            conn,
        )


def upsert_budget_headcount(year: int, month: int, role_id: int,
                             headcount: float) -> None:
    with connect() as conn:
        conn.execute(
            """INSERT INTO budget_headcount (year, month, role_id, headcount)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(year, month, role_id) DO UPDATE SET headcount = excluded.headcount""",
            (year, month, role_id, headcount),
        )


def replace_all_budget_hours(rows: list[tuple[int, int, float]]) -> None:
    """Replace the entire budget_monthly_hours table with the given rows."""
    with connect() as conn:
        conn.execute("DELETE FROM budget_monthly_hours")
        conn.executemany(
            "INSERT INTO budget_monthly_hours (year, month, total_hours) VALUES (?, ?, ?)",
            rows,
        )


def replace_all_budget_headcount(rows: list[tuple[int, int, int, float]]) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM budget_headcount")
        conn.executemany(
            "INSERT INTO budget_headcount (year, month, role_id, headcount) VALUES (?, ?, ?, ?)",
            rows,
        )


# ---------------------------------------------------------------------------
# Actuals
# ---------------------------------------------------------------------------


def list_actuals_hours() -> pd.DataFrame:
    with connect() as conn:
        return pd.read_sql_query(
            "SELECT year, month, total_hours FROM actuals_monthly_hours ORDER BY year, month",
            conn,
        )


def upsert_actuals_hours(year: int, month: int, total_hours: float) -> None:
    with connect() as conn:
        conn.execute(
            """INSERT INTO actuals_monthly_hours (year, month, total_hours)
               VALUES (?, ?, ?)
               ON CONFLICT(year, month) DO UPDATE SET total_hours = excluded.total_hours""",
            (year, month, total_hours),
        )


def list_actuals_headcount() -> pd.DataFrame:
    with connect() as conn:
        return pd.read_sql_query(
            """SELECT ah.year, ah.month, ah.role_id, r.name AS role_name, ah.headcount
               FROM actuals_headcount ah JOIN roles r ON r.role_id = ah.role_id
               ORDER BY ah.year, ah.month, r.display_order""",
            conn,
        )


def upsert_actuals_headcount(year: int, month: int, role_id: int,
                              headcount: float) -> None:
    with connect() as conn:
        conn.execute(
            """INSERT INTO actuals_headcount (year, month, role_id, headcount)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(year, month, role_id) DO UPDATE SET headcount = excluded.headcount""",
            (year, month, role_id, headcount),
        )


def delete_actuals_for_month(year: int, month: int) -> None:
    with connect() as conn:
        conn.execute(
            "DELETE FROM actuals_monthly_hours WHERE year = ? AND month = ?",
            (year, month),
        )
        conn.execute(
            "DELETE FROM actuals_headcount WHERE year = ? AND month = ?",
            (year, month),
        )
        conn.execute(
            "DELETE FROM actuals_role_billables WHERE year = ? AND month = ?",
            (year, month),
        )


# ---------------------------------------------------------------------------
# Per-role billable hours (captured from monthly actuals workbooks)
# ---------------------------------------------------------------------------


def list_actuals_role_billables() -> pd.DataFrame:
    with connect() as conn:
        return pd.read_sql_query(
            """SELECT arb.year, arb.month, arb.role_id, r.name AS role_name,
                      arb.billable_hours
               FROM actuals_role_billables arb
                 JOIN roles r ON r.role_id = arb.role_id
               ORDER BY arb.year, arb.month, r.display_order""",
            conn,
        )


def upsert_actuals_role_billables(year: int, month: int, role_id: int,
                                    billable_hours: float) -> None:
    with connect() as conn:
        conn.execute(
            """INSERT INTO actuals_role_billables (year, month, role_id, billable_hours)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(year, month, role_id) DO UPDATE SET
                   billable_hours = excluded.billable_hours""",
            (year, month, role_id, billable_hours),
        )


def delete_actuals_role_billables_for_month(year: int, month: int) -> None:
    with connect() as conn:
        conn.execute(
            "DELETE FROM actuals_role_billables WHERE year = ? AND month = ?",
            (year, month),
        )


# ---------------------------------------------------------------------------
# Hires / Departures / Promotions
# ---------------------------------------------------------------------------


def list_hires() -> pd.DataFrame:
    with connect() as conn:
        return pd.read_sql_query(
            """SELECT h.hire_id, h.role_id, r.name AS role_name,
                      h.start_year, h.start_month, h.fte, h.name, h.is_planned, h.notes
               FROM hires h JOIN roles r ON r.role_id = h.role_id
               ORDER BY h.start_year, h.start_month""",
            conn,
        )


def add_hire(role_id: int, start_year: int, start_month: int, fte: float,
             name: str | None, is_planned: bool, notes: str | None) -> int:
    with connect() as conn:
        cur = conn.execute(
            """INSERT INTO hires (role_id, start_year, start_month, fte, name, is_planned, notes)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (role_id, start_year, start_month, fte, name, int(is_planned), notes),
        )
        return cur.lastrowid


def delete_hire(hire_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM hires WHERE hire_id = ?", (hire_id,))


def list_departures() -> pd.DataFrame:
    with connect() as conn:
        return pd.read_sql_query(
            """SELECT d.departure_id, d.role_id, r.name AS role_name,
                      d.end_year, d.end_month, d.fte, d.name, d.notes
               FROM departures d JOIN roles r ON r.role_id = d.role_id
               ORDER BY d.end_year, d.end_month""",
            conn,
        )


def add_departure(role_id: int, end_year: int, end_month: int, fte: float,
                  name: str | None, notes: str | None) -> int:
    with connect() as conn:
        cur = conn.execute(
            """INSERT INTO departures (role_id, end_year, end_month, fte, name, notes)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (role_id, end_year, end_month, fte, name, notes),
        )
        return cur.lastrowid


def delete_departure(departure_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM departures WHERE departure_id = ?", (departure_id,))


def list_promotions() -> pd.DataFrame:
    with connect() as conn:
        return pd.read_sql_query(
            """SELECT p.promotion_id,
                      p.from_role_id, fr.name AS from_role_name,
                      p.to_role_id,   tr.name AS to_role_name,
                      p.effective_year, p.effective_month, p.fte, p.name, p.notes
               FROM promotions p
                 JOIN roles fr ON fr.role_id = p.from_role_id
                 JOIN roles tr ON tr.role_id = p.to_role_id
               ORDER BY p.effective_year, p.effective_month""",
            conn,
        )


def add_promotion(from_role_id: int, to_role_id: int,
                  effective_year: int, effective_month: int, fte: float,
                  name: str | None, notes: str | None) -> int:
    with connect() as conn:
        cur = conn.execute(
            """INSERT INTO promotions
                 (from_role_id, to_role_id, effective_year, effective_month, fte, name, notes)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (from_role_id, to_role_id, effective_year, effective_month, fte, name, notes),
        )
        return cur.lastrowid


def delete_promotion(promotion_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM promotions WHERE promotion_id = ?", (promotion_id,))


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------


def list_scenarios() -> pd.DataFrame:
    with connect() as conn:
        return pd.read_sql_query(
            "SELECT scenario_id, name, created_at FROM scenarios ORDER BY created_at DESC",
            conn,
        )


def save_scenario(name: str, payload: dict) -> int:
    with connect() as conn:
        cur = conn.execute(
            """INSERT INTO scenarios (name, created_at, payload)
               VALUES (?, ?, ?)
               ON CONFLICT(name) DO UPDATE SET
                   created_at = excluded.created_at,
                   payload    = excluded.payload""",
            (name, datetime.utcnow().isoformat(timespec="seconds"), json.dumps(payload)),
        )
        return cur.lastrowid


def load_scenario(scenario_id: int) -> dict:
    with connect() as conn:
        row = conn.execute(
            "SELECT payload FROM scenarios WHERE scenario_id = ?", (scenario_id,)
        ).fetchone()
    return json.loads(row["payload"]) if row else {}


def delete_scenario(scenario_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM scenarios WHERE scenario_id = ?", (scenario_id,))
