"""SQLite schema definitions and connection helpers.

The database is a single file at data/utilization.db. We use SQLite
because it requires no external service and the dataset is small
(thousands of rows max). The schema is intentionally narrow: each
table maps to one logical concept and uses (year, month) as its
calendar coordinate so we never have to parse date strings in SQL.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

# Database file lives next to the app at data/utilization.db by default.
# In a hosted environment (e.g. Railway with a mounted volume) set the
# UTILIZATION_DB_PATH env var to point at a path inside the persistent
# volume, e.g. /data/utilization.db. The parent directory is created on
# first use.
def _resolve_db_path() -> Path:
    override = os.environ.get("UTILIZATION_DB_PATH")
    if override:
        return Path(override)
    return Path(__file__).resolve().parent.parent / "data" / "utilization.db"


DB_PATH = _resolve_db_path()
DB_DIR = DB_PATH.parent


# ---------------------------------------------------------------------------
# Connection management
# ---------------------------------------------------------------------------


def _ensure_dir() -> None:
    DB_DIR.mkdir(parents=True, exist_ok=True)


def get_connection() -> sqlite3.Connection:
    """Return a SQLite connection with row-factory and FK enforcement."""
    _ensure_dir()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def connect():
    """Context manager that commits on success, rolls back on error."""
    conn = get_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Schema DDL
# ---------------------------------------------------------------------------


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS roles (
    role_id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name                 TEXT NOT NULL UNIQUE,
    primary_pool         TEXT NOT NULL,
    primary_target_pct   REAL NOT NULL,
    secondary_pool       TEXT,
    secondary_target_pct REAL,
    secondary_share      REAL NOT NULL DEFAULT 0.0,
    display_order        INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL  -- JSON-encoded
);

CREATE TABLE IF NOT EXISTS budget_monthly_hours (
    year        INTEGER NOT NULL,
    month       INTEGER NOT NULL,
    total_hours REAL NOT NULL,
    PRIMARY KEY (year, month)
);

CREATE TABLE IF NOT EXISTS budget_headcount (
    year      INTEGER NOT NULL,
    month     INTEGER NOT NULL,
    role_id   INTEGER NOT NULL REFERENCES roles(role_id) ON DELETE CASCADE,
    headcount REAL NOT NULL,
    PRIMARY KEY (year, month, role_id)
);

CREATE TABLE IF NOT EXISTS actuals_monthly_hours (
    year        INTEGER NOT NULL,
    month       INTEGER NOT NULL,
    total_hours REAL NOT NULL,
    PRIMARY KEY (year, month)
);

CREATE TABLE IF NOT EXISTS actuals_headcount (
    year      INTEGER NOT NULL,
    month     INTEGER NOT NULL,
    role_id   INTEGER NOT NULL REFERENCES roles(role_id) ON DELETE CASCADE,
    headcount REAL NOT NULL,
    PRIMARY KEY (year, month, role_id)
);

-- Per-role billable hours captured from monthly actuals workbooks. Used
-- for derived analyses (auto-suggested pool billable splits, per-role
-- utilization drilldown, mix-shift charts). Optional -- the engine still
-- works if this table is empty.
CREATE TABLE IF NOT EXISTS actuals_role_billables (
    year           INTEGER NOT NULL,
    month          INTEGER NOT NULL,
    role_id        INTEGER NOT NULL REFERENCES roles(role_id) ON DELETE CASCADE,
    billable_hours REAL NOT NULL,
    PRIMARY KEY (year, month, role_id)
);

CREATE TABLE IF NOT EXISTS hires (
    hire_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    role_id      INTEGER NOT NULL REFERENCES roles(role_id) ON DELETE CASCADE,
    start_year   INTEGER NOT NULL,
    start_month  INTEGER NOT NULL,
    fte          REAL NOT NULL DEFAULT 1.0,
    name         TEXT,
    is_planned   INTEGER NOT NULL DEFAULT 1,
    notes        TEXT
);

CREATE TABLE IF NOT EXISTS departures (
    departure_id INTEGER PRIMARY KEY AUTOINCREMENT,
    role_id      INTEGER NOT NULL REFERENCES roles(role_id) ON DELETE CASCADE,
    end_year     INTEGER NOT NULL,
    end_month    INTEGER NOT NULL,
    fte          REAL NOT NULL DEFAULT 1.0,
    name         TEXT,
    notes        TEXT
);

CREATE TABLE IF NOT EXISTS promotions (
    promotion_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    from_role_id    INTEGER NOT NULL REFERENCES roles(role_id) ON DELETE CASCADE,
    to_role_id      INTEGER NOT NULL REFERENCES roles(role_id) ON DELETE CASCADE,
    effective_year  INTEGER NOT NULL,
    effective_month INTEGER NOT NULL,
    fte             REAL NOT NULL DEFAULT 1.0,
    name            TEXT,
    notes           TEXT
);

CREATE TABLE IF NOT EXISTS scenarios (
    scenario_id INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL UNIQUE,
    created_at  TEXT NOT NULL,
    payload     TEXT NOT NULL  -- JSON snapshot of overrides
);
"""


def init_schema() -> None:
    """Create all tables if they do not already exist."""
    with connect() as conn:
        conn.executescript(SCHEMA_SQL)


def is_empty() -> bool:
    """Return True if the roles table is empty (i.e. fresh DB needs seeding)."""
    with connect() as conn:
        row = conn.execute("SELECT COUNT(*) AS n FROM roles").fetchone()
        return row["n"] == 0


def reset_database() -> None:
    """Drop all tables and recreate. Used by 'Reset to Sample Data' in Settings."""
    if DB_PATH.exists():
        os.remove(DB_PATH)
    init_schema()
