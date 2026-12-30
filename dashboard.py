"""The dashboard page. Start it through app.py: `streamlit run app.py`."""
import os
import tomllib
from pathlib import Path

import pandas as pd
import psycopg
import streamlit as st
from dotenv import load_dotenv

from jobscout.login import require_user
from jobscout.preferences import preferences_form
from jobscout.scoring import user_settings
from jobscout.storage_pg import PgStore

load_dotenv()
st.set_page_config(page_title="JobScout", layout="wide")


def alive(s: PgStore) -> bool:
    try:
        s.db.execute("SELECT 1")
        return True
    except psycopg.Error:
        return False


@st.cache_resource(validate=alive)       # reconnects when the database dropped us
def store():
    s = PgStore(os.environ["DATABASE_URL"])
    # One connection shared by every visitor. With autocommit each statement stands
    # alone: nobody sees an old snapshot or ends up in someone else's transaction.
    s.db.autocommit = True
    return s


@st.cache_data(ttl=600, show_spinner=False)
def open_jobs():
    """The listings themselves, the same for everyone. Used to preview a filter."""
    return store().open_jobs()


@st.cache_data
def config() -> dict:
    return tomllib.loads((Path(__file__).parent / "config.toml").read_text(encoding="utf-8"))


# Everything below runs for this user only. It is looked up again on every click,
# so switching someone off takes effect immediately.
user = require_user(store())
USER_ID = user["id"]


def job_table(rows: list[dict], columns: list[str]):
    st.dataframe(pd.DataFrame(rows, columns=columns), hide_index=True, width="stretch",
                 height="content",
                 column_config={"url": st.column_config.LinkColumn("Listing", display_text="open")})


def status_form(key: str, id_label: str, statuses: list[str]):
    """Id + status picker + button. `key` keeps widget ids unique across tabs."""
    col1, col2, col3 = st.columns(3, vertical_alignment="bottom")
    job_id = col1.number_input(id_label, step=1, min_value=0, key=f"{key}_id")
    status = col2.selectbox("Status", statuses, key=f"{key}_status")
    if col3.button("Mark", key=f"{key}_mark") and job_id:
        try:
            store().set_status(USER_ID, int(job_id), status)
        except psycopg.errors.ForeignKeyViolation:
            st.error(f"There is no job {job_id}.")
        else:
            st.rerun()


with st.sidebar:
    st.text(f"Logged in as {user['email']}")
    st.button("Log out", on_click=st.logout)

settings, max_per_day = user_settings(store(), config(), USER_ID)
if settings is None:
    st.title("Welcome to JobScout")
    st.write("First, tell it what jobs you're looking for. You can change this at any time.")
    preferences_form(store(), config(), user, None, max_per_day, open_jobs)
    st.stop()

inbox_tab, apps_tab, all_open, prefs_tab = st.tabs(
    ["Open positions", "Applications", "Semi-relevant open", "Preferences"])

with inbox_tab:
    job_table(store().inbox(USER_ID),
              ["id", "score", "title", "company", "remote_type", "salary_from", "url"])
    status_form("inbox", "Job id", ["applied", "saved", "interview", "rejected", "hidden"])

with apps_tab:
    job_table(store().applications(USER_ID),
              ["id", "title", "company", "status", "applied_at", "url"])
    status_form("apps", "Job id", ["interview", "rejected", "hidden"])

with all_open:
    job_table(store().semi_relevant(USER_ID),
              ["id", "title", "company", "remote_type", "salary_from", "url"])
    status_form("all", "Job id", ["applied", "saved", "interview", "rejected", "hidden"])

with prefs_tab:
    preferences_form(store(), config(), user, settings, max_per_day, open_jobs)
