"""Store behaviour. Tests taking `store` run on SQLite and on Postgres (when
JOBSCOUT_TEST_DSN is set), because run.py treats the two as drop-in replacements."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import run as cli
from fakes import PAGE1, PAGE2, RELEVANT, cfg, load_all, vac
from jobscout.models import Job
from jobscout.sources.cvlv import CvLv
from jobscout.storage import Store, _content_hash, fingerprint, ts


def titles(rows):
    return [r["title"] for r in rows]


# ---------------------------------------------------------------- helpers (no DB)

def test_ts_is_utc_text():
    riga = timezone(timedelta(hours=2))
    assert ts(datetime(2026, 10, 28, 17, 4, 5, tzinfo=riga)) == "2026-10-28T15:04:05Z"
    assert ts(datetime(2026, 10, 28, 15, 4, 5)) == "2026-10-28T15:04:05Z"   # naive = UTC


def test_fingerprint_ignores_legal_form_gender_suffix_and_punctuation():
    assert fingerprint('SIA "ACME"', "DevOps inženieris/-e") == "acme|devops inženieris"
    assert fingerprint("ACME Latvijas filiāle", "DevOps Inženieris") == "acme|devops inženieris"
    assert fingerprint("ACME", "DevOps") != fingerprint("ACME", "Python")


def test_content_hash_changes_only_when_the_listing_does():
    a, b = CvLv.parse(PAGE1[0]), CvLv.parse(PAGE1[0])
    assert _content_hash(a) == _content_hash(b)
    b.tags = ["something else"]                      # tags aren't part of the hash
    assert _content_hash(a) == _content_hash(b)
    b.salary_to = 5000
    assert _content_hash(a) != _content_hash(b)


# ---------------------------------------------------------------- both backends

def test_new_only_once_and_raw_kept(store):
    run = store.start_run("cv.lv")
    job = CvLv.parse(PAGE1[0])
    jid, new1 = store.upsert(job, run)
    jid2, new2 = store.upsert(job, run)
    assert (new1, new2) == (True, False) and jid == jid2
    raw = store.db.execute("SELECT raw FROM jobs").fetchone()["raw"]
    raw = json.loads(raw) if isinstance(raw, str) else raw        # SQLite text / PG jsonb
    assert raw["positionTitle"] == "DevOps Engineer(DevOps Inženieris)"


def test_upsert_refreshes_fields_and_last_run(store):
    run1 = store.start_run("cv.lv")
    store.upsert(CvLv.parse(PAGE1[0]), run1)
    run2 = store.start_run("cv.lv")
    store.upsert(CvLv.parse({**PAGE1[0], "salaryTo": 4500.0}), run2)
    r = store.db.execute("SELECT salary_to, first_run_id, last_run_id FROM jobs").fetchone()
    assert float(r["salary_to"]) == 4500
    assert (r["first_run_id"], r["last_run_id"]) == (run1, run2)


def test_scrape_runs_record_outcome(store):
    ok, bad = store.start_run("cv.lv"), store.start_run("other")
    store.finish_run(ok, 10, 3)
    store.finish_run(bad, 2, 0, "ConnectionError: boom")
    rows = store.db.execute("SELECT * FROM scrape_runs ORDER BY id").fetchall()
    assert [(r["status"], r["fetched"], r["new"], r["error"]) for r in rows] == [
        ("ok", 10, 3, None), ("failed", 2, 0, "ConnectionError: boom")]
    assert all(r["finished_at"] for r in rows)


def test_inbox_and_rescore_on_config_change(store):
    load_all(store)
    assert cli.rescore(store, cfg()) == 4
    assert cli.rescore(store, cfg()) == 0                   # nothing stale
    assert titles(store.inbox()) == RELEVANT                 # highest score first
    assert cli.rescore(store, cfg(min_score=20)) == 4       # config changed -> all re-scored
    assert titles(store.inbox()) == [RELEVANT[0]]


def test_inbox_filters_by_run_and_date(store):
    run = load_all(store)
    cli.rescore(store, cfg())
    assert len(store.inbox(run_ids=[run])) == 2
    assert len(store.inbox(run_ids=[run + 1000])) == 0
    assert store.inbox(run_ids=[]) == []
    assert len(store.inbox(only_new_since="2000-01-01T00:00:00Z")) == 2
    assert store.inbox(only_new_since="2999-01-01T00:00:00Z") == []


def test_hidden_and_applied_leave_inbox(store):
    load_all(store)
    cli.rescore(store, cfg())
    ids = [r["id"] for r in store.inbox()]
    store.set_status(ids[0], "applied", cv_file="my_CV_Indra.tex")
    store.set_status(ids[1], "saved")
    assert [r["status"] for r in store.inbox()] == ["saved"]
    store.set_status(ids[0], "interview", notes="call on Friday")   # cv_file kept
    app = store.db.execute("SELECT * FROM v_applications").fetchone()
    assert app["id"] == ids[0]                                        # app.py needs it
    assert app["status"] == "interview" and app["cv_file"] == "my_CV_Indra.tex"
    assert app["applied_at"] is not None and app["notes"] == "call on Friday"
    store.set_status(ids[1], "hidden")
    assert store.inbox() == []


def test_expired_and_cross_board_duplicates(store):
    load_all(store)
    # same DevOps ad on a second board, company written differently
    dup = CvLv.parse(PAGE1[0])
    dup.source, dup.source_id, dup.company = "otherboard", "x1", 'SIA "ACME"'
    # an expired relevant ad
    old = CvLv.parse(vac(1, "DevOps inženieris", "Terraform, Kubernetes"))
    old.expires = datetime.now(timezone.utc) - timedelta(days=1)
    run = store.start_run("otherboard")
    store.upsert(dup, run)
    store.upsert(old, run)
    cli.rescore(store, cfg())
    t = titles(store.inbox())
    assert t.count(RELEVANT[0]) == 1
    assert "DevOps inženieris" not in t


def test_listing_gone_from_board_for_a_week_leaves_inbox(store):
    load_all(store)
    cli.rescore(store, cfg())
    store.db.execute("UPDATE jobs SET last_seen_at = '2020-01-01T00:00:00Z' "
                     "WHERE source_id = '1670189'")
    assert titles(store.inbox()) == [RELEVANT[1]]


def test_edited_listing_gets_rescored(store):
    load_all(store)
    cli.rescore(store, cfg())
    edited = CvLv.parse(PAGE2[1])
    edited.description += " Kubernetes, Terraform."
    store.upsert(edited, store.start_run("cv.lv"))
    assert cli.rescore(store, cfg()) == 1
    store.upsert(CvLv.parse(PAGE2[0]), store.start_run("cv.lv"))   # unchanged
    assert cli.rescore(store, cfg()) == 0


def test_unscored_rebuilds_jobs_for_the_filter(store):
    run = store.start_run("cv.lv")
    store.upsert(CvLv.parse(PAGE1[0]), run)
    [(job_id, job)] = list(store.unscored("some-hash"))
    assert isinstance(job, Job)
    assert job.title == RELEVANT[0] and "Terraform" in job.tags and "Docker" in job.description


# ---------------------------------------------------------------- SQLite only

def test_sqlite_reopen_keeps_data(tmp_path):
    path = str(tmp_path / "j.sqlite")
    load_all(Store(path))
    again = Store(path)                                      # schema re-applied, no error
    assert again.db.execute("SELECT count(*) FROM jobs").fetchone()[0] == 4
    assert again.db.execute("PRAGMA user_version").fetchone()[0] == 1


def test_sqlite_rebuilds_outdated_views(tmp_path):
    path = str(tmp_path / "j.sqlite")
    store = Store(path)
    store.db.executescript("DROP VIEW v_applications; "
                           "CREATE VIEW v_applications AS SELECT title FROM jobs;")
    again = Store(path)
    cols = [c[0] for c in again.db.execute("SELECT * FROM v_applications").description]
    assert cols[0] == "id"


def test_sqlite_moves_first_draft_table_aside(tmp_path):
    path = str(tmp_path / "old.sqlite")
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY, title TEXT)")
    db.execute("INSERT INTO jobs (title) VALUES ('kept')")
    db.commit()
    db.close()
    store = Store(path)
    assert store.db.execute("SELECT title FROM jobs_legacy").fetchone()[0] == "kept"
    load_all(store)                                          # new table works
