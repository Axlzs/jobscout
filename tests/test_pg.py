"""Postgres features the store relies on: native types, full-text search."""
import run as cli
from conftest import ROOT
from fakes import PAGE1, RELEVANT, cfg, load_all, vac
from jobscout.sources.cvlv import CvLv
from jobscout.storage_pg import OWNER_ID


def test_native_types(store):
    run = store.start_run("cv.lv")
    store.upsert(CvLv.parse(PAGE1[0]), run)
    r = store.db.execute(
        "SELECT raw->>'positionTitle' AS t, tags, published_at FROM jobs").fetchone()
    assert r["t"] == "DevOps Engineer(DevOps Inženieris)"   # jsonb, queryable
    assert "Terraform" in r["tags"]                          # real text[] array
    assert r["published_at"].tzinfo is not None              # real timestamptz


def test_matched_terms_are_an_array(store):
    load_all(store)
    cli.rescore(store, cfg(), OWNER_ID)
    assert "terraform" in store.inbox(OWNER_ID)[0]["matched"]


def test_semi_relevant_needs_a_matching_term(store):
    run = load_all(store)
    store.upsert(CvLv.parse(vac(1, "Tester", "Python")), run)        # below min_score
    store.upsert(CvLv.parse(vac(2, "Pavārs", "Virtuve")), run)       # matches nothing
    cli.rescore(store, cfg(), OWNER_ID)
    # the two excluded titles from load_all are left out as well
    assert {r["title"] for r in store.semi_relevant(OWNER_ID)} == {*RELEVANT, "Tester"}
    marked = next(r["id"] for r in store.semi_relevant(OWNER_ID) if r["title"] == "Tester")
    store.set_status(OWNER_ID, marked, "hidden")
    assert {r["title"] for r in store.semi_relevant(OWNER_ID)} == set(RELEVANT)


def test_full_text_search(store):
    load_all(store)
    rows = store.db.execute(
        "SELECT title FROM jobs WHERE search @@ websearch_to_tsquery('simple', %(q)s) "
        "ORDER BY title", {"q": "docker -terraform"}).fetchall()
    assert [r["title"] for r in rows] == ["Backend programmētājs (Python)"]


def test_cli_end_to_end(store, dsn, capsys):
    load_all(store)
    config = str(ROOT / "config.toml")
    assert cli.main(["--config", config, "--db-url", dsn, "list"]) == 0
    job_id = store.inbox(OWNER_ID)[0]["id"]
    store.commit()                                      # release the read before the CLI writes
    assert cli.main(["--config", config, "--db-url", dsn, "mark", str(job_id), "hidden"]) == 0
    assert job_id not in [r["id"] for r in store.inbox(OWNER_ID)]
    assert "relevant open jobs" in capsys.readouterr().out
