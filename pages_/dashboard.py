"""Dashboard page: KPI cards, the grouped utilization chart, hiring signals."""

from __future__ import annotations

import streamlit as st

from services import engine, repository as repo
from services.dates import current_year_month
from services.engine import POOL_ORDER, Overrides
from ui.charts import headcount_chart, utilization_chart


def _kpi_card(col, pool: str, util: float, target: float, headcount: float) -> None:
    delta_pct = (util - target) * 100
    delta_label = f"{delta_pct:+.1f} pp vs target"
    col.metric(
        label=pool,
        value=f"{util * 100:.1f}%",
        delta=delta_label,
        delta_color="inverse" if util > target * 1.10 else "normal",
        help=f"Target {target * 100:.1f}% | Headcount {headcount:.1f} FTE",
    )


def render() -> None:
    st.title("Utilization Dashboard")
    st.caption("Pool utilization vs. headcount-weighted target across the configured horizon.")

    # Use any active scenario from session state, otherwise no overrides
    overrides = st.session_state.get("whatif_overrides")
    if overrides is None:
        overrides = Overrides()

    df = engine.compute_utilization(overrides=overrides)
    if df.empty:
        st.warning("No data to display. Add a budget on the Budget & Forecast page.")
        return

    today = current_year_month()
    near = float(repo.get_setting("near_target_band", 0.05))
    over = float(repo.get_setting("over_target_threshold", 1.10))

    # ---- KPI cards: current month per pool ------------------------------------
    cur = df[(df["year"] == today.year) & (df["month"] == today.month)]
    if cur.empty:
        # Fall back to first month in the horizon
        cur = df.iloc[: len(POOL_ORDER)]
        cur_label = cur["month_label"].iloc[0]
        st.info(f"Current month is outside the horizon -- showing {cur_label} instead.")
    else:
        cur_label = cur["month_label"].iloc[0]

    st.subheader(f"Current month: {cur_label}")
    cols = st.columns(len(POOL_ORDER))
    for i, pool in enumerate(POOL_ORDER):
        row = cur[cur["pool"].astype(str) == pool]
        if row.empty:
            cols[i].metric(label=pool, value="--")
            continue
        _kpi_card(
            cols[i], pool,
            float(row["utilization_pct"].iloc[0]),
            float(row["target_pct"].iloc[0]),
            float(row["headcount"].iloc[0]),
        )

    st.divider()

    # ---- Main chart -----------------------------------------------------------
    forecast_start = None
    actuals_hours = repo.list_actuals_hours()
    if not actuals_hours.empty:
        last_actual = actuals_hours.sort_values(["year", "month"]).iloc[-1]
        next_year = int(last_actual["year"]) + (1 if last_actual["month"] == 12 else 0)
        next_month = 1 if last_actual["month"] == 12 else int(last_actual["month"]) + 1
        # Build a label matching the engine's convention
        from services.dates import YearMonth
        forecast_start = YearMonth(next_year, next_month).label()

    fig = utilization_chart(df, near_band=near, over_threshold=over,
                             forecast_start_label=forecast_start)
    st.plotly_chart(fig, use_container_width=True)

    # ---- Hiring signals -------------------------------------------------------
    st.subheader("Hiring signals")
    signals = engine.compute_hiring_signals(df)
    sig_cols = st.columns(len(POOL_ORDER))
    for i, pool in enumerate(POOL_ORDER):
        s = signals.get(pool, {"status": "no_data"})
        with sig_cols[i]:
            st.markdown(f"**{pool}**")
            status = s["status"]
            if status == "already_over":
                st.error(
                    f"Currently over target ({s['utilization_pct']*100:.1f}% vs "
                    f"{s['target_pct']*100:.1f}%). Hire now."
                )
            elif status == "crosses_in_horizon":
                st.warning(
                    f"Crosses target in **{s['first_over_label']}** "
                    f"({s['utilization_pct']*100:.1f}% vs {s['target_pct']*100:.1f}%)."
                )
            elif status == "no_cross_in_horizon":
                st.success("Stays under target across the horizon.")
            else:
                st.caption("No data.")

    # ---- Demand factor banner -------------------------------------------------
    factor, n = engine.compute_demand_factor(
        repo.list_actuals_hours(), repo.list_budget_hours(),
    )
    if factor != 1.0:
        st.info(
            f"Rolling demand factor active: **{factor:.2f}x** (based on the last "
            f"{n} months of actuals). Forecast months are scaled accordingly."
        )

    # ---- Auto carry-forward banner -------------------------------------------
    if bool(repo.get_setting("auto_carry_forward_actuals", False)):
        cf_period, cf_per_role = engine.compute_carry_forward_state(
            repo.list_actuals_headcount(),
        )
        if cf_period is not None:
            st.info(
                f"**Auto carry-forward is ON.** Forecast months use the "
                f"{cf_period.label()} actuals headcount as their baseline "
                f"(covers {len(cf_per_role)} roles). Hires / departures / "
                f"promotions on or before {cf_period.label()} are skipped to "
                f"avoid double-counting. Toggle in Settings -> Forecast Baseline."
            )
        else:
            st.caption(
                "Auto carry-forward is enabled but no completed-month actuals "
                "exist yet -- forecast falls back to budget headcount."
            )

    # ---- Detail table + headcount area chart ---------------------------------
    with st.expander("Headcount over time"):
        st.plotly_chart(headcount_chart(df), use_container_width=True)

    with st.expander("Detail table"):
        display = df[[
            "month_label", "pool", "headcount", "available_hrs",
            "allocated_hrs", "utilization_pct", "target_pct", "source",
        ]].copy()
        display["utilization_pct"] = (display["utilization_pct"] * 100).round(1)
        display["target_pct"] = (display["target_pct"] * 100).round(1)
        display = display.rename(columns={
            "month_label": "Month", "pool": "Pool", "headcount": "FTE",
            "available_hrs": "Avail (hrs)", "allocated_hrs": "Allocated (hrs)",
            "utilization_pct": "Util %", "target_pct": "Target %", "source": "Source",
        })
        st.dataframe(display, use_container_width=True, hide_index=True)
