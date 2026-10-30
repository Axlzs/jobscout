"""Postgres store tests. Same scenarios as the SQLite ones, against a real server.

Needs a THROWAWAY database: every test drops and recreates the jobscout tables.

    createdb jobscout_test
    JOBSCOUT_TEST_DSN=postgresql://localhost/jobscout_test python tests/test_pg.py

Skipped (prints a note) when JOBSCOUT_TEST_DSN isn't set.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from test_pipeline import PAGE1, PAGE2, _cfg, vac    # shared fixtures
from jobscout.sources.cvlv import CvLv

DSN = os.environ.get("JOBSCOUT_TEST_DSN")

RESET = """
DROP VIEW  IF EXISTS v_inbox, v_applications;
DROP TABLE IF EXISTS job_tracking, job_scores, jobs, scrape_runs CASCADE;
"""


def _store():
    import psycopg
    from jobscout.storage_pg import PgStore
    with psycopg.connect(DSN) as c:
        c.execute(RESET)
    return PgStore(DSN)


def _load_all(store):
    run = store.start_run("cv.lv")
    for v in PAGE1 + PAGE2:
        store.upsert(CvLv.parse(v), run)
    store.finish_run(run, 4, 4)
    store.commit()
    return run


def test_pg_new_only_once_and_native_types():
    store = _store()
    run = store.start_run("cv.lv")
    job = CvLv.parse(PAGE1[0])
    jid, new1 = store.upsert(job, run)
    jid2, new2 = store.upsert(job, run)
    assert (new1, new2) == (True, False) and jid == jid2
    r = store.db.execute(
        "SELECT raw->>'positionTitle' AS t, tags, published_at FROM jobs").fetchone()
    assert r["t"] == "DevOps Engineer(DevOps Inženieris)"   # jsonb, queryable
    assert "Terraform" in r["tags"]                          # real text[] array
    assert r["published_at"].year == 2026                    # real timestamp


def test_pg_inbox_and_rescore_on_config_change():
    import run as cli
    store = _store()
    _load_all(store)
    assert cli.rescore(store, _cfg()) == 4
    assert cli.rescore(store, _cfg()) == 0
    titles = [r["title"] for r in store.inbox()]
    assert titles == ["DevOps Engineer(DevOps Inženieris)", "Backend programmētājs (Python)"]
    assert cli.rescore(store, _cfg(min_score=20)) == 4
    assert [r["title"] for r in store.inbox()] == ["DevOps Engineer(DevOps Inženieris)"]


def test_pg_inbox_filters_by_run_and_date():
    import run as cli
    store = _store()
    run = _load_all(store)
    cli.rescore(store, _cfg())
    assert len(store.inbox(run_ids=[run])) == 2
    assert store.inbox(run_ids=[]) == []
    assert len(store.inbox(only_new_since="2000-01-01T00:00:00Z")) == 2
    assert store.inbox(only_new_since="2999-01-01T00:00:00Z") == []


def test_pg_hidden_and_applied_leave_inbox():
    import run as cli
    store = _store()
    _load_all(store)
    cli.rescore(store, _cfg())
    ids = [r["id"] for r in store.inbox()]
    store.set_status(ids[0], "applied", cv_file="my_CV_Indra.tex")
    store.set_status(ids[1], "saved")
    assert [r["status"] for r in store.inbox()] == ["saved"]
    store.set_status(ids[0], "interview", notes="call on Friday")   # cv_file kept
    app = store.db.execute("SELECT * FROM v_applications").fetchone()
    assert app["status"] == "interview" and app["cv_file"] == "my_CV_Indra.tex"
    assert app["applied_at"] is not None and app["notes"] == "call on Friday"


def test_pg_expired_and_cross_board_duplicates():
    import run as cli
    store = _store()
    _load_all(store)
    dup = CvLv.parse(PAGE1[0]); dup.source, dup.source_id = "otherboard", "x1"
    dup.company = 'SIA "ACME"'
    old = CvLv.parse(vac(1, "DevOps inženieris", "Terraform, Kubernetes"))
    old.expires = old.expires.replace(year=2025)
    run = store.start_run("otherboard")
    store.upsert(dup, run); store.upsert(old, run)
    cli.rescore(store, _cfg())
    titles = [r["title"] for r in store.inbox()]
    assert titles.count("DevOps Engineer(DevOps Inženieris)") == 1
    assert "DevOps inženieris" not in titles


def test_pg_edited_listing_gets_rescored():
    import run as cli
    store = _store()
    _load_all(store)
    cli.rescore(store, _cfg())
    edited = CvLv.parse(PAGE2[1]); edited.description += " Kubernetes, Terraform."
    store.upsert(edited, store.start_run("cv.lv"))
    assert cli.rescore(store, _cfg()) == 1
    same = CvLv.parse(PAGE2[0])                         # unchanged -> stays scored
    store.upsert(same, store.start_run("cv.lv"))
    assert cli.rescore(store, _cfg()) == 0


def test_pg_full_text_search():
    store = _store()
    _load_all(store)
    rows = store.db.execute(
        "SELECT title FROM jobs WHERE search @@ websearch_to_tsquery('simple', %(q)s) "
        "ORDER BY title", {"q": "docker -terraform"}).fetchall()
    assert [r["title"] for r in rows] == ["Backend programmētājs (Python)"]


def test_pg_cli_end_to_end(capsys=None):
    import run as cli
    _store()
    from jobscout.storage_pg import PgStore
    store = PgStore(DSN)
    _load_all(store)
    cfg_path = os.path.join(os.path.dirname(HERE), "config.toml")
    assert cli.main(["--config", cfg_path, "--db-url", DSN, "list"]) == 0
    assert cli.main(["--config", cfg_path, "--db-url", DSN, "mark",
                     str(store.inbox()[0]["id"]), "hidden"]) == 0


if __name__ == "__main__":
    if not DSN:
        print("JOBSCOUT_TEST_DSN not set, skipping Postgres tests")
        sys.exit(0)
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn(); print("ok", name)
