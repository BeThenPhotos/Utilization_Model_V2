"""People & Staffing: roles, hires, departures, promotions."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from services import repository as repo
from services.dates import MONTH_NAMES


def _roles_section() -> None:
    st.subheader("Roles & Targets")
    df = repo.list_roles()
    display = df[[
        "role_id", "name", "primary_pool", "primary_target_pct",
        "secondary_pool", "secondary_target_pct", "secondary_share",
    ]].copy()
    display["primary_target_pct"] = (display["primary_target_pct"] * 100).round(1)
    display["secondary_target_pct"] = (display["secondary_target_pct"].fillna(0) * 100).round(1)
    display["secondary_share"] = display["secondary_share"].round(2)
    display = display.rename(columns={
        "name": "Role", "primary_pool": "Primary Pool",
        "primary_target_pct": "Primary Target %", "secondary_pool": "Secondary Pool",
        "secondary_target_pct": "Secondary Target %", "secondary_share": "Secondary Share",
    })
    edited = st.data_editor(
        display, key="roles_editor", use_container_width=True, num_rows="fixed",
        disabled=["role_id", "Role", "Primary Pool", "Secondary Pool", "Secondary Share"],
    )
    if st.button("Save target changes", type="primary"):
        for _, r in edited.iterrows():
            primary = float(r["Primary Target %"]) / 100.0
            secondary = (
                None if pd.isna(r["Secondary Target %"]) or r["Secondary Target %"] == 0
                else float(r["Secondary Target %"]) / 100.0
            )
            # Preserve the original secondary value if it was set
            orig = df[df["role_id"] == r["role_id"]].iloc[0]
            if orig["secondary_pool"]:
                secondary = float(r["Secondary Target %"]) / 100.0
            else:
                secondary = None
            repo.update_role_targets(int(r["role_id"]), primary, secondary)
        st.success("Saved role targets.")
        st.rerun()


def _hire_picker(roles: pd.DataFrame, key_prefix: str) -> tuple[int, int, int, float]:
    c1, c2, c3, c4 = st.columns([2, 1, 1, 1])
    with c1:
        role_name = st.selectbox("Role", options=roles["name"].tolist(),
                                   key=f"{key_prefix}_role")
    with c2:
        year = st.number_input(
            "Year", value=int(repo.get_setting("horizon_start_year")),
            step=1, format="%d", key=f"{key_prefix}_year",
        )
    with c3:
        month = st.selectbox(
            "Month", options=list(range(1, 13)),
            format_func=lambda m: MONTH_NAMES[m - 1], key=f"{key_prefix}_month",
        )
    with c4:
        fte = st.number_input("FTE", value=1.0, min_value=0.1, max_value=2.0,
                                step=0.1, format="%.1f", key=f"{key_prefix}_fte")
    rid = int(roles[roles["name"] == role_name]["role_id"].iloc[0])
    return rid, int(year), int(month), float(fte)


def _hires_section() -> None:
    st.subheader("Planned & Active Hires")
    roles = repo.list_roles()
    with st.expander("Add hire", expanded=False):
        rid, y, m, fte = _hire_picker(roles, "hire_add")
        c1, c2 = st.columns(2)
        with c1:
            name = st.text_input("Name (optional)", key="hire_add_name")
        with c2:
            planned = st.checkbox("Planned (vs. confirmed)", value=True,
                                    key="hire_add_planned")
        notes = st.text_area("Notes", key="hire_add_notes")
        if st.button("Add hire", key="hire_add_btn", type="primary"):
            repo.add_hire(rid, y, m, fte, name or None, planned, notes or None)
            st.success("Added.")
            st.rerun()

    df = repo.list_hires()
    if df.empty:
        st.caption("No hires recorded.")
        return
    df = df.copy()
    df["Start"] = df.apply(
        lambda r: f"{MONTH_NAMES[int(r['start_month']) - 1]} {int(r['start_year'])}", axis=1
    )
    display = df[["hire_id", "role_name", "Start", "fte", "name", "is_planned", "notes"]]
    display = display.rename(columns={
        "hire_id": "ID", "role_name": "Role", "fte": "FTE", "name": "Name",
        "is_planned": "Planned", "notes": "Notes",
    })
    st.dataframe(display, use_container_width=True, hide_index=True)
    to_delete = st.number_input("Delete hire ID", value=0, step=1, format="%d",
                                  key="hire_delete_id")
    if to_delete > 0 and st.button("Delete", key="hire_delete_btn"):
        repo.delete_hire(int(to_delete))
        st.success(f"Deleted hire {int(to_delete)}.")
        st.rerun()


def _departures_section() -> None:
    st.subheader("Departures")
    roles = repo.list_roles()
    with st.expander("Add departure"):
        rid, y, m, fte = _hire_picker(roles, "dep_add")
        name = st.text_input("Name (optional)", key="dep_add_name")
        notes = st.text_area("Notes", key="dep_add_notes")
        if st.button("Add departure", key="dep_add_btn", type="primary"):
            repo.add_departure(rid, y, m, fte, name or None, notes or None)
            st.success("Added.")
            st.rerun()

    df = repo.list_departures()
    if df.empty:
        st.caption("No departures recorded.")
        return
    df = df.copy()
    df["End"] = df.apply(
        lambda r: f"{MONTH_NAMES[int(r['end_month']) - 1]} {int(r['end_year'])}", axis=1
    )
    display = df[["departure_id", "role_name", "End", "fte", "name", "notes"]]
    display = display.rename(columns={
        "departure_id": "ID", "role_name": "Role", "fte": "FTE",
        "name": "Name", "notes": "Notes",
    })
    st.dataframe(display, use_container_width=True, hide_index=True)
    to_delete = st.number_input("Delete departure ID", value=0, step=1, format="%d",
                                  key="dep_delete_id")
    if to_delete > 0 and st.button("Delete", key="dep_delete_btn"):
        repo.delete_departure(int(to_delete))
        st.success(f"Deleted.")
        st.rerun()


def _promotions_section() -> None:
    st.subheader("Promotions")
    roles = repo.list_roles()
    with st.expander("Add promotion"):
        c1, c2, c3, c4, c5 = st.columns([2, 2, 1, 1, 1])
        with c1:
            from_name = st.selectbox("From role", options=roles["name"].tolist(),
                                       key="promo_from")
        with c2:
            to_name = st.selectbox(
                "To role",
                options=[n for n in roles["name"].tolist() if n != from_name],
                key="promo_to",
            )
        with c3:
            year = st.number_input(
                "Year", value=int(repo.get_setting("horizon_start_year")),
                step=1, format="%d", key="promo_year",
            )
        with c4:
            month = st.selectbox(
                "Month", options=list(range(1, 13)),
                format_func=lambda m: MONTH_NAMES[m - 1], key="promo_month",
            )
        with c5:
            fte = st.number_input("FTE", value=1.0, min_value=0.1, max_value=2.0,
                                    step=0.1, format="%.1f", key="promo_fte")
        name = st.text_input("Name (optional)", key="promo_name")
        notes = st.text_area("Notes", key="promo_notes")
        if st.button("Add promotion", key="promo_add_btn", type="primary"):
            from_rid = int(roles[roles["name"] == from_name]["role_id"].iloc[0])
            to_rid = int(roles[roles["name"] == to_name]["role_id"].iloc[0])
            repo.add_promotion(from_rid, to_rid, int(year), int(month), float(fte),
                                name or None, notes or None)
            st.success("Added.")
            st.rerun()

    df = repo.list_promotions()
    if df.empty:
        st.caption("No promotions recorded.")
        return
    df = df.copy()
    df["Effective"] = df.apply(
        lambda r: f"{MONTH_NAMES[int(r['effective_month']) - 1]} {int(r['effective_year'])}",
        axis=1,
    )
    display = df[["promotion_id", "from_role_name", "to_role_name", "Effective",
                   "fte", "name", "notes"]]
    display = display.rename(columns={
        "promotion_id": "ID", "from_role_name": "From", "to_role_name": "To",
        "fte": "FTE", "name": "Name", "notes": "Notes",
    })
    st.dataframe(display, use_container_width=True, hide_index=True)
    to_delete = st.number_input("Delete promotion ID", value=0, step=1, format="%d",
                                  key="promo_delete_id")
    if to_delete > 0 and st.button("Delete", key="promo_delete_btn"):
        repo.delete_promotion(int(to_delete))
        st.success("Deleted.")
        st.rerun()


def render() -> None:
    st.title("People & Staffing")
    tab_roles, tab_hires, tab_dep, tab_promo = st.tabs([
        "Roles", "Hires", "Departures", "Promotions",
    ])
    with tab_roles:
        _roles_section()
    with tab_hires:
        _hires_section()
    with tab_dep:
        _departures_section()
    with tab_promo:
        _promotions_section()
