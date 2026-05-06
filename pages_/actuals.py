"""Actuals page: monthly upload of real billable hours and real headcount."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from services import engine, importers, repository as repo
from services.dates import MONTH_NAMES


def _add_actuals_form() -> None:
    st.markdown("Add or update a single month manually.")
    horizon_year = int(repo.get_setting("horizon_start_year"))
    c1, c2, c3 = st.columns([1, 1, 2])
    with c1:
        year = st.number_input("Year", value=horizon_year, step=1, format="%d",
                                key="actual_form_year")
    with c2:
        month = st.selectbox("Month", options=list(range(1, 13)),
                              format_func=lambda m: MONTH_NAMES[m - 1],
                              key="actual_form_month")
    with c3:
        hours = st.number_input("Total billable hours", value=0.0, step=50.0,
                                  format="%.0f", key="actual_form_hours")

    if st.button("Save monthly hours", type="primary", key="save_actual_hours"):
        repo.upsert_actuals_hours(int(year), int(month), float(hours))
        st.success(f"Saved actual hours for {MONTH_NAMES[int(month) - 1]} {int(year)}.")
        st.rerun()


def _hc_editor() -> None:
    """Allow per-month per-role actuals headcount editing for any year."""
    st.markdown("**Actuals headcount by role per month**")
    df = repo.list_actuals_headcount()
    if df.empty:
        st.caption("No actuals headcount recorded yet. Upload via the Import tab "
                   "or copy budget headcount as a starting point below.")
        if st.button("Copy budget headcount into actuals (for completed months only)"):
            actuals_hours = repo.list_actuals_hours()
            if actuals_hours.empty:
                st.warning("No actuals hours yet -- nothing to copy against.")
                return
            budget_hc = repo.list_budget_headcount()
            for _, ah in actuals_hours.iterrows():
                y, m = int(ah["year"]), int(ah["month"])
                rows = budget_hc[(budget_hc["year"] == y) & (budget_hc["month"] == m)]
                for _, r in rows.iterrows():
                    repo.upsert_actuals_headcount(y, m, int(r["role_id"]),
                                                    float(r["headcount"]))
            st.success("Copied budget headcount to actuals for all months that have hours.")
            st.rerun()
        return

    # Show as a flat editable table
    display = df[["year", "month", "role_name", "headcount"]].copy()
    display["Month"] = display.apply(
        lambda r: f"{int(r['year'])}-{int(r['month']):02d}", axis=1
    )
    display = display[["Month", "role_name", "headcount"]].rename(
        columns={"role_name": "Role", "headcount": "Headcount"}
    )
    st.dataframe(display, use_container_width=True, hide_index=True)


def _delete_month() -> None:
    df = repo.list_actuals_hours()
    if df.empty:
        return
    options = [f"{int(r['year'])}-{int(r['month']):02d}" for _, r in df.iterrows()]
    chosen = st.selectbox("Choose a month to delete its actuals",
                            options=["(none)"] + options)
    if chosen != "(none)" and st.button("Delete this month's actuals", type="secondary"):
        y, m = chosen.split("-")
        repo.delete_actuals_for_month(int(y), int(m))
        st.success(f"Deleted actuals for {chosen}.")
        st.rerun()


def render() -> None:
    st.title("Actuals")
    st.caption(
        "Replace budget with real billable hours and real headcount each month. "
        "After three or more months of actuals, a rolling 3-month demand factor "
        "kicks in to scale the remaining forecast."
    )

    # Demand factor banner
    factor, n_used = engine.compute_demand_factor(
        repo.list_actuals_hours(), repo.list_budget_hours(),
    )
    if factor != 1.0:
        st.info(
            f"**Active rolling demand factor: {factor:.2f}x** "
            f"(based on {n_used} most recent completed months). "
            "Forecast months are multiplied by this factor."
        )
    else:
        st.warning(
            f"Demand factor is 1.0x. Need at least 3 completed months of actuals "
            f"with matching budgets to activate. Currently have {n_used}."
        )

    tab_summary, tab_add, tab_hc, tab_import, tab_delete = st.tabs([
        "Summary", "Add Hours", "Headcount", "Import", "Delete",
    ])

    with tab_summary:
        df = repo.list_actuals_hours()
        budget = repo.list_budget_hours()
        merged = df.merge(budget, on=["year", "month"], suffixes=("_actual", "_budget"),
                           how="left")
        if merged.empty:
            st.caption("No actuals recorded yet.")
        else:
            merged["Month"] = merged.apply(
                lambda r: f"{MONTH_NAMES[int(r['month']) - 1]} {int(r['year'])}", axis=1
            )
            merged["Variance"] = merged["total_hours_actual"] - merged["total_hours_budget"]
            merged["Variance %"] = (
                merged["Variance"] / merged["total_hours_budget"] * 100
            ).round(1)
            display = merged[[
                "Month", "total_hours_actual", "total_hours_budget", "Variance", "Variance %",
            ]].rename(columns={
                "total_hours_actual": "Actual hrs",
                "total_hours_budget": "Budget hrs",
            })
            st.dataframe(display, use_container_width=True, hide_index=True)

    with tab_add:
        _add_actuals_form()

    with tab_hc:
        _hc_editor()

    with tab_import:
        c1, c2 = st.columns(2)
        with c1:
            up1 = st.file_uploader(
                "Monthly actual hours (CSV / XLSX)", type=["csv", "xlsx", "xls"],
                key="upl_actual_hours",
            )
            if up1 and st.button("Import actual hours"):
                result = importers.import_monthly_hours(up1, kind="actuals")
                st.success(f"Imported {result.rows_imported} rows.")
                for w in result.warnings[:10]:
                    st.warning(w)
        with c2:
            up2 = st.file_uploader(
                "Actual headcount by role (CSV / XLSX)", type=["csv", "xlsx", "xls"],
                key="upl_actual_hc",
            )
            if up2 and st.button("Import actual headcount"):
                result = importers.import_headcount(up2, kind="actuals")
                st.success(f"Imported {result.rows_imported} rows.")
                for w in result.warnings[:10]:
                    st.warning(w)
                if result.unknown_roles:
                    st.error("Unknown roles: " + ", ".join(result.unknown_roles))

    with tab_delete:
        _delete_month()
