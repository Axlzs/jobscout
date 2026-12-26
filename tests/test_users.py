"""Two users on one database: nothing one does may show up for the other."""
import inspect

import psycopg
import pytest

import run as cli
from fakes import PAGE1, PAGE2, RELEVANT, cfg, load_all
from jobscout.filtering import KeywordFilter
from jobscout.sources.cvlv import CvLv
from jobscout.storage_pg import OWNER_ID, PgStore


def score_as(store, user_id, **terms):
    filt = KeywordFilter(terms=terms, min_score=1)
    for job_id, job in list(store.unscored(user_id, "h")):
        filt.score(job)
        store.save_score(user_id, job_id, job, filt.keep(job), "h")
    store.commit()


def titles(rows):
    return {r["title"] for r in rows}


@pytest.fixture
def friend(store):
    """The owner has scored everything with the usual filter; the friend wants IT support."""
    load_all(store)
    cli.rescore(store, cfg(), OWNER_ID)
    uid = store.add_user("friend")
    score_as(store, uid, windows=2, python=1)
    return uid


def test_new_database_has_only_the_owner(store):
    assert [(u["id"], u["name"]) for u in store.db.execute("SELECT * FROM users")] == [
        (OWNER_ID, "owner")]
    assert store.add_user("friend") != OWNER_ID


def test_each_user_has_their_own_inbox(store, friend):
    assert titles(store.inbox(OWNER_ID)) == set(RELEVANT)
    assert titles(store.inbox(friend)) == {*RELEVANT, "IT atbalsta speciālists"}
    assert "IT atbalsta speciālists" not in titles(store.semi_relevant(OWNER_ID))
    assert "IT atbalsta speciālists" in titles(store.semi_relevant(friend))


def test_statuses_and_notes_are_private(store, friend):
    job_id = store.inbox(OWNER_ID)[0]["id"]
    store.set_status(friend, job_id, "applied", cv_file="friend.pdf", notes="secret")
    assert job_id in [r["id"] for r in store.inbox(OWNER_ID)]          # still new for the owner
    assert job_id not in [r["id"] for r in store.inbox(friend)]
    assert store.applications(OWNER_ID) == []

    store.set_status(OWNER_ID, job_id, "interview", notes="mine")
    [theirs], [mine] = store.applications(friend), store.applications(OWNER_ID)
    assert (theirs["status"], theirs["cv_file"], theirs["notes"]) == ("applied", "friend.pdf", "secret")
    assert (mine["status"], mine["cv_file"], mine["notes"]) == ("interview", None, "mine")


def test_hiding_only_hides_for_yourself(store, friend):
    job_id = store.inbox(OWNER_ID)[0]["id"]
    store.set_status(OWNER_ID, job_id, "hidden")
    assert job_id not in [r["id"] for r in store.semi_relevant(OWNER_ID)]
    assert job_id in [r["id"] for r in store.semi_relevant(friend)]


def test_new_filter_only_rescores_that_user(store, friend):
    before = store.inbox(friend)
    assert cli.rescore(store, cfg(min_score=20), OWNER_ID) == 4
    assert store.inbox(friend) == before


def test_edited_listing_is_rescored_for_everyone(store, friend):
    edited = CvLv.parse(PAGE2[1])
    edited.description += " Kubernetes."
    store.upsert(edited, store.start_run("cv.lv"))
    assert cli.rescore(store, cfg(), OWNER_ID) == 1
    assert len(list(store.unscored(friend, "h"))) == 1


def test_duplicate_ads_collapse_per_user(store, friend):
    dup = CvLv.parse(PAGE1[0])
    dup.source, dup.source_id = "otherboard", "x1"
    store.upsert(dup, store.start_run("otherboard"))
    cli.rescore(store, cfg(), OWNER_ID)
    score_as(store, friend, windows=2, python=1)
    for user in (OWNER_ID, friend):
        assert [r["title"] for r in store.inbox(user)].count(RELEVANT[0]) == 1


def test_deleting_a_user_removes_their_data_and_nothing_else(store, friend):
    job_id = store.inbox(OWNER_ID)[0]["id"]
    for user in (OWNER_ID, friend):
        store.set_status(user, job_id, "applied")
    store.db.execute("DELETE FROM users WHERE id = %s", (friend,))
    assert store.inbox(friend) == [] and store.applications(friend) == []
    assert len(store.applications(OWNER_ID)) == 1


def test_unknown_user_cannot_write(store):
    load_all(store)
    job_id = store.db.execute("SELECT min(id) AS id FROM jobs").fetchone()["id"]
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        store.set_status(999, job_id, "saved")


@pytest.mark.parametrize("method", ["inbox", "applications", "semi_relevant", "set_status",
                                    "unscored", "save_score", "save_scores",
                                    "preferences", "save_preferences", "to_notify", "mark_notified"])
def test_user_id_is_never_optional(method):
    param = inspect.signature(getattr(PgStore, method)).parameters["user_id"]
    assert param.default is inspect.Parameter.empty


def test_web_api_roles_see_nothing(store, friend):
    """Supabase gives its public API role access to every table and view in the
    schema; row level security has to be what stops it."""
    db = store.db
    db.execute("CREATE ROLE jobscout_test_anon")            # rolled back below
    db.execute("GRANT USAGE ON SCHEMA public TO jobscout_test_anon")
    db.execute("GRANT SELECT ON ALL TABLES IN SCHEMA public TO jobscout_test_anon")
    names = [r["relname"] for r in db.execute(
        "SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace "
        "AND relkind IN ('r', 'v')")]
    assert {"users", "jobs", "v_user_inbox", "v_user_applications"} <= set(names)
    db.execute("SET LOCAL ROLE jobscout_test_anon")
    visible = {n: db.execute(f"SELECT count(*) AS n FROM {n}").fetchone()["n"] for n in names}
    db.rollback()
    assert set(visible.values()) == {0}, visible
