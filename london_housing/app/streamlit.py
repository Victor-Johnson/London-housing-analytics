import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import streamlit as st
import duckdb
import json
from pathlib import Path
from app.queries import DB_PATH, get_db_path
from warehouse import pin_snapshot

st.set_page_config(page_title="London Housing", page_icon="🏙️", layout="wide")

pg = st.navigation([
    st.Page("pages/find_my_area.py", title="Find My Area", icon="🔎"),
    st.Page("pages/briefing.py", title="Market Briefing", icon="📈"),
    st.Page("pages/affordability.py", title="Buy Affordability", icon="🏠"),
    st.Page("pages/rent_affordability.py", title="Rent Affordability", icon="🔑"),
])
try:
    with pin_snapshot(DB_PATH):
        root = os.getenv("WAREHOUSE_DIR")
        if root:
            metadata = Path(get_db_path()).with_suffix(".json")
            manifest = json.loads(metadata.read_text()) if metadata.is_file() else {}
            if manifest:
                st.sidebar.caption(f"Data published: {manifest['published_at'][:10]}")
            else:
                st.sidebar.info("Using legacy data until the first successful Dagster refresh.")
            status_path = Path(root) / "last_refresh.json"
            if status_path.exists():
                status = json.loads(status_path.read_text())
                if status.get("status") == "failed":
                    st.sidebar.warning("The latest refresh failed. Showing the last published data.")
        pg.run()
except (OSError, ValueError, duckdb.Error):
    st.warning("Housing data is temporarily unavailable. Please try again after the next successful refresh.")
