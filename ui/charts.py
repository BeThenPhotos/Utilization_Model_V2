"""Plotly figure builders for the dashboard.

The flagship chart matches the user's hand-drawn sketch:
* X-axis = months across the configured horizon
* Per-month cluster of four bars in fixed order Support, Field Staff,
  Project Management, Management
* Smooth gold spline overlay = headcount-weighted blended target across
  all pools, labeled "Group Target Utilization"
* Per-bar conditional color: green near target, amber transition, red
  significantly over target

All figures return a plotly.graph_objects.Figure ready for st.plotly_chart.
"""

from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go

from services.engine import POOL_ORDER


# Colors picked for clear contrast on a light background; pool stripes use
# muted hues so the conditional bar fill stays the eye-catcher.
POOL_COLORS = {
    "Support":            "#7B68EE",   # medium slate blue
    "Field Staff":        "#2E86AB",   # ocean blue
    "Project Management": "#E07A5F",   # terracotta
    "Management":         "#3D405B",   # dark slate
}

OK_GREEN     = "#2E8B57"
NEAR_GREEN   = "#8FBC8F"
TRANSITION   = "#E5C07B"   # warm amber
OVER_RED     = "#C0392B"


def _bar_color(util: float, target: float, near_band: float, over_threshold: float) -> str:
    """Color a single bar based on how it compares to its pool target."""
    if target <= 0:
        return TRANSITION
    over_line = target * over_threshold
    near_line = target * (1.0 + near_band)
    under_line = target * (1.0 - near_band)
    if util >= over_line:
        return OVER_RED
    if util >= near_line:
        return TRANSITION
    if util >= under_line:
        return OK_GREEN
    return NEAR_GREEN


def _blended_target(df: pd.DataFrame) -> pd.DataFrame:
    """Compute the headcount-weighted blended target per month."""
    grouped = df.groupby(["year", "month", "month_label"], observed=True).apply(
        lambda g: (
            (g["target_pct"] * g["headcount"]).sum() / g["headcount"].sum()
            if g["headcount"].sum() > 0 else 0.0
        ),
        include_groups=False,
    ).reset_index(name="blended_target")
    grouped = grouped.sort_values(["year", "month"])
    return grouped


def utilization_chart(
    df: pd.DataFrame,
    *,
    near_band: float = 0.05,
    over_threshold: float = 1.10,
    forecast_start_label: str | None = None,
) -> go.Figure:
    """Grouped bar chart with overlaid blended-target spline."""
    if df.empty:
        return go.Figure().update_layout(title="No data")

    df = df.copy()
    df["pool"] = df["pool"].astype(str)
    df = df.sort_values(["year", "month", "pool"])
    month_labels = (
        df[["year", "month", "month_label"]]
        .drop_duplicates()
        .sort_values(["year", "month"])
        ["month_label"]
        .tolist()
    )

    fig = go.Figure()

    for pool in POOL_ORDER:
        pool_rows = df[df["pool"] == pool].sort_values(["year", "month"])
        if pool_rows.empty:
            continue
        colors = [
            _bar_color(u, t, near_band, over_threshold)
            for u, t in zip(pool_rows["utilization_pct"], pool_rows["target_pct"])
        ]
        fig.add_trace(go.Bar(
            name=pool,
            x=pool_rows["month_label"],
            y=pool_rows["utilization_pct"] * 100,  # display as %
            marker={
                "color": colors,
                "line": {"color": POOL_COLORS[pool], "width": 1.5},
            },
            customdata=list(zip(
                pool_rows["headcount"],
                pool_rows["allocated_hrs"],
                pool_rows["available_hrs"],
                pool_rows["target_pct"] * 100,
                pool_rows["source"],
            )),
            hovertemplate=(
                "<b>%{x} &mdash; " + pool + "</b><br>"
                "Utilization: %{y:.1f}%<br>"
                "Headcount: %{customdata[0]:.1f} FTE<br>"
                "Allocated: %{customdata[1]:,.0f} hrs<br>"
                "Available: %{customdata[2]:,.0f} hrs<br>"
                "Target: %{customdata[3]:.1f}%<br>"
                "Source: %{customdata[4]}"
                "<extra></extra>"
            ),
        ))

    # Blended target overlay (spline) labeled to match the sketch
    blended = _blended_target(df)
    fig.add_trace(go.Scatter(
        name="Group Target Utilization",
        x=blended["month_label"],
        y=blended["blended_target"] * 100,
        mode="lines+markers",
        line={"shape": "spline", "color": "#D4A017", "width": 3},
        marker={"size": 6, "color": "#D4A017"},
        hovertemplate="Blended target: %{y:.1f}%<extra></extra>",
    ))

    # Reference line at 100%
    fig.add_hline(
        y=100, line_dash="dot", line_color="#888", opacity=0.5,
        annotation_text="100%", annotation_position="top right",
    )

    # Subtle vertical band marking the start of the forecast region
    if forecast_start_label and forecast_start_label in month_labels:
        idx = month_labels.index(forecast_start_label)
        if idx < len(month_labels):
            fig.add_vrect(
                x0=idx - 0.5, x1=len(month_labels) - 0.5,
                fillcolor="#FFF4E6", opacity=0.25, line_width=0,
                layer="below",
            )

    fig.update_layout(
        title="Pool Utilization vs Group Target",
        barmode="group",
        legend={"orientation": "h", "y": -0.20, "x": 0.5, "xanchor": "center"},
        yaxis={"title": "Utilization (%)", "ticksuffix": "%", "rangemode": "tozero"},
        xaxis={"title": "", "categoryorder": "array", "categoryarray": month_labels},
        margin={"l": 60, "r": 30, "t": 60, "b": 80},
        height=520,
        plot_bgcolor="white",
        hoverlabel={"bgcolor": "white", "font_size": 12},
    )
    return fig


def headcount_chart(df: pd.DataFrame) -> go.Figure:
    """Stacked area chart of headcount per pool over the horizon."""
    if df.empty:
        return go.Figure()
    df = df.copy()
    df["pool"] = df["pool"].astype(str)
    fig = go.Figure()
    for pool in POOL_ORDER:
        pool_rows = df[df["pool"] == pool].sort_values(["year", "month"])
        fig.add_trace(go.Scatter(
            name=pool,
            x=pool_rows["month_label"],
            y=pool_rows["headcount"],
            stackgroup="hc",
            mode="lines",
            line={"color": POOL_COLORS[pool], "width": 0.5},
            fillcolor=POOL_COLORS[pool],
            hovertemplate=f"<b>%{{x}} &mdash; {pool}</b><br>%{{y:.1f}} FTE<extra></extra>",
        ))
    fig.update_layout(
        title="Pool Headcount (FTE)",
        legend={"orientation": "h", "y": -0.20, "x": 0.5, "xanchor": "center"},
        yaxis={"title": "FTE"},
        xaxis={"title": ""},
        margin={"l": 60, "r": 30, "t": 60, "b": 80},
        height=380,
        plot_bgcolor="white",
    )
    return fig
