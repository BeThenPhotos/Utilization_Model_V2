"""Actuals page: monthly upload of real billable hours and real headcount."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from services import (
    actuals_workbook_importer,
    engine,
    repository as repo,
)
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


def _monthly_workbook_section() -> None:
    """Upload a single-month actuals workbook (e.g. 'HAZ April 2026.xlsx').

    Format expected:
        Job Title | Avg FTE's | Billable Hrs | Promo | Total Hours |
        Standard Hrs | Util % (Std.) | Util % (Total) | Util % (Avl) | Target %
    Plus a 'Total' footer row.
    """
    st.markdown(
        "Upload one month's timesheet export (e.g. `HAZ April 2026.xlsx`). "
        "The importer captures **per-role headcount, per-role billable hours, "
        "and the monthly total**. Promo hours and pre-computed util %s are ignored "
        "(utilization is recomputed by the engine)."
    )
    st.caption(
        "**Apply replaces all actuals for the imported month**: total hours, per-role "
        "headcount, and per-role billable hours for that month are wiped and rewritten. "
        "Other months and budget data are untouched."
    )

    up = st.file_uploader(
        "Monthly actuals workbook (.xlsx)", type=["xlsx", "xls", "xlsm"],
        key="upl_actuals_wb",
    )
    if up is None:
        st.caption("Choose a workbook to begin.")
        return

    cache_key = f"_awb_parsed::{up.name}::{up.size}"
    if cache_key not in st.session_state:
        try:
            st.session_state[cache_key] = actuals_workbook_importer.parse_workbook(
                up, filename=up.name,
            )
        except Exception as exc:
            st.error(f"Could not parse workbook: {exc}")
            return
    parsed = st.session_state[cache_key]

    # ---- Period detection / override ------------------------------------
    st.subheader("Period")
    c1, c2 = st.columns(2)
    with c1:
        default_year = parsed.detected_year or 2026
        year = st.number_input(
            "Year", value=default_year, min_value=2000, max_value=2100,
            step=1, format="%d", key=f"awb_year_{up.name}",
        )
    with c2:
        default_month = parsed.detected_month or 1
        month = st.selectbox(
            "Month", options=list(range(1, 13)),
            format_func=lambda m: MONTH_NAMES[m - 1],
            index=default_month - 1, key=f"awb_month_{up.name}",
        )
    if parsed.detected_year and parsed.detected_month:
        st.caption(
            f"Detected from filename: **{MONTH_NAMES[parsed.detected_month - 1]} "
            f"{parsed.detected_year}** (override above if wrong)."
        )
    else:
        st.warning(
            "Could not detect month/year from filename -- please confirm above."
        )

    for w in parsed.warnings:
        st.warning(w)

    # ---- File summary ---------------------------------------------------
    c1, c2, c3 = st.columns(3)
    c1.metric("Total billable hrs", f"{parsed.total_billable_hrs:,.1f}")
    c2.metric("Total Avg FTE", f"{parsed.total_avg_fte:.1f}")
    c3.metric("Role rows", len(parsed.role_rows))

    # ---- Mapping table --------------------------------------------------
    st.subheader("Map source titles to schema roles")
    roles = repo.list_roles()
    role_options = ["(skip)"] + roles["name"].tolist()

    suggested = actuals_workbook_importer.suggest_mappings(parsed)
    map_state_key = f"_awb_mappings::{up.name}::{up.size}"
    if map_state_key not in st.session_state:
        st.session_state[map_state_key] = dict(suggested)
    current_mappings: dict[str, str | None] = st.session_state[map_state_key]

    map_rows = []
    for r in parsed.role_rows:
        map_rows.append({
            "Source title":   r.title,
            "Avg FTE":        r.avg_fte,
            "Billable hrs":   r.billable_hrs,
            "Map to schema role": current_mappings.get(r.title) or "(skip)",
        })
    map_df = pd.DataFrame(map_rows)
    edited = st.data_editor(
        map_df, key=f"awb_map_editor_{up.name}", num_rows="fixed",
        use_container_width=True,
        column_config={
            "Source title":   st.column_config.TextColumn(disabled=True),
            "Avg FTE":        st.column_config.NumberColumn(disabled=True, format="%.2f"),
            "Billable hrs":   st.column_config.NumberColumn(disabled=True, format="%.1f"),
            "Map to schema role": st.column_config.SelectboxColumn(options=role_options),
        },
    )
    for _, r in edited.iterrows():
        choice = r["Map to schema role"]
        current_mappings[r["Source title"]] = None if choice == "(skip)" else choice

    unmapped = [t for t, v in current_mappings.items() if not v]
    if unmapped:
        st.info("Skipped titles will be excluded: " + ", ".join(unmapped))

    # ---- Preview --------------------------------------------------------
    st.subheader("Preview vs. budget")
    budget_hc = repo.list_budget_headcount()
    budget_hc = budget_hc[(budget_hc["year"] == int(year))
                          & (budget_hc["month"] == int(month))]
    role_lookup = repo.role_id_by_name()

    preview_rows = []
    for r in parsed.role_rows:
        target = current_mappings.get(r.title)
        if not target:
            continue
        rid = role_lookup.get(target)
        budgeted = float(
            budget_hc[budget_hc["role_id"] == rid]["headcount"].sum()
        ) if rid is not None else 0.0
        delta = r.avg_fte - budgeted
        preview_rows.append({
            "Schema role": target,
            "Actual FTE": r.avg_fte,
            "Budget FTE": budgeted,
            "Delta": delta,
            "Billable hrs": r.billable_hrs,
        })
    if preview_rows:
        st.dataframe(pd.DataFrame(preview_rows), use_container_width=True,
                       hide_index=True)
    else:
        st.caption("No mapped roles to preview.")

    # ---- Apply ----------------------------------------------------------
    st.divider()
    period_label = f"{MONTH_NAMES[int(month) - 1]} {int(year)}"
    st.warning(
        f"Clicking Apply will REPLACE all actuals for **{period_label}** "
        f"(total billable hrs, per-role headcount, per-role billable hrs). "
        f"Type CONFIRM to enable."
    )
    confirm = st.text_input("Type CONFIRM to enable Apply",
                              key=f"awb_confirm_{up.name}")
    if st.button("Apply import", type="primary",
                   disabled=(confirm != "CONFIRM"),
                   key=f"awb_apply_{up.name}"):
        try:
            result = actuals_workbook_importer.apply_import(
                parsed, current_mappings, int(year), int(month),
            )
        except Exception as exc:
            st.error(f"Import failed: {exc}")
            return
        st.success(
            f"Imported {period_label}: total {result.total_hours_written:,.1f} hrs, "
            f"{result.rows_written_headcount} headcount rows, "
            f"{result.rows_written_role_billables} per-role billable rows."
        )
        if result.skipped_titles:
            st.info("Skipped titles: " + ", ".join(result.skipped_titles))
        st.session_state.pop(cache_key, None)
        st.session_state.pop(map_state_key, None)


def _delete_month() -> None:
    """Delete every piece of actuals data for a chosen month: total billable
    hours, per-role headcount, and per-role billable hours. Used to roll
    back a bad workbook import or wipe a month before re-uploading.
    """
    st.markdown(
        "Delete all actuals stored for a single month -- total monthly "
        "hours, per-role headcount, **and** per-role billable hours from "
        "the Monthly Workbook import. Other months are not affected."
    )

    hours_df = repo.list_actuals_hours()
    hc_df = repo.list_actuals_headcount()
    bill_df = repo.list_actuals_role_billables()

    # Union of (year, month) across all three actuals tables
    months: set[tuple[int, int]] = set()
    for df in (hours_df, hc_df, bill_df):
        if df is None or df.empty:
            continue
        for _, r in df[["year", "month"]].drop_duplicates().iterrows():
            months.add((int(r["year"]), int(r["month"])))

    if not months:
        st.caption("No actuals data stored.")
        return

    # Per-month summary so the user can see what they're about to delete
    summary_rows = []
    for y, m in sorted(months):
        total_hrs = float(
            hours_df[(hours_df["year"] == y) & (hours_df["month"] == m)]
            ["total_hours"].sum()
        ) if not hours_df.empty else 0.0
        n_hc = int(((hc_df["year"] == y) & (hc_df["month"] == m)).sum()) \
            if not hc_df.empty else 0
        n_bill = int(((bill_df["year"] == y) & (bill_df["month"] == m)).sum()) \
            if not bill_df.empty else 0
        summary_rows.append({
            "Month": f"{MONTH_NAMES[m - 1]} {y}",
            "Total billable hrs": total_hrs,
            "Headcount rows": n_hc,
            "Per-role billable rows": n_bill,
            "_key": f"{y}-{m:02d}",
        })
    summary_df = pd.DataFrame(summary_rows)
    st.dataframe(
        summary_df.drop(columns=["_key"]),
        use_container_width=True, hide_index=True,
        column_config={
            "Total billable hrs": st.column_config.NumberColumn(format="%.1f"),
        },
    )

    chosen = st.selectbox(
        "Select a month to delete",
        options=["(none)"] + summary_df["_key"].tolist(),
        format_func=lambda v: (
            "Choose..." if v == "(none)"
            else f"{MONTH_NAMES[int(v.split('-')[1]) - 1]} {v.split('-')[0]}"
        ),
        key="del_month_select",
    )
    if chosen == "(none)":
        return

    y, m = chosen.split("-")
    period_label = f"{MONTH_NAMES[int(m) - 1]} {y}"
    chosen_row = summary_df[summary_df["_key"] == chosen].iloc[0]

    st.warning(
        f"This will permanently delete actuals for **{period_label}**: "
        f"{chosen_row['Total billable hrs']:,.1f} total hrs, "
        f"{int(chosen_row['Headcount rows'])} headcount rows, "
        f"{int(chosen_row['Per-role billable rows'])} per-role billable rows."
    )
    confirm = st.text_input(
        "Type DELETE to enable",
        key=f"del_confirm_{chosen}",
    )
    if st.button(
        "Delete this month's actuals",
        type="secondary",
        disabled=(confirm != "DELETE"),
        key=f"del_btn_{chosen}",
    ):
        repo.delete_actuals_for_month(int(y), int(m))
        st.success(f"Deleted actuals for {period_label}.")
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

    tab_summary, tab_workbook, tab_add, tab_hc, tab_delete = st.tabs([
        "Summary", "Monthly Workbook", "Add Hours", "Headcount", "Delete",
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

    with tab_workbook:
        _monthly_workbook_section()

    with tab_add:
        _add_actuals_form()

    with tab_hc:
        _hc_editor()

    with tab_delete:
        _delete_month()
