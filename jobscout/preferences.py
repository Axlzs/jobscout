"""The preferences form: a user's own filter, with a preview before saving."""
import pandas as pd
import streamlit as st

from .filtering import check_filter
from .models import format_pay
from .notify import chat_for
from .scoring import preview, rescore
from .storage_pg import OWNER_ID


DEFAULT_POINTS = 3.0


def parse_terms(text: str) -> dict[str, float]:
    """{word: points} from lines like "grāmatvedis = 3". Points can be left out."""
    terms = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        word, equals, points = line.rpartition("=")
        if not equals:
            word, points = line, str(DEFAULT_POINTS)
        word = word.strip().lower()
        if not word:
            raise ValueError(f"“{line.strip()}” has no word before the =")
        if word in terms:            # upper and lower case count as the same word
            raise ValueError(f"“{word}” is in the list twice")
        try:
            terms[word] = float(points.strip().replace(",", "."))
        except ValueError:
            raise ValueError(f"“{line.strip()}” should end with a number, "
                             "like: python = 2") from None
    return terms


def format_terms(terms: dict[str, float]) -> str:
    return "\n".join(f"{word} = {points:g}" for word, points in terms.items())


def preferences_form(store, cfg: dict, user: dict, settings: dict | None, max_per_day: int,
                     open_jobs):
    """`settings` is the filter in use, None if they have none yet. `open_jobs` is a
    function returning the listings to preview with."""
    uid = user["id"]
    # Fields keep what was typed. New keys after saving make them show what was saved.
    version = st.session_state.setdefault("prefs_version", 0)
    if message := st.session_state.pop("prefs_saved", None):
        st.success(message)

    current = check_filter(settings) if settings else {
        "terms": {}, "exclude_in_title": [], "title_multiplier": 3.0, "min_score": 4.0,
        "min_salary": None}

    left, right = st.columns(2)
    with left:
        st.subheader("Words to look for")
        words = st.text_area(
            "One per line, with points: more points = matters more",
            format_terms(current["terms"]), height=400, key=f"prefs_terms_{version}",
            placeholder="grāmatvedis = 4\naccountant = 4\nexcel = 1")
        st.caption("Only whole words match, so add other forms and languages too: "
                   "grāmatvedis, grāmatvede, accountant.")
    with right:
        st.subheader("Words to avoid")
        excluded = st.text_area(
            "Skip a job if its title contains one of these (one per line)",
            "\n".join(current["exclude_in_title"]), height=200, key=f"prefs_exclude_{version}")
        min_salary = st.number_input(
            "Lowest monthly pay in €, before tax (0 = any)", 0, 100_000,
            current["min_salary"] or 0, 100, key=f"prefs_salary_{version}",
            help="Hides a job if even the most it offers is below this. Jobs that don't say "
                 "what they pay are still shown.")
        min_score = st.number_input(
            "Points a job needs to be shown", 0.5, 1000.0, max(0.5, current["min_score"]), 0.5,
            key=f"prefs_min_{version}", help="Raise it if you see too many jobs.")
        multiplier = st.number_input(
            "A word in the title counts this many times", 1.0, 1000.0,
            max(1.0, current["title_multiplier"]), 0.5, key=f"prefs_mult_{version}")
        limit = st.number_input("Most Telegram messages per day", 0, 1000, max_per_day,
                                key=f"prefs_limit_{version}")
        # the owner's chat id may only be known to the GitHub jobs, not to this app
        if chat_for(user) is None and uid != OWNER_ID:
            st.caption("Telegram isn't connected to your account yet.")

    show, save = st.columns([1, 5])
    want_preview = show.button("Preview", width="stretch")
    want_save = save.button("Save", type="primary")
    st.caption("The person who runs JobScout can see your preferences, applications and notes "
               "in its database. Other users can't.")
    if not (want_preview or want_save):
        return

    try:
        new = check_filter({
            "terms": parse_terms(words),
            "exclude_in_title": [w.strip().lower() for w in excluded.splitlines() if w.strip()],
            "title_multiplier": multiplier, "min_score": min_score,
            "min_salary": min_salary or None})
    except ValueError as e:
        st.error(f"Not saved: {e}." if want_save else f"{e}.")
        return

    if want_save:
        with st.spinner("Saving and checking every listing..."):
            store.save_preferences(uid, new, int(limit))
            rescore(store, cfg, uid)
        st.session_state["prefs_saved"] = "Saved. Your job list is updated."
        st.session_state["prefs_version"] = version + 1
        st.rerun()

    jobs = open_jobs()
    matches = preview(new, jobs)
    st.write(f"**{len(matches)}** of {len(jobs)} open listings would match. Not saved yet.")
    st.dataframe(
        pd.DataFrame([{"score": j.score, "title": j.title, "company": j.company,
                       "pay": format_pay(j.salary_from, j.salary_to),
                       "matched": ", ".join(j.matched), "url": j.url} for j in matches[:50]],
                     columns=["score", "title", "company", "pay", "matched", "url"]),
        hide_index=True, width="stretch",
        column_config={"url": st.column_config.LinkColumn("Listing", display_text="open")})
    if len(matches) > 50:
        st.caption("These are the best 50.")
