"""Budget & Forecast page: edit/import the annual budget."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from services import importers, personnel_importer, repository as repo
from services.dates import MONTH_NAMES


def _hours_editor(year: int) -> None:
    df = repo.list_budget_hours()
    year_rows = df[df["year"] == year].copy()
    if year_rows.empty:
        year_rows = pd.DataFrame({
            "year": [year] * 12, "month": list(range(1, 13)),
            "total_hours": [0.0] * 12,
        })
    year_rows["Month"] = year_rows["month"].apply(lambda m: MONTH_NAMES[m - 1])
    year_rows = year_rows[["Month", "total_hours"]].rename(
        columns={"total_hours": "Total Billable Hours"}
    ).reset_index(drop=True)

    edited = st.data_editor(
        year_rows,
        key=f"budget_hours_{year}",
        use_container_width=True,
        num_rows="fixed",
        column_config={
            "Month": st.column_config.TextColumn(disabled=True),
            "Total Billable Hours": st.column_config.NumberColumn(
                min_value=0, format="%.0f",
            ),
        },
    )
    if st.button("Save monthly hours", type="primary", key=f"save_hours_{year}"):
        for i, r in edited.iterrows():
            repo.upsert_budget_hours(year, i + 1, float(r["Total Billable Hours"]))
        st.success(f"Saved {len(edited)} months of budget hours for {year}.")
        st.rerun()


def _headcount_editor(year: int) -> None:
    roles = repo.list_roles()
    hc = repo.list_budget_headcount()
    hc = hc[hc["year"] == year]

    # Pivot to wide: rows=role, columns=month
    if hc.empty:
        wide = pd.DataFrame({"role_id": roles["role_id"], "role_name": roles["name"]})
        for m in range(1, 13):
            wide[MONTH_NAMES[m - 1]] = 0.0
    else:
        wide = hc.pivot_table(
            index=["role_id", "role_name"], columns="month",
            values="headcount", fill_value=0.0,
        ).reset_index()
        for m in range(1, 13):
            if m not in wide.columns:
                wide[m] = 0.0
        wide = wide[["role_id", "role_name"] + list(range(1, 13))]
        wide.columns = ["role_id", "role_name"] + [MONTH_NAMES[m - 1] for m in range(1, 13)]
        # Make sure we have a row for every role (even ones with no data)
        present = set(wide["role_id"])
        missing = roles[~roles["role_id"].isin(present)]
        if not missing.empty:
            extra = pd.DataFrame({
                "role_id": missing["role_id"], "role_name": missing["name"],
            })
            for m in range(1, 13):
                extra[MONTH_NAMES[m - 1]] = 0.0
            wide = pd.concat([wide, extra], ignore_index=True)
        # Sort by role display order
        order_map = dict(zip(roles["role_id"], roles["display_order"]))
        wide["__order"] = wide["role_id"].map(order_map)
        wide = wide.sort_values("__order").drop(columns="__order")

    display = wide.drop(columns=["role_id"]).rename(columns={"role_name": "Role"})
    edited = st.data_editor(
        display, key=f"budget_hc_{year}", use_container_width=True,
        num_rows="fixed",
        column_config={
            "Role": st.column_config.TextColumn(disabled=True),
            **{
                MONTH_NAMES[m - 1]: st.column_config.NumberColumn(
                    min_value=0.0, step=0.5, format="%.2f",
                )
                for m in range(1, 13)
            },
        },
    )
    if st.button("Save headcount", type="primary", key=f"save_hc_{year}"):
        # Re-attach role_id by row order (data_editor doesn't expose hidden cols reliably)
        role_ids = wide["role_id"].tolist()
        for row_i, r in edited.iterrows():
            rid = role_ids[row_i]
            for m in range(1, 13):
                repo.upsert_budget_headcount(year, m, int(rid), float(r[MONTH_NAMES[m - 1]]))
        st.success(f"Saved budget headcount for {year}.")
        st.rerun()


def _personnel_workbook_section() -> None:
    """Personnel-style workbook: titles, monthly utilization, totals row."""
    st.markdown(
        "Upload your team's annual personnel budget workbook (e.g. "
        "`GTA HAZ 2026 Staff Budget Utilization.xlsx`). Each row should be one "
        "person; monthly cells should contain a utilization % (or blank/0 if the "
        "person is not on the team that month). The bottom 'Billable Hours - All Staff' "
        "totals row supplies the monthly billable budget."
    )
    st.caption(
        "**Apply replaces all data for the imported year**: budget headcount, monthly "
        "billable hours, hires, and departures for that year are wiped and rewritten. "
        "Actuals and other years are left alone."
    )

    up = st.file_uploader(
        "Personnel workbook (.xlsx)", type=["xlsx", "xls", "xlsm"],
        key="upl_personnel_wb",
    )
    if up is None:
        st.caption("Choose a workbook to begin.")
        return

    # Cache the parsed workbook in session state keyed by file name + size so
    # we don't reparse on every interaction.
    cache_key = f"_pwb_parsed::{up.name}::{up.size}"
    if cache_key not in st.session_state:
        try:
            st.session_state[cache_key] = personnel_importer.parse_workbook(up)
        except Exception as exc:
            st.error(f"Could not parse workbook: {exc}")
            return
    parsed = st.session_state[cache_key]

    # Show what we found
    c1, c2, c3 = st.columns(3)
    c1.metric("Year detected", parsed.year)
    c2.metric("Person rows", len(parsed.person_rows))
    c3.metric("Months of billables", len(parsed.monthly_billables))
    if parsed.unit_name:
        st.caption(f"Reporting unit: **{parsed.unit_name}**")
    for w in parsed.warnings:
        st.warning(w)

    # ---- Mapping table ---------------------------------------------------
    st.subheader("Map source titles to schema roles")
    roles = repo.list_roles()
    role_options = ["(skip)"] + roles["name"].tolist()

    suggested = personnel_importer.suggest_mappings(parsed)
    map_state_key = f"_pwb_mappings::{up.name}::{up.size}"
    if map_state_key not in st.session_state:
        st.session_state[map_state_key] = dict(suggested)
    current_mappings: dict[str, str | None] = st.session_state[map_state_key]

    rows = []
    for title in parsed.source_titles:
        rows.append({
            "Source title": title,
            "Count in file": parsed.title_counts.get(title, 0),
            "Map to schema role": current_mappings.get(title) or "(skip)",
        })
    map_df = pd.DataFrame(rows)
    edited = st.data_editor(
        map_df, key=f"pwb_map_editor_{up.name}", num_rows="fixed",
        use_container_width=True,
        column_config={
            "Source title": st.column_config.TextColumn(disabled=True),
            "Count in file": st.column_config.NumberColumn(disabled=True),
            "Map to schema role": st.column_config.SelectboxColumn(options=role_options),
        },
    )
    # Sync back to session state
    for _, r in edited.iterrows():
        choice = r["Map to schema role"]
        current_mappings[r["Source title"]] = None if choice == "(skip)" else choice

    unmapped = [t for t, v in current_mappings.items() if not v]
    if unmapped:
        st.info(
            "Skipped titles will be excluded from the import: "
            + ", ".join(unmapped)
        )

    # ---- Preview ---------------------------------------------------------
    st.subheader("Preview")
    preview = personnel_importer.build_preview(parsed, current_mappings)

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Baseline Jan FTE",
                sum(preview.baseline_headcount_by_role.values()))
    c2.metric("Mid-year hires", preview.n_hires)
    c3.metric("Departures", preview.n_departures)
    c4.metric("Annual budget hrs", f"{preview.total_annual_billables:,.0f}")

    with st.expander("Baseline headcount by role (people starting in January)"):
        bdf = pd.DataFrame(
            sorted(preview.baseline_headcount_by_role.items()),
            columns=["Role", "Headcount"],
        )
        st.dataframe(bdf, use_container_width=True, hide_index=True)

    with st.expander("Total active people per month"):
        mdf = pd.DataFrame({
            "Month": [MONTH_NAMES[m - 1] for m in sorted(preview.monthly_total_headcount)],
            "Total active": [preview.monthly_total_headcount[m]
                              for m in sorted(preview.monthly_total_headcount)],
        })
        st.dataframe(mdf, use_container_width=True, hide_index=True)

    with st.expander("Monthly billable hours from totals row"):
        bldf = pd.DataFrame({
            "Month": [MONTH_NAMES[m - 1] for m in sorted(parsed.monthly_billables)],
            "Hours": [parsed.monthly_billables[m]
                       for m in sorted(parsed.monthly_billables)],
        })
        st.dataframe(bldf, use_container_width=True, hide_index=True)

    # ---- Apply -----------------------------------------------------------
    st.divider()
    st.warning(
        f"Clicking Apply will REPLACE all budget data for **{parsed.year}** "
        f"(headcount, monthly hours, hires, departures). Type CONFIRM to enable."
    )
    confirm = st.text_input("Type CONFIRM to enable Apply", key=f"pwb_confirm_{up.name}")
    if st.button("Apply import", type="primary", disabled=(confirm != "CONFIRM"),
                  key=f"pwb_apply_{up.name}"):
        try:
            result = personnel_importer.apply_import(parsed, current_mappings)
        except Exception as exc:
            st.error(f"Import failed: {exc}")
            return
        st.success(
            f"Imported {parsed.year}: {result.rows_written_headcount} headcount rows, "
            f"{result.rows_written_hours} months of hours, "
            f"{result.n_hires_inserted} hires, "
            f"{result.n_departures_inserted} departures."
        )
        for w in result.warnings:
            st.warning(w)
        # Clear caches so a re-upload re-parses cleanly
        st.session_state.pop(cache_key, None)
        st.session_state.pop(map_state_key, None)


def render() -> None:
    st.title("Budget & Forecast")
    st.caption(
        "Top-down annual budget. Monthly billable hours and per-role headcount "
        "drive the forecast for any month that doesn't have actuals yet."
    )

    horizon_year = int(repo.get_setting("horizon_start_year"))
    year = st.number_input("Year", value=horizon_year, step=1, format="%d")

    tab_hours, tab_hc, tab_personnel, tab_import = st.tabs([
        "Monthly Hours", "Headcount by Role", "Personnel Workbook", "Import / Export",
    ])

    with tab_hours:
        st.markdown("Total billable hours for each month.")
        _hours_editor(int(year))

    with tab_hc:
        st.markdown(
            "FTE per role per month. The four-pool aggregation is computed automatically "
            "from these numbers (Team Leaders and Project Coordinators contribute 50 / 50)."
        )
        _headcount_editor(int(year))

    with tab_personnel:
        _personnel_workbook_section()

    with tab_import:
        st.markdown("**Import**")
        c1, c2 = st.columns(2)
        with c1:
            up1 = st.file_uploader(
                "Monthly hours (CSV / XLSX)", type=["csv", "xlsx", "xls"],
                key="upl_budget_hours",
            )
            if up1 and st.button("Import budget hours"):
                result = importers.import_monthly_hours(up1, kind="budget")
                st.success(f"Imported {result.rows_imported} rows.")
                for w in result.warnings[:10]:
                    st.warning(w)
        with c2:
            up2 = st.file_uploader(
                "Headcount by role (CSV / XLSX)", type=["csv", "xlsx", "xls"],
                key="upl_budget_hc",
            )
            if up2 and st.button("Import budget headcount"):
                result = importers.import_headcount(up2, kind="budget")
                st.success(f"Imported {result.rows_imported} rows.")
                for w in result.warnings[:10]:
                    st.warning(w)
                if result.unknown_roles:
                    st.error("Unknown roles: " + ", ".join(result.unknown_roles))

        st.markdown("**Templates**")
        c3, c4 = st.columns(2)
        with c3:
            st.download_button(
                "Download monthly-hours template",
                data=importers.export_monthly_hours_template(),
                file_name="budget_hours_template.csv", mime="text/csv",
            )
        with c4:
            st.download_button(
                "Download headcount template",
                data=importers.export_headcount_template(),
                file_name="budget_headcount_template.csv", mime="text/csv",
            )
