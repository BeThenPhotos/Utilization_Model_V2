"""Streamlit entrypoint.

Run with: ``streamlit run app.py``

The sidebar lists the six top-level pages; each one delegates to a
``render()`` function in its module. The database is initialized and
sample data is seeded on the first run automatically.

Environment variables (used in hosted deployments):
    UTILIZATION_DB_PATH   path to the SQLite file (default: data/utilization.db)
    APP_PASSWORD          if set, requires the user to type this password
                          before any page renders. Leave unset for local dev.
"""

from __future__ import annotations

import os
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


def _check_password() -> bool:
    """Simple shared-password gate.

    If the APP_PASSWORD env var is unset or empty, no auth is required
    (intended for local development). Otherwise the user must type the
    matching password once per session before any page renders.

    Not a substitute for real multi-user auth -- this is a single shared
    password meant to keep a Railway URL from being publicly readable
    by anyone who guesses it. For per-user accounts and audit trails,
    swap in streamlit-authenticator or front the app with Cloudflare
    Access / similar SSO.
    """
    expected = os.environ.get("APP_PASSWORD", "").strip()
    if not expected:
        return True   # No password configured -> open access (dev mode)

    if st.session_state.get("_authenticated"):
        return True

    st.title("Engineering Utilization Forecasting")
    st.caption("Enter the access password to continue.")
    pw = st.text_input("Password", type="password", key="_pw_input")
    if st.button("Sign in", type="primary"):
        if pw == expected:
            st.session_state["_authenticated"] = True
            st.rerun()
        else:
            st.error("Incorrect password.")
    return False


def main() -> None:
    st.set_page_config(
        page_title="Engineering Utilization Forecasting",
        page_icon="📈",
        layout="wide",
        initial_sidebar_state="expanded",
    )

    # Auth gate: blocks all page rendering until the user signs in
    # (only takes effect when APP_PASSWORD is set on the server).
    if not _check_password():
        return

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
