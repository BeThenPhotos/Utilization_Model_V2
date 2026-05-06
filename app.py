"""Streamlit entrypoint.

Run with: ``streamlit run app.py``

The sidebar lists the six top-level pages; each one delegates to a
``render()`` function in its module. The database is initialized and
sample data is seeded on the first run automatically.
"""

from __future__ import annotations

import sys
from pathlib import Path

# Make sibling packages importable when Streamlit runs this from any cwd.
_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import streamlit as st

from db.seed import seed_if_empty
from pages_ import actuals, budget, dashboard, people, settings, whatif


PAGES = {
    "Dashboard":          dashboard.render,
    "Budget & Forecast":  budget.render,
    "Actuals":            actuals.render,
    "What-If Simulator":  whatif.render,
    "People & Staffing":  people.render,
    "Settings":           settings.render,
}


def main() -> None:
    st.set_page_config(
        page_title="Engineering Utilization Forecasting",
        page_icon="📈",
        layout="wide",
        initial_sidebar_state="expanded",
    )

    # Initialize DB + sample data on first run
    if "db_seeded" not in st.session_state:
        seeded = seed_if_empty()
        st.session_state["db_seeded"] = True
        if seeded:
            st.toast("Sample data loaded.", icon="✅")

    with st.sidebar:
        st.markdown("### Engineering Utilization")
        st.caption("Team capacity & forecasting")
        choice = st.radio(
            "Navigate",
            options=list(PAGES.keys()),
            label_visibility="collapsed",
        )
        st.divider()
        st.caption(
            "Bars show pool-level utilization vs. headcount-weighted target. "
            "Use What-If to explore hires without saving."
        )

    PAGES[choice]()


if __name__ == "__main__":
    main()
