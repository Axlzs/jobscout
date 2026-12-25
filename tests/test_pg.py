"""Postgres-only features. The scenarios shared with SQLite live in test_storage.py.

Needs a THROWAWAY database: every test drops and recreates the jobscout tables.

    createdb jobscout_test
    JOBSCOUT_TEST_DSN=postgresql://localhost/jobscout_test python -m pytest

Skipped when JOBSCOUT_TEST_DSN isn't set (but required in CI).
"""
import pytest

import run as cli
from conftest import PG_DSN, ROOT
from fakes import PAGE1, RELEVANT, cfg, load_all, vac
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


def test_pg_semi_relevant_needs_a_matching_term(pg):
    run = load_all(pg)
    pg.upsert(CvLv.parse(vac(1, "Tester", "Python")), run)        # below min_score
    pg.upsert(CvLv.parse(vac(2, "Pavārs", "Virtuve")), run)       # matches nothing
    cli.rescore(pg, cfg())
    # the two excluded titles from load_all are left out as well
    assert {r["title"] for r in pg.semi_relevant()} == {*RELEVANT, "Tester"}
    marked = next(r["id"] for r in pg.semi_relevant() if r["title"] == "Tester")
    pg.set_status(marked, "hidden")
    assert {r["title"] for r in pg.semi_relevant()} == set(RELEVANT)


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


def test_pg_schema_upgrades_outdated_views(pg):
    """A database created before v_applications gained its id column
    (CREATE OR REPLACE VIEW can't add a column in front)."""
    from jobscout.storage_pg import PgStore
    pg.db.execute("DROP VIEW v_applications")
    pg.db.execute("CREATE VIEW v_applications AS "
                  "SELECT j.title, j.company, j.url FROM jobs j")
    pg.commit()
    again = PgStore(PG_DSN)
    try:
        cols = [c.name for c in again.db.execute("SELECT * FROM v_applications").description]
        assert cols[0] == "id"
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
