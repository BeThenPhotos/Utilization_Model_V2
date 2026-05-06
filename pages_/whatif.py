"""What-If simulator: edit overrides in session state and preview the chart.

Nothing here writes to the database unless the user explicitly clicks
'Save Scenario'. That keeps exploration cheap and reversible.
"""

from __future__ import annotations

import pandas as pd
import streamlit as st

from services import engine, repository as repo
from services.dates import MONTH_NAMES, YearMonth, current_year_month
from services.engine import POOL_ORDER, Overrides
from ui.charts import utilization_chart


def _ensure_session() -> Overrides:
    if "whatif_overrides" not in st.session_state or st.session_state["whatif_overrides"] is None:
        st.session_state["whatif_overrides"] = Overrides(
            billable_hours={}, headcount={}, extra_hires=[],
            excluded_hire_ids=set(), excluded_departure_ids=set(),
            excluded_promotion_ids=set(),
        )
    return st.session_state["whatif_overrides"]


def _format_month_options() -> list[tuple[str, int, int]]:
    start_year = int(repo.get_setting("horizon_start_year"))
    start_month = int(repo.get_setting("horizon_start_month"))
    n = int(repo.get_setting("horizon_months"))
    out = []
    for i in range(n):
        ym = YearMonth(start_year, start_month).add_months(i)
        out.append((ym.label(), ym.year, ym.month))
    return out


def _month_picker(label: str, key: str) -> tuple[int, int]:
    options = _format_month_options()
    labels = [o[0] for o in options]
    chosen = st.selectbox(label, options=labels, key=key)
    idx = labels.index(chosen)
    return options[idx][1], options[idx][2]


def _hours_override_section(overrides: Overrides) -> None:
    st.markdown("**Override total billable hours for a month**")
    c1, c2, c3 = st.columns([2, 2, 1])
    with c1:
        y, m = _month_picker("Month", key="wi_hours_month")
    with c2:
        # Pre-fill with current value if any
        existing = overrides.billable_hours.get((y, m))
        budget = repo.list_budget_hours()
        match = budget[(budget["year"] == y) & (budget["month"] == m)]
        default = float(existing) if existing else float(
            match["total_hours"].iloc[0] if not match.empty else 0.0
        )
        new_val = st.number_input("New hours", value=default, step=50.0, format="%.0f",
                                    key="wi_hours_value")
    with c3:
        if st.button("Apply", key="wi_hours_apply"):
            overrides.billable_hours[(y, m)] = float(new_val)
            st.success(f"Override set for {MONTH_NAMES[m - 1]} {y}.")

    if overrides.billable_hours:
        st.caption("Active hour overrides:")
        rows = [{"Month": f"{MONTH_NAMES[m_ - 1]} {y_}", "New hours": v}
                for (y_, m_), v in overrides.billable_hours.items()]
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)


def _hires_override_section(overrides: Overrides) -> None:
    st.markdown("**Add a hypothetical hire**")
    roles = repo.list_roles()
    c1, c2, c3, c4 = st.columns([2, 1, 1, 1])
    with c1:
        role_name = st.selectbox("Role", options=roles["name"].tolist(),
                                   key="wi_hire_role")
    with c2:
        y, m = _month_picker("Start", key="wi_hire_month")
    with c3:
        fte = st.number_input("FTE", value=1.0, min_value=0.1, max_value=2.0,
                                step=0.1, format="%.1f", key="wi_hire_fte")
    with c4:
        if st.button("Add hire", key="wi_hire_add"):
            rid = int(roles[roles["name"] == role_name]["role_id"].iloc[0])
            overrides.extra_hires.append({
                "role_id": rid, "start_year": int(y), "start_month": int(m),
                "fte": float(fte),
            })
            st.success(f"Added hypothetical hire: {role_name} starting {MONTH_NAMES[m - 1]} {y}.")

    if overrides.extra_hires:
        st.caption("Active hypothetical hires:")
        roles_lookup = dict(zip(roles["role_id"], roles["name"]))
        rows = [{
            "Role": roles_lookup.get(int(h["role_id"]), "?"),
            "Start": f"{MONTH_NAMES[int(h['start_month']) - 1]} {int(h['start_year'])}",
            "FTE": h["fte"],
        } for h in overrides.extra_hires]
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)


def _scenario_section(overrides: Overrides) -> None:
    st.markdown("**Scenarios**")
    c1, c2 = st.columns([3, 1])
    with c1:
        name = st.text_input("Scenario name", key="wi_scen_name")
    with c2:
        if st.button("Save", key="wi_scen_save", type="primary"):
            if not name.strip():
                st.error("Please enter a name.")
            else:
                repo.save_scenario(name.strip(), overrides.to_dict())
                st.success(f"Saved scenario '{name.strip()}'.")

    scenarios = repo.list_scenarios()
    if not scenarios.empty:
        chosen = st.selectbox(
            "Load scenario",
            options=["(none)"] + scenarios["name"].tolist(),
            key="wi_scen_load",
        )
        cols = st.columns(2)
        with cols[0]:
            if chosen != "(none)" and st.button("Load", key="wi_scen_load_btn"):
                sid = int(scenarios[scenarios["name"] == chosen]["scenario_id"].iloc[0])
                payload = repo.load_scenario(sid)
                st.session_state["whatif_overrides"] = Overrides.from_dict(payload)
                st.success(f"Loaded scenario '{chosen}'.")
                st.rerun()
        with cols[1]:
            if chosen != "(none)" and st.button("Delete", key="wi_scen_delete"):
                sid = int(scenarios[scenarios["name"] == chosen]["scenario_id"].iloc[0])
                repo.delete_scenario(sid)
                st.success(f"Deleted scenario '{chosen}'.")
                st.rerun()


def render() -> None:
    st.title("What-If Simulator")
    st.caption(
        "Adjust billable hours, add hires, or tweak headcount and watch the "
        "dashboard update live. Nothing is saved unless you click 'Save Scenario'."
    )

    overrides = _ensure_session()

    if st.button("Reset all what-if overrides", type="secondary"):
        st.session_state["whatif_overrides"] = None
        _ensure_session()
        st.rerun()

    with st.expander("Billable hours overrides", expanded=True):
        _hours_override_section(overrides)

    with st.expander("Hypothetical hires", expanded=True):
        _hires_override_section(overrides)

    with st.expander("Scenarios"):
        _scenario_section(overrides)

    st.divider()
    st.subheader("Live preview")
    df = engine.compute_utilization(overrides=overrides)
    near = float(repo.get_setting("near_target_band", 0.05))
    over = float(repo.get_setting("over_target_threshold", 1.10))
    st.plotly_chart(
        utilization_chart(df, near_band=near, over_threshold=over),
        use_container_width=True,
    )
