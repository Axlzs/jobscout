"""run.py: the fetch pipeline and the CLI commands, on a temp SQLite file."""
import argparse
import csv
import json
from decimal import Decimal

import pytest

import jobscout.storage_pg as storage_pg
import jobscout.telegram_bot as tg
import run as cli
from fakes import FILTER, PAGE1, PAGE2, RELEVANT, cfg, load_all
from jobscout.sources.base import Source
from jobscout.sources.cvlv import CvLv
from jobscout.storage import Store


class GoodSource(Source):
    name = "good"
    built = []                                       # options of every instance created

    def __init__(self, session, **options):
        super().__init__(session, **options)
        GoodSource.built.append(options)

    def fetch(self):
        for v in PAGE1 + PAGE2:
            job = CvLv.parse(v)
            job.source = self.name
            yield job


class BrokenSource(Source):
    """Yields one listing, then the site falls over."""
    name = "broken"

    def fetch(self):
        job = CvLv.parse(PAGE1[0])
        job.source, job.source_id = self.name, "b1"
        yield job
        raise ConnectionError("site is down")


@pytest.fixture
def fake_boards(monkeypatch):
    GoodSource.built = []
    monkeypatch.setattr(cli, "REGISTRY", {"good": GoodSource, "broken": BrokenSource})
    monkeypatch.setattr(cli, "PoliteSession", lambda **kw: object())


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "jobs.sqlite")


def write_config(tmp_path, sources=()) -> str:
    lines = []
    for s in sources:
        lines.append("[[sources]]")
        lines += [f"{k} = {json.dumps(v)}" for k, v in s.items()]
    lines += ["[filter]", f"min_score = {FILTER.min_score}",
              f"exclude_in_title = {json.dumps(FILTER.exclude_in_title, ensure_ascii=False)}",
              "[filter.terms]"]
    lines += [f"{json.dumps(t, ensure_ascii=False)} = {w}" for t, w in FILTER.terms.items()]
    path = tmp_path / "config.toml"
    path.write_text("\n".join(lines), encoding="utf-8")
    return str(path)


# ---------------------------------------------------------------- fetch

def test_fetch_survives_a_broken_source_and_skips_disabled(fake_boards, db):
    config = cfg(sources=[{"type": "broken"}, {"type": "good", "max_pages": 2},
                          {"type": "good", "enabled": False}])
    store = Store(db)
    run_ids = cli.fetch(store, config)

    assert len(run_ids) == 2
    assert GoodSource.built == [{"max_pages": 2}]          # disabled one never built
    runs = store.db.execute("SELECT * FROM scrape_runs ORDER BY id").fetchall()
    assert [(r["source"], r["status"], r["fetched"], r["new"]) for r in runs] == [
        ("broken", "failed", 1, 1), ("good", "ok", 4, 4)]
    assert runs[0]["error"] == "ConnectionError: site is down"
    assert config["sources"][2] == {"type": "good", "enabled": False}   # config untouched
    # everything got scored; the duplicate ad from "broken" is collapsed in the inbox
    assert store.db.execute("SELECT count(*) FROM job_scores").fetchone()[0] == 5
    assert [r["title"] for r in store.inbox(run_ids=run_ids)] == RELEVANT


def test_second_fetch_finds_nothing_new(fake_boards, db):
    store = Store(db)
    config = cfg(sources=[{"type": "good"}])
    cli.fetch(store, config)
    second = cli.fetch(store, config)
    assert store.db.execute("SELECT new FROM scrape_runs WHERE id = ?", second).fetchone()[0] == 0
    assert store.inbox(run_ids=second) == []


