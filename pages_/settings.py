"""Settings: billable split, ramp curve, std hours, thresholds, horizon."""

from __future__ import annotations

import math

import pandas as pd
import streamlit as st

from db.schema import reset_database
from db.seed import seed_if_empty
from services import repository as repo
from services.dates import MONTH_NAMES
from services.engine import POOL_ORDER


def _billable_split_section() -> None:
    st.subheader("Pool Billable Split")
    st.caption(
        "Allocates total monthly billable hours across the four pools. "
        "Must sum to exactly 100%."
    )
    current = repo.get_setting("billable_split", {p: 0.0 for p in POOL_ORDER})
    cols = st.columns(len(POOL_ORDER))
    new_values: dict[str, float] = {}
    for i, pool in enumerate(POOL_ORDER):
        with cols[i]:
            v = st.number_input(
                f"{pool} %",
                value=float(current.get(pool, 0.0)) * 100,
                min_value=0.0, max_value=100.0, step=1.0, format="%.2f",
                key=f"split_{pool}",
            )
            new_values[pool] = v / 100.0
    total = sum(new_values.values())
    if math.isclose(total, 1.0, abs_tol=1e-4):
        st.success(f"Total: {total * 100:.2f}%  (OK)")
    else:
        st.error(f"Total: {total * 100:.2f}%  (must equal 100% to save)")
    if st.button("Save split", type="primary", disabled=not math.isclose(total, 1.0, abs_tol=1e-4)):
        repo.set_setting("billable_split", new_values)
        st.success("Saved billable split.")
        st.rerun()


def _ramp_curve_section() -> None:
    st.subheader("New-Hire Ramp Curve")
    st.caption(
        "Productivity multiplier applied to a hire's billable contribution during "
        "their ramp window. The last value applies to all subsequent months."
    )
    current = repo.get_setting("ramp_curve", [0.40, 0.70, 0.90, 1.00])

    n = st.number_input("Ramp length (months)", value=len(current), min_value=1,
                          max_value=12, step=1, format="%d", key="ramp_len")
    n = int(n)
    while len(current) < n:
        current.append(1.00)
    current = current[:n]

    df = pd.DataFrame({
        "Month": [f"Month {i + 1}" for i in range(n)],
        "Productivity %": [round(c * 100, 1) for c in current],
    })
    edited = st.data_editor(
        df, key="ramp_editor", num_rows="fixed", use_container_width=True,
        column_config={
            "Month": st.column_config.TextColumn(disabled=True),
            "Productivity %": st.column_config.NumberColumn(
                min_value=0.0, max_value=100.0, format="%.1f",
            ),
        },
    )
    if st.button("Save ramp curve", type="primary", key="save_ramp"):
        new_curve = [float(v) / 100.0 for v in edited["Productivity %"].tolist()]
        repo.set_setting("ramp_curve", new_curve)
        st.success("Saved ramp curve.")
        st.rerun()


def _hours_thresholds_section() -> None:
    st.subheader("Hours & Thresholds")
    c1, c2, c3 = st.columns(3)
    with c1:
        std = st.number_input(
            "Standard hours per week",
            value=float(repo.get_setting("std_hrs_per_week", 37.5)),
            min_value=20.0, max_value=60.0, step=0.5, format="%.1f",
            key="std_hrs",
        )
    with c2:
        near = st.number_input(
            "Near-target band (+/- of target)",
            value=float(repo.get_setting("near_target_band", 0.05)) * 100,
            min_value=0.0, max_value=50.0, step=1.0, format="%.1f",
            key="near_band",
        )
    with c3:
        over = st.number_input(
            "Over-target threshold (multiple of target)",
            value=float(repo.get_setting("over_target_threshold", 1.10)),
            min_value=1.0, max_value=2.0, step=0.05, format="%.2f",
            key="over_thresh",
        )
    if st.button("Save thresholds", type="primary", key="save_thresholds"):
        repo.set_setting("std_hrs_per_week", float(std))
        repo.set_setting("near_target_band", float(near) / 100.0)
        repo.set_setting("over_target_threshold", float(over))
        st.success("Saved.")
        st.rerun()


def _carry_forward_section() -> None:
    st.subheader("Forecast Baseline")
    st.caption(
        "By default, forecast months use the **budget headcount** as their "
        "starting point, and any persisted hires / departures / promotions "
        "are layered on top. Enabling auto carry-forward switches the "
        "baseline to the **most recent completed month's actuals headcount** "
        "instead -- so headcount changes captured in actuals (e.g. an "
        "unplanned hire) automatically persist into all future months without "
        "you having to also add a Hires entry. Past events that are already "
        "absorbed in the actuals number are skipped to avoid double-counting."
    )
    current = bool(repo.get_setting("auto_carry_forward_actuals", False))
    new_value = st.toggle(
        "Auto carry-forward actuals headcount into the forecast",
        value=current,
        key="auto_carry_toggle",
        help=(
            "Off (default): forecast = budget + planned hires/departures/promotions. "
            "On: forecast = latest actuals headcount + hires/departures/promotions "
            "scheduled AFTER the latest actuals month."
        ),
    )
    if new_value != current:
        repo.set_setting("auto_carry_forward_actuals", new_value)
        st.success(f"Auto carry-forward {'enabled' if new_value else 'disabled'}.")
        st.rerun()


def _horizon_section() -> None:
    st.subheader("Forecast Horizon")
    c1, c2, c3 = st.columns(3)
    with c1:
        year = st.number_input(
            "Start year",
            value=int(repo.get_setting("horizon_start_year")), step=1, format="%d",
            key="hz_year",
        )
    with c2:
        month = st.selectbox(
            "Start month",
            options=list(range(1, 13)),
            format_func=lambda m: MONTH_NAMES[m - 1],
            index=int(repo.get_setting("horizon_start_month", 1)) - 1,
            key="hz_month",
        )
    with c3:
        n = st.number_input(
            "Horizon (months)", value=int(repo.get_setting("horizon_months", 12)),
            min_value=1, max_value=60, step=1, format="%d", key="hz_n",
        )
    if st.button("Save horizon", type="primary", key="save_horizon"):
        repo.set_setting("horizon_start_year", int(year))
        repo.set_setting("horizon_start_month", int(month))
        repo.set_setting("horizon_months", int(n))
        st.success("Saved.")
        st.rerun()


def _danger_zone() -> None:
    st.subheader("Database")
    with st.expander("Danger zone -- reset to sample data"):
        st.warning(
            "This will **delete every record** in the database and reseed with "
            "the original sample data. Used to start over from a clean state."
        )
        confirm = st.text_input(
            "Type RESET to confirm", key="reset_confirm",
        )
        if confirm == "RESET" and st.button("Reset database", type="secondary"):
            reset_database()
            seed_if_empty()
            st.success("Database reset and reseeded.")
            st.rerun()


def render() -> None:
    st.title("Settings")
    _billable_split_section()
    st.divider()
    _ramp_curve_section()
    st.divider()
    _hours_thresholds_section()
    st.divider()
    _carry_forward_section()
    st.divider()
    _horizon_section()
    st.divider()
    _danger_zone()
