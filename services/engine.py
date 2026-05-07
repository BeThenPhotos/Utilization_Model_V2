"""Core utilization calculation engine.

The engine returns a long-form pandas DataFrame indexed by
(year, month, pool). Pages render directly from this frame; no UI
logic lives here.

Mental model
------------
Every month has:

* an *effective headcount* per role (budget + hires - departures + promotions
  for forecast months; actuals_headcount as-is for completed months)
* an *effective billable capacity* per pool (effective HC summed into pools
  using each role's primary/secondary share, multiplied by std weekly hours
  and weeks-in-month, then attenuated by the ramp curve for any FTE that is
  still in its hire- or promotion-ramp window)
* a *pool target %* (headcount-weighted average of role targets)
* an *allocated billables* per pool (total monthly billable workload --
  actuals if present, else budget * demand_factor -- split across pools using
  the configurable billable_split)
* a *utilization* = allocated / available

Headcount and capacity are intentionally separated so a hover tooltip can
show "headcount = 11" while the math knows that one of those eleven people
is only 40% productive this month.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional

import pandas as pd

from services import repository as repo
from services.dates import (
    YearMonth,
    current_year_month,
    horizon,
    is_completed_month,
    weeks_in_month,
)


# Pool order is fixed everywhere in the app to match the user's sketch
# (left -> right within each monthly cluster).
POOL_ORDER = ["Support", "Field Staff", "Project Management", "Management"]


# ---------------------------------------------------------------------------
# Overrides container (used by the What-If simulator)
# ---------------------------------------------------------------------------


@dataclass
class Overrides:
    """Transient adjustments applied on top of the persisted DB state.

    The What-If page mutates an instance of this in session state and passes
    it into compute_utilization. None of the fields touch the database.
    """

    # (year, month) -> billable hours override
    billable_hours: dict[tuple[int, int], float] | None = None
    # (year, month, role_id) -> headcount override
    headcount: dict[tuple[int, int, int], float] | None = None
    # extra hires (same shape as repository.add_hire input)
    extra_hires: list[dict] | None = None
    # role_ids removed from the hires/departures/promotions tables for this run
    excluded_hire_ids: set[int] | None = None
    excluded_departure_ids: set[int] | None = None
    excluded_promotion_ids: set[int] | None = None

    def to_dict(self) -> dict:
        return {
            "billable_hours": {f"{y}-{m}": v for (y, m), v in (self.billable_hours or {}).items()},
            "headcount": {
                f"{y}-{m}-{r}": v for (y, m, r), v in (self.headcount or {}).items()
            },
            "extra_hires": self.extra_hires or [],
            "excluded_hire_ids": list(self.excluded_hire_ids or []),
            "excluded_departure_ids": list(self.excluded_departure_ids or []),
            "excluded_promotion_ids": list(self.excluded_promotion_ids or []),
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Overrides":
        def _split3(s: str) -> tuple[int, int, int]:
            y, m, r = s.split("-")
            return int(y), int(m), int(r)

        def _split2(s: str) -> tuple[int, int]:
            y, m = s.split("-")
            return int(y), int(m)

        return cls(
            billable_hours={_split2(k): v for k, v in (d.get("billable_hours") or {}).items()},
            headcount={_split3(k): v for k, v in (d.get("headcount") or {}).items()},
            extra_hires=list(d.get("extra_hires") or []),
            excluded_hire_ids=set(d.get("excluded_hire_ids") or []),
            excluded_departure_ids=set(d.get("excluded_departure_ids") or []),
            excluded_promotion_ids=set(d.get("excluded_promotion_ids") or []),
        )


# ---------------------------------------------------------------------------
# Pool membership math
# ---------------------------------------------------------------------------


def role_pool_shares(role_row: pd.Series) -> list[tuple[str, float, float]]:
    """Return [(pool, share, target_pct), ...] for a role.

    A regular role has one entry with share=1.0. Team Leader and Project
    Coordinator have two entries summing to 1.0.
    """
    shares: list[tuple[str, float, float]] = []
    primary_share = 1.0 - float(role_row["secondary_share"] or 0.0)
    if primary_share > 0:
        shares.append((
            role_row["primary_pool"],
            primary_share,
            float(role_row["primary_target_pct"]),
        ))
    if role_row["secondary_share"] and role_row["secondary_pool"]:
        shares.append((
            role_row["secondary_pool"],
            float(role_row["secondary_share"]),
            float(role_row["secondary_target_pct"] or 0.0),
        ))
    return shares


def aggregate_to_pools(
    headcount_by_role_id: dict[int, float],
    productive_by_role_id: dict[int, float],
    roles_df: pd.DataFrame,
) -> tuple[dict[str, float], dict[str, float], dict[str, float]]:
    """Aggregate role-level headcount to pool-level metrics.

    Returns three dicts keyed by pool:
        - displayed_headcount: full FTE (for hover tooltips and KPI cards)
        - productive_fte: ramp-attenuated FTE (drives available capacity)
        - target_pct: headcount-weighted target %
    """
    displayed: dict[str, float] = {p: 0.0 for p in POOL_ORDER}
    productive: dict[str, float] = {p: 0.0 for p in POOL_ORDER}
    target_num: dict[str, float] = {p: 0.0 for p in POOL_ORDER}
    target_den: dict[str, float] = {p: 0.0 for p in POOL_ORDER}

    role_index = roles_df.set_index("role_id")
    for role_id, hc in headcount_by_role_id.items():
        if hc <= 0 or role_id not in role_index.index:
            continue
        role_row = role_index.loc[role_id]
        prod_hc = productive_by_role_id.get(role_id, hc)
        for pool, share, target in role_pool_shares(role_row):
            if pool not in displayed:
                continue
            displayed[pool] += hc * share
            productive[pool] += prod_hc * share
            target_num[pool] += hc * share * target
            target_den[pool] += hc * share

    target_pct = {
        p: (target_num[p] / target_den[p] if target_den[p] > 0 else 0.0)
        for p in POOL_ORDER
    }
    return displayed, productive, target_pct


# ---------------------------------------------------------------------------
# Headcount resolution (budget + events) for a single month
# ---------------------------------------------------------------------------


def _hire_active(hire_row: pd.Series, ym: YearMonth) -> bool:
    start = YearMonth(int(hire_row["start_year"]), int(hire_row["start_month"]))
    return start <= ym


def _departure_active(dep_row: pd.Series, ym: YearMonth) -> bool:
    end = YearMonth(int(dep_row["end_year"]), int(dep_row["end_month"]))
    # FTE is removed starting the month AFTER end_month
    return end < ym


def _promotion_active(promo_row: pd.Series, ym: YearMonth) -> bool:
    eff = YearMonth(int(promo_row["effective_year"]), int(promo_row["effective_month"]))
    return eff <= ym


def _months_since(start: YearMonth, ym: YearMonth) -> int:
    """Returns 0 for the month that equals start, 1 for the next month, etc."""
    return (ym.year - start.year) * 12 + (ym.month - start.month)


def _ramp_pct(months_since: int, ramp_curve: list[float]) -> float:
    """Look up the ramp factor. Past the curve length, returns 1.0."""
    if months_since < 0:
        return 0.0
    if months_since >= len(ramp_curve):
        return 1.0
    return float(ramp_curve[months_since])


# ---------------------------------------------------------------------------
# Demand factor
# ---------------------------------------------------------------------------


def compute_demand_factor(
    actuals_hours: pd.DataFrame,
    budget_hours: pd.DataFrame,
    today: YearMonth | None = None,
) -> tuple[float, int]:
    """Rolling 3-month average of actual_hours / budget_hours.

    Returns (factor, n_months_used). Factor is 1.0 until at least 3 completed
    months of actuals exist with matching budgets.
    """
    today = today or current_year_month()
    if actuals_hours.empty or budget_hours.empty:
        return 1.0, 0

    a = actuals_hours.copy()
    a = a[a.apply(lambda r: is_completed_month(YearMonth(int(r["year"]), int(r["month"])),
                                                today), axis=1)]
    if len(a) < 3:
        return 1.0, len(a)

    merged = a.merge(budget_hours, on=["year", "month"], suffixes=("_actual", "_budget"))
    merged = merged.sort_values(["year", "month"]).tail(3)
    if merged.empty or (merged["total_hours_budget"] <= 0).any():
        return 1.0, 0
    ratio = (merged["total_hours_actual"] / merged["total_hours_budget"]).mean()
    return float(ratio), len(merged)


# ---------------------------------------------------------------------------
# Carry-forward of actuals into the forecast baseline
# ---------------------------------------------------------------------------


def compute_carry_forward_state(
    actuals_hc: pd.DataFrame,
    today: YearMonth | None = None,
) -> tuple[YearMonth | None, dict[int, float]]:
    """Used when the auto-carry-forward setting is enabled.

    Finds the most recent completed month that has any actuals headcount
    rows. Returns:
        (latest_period, {role_id: headcount_at_latest_period})

    For every role that has at least one actuals headcount row in a
    completed month, the dict carries the value from the latest such
    period. Roles with no actuals are absent from the dict (callers
    should fall back to budget for them).

    Returns (None, {}) if there is no actuals data at all.
    """
    today = today or current_year_month()
    if actuals_hc is None or actuals_hc.empty:
        return None, {}

    completed = actuals_hc[actuals_hc.apply(
        lambda r: is_completed_month(YearMonth(int(r["year"]), int(r["month"])), today),
        axis=1,
    )]
    if completed.empty:
        return None, {}

    latest_y = int(completed["year"].max())
    latest_m = int(completed[completed["year"] == latest_y]["month"].max())
    latest_period = YearMonth(latest_y, latest_m)

    # For every role, take its latest completed-month value (which may be
    # earlier than latest_period if that role has stopped being reported).
    per_role: dict[int, float] = {}
    for rid, group in completed.groupby("role_id"):
        last = group.sort_values(["year", "month"]).iloc[-1]
        per_role[int(rid)] = float(last["headcount"])

    return latest_period, per_role


# ---------------------------------------------------------------------------
# Effective headcount per (month, role)
# ---------------------------------------------------------------------------


def effective_headcount_by_role(
    ym: YearMonth,
    *,
    budget_hc: pd.DataFrame,
    actuals_hc: pd.DataFrame,
    hires: pd.DataFrame,
    departures: pd.DataFrame,
    promotions: pd.DataFrame,
    overrides: Overrides | None = None,
    today: YearMonth | None = None,
    carry_forward: bool = False,
    carry_forward_state: tuple[YearMonth | None, dict[int, float]] | None = None,
) -> tuple[dict[int, float], dict[int, float], str]:
    """Resolve headcount per role for a given month.

    Returns (headcount_by_role_id, productive_fte_by_role_id, source) where
    source is one of {actual, budget, forecast}. Productive FTE differs from
    headcount only for FTE that is currently in its hire- or promotion-ramp
    window.

    When ``carry_forward`` is True and ``carry_forward_state`` is provided,
    forecast months use the latest-completed-month actuals headcount per
    role as the baseline (instead of budget_headcount), and any persisted
    hire/departure/promotion whose effective date falls on or before the
    latest actuals month is skipped (it's already absorbed into actuals).
    """
    today = today or current_year_month()
    overrides = overrides or Overrides()

    # Look up the ramp curve once
    ramp_curve = repo.get_setting("ramp_curve", [0.40, 0.70, 0.90, 1.00])

    latest_actuals_period: YearMonth | None = None
    latest_actuals_per_role: dict[int, float] = {}
    if carry_forward and carry_forward_state is not None:
        latest_actuals_period, latest_actuals_per_role = carry_forward_state

    headcount: dict[int, float] = {}
    productive: dict[int, float] = {}

    # --- Step 1: baseline from actuals (completed months) or budget (else) ---
    has_actuals_for_month = (
        not actuals_hc.empty
        and ((actuals_hc["year"] == ym.year) & (actuals_hc["month"] == ym.month)).any()
    )

    if is_completed_month(ym, today) and has_actuals_for_month:
        rows = actuals_hc[(actuals_hc["year"] == ym.year)
                          & (actuals_hc["month"] == ym.month)]
        for _, r in rows.iterrows():
            rid = int(r["role_id"])
            headcount[rid] = headcount.get(rid, 0.0) + float(r["headcount"])
        source = "actual"
        # Apply overrides on top
        for (oy, om, rid), hc in (overrides.headcount or {}).items():
            if oy == ym.year and om == ym.month:
                headcount[int(rid)] = float(hc)
        # Productive == headcount for actuals (no ramp drag for past months)
        productive = dict(headcount)
        return headcount, productive, source

    # --- Step 2: forecast baseline ---
    # Either latest actuals (if carry-forward is on and we have actuals),
    # or budget for this month (default behaviour).
    if carry_forward and latest_actuals_per_role:
        # Use the latest completed-month actuals as baseline for every role
        # that has actuals; fall back to this month's budget for roles that
        # have no actuals (e.g. roles omitted from the timesheet export).
        for rid, hc in latest_actuals_per_role.items():
            headcount[rid] = headcount.get(rid, 0.0) + hc
        rows = budget_hc[(budget_hc["year"] == ym.year)
                         & (budget_hc["month"] == ym.month)]
        for _, r in rows.iterrows():
            rid = int(r["role_id"])
            if rid not in latest_actuals_per_role:
                headcount[rid] = headcount.get(rid, 0.0) + float(r["headcount"])
    else:
        rows = budget_hc[(budget_hc["year"] == ym.year)
                         & (budget_hc["month"] == ym.month)]
        for _, r in rows.iterrows():
            rid = int(r["role_id"])
            headcount[rid] = headcount.get(rid, 0.0) + float(r["headcount"])

    # --- Step 3: apply persisted hires / departures / promotions ---
    excluded_hires = overrides.excluded_hire_ids or set()
    excluded_deps = overrides.excluded_departure_ids or set()
    excluded_promos = overrides.excluded_promotion_ids or set()

    # When carry-forward is on, skip events that started on or before the
    # latest actuals month -- they're already counted in the carried-forward
    # baseline and re-applying them would double-count.
    def _absorbed_by_actuals(start: YearMonth) -> bool:
        return (carry_forward
                and latest_actuals_period is not None
                and start <= latest_actuals_period)

    ramping_per_role: dict[int, list[tuple[float, int]]] = {}  # role_id -> [(fte, months_since), ...]

    if not hires.empty:
        for _, h in hires.iterrows():
            if int(h["hire_id"]) in excluded_hires:
                continue
            if not _hire_active(h, ym):
                continue
            start = YearMonth(int(h["start_year"]), int(h["start_month"]))
            if _absorbed_by_actuals(start):
                continue
            rid = int(h["role_id"])
            fte = float(h["fte"])
            headcount[rid] = headcount.get(rid, 0.0) + fte
            ramping_per_role.setdefault(rid, []).append((fte, _months_since(start, ym)))

    if not departures.empty:
        for _, d in departures.iterrows():
            if int(d["departure_id"]) in excluded_deps:
                continue
            if not _departure_active(d, ym):
                continue
            end = YearMonth(int(d["end_year"]), int(d["end_month"]))
            if _absorbed_by_actuals(end):
                continue
            rid = int(d["role_id"])
            headcount[rid] = headcount.get(rid, 0.0) - float(d["fte"])

    if not promotions.empty:
        for _, p in promotions.iterrows():
            if int(p["promotion_id"]) in excluded_promos:
                continue
            if not _promotion_active(p, ym):
                continue
            eff = YearMonth(int(p["effective_year"]), int(p["effective_month"]))
            if _absorbed_by_actuals(eff):
                continue
            from_rid = int(p["from_role_id"])
            to_rid = int(p["to_role_id"])
            fte = float(p["fte"])
            headcount[from_rid] = headcount.get(from_rid, 0.0) - fte
            headcount[to_rid] = headcount.get(to_rid, 0.0) + fte
            ramping_per_role.setdefault(to_rid, []).append((fte, _months_since(eff, ym)))

    # --- Step 4: extra hires from What-If overrides ---
    for h in (overrides.extra_hires or []):
        if (h["start_year"], h["start_month"]) <= (ym.year, ym.month):
            rid = int(h["role_id"])
            fte = float(h.get("fte", 1.0))
            headcount[rid] = headcount.get(rid, 0.0) + fte
            start = YearMonth(int(h["start_year"]), int(h["start_month"]))
            ramping_per_role.setdefault(rid, []).append((fte, _months_since(start, ym)))

    # --- Step 5: per-month per-role headcount overrides (full replacement) ---
    for (oy, om, rid), hc in (overrides.headcount or {}).items():
        if oy == ym.year and om == ym.month:
            headcount[int(rid)] = float(hc)

    # Floor at 0 for any role that ended up negative due to data weirdness
    for rid in list(headcount.keys()):
        if headcount[rid] < 0:
            headcount[rid] = 0.0

    # --- Step 6: compute productive FTE (ramp drag) ---
    for rid, hc in headcount.items():
        productive[rid] = hc
    for rid, ramp_list in ramping_per_role.items():
        # For each ramping FTE, deduct (1 - ramp_pct) * fte from productive count
        drag = sum(fte * (1.0 - _ramp_pct(months_since, ramp_curve))
                   for fte, months_since in ramp_list)
        productive[rid] = max(0.0, productive.get(rid, 0.0) - drag)

    return headcount, productive, "forecast"


# ---------------------------------------------------------------------------
# Total billable workload for a month (actuals or budget * demand_factor)
# ---------------------------------------------------------------------------


def _monthly_billables(
    ym: YearMonth,
    *,
    budget_hours: pd.DataFrame,
    actuals_hours: pd.DataFrame,
    demand_factor: float,
    overrides: Overrides | None = None,
    today: YearMonth | None = None,
) -> tuple[float, str]:
    """Return (hours, source) for a given month."""
    today = today or current_year_month()
    overrides = overrides or Overrides()

    # Override always wins
    if overrides.billable_hours and (ym.year, ym.month) in overrides.billable_hours:
        return float(overrides.billable_hours[(ym.year, ym.month)]), "override"

    # Actuals for completed months
    if is_completed_month(ym, today):
        match = actuals_hours[(actuals_hours["year"] == ym.year)
                              & (actuals_hours["month"] == ym.month)]
        if not match.empty:
            return float(match["total_hours"].iloc[0]), "actual"

    # Budget * demand factor for forecast months
    match = budget_hours[(budget_hours["year"] == ym.year)
                         & (budget_hours["month"] == ym.month)]
    if not match.empty:
        return float(match["total_hours"].iloc[0]) * demand_factor, "budget"

    return 0.0, "missing"


# ---------------------------------------------------------------------------
# Public: compute_utilization
# ---------------------------------------------------------------------------


def compute_utilization(
    start: Optional[YearMonth] = None,
    n_months: Optional[int] = None,
    overrides: Overrides | None = None,
    today: YearMonth | None = None,
) -> pd.DataFrame:
    """Build the long-form utilization frame consumed by the dashboard.

    Columns:
        year, month, month_label, pool, headcount, productive_fte,
        available_hrs, allocated_hrs, utilization_pct, target_pct, source
    """
    overrides = overrides or Overrides()
    today = today or current_year_month()

    # Settings
    start_year = repo.get_setting("horizon_start_year", today.year)
    start_month = repo.get_setting("horizon_start_month", 1)
    horizon_months = repo.get_setting("horizon_months", 12)
    std_hrs_per_week = float(repo.get_setting("std_hrs_per_week", 37.5))
    billable_split = repo.get_setting("billable_split", {})

    if start is None:
        start = YearMonth(int(start_year), int(start_month))
    if n_months is None:
        n_months = int(horizon_months)

    # Pull all the data once
    roles_df = repo.list_roles()
    budget_hours = repo.list_budget_hours()
    budget_hc = repo.list_budget_headcount()
    actuals_hours = repo.list_actuals_hours()
    actuals_hc = repo.list_actuals_headcount()
    hires = repo.list_hires()
    departures = repo.list_departures()
    promotions = repo.list_promotions()

    demand_factor, _ = compute_demand_factor(actuals_hours, budget_hours, today)

    # Carry-forward state: precomputed once so per-month calls don't redo it
    carry_forward = bool(repo.get_setting("auto_carry_forward_actuals", False))
    cf_state = compute_carry_forward_state(actuals_hc, today) if carry_forward else (None, {})

    out_rows: list[dict] = []
    for ym in horizon(start, n_months):
        # Resolve headcount + productive FTE per role
        hc_by_role, prod_by_role, hc_source = effective_headcount_by_role(
            ym,
            budget_hc=budget_hc,
            actuals_hc=actuals_hc,
            hires=hires,
            departures=departures,
            promotions=promotions,
            overrides=overrides,
            today=today,
            carry_forward=carry_forward,
            carry_forward_state=cf_state,
        )

        # Aggregate to pools
        displayed_pool, productive_pool, target_pool = aggregate_to_pools(
            hc_by_role, prod_by_role, roles_df,
        )

        # Total monthly billable workload
        total_hrs, hrs_source = _monthly_billables(
            ym,
            budget_hours=budget_hours,
            actuals_hours=actuals_hours,
            demand_factor=demand_factor,
            overrides=overrides,
            today=today,
        )

        # Source label: actual if both came from actuals, else forecast/budget
        if hrs_source == "actual" and hc_source == "actual":
            source = "actual"
        elif hrs_source == "override" or hc_source == "forecast" and overrides.headcount:
            source = "forecast"
        elif hrs_source == "budget" and not is_completed_month(ym, today):
            source = "forecast" if (demand_factor != 1.0 or hires.shape[0] or
                                    overrides.extra_hires) else "budget"
        else:
            source = hrs_source

        weeks = weeks_in_month(ym.year, ym.month)

        for pool in POOL_ORDER:
            productive_hc = productive_pool.get(pool, 0.0)
            displayed_hc = displayed_pool.get(pool, 0.0)
            # Standard industry definition: utilization uses displayed (full)
            # headcount in the denominator. A new hire counts as full FTE in
            # the available-hours pool from their start month, so utilization
            # drops fully on hire date even though they haven't ramped up
            # productively yet. The productive_fte field is retained on the
            # output frame for informational display but is no longer used
            # in the math.
            available_hrs = displayed_hc * std_hrs_per_week * weeks
            allocated_hrs = total_hrs * float(billable_split.get(pool, 0.0))
            util = (allocated_hrs / available_hrs) if available_hrs > 0 else 0.0
            out_rows.append({
                "year": ym.year,
                "month": ym.month,
                "month_label": ym.label(),
                "pool": pool,
                "headcount": round(displayed_hc, 3),
                "productive_fte": round(productive_hc, 3),
                "available_hrs": round(available_hrs, 1),
                "allocated_hrs": round(allocated_hrs, 1),
                "utilization_pct": util,
                "target_pct": target_pool.get(pool, 0.0),
                "source": source,
            })

    df = pd.DataFrame(out_rows)
    # Ensure pool column is categorical with our fixed order
    df["pool"] = pd.Categorical(df["pool"], categories=POOL_ORDER, ordered=True)
    return df


# ---------------------------------------------------------------------------
# Suggested pool billable split (from per-role actuals)
# ---------------------------------------------------------------------------


def suggested_billable_split_from_actuals() -> tuple[dict[str, float], int, float]:
    """Derive a pool billable split from the actuals_role_billables table.

    Per-role billable hours are summed across every month of actuals
    we have, then allocated to pools using the same primary/secondary
    share rules used elsewhere (Project Coordinators contribute 50/50
    to PM/Field, Team Leaders 50/50 to Mgmt/PM, etc.).

    Returns:
        (pool -> fractional split (0..1), n_months_used, total_billable_hours)
        ({}, 0, 0.0) if the actuals_role_billables table is empty.
    """
    bills = repo.list_actuals_role_billables()
    if bills.empty:
        return {}, 0, 0.0

    roles_df = repo.list_roles().set_index("role_id")
    pool_totals: dict[str, float] = {p: 0.0 for p in POOL_ORDER}
    grand_total = 0.0

    for _, r in bills.iterrows():
        role_id = int(r["role_id"])
        if role_id not in roles_df.index:
            continue
        hours = float(r["billable_hours"])
        if hours <= 0:
            continue
        role_row = roles_df.loc[role_id]
        for pool, share, _target in role_pool_shares(role_row):
            if pool in pool_totals:
                pool_totals[pool] += hours * share
        grand_total += hours

    if grand_total <= 0:
        return {}, 0, 0.0

    n_months = int(bills[["year", "month"]].drop_duplicates().shape[0])
    fractions = {p: (pool_totals[p] / grand_total) for p in POOL_ORDER}
    return fractions, n_months, grand_total


# ---------------------------------------------------------------------------
# Hiring signal (when does a pool first cross its target?)
# ---------------------------------------------------------------------------


def compute_hiring_signals(df: pd.DataFrame) -> dict[str, dict]:
    """For each pool, identify when (if ever) utilization crosses the target.

    Returns: pool -> {"status": str, "first_over_label": str | None, ...}
    Status values: "already_over", "crosses_in_horizon", "no_cross_in_horizon".
    """
    today = current_year_month()
    out: dict[str, dict] = {}
    for pool in POOL_ORDER:
        rows = df[df["pool"] == pool].sort_values(["year", "month"])
        if rows.empty:
            out[pool] = {"status": "no_data"}
            continue
        # Is the current month already over target?
        cur = rows[(rows["year"] == today.year) & (rows["month"] == today.month)]
        if not cur.empty and cur["utilization_pct"].iloc[0] >= cur["target_pct"].iloc[0]:
            out[pool] = {
                "status": "already_over",
                "first_over_label": cur["month_label"].iloc[0],
                "utilization_pct": float(cur["utilization_pct"].iloc[0]),
                "target_pct": float(cur["target_pct"].iloc[0]),
            }
            continue
        # Find first future month above target
        future = rows[(rows["year"] > today.year) |
                      ((rows["year"] == today.year) & (rows["month"] > today.month))]
        crossed = future[future["utilization_pct"] >= future["target_pct"]]
        if not crossed.empty:
            r = crossed.iloc[0]
            out[pool] = {
                "status": "crosses_in_horizon",
                "first_over_label": r["month_label"],
                "utilization_pct": float(r["utilization_pct"]),
                "target_pct": float(r["target_pct"]),
            }
        else:
            out[pool] = {"status": "no_cross_in_horizon"}
    return out