def test_fetch_command_notifies_new_relevant_jobs_once(fake_boards, db, tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_TOKEN", "123456:TEST-TOKEN")
    sent = []
    monkeypatch.setattr(tg, "send_job", lambda r: sent.append(r["title"]))
    config = write_config(tmp_path, [{"type": "good"}])
    assert cli.main(["--config", config, "--db", db, "fetch"]) == 0
    assert sent == RELEVANT
    assert cli.main(["--config", config, "--db", db, "fetch"]) == 0
    assert sent == RELEVANT                                   # nothing sent twice


def test_fetch_no_notify_mutes_that_run_for_good(fake_boards, db, tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_TOKEN", "123456:TEST-TOKEN")
    monkeypatch.setattr(tg, "send_job", lambda r: pytest.fail("should not send"))
    config = write_config(tmp_path, [{"type": "good"}])
    assert cli.main(["--config", config, "--db", db, "fetch", "--no-notify"]) == 0
    assert [r["title"] for r in Store(db).db.execute(
        "SELECT title FROM v_inbox ORDER BY score DESC")] == RELEVANT      # still in the inbox
    assert cli.main(["--config", config, "--db", db, "fetch"]) == 0        # not sent later either


def test_fetch_without_telegram_token_still_works(fake_boards, db, tmp_path, monkeypatch):
    monkeypatch.setattr(tg, "send_job", lambda r: pytest.fail("should not send"))
    config = write_config(tmp_path, [{"type": "good"}])
    assert cli.main(["--config", config, "--db", db, "fetch"]) == 0


def test_no_command_fetches_and_shows_new(fake_boards, db, tmp_path, capsys):
    config = write_config(tmp_path, [{"type": "good"}])
    assert cli.main(["--config", config, "--db", db]) == 0
    out = capsys.readouterr().out
    assert "2 relevant open jobs" in out and RELEVANT[0] in out


# ---------------------------------------------------------------- list / mark / rescore

@pytest.fixture
def loaded(db, tmp_path):
    load_all(Store(db))
    return ["--config", write_config(tmp_path), "--db", db]


def test_list(loaded, capsys):
    assert cli.main([*loaded, "list"]) == 0
    out = capsys.readouterr().out
    assert "2 relevant open jobs" in out
    assert all(t in out for t in RELEVANT)
    assert "matched: devops, terraform" in out


def test_list_new(loaded, capsys):
    assert cli.main([*loaded, "list", "--new", "1"]) == 0
    assert "2 relevant open jobs" in capsys.readouterr().out


def test_list_csv(loaded, tmp_path):
    out = tmp_path / "out.csv"
    assert cli.main([*loaded, "list", "--csv", str(out)]) == 0
    rows = list(csv.DictReader(out.open(encoding="utf-8")))
    assert [r["title"] for r in rows] == RELEVANT
    assert rows[0]["matched"].startswith("devops, terraform")      # joined, not JSON


def test_mark_and_rescore(loaded, db, capsys):
    assert cli.main([*loaded, "rescore"]) == 0
    assert "re-scored 4 listings" in capsys.readouterr().out
    job_id = Store(db).inbox()[0]["id"]
    assert cli.main([*loaded, "mark", str(job_id), "applied", "--cv", "cv.tex"]) == 0
    assert f"job #{job_id} -> applied" in capsys.readouterr().out
    app = Store(db).db.execute("SELECT * FROM v_applications").fetchone()
    assert app["cv_file"] == "cv.tex" and app["status"] == "applied"


def test_mark_rejects_unknown_status(loaded):
    with pytest.raises(SystemExit):
        cli.main([*loaded, "mark", "1", "ghosted"])


# ---------------------------------------------------------------- resend

def test_resend_top_jobs_and_explicit_ids(db, monkeypatch):
    sent = []
    monkeypatch.setattr(tg, "send_job", lambda r: sent.append(r["id"]))
    store = Store(db)
    load_all(store)
    assert cli.resend(store, cfg(), [], limit=1, days=None) == 1
    top, second = [r["id"] for r in store.inbox()]
    assert sent == [top]
    assert cli.resend(store, cfg(), [second], limit=1, days=None) == 1
    assert sent == [top, second]


def test_resend_reports_failures_and_keeps_going(db, monkeypatch, capsys):
    store = Store(db)
    load_all(store)
    cli.rescore(store, cfg())
    top, second = [r["id"] for r in store.inbox()]

    def send(r):
        if r["id"] == top:
            raise RuntimeError("Telegram 400: bad request")

    monkeypatch.setattr(tg, "send_job", send)
    assert cli.resend(store, cfg(), [], limit=5, days=1) == 1
    assert f"not sent: {top}" in capsys.readouterr().out


# ---------------------------------------------------------------- helpers

def test_open_store_precedence(monkeypatch, tmp_path):
    monkeypatch.setattr(storage_pg, "PgStore", lambda url: ("pg", url))
    args = argparse.Namespace(db_url=None, db=str(tmp_path / "x.sqlite"))
    assert isinstance(cli.open_store(args, {"database": {}}), Store)
    assert cli.open_store(args, {"database": {"url": "cfg"}}) == ("pg", "cfg")
    monkeypatch.setenv("DATABASE_URL", "env")
    assert cli.open_store(args, {"database": {"url": "cfg"}}) == ("pg", "env")
    args.db_url = "flag"
    assert cli.open_store(args, {"database": {"url": "cfg"}}) == ("pg", "flag")


@pytest.mark.parametrize("lo, hi, expected", [
    (3000, 4500, "3000-4500"), (3000, None, "from 3000"), (None, 4500, "up to 4500"),
    (None, None, ""), (Decimal("3000.00"), Decimal("4500.00"), "3000-4500")])
def test_format_pay(lo, hi, expected):
    assert cli.format_pay(lo, hi) == expected


def test_show_handles_postgres_rows(capsys):
    row = {"id": 7, "score": 14.0, "title": "DevOps", "company": None,
           "salary_from": Decimal("3000.00"), "salary_to": None, "remote_type": None,
           "status": "saved", "url": "https://x", "matched": ["devops", "aws"]}
    cli.show([row])
    out = capsys.readouterr().out
    assert "*#7" in out and "from 3000" in out and "matched: devops, aws" in out
