import os

import pandas as pd
import streamlit as st
from dotenv import load_dotenv

from jobscout.storage_pg import OWNER_ID, PgStore

load_dotenv()
st.set_page_config(page_title="JobScout", layout="wide")
USER_ID = OWNER_ID        # until there are logins (phase 4), the dashboard is the owner's


@st.cache_resource(ttl=600)
def store():
    s = PgStore(os.environ["DATABASE_URL"])
    # Dashboard only reads + single-row writes: without autocommit every SELECT
    # leaves the shared connection "idle in transaction", so reruns can keep
    # seeing an old snapshot instead of the row we just marked.
    s.db.autocommit = True
    return s


def status_form(key: str, id_label: str, statuses: list[str]):
    """Id + status picker + button. `key` keeps widget ids unique across tabs."""
    col1, col2, col3 = st.columns(3, vertical_alignment="bottom")
    job_id = col1.number_input(id_label, step=1, min_value=0, key=f"{key}_id")
    status = col2.selectbox("Status", statuses, key=f"{key}_status")
    if col3.button("Mark", key=f"{key}_mark") and job_id:
        store().set_status(USER_ID, int(job_id), status)
        st.rerun()


inbox_tab, apps_tab, all_open = st.tabs(["Open positions", "Applications", "Semi-relevant open"])

with inbox_tab:
    df = pd.DataFrame(store().inbox(USER_ID))
    st.dataframe(
        df[["id", "score", "title", "company", "remote_type", "salary_from", "url"]],
        column_config={"url": st.column_config.LinkColumn("Listing", display_text="open")},
        hide_index=True, width='stretch', height='content')
    status_form("inbox", "Job id", ["applied", "saved", "interview", "rejected", "hidden"])

with apps_tab:
    rows = store().applications(USER_ID)
    st.dataframe(pd.DataFrame(rows, columns=["id", "title", "company", "status", "applied_at", "url"]), hide_index=True, width='stretch', height='content', column_config={"url": st.column_config.LinkColumn("Listing", display_text="open")})
    status_form("apps", "Job id", ["interview", "rejected", "hidden"])

with all_open:
    df = pd.DataFrame(store().semi_relevant(USER_ID))
    st.dataframe(
        df[["id", "title", "company", "remote_type", "salary_from", "url"]],
        column_config={"url": st.column_config.LinkColumn("Listing", display_text="open")},
        hide_index=True, width='stretch', height='content')
    status_form("all", "Job id", ["applied", "saved", "interview", "rejected", "hidden"])

