"""Postgres-only features. The scenarios shared with SQLite live in test_storage.py.

Needs a THROWAWAY database: every test drops and recreates the jobscout tables.

    createdb jobscout_test
    JOBSCOUT_TEST_DSN=postgresql://localhost/jobscout_test python -m pytest

Skipped when JOBSCOUT_TEST_DSN isn't set (but required in CI).
"""
import pytest

import run as cli
from conftest import PG_DSN, ROOT
from fakes import PAGE1, cfg, load_all
from jobscout.sources.cvlv import CvLv

pytestmark = pytest.mark.pg


def test_pg_native_types(pg):
    run = pg.start_run("cv.lv")
    pg.upsert(CvLv.parse(PAGE1[0]), run)
    r = pg.db.execute(
        "SELECT raw->>'positionTitle' AS t, tags, published_at FROM jobs").fetchone()
    assert r["t"] == "DevOps Engineer(DevOps Inženieris)"   # jsonb, queryable
    assert "Terraform" in r["tags"]                          # real text[] array
    assert r["published_at"].tzinfo is not None              # real timestamptz


def test_pg_matched_terms_are_an_array(pg):
    load_all(pg)
    cli.rescore(pg, cfg())
    assert "terraform" in pg.inbox()[0]["matched"]


def test_pg_full_text_search(pg):
    load_all(pg)
    rows = pg.db.execute(
        "SELECT title FROM jobs WHERE search @@ websearch_to_tsquery('simple', %(q)s) "
        "ORDER BY title", {"q": "docker -terraform"}).fetchall()
    assert [r["title"] for r in rows] == ["Backend programmētājs (Python)"]


def test_pg_schema_can_be_applied_again(pg):
    from jobscout.storage_pg import PgStore
    load_all(pg)
    again = PgStore(PG_DSN)                         # run.py does this on every start
    try:
        assert again.db.execute("SELECT count(*) AS n FROM jobs").fetchone()["n"] == 4
    finally:
        again.db.close()


def test_pg_cli_end_to_end(pg, capsys):
    load_all(pg)
    config = str(ROOT / "config.toml")
    assert cli.main(["--config", config, "--db-url", PG_DSN, "list"]) == 0
    job_id = pg.inbox()[0]["id"]
    pg.commit()                                      # release the read before the CLI writes
    assert cli.main(["--config", config, "--db-url", PG_DSN, "mark", str(job_id), "hidden"]) == 0
    assert job_id not in [r["id"] for r in pg.inbox()]
    assert "relevant open jobs" in capsys.readouterr().out
