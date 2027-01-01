"""Upgrading older databases. schema_v1.sql (single user) and schema_v2.sql are
frozen copies of the schema as it was then."""
import psycopg
import pytest
from psycopg.rows import dict_row

import jobscout.storage_pg as storage_pg
import run as cli
from conftest import ROOT
from fakes import RELEVANT, cfg, load_all
from jobscout.storage_pg import OWNER_ID, SCHEMA_VERSION, PgStore, SchemaMismatch, migrate

V1 = (ROOT / "tests" / "schema_v1.sql").read_text(encoding="utf-8")
V2 = (ROOT / "tests" / "schema_v2.sql").read_text(encoding="utf-8")


@pytest.fixture
def v1(dsn):
    """An old database: 4 jobs, all scored, one applied and one hidden."""
    s = PgStore.__new__(PgStore)                       # skip the version check
    s.db = psycopg.connect(dsn, row_factory=dict_row)
    s.db.execute(V1)
    load_all(s)
    s.db.execute("INSERT INTO job_scores (job_id, score, matched, is_relevant, filter_hash) "
                 "SELECT id, 9, '{devops}', true, 'old' FROM jobs")
    s.db.execute("INSERT INTO job_tracking (job_id, status, cv_file, applied_at, notes) "
                 "SELECT id, 'applied', 'cv.tex', '2026-11-01', 'called' FROM jobs WHERE title = %s",
                 (RELEVANT[0],))
    s.db.execute("INSERT INTO job_tracking (job_id, status) "
                 "SELECT id, 'hidden' FROM jobs WHERE title = %s", (RELEVANT[1],))
    s.commit()
    s.close()
    return dsn


def dump(dsn, table, cols):
    with psycopg.connect(dsn) as c:
        return c.execute(f"SELECT {cols} FROM {table} ORDER BY 1").fetchall()


SCORES = ("job_scores", "job_id, score, matched, is_relevant, filter_hash, scored_at")
TRACKING = ("job_tracking", "job_id, status, cv_file, applied_at, notes, updated_at")
JOBS = ("jobs", "id, source_id, title, first_seen_at, raw::text")


def test_nothing_is_lost_and_it_all_belongs_to_the_owner(v1):
    before = [dump(v1, *t) for t in (SCORES, TRACKING, JOBS)]
    assert migrate(v1) == {"from": 1, "migrated": True, "scores": 4, "tracking": 2}
    assert [dump(v1, *t) for t in (SCORES, TRACKING, JOBS)] == before
    assert dump(v1, "job_scores", "DISTINCT user_id") == [(OWNER_ID,)]
    store = PgStore(v1)
    [app] = store.applications(OWNER_ID)
    assert (app["title"], app["cv_file"], app["notes"]) == (RELEVANT[0], "cv.tex", "called")
    assert cli.rescore(store, cfg(), OWNER_ID) == 4                       # and it works as usual
    store.close()


def test_running_it_twice_is_harmless(v1):
    migrate(v1)
    assert migrate(v1) == {"from": SCHEMA_VERSION, "migrated": False}
    assert len(dump(v1, *TRACKING)) == 2


def test_old_database_is_refused_and_left_alone(v1):
    before = dump(v1, *TRACKING)
    with pytest.raises(SchemaMismatch, match="run.py migrate"):
        PgStore(v1)
    assert dump(v1, *TRACKING) == before
    assert dump(v1, "to_regclass('public.users')", "1, to_regclass") == [(1, None)]


def test_failure_halfway_changes_nothing(v1, monkeypatch):
    before = dump(v1, *TRACKING)
    monkeypatch.setattr(storage_pg, "SCHEMA", storage_pg.SCHEMA + "SELECT 1/0;")
    with pytest.raises(psycopg.errors.DivisionByZero):
        migrate(v1)
    assert dump(v1, *TRACKING) == before
    assert len(dump(v1, "v_applications", "id")) == 1


@pytest.fixture
def v2(dsn):
    """A version 2 database in use: two users, saved preferences, a status."""
    with psycopg.connect(dsn) as c:
        c.execute(V2)
        c.execute("INSERT INTO users (name, email) VALUES ('Anna', 'anna@example.com')")
        c.execute("INSERT INTO preferences (user_id, terms, min_score, max_per_day) "
                  "VALUES (2, '{\"python\": 2}', 1, 7)")
        c.execute("INSERT INTO jobs (source, source_id, url, title, content_hash, fingerprint, "
                  "salary_to) VALUES ('cv.lv', '1', 'u', 'Python dev', 'h', 'f', 1500)")
        c.execute("INSERT INTO job_scores VALUES (2, 1, 6, '{python}', true, 'old')")
        c.execute("INSERT INTO job_tracking (user_id, job_id, status, notes) "
                  "VALUES (2, 1, 'saved', 'nice')")
    return dsn


def test_version_2_keeps_everything(v2):
    tables = [("users", "*"), ("job_scores", "*"), ("job_tracking", "*"), ("jobs", "*"),
              ("preferences", "user_id, terms, exclude_in_title, title_multiplier, min_score, "
                              "max_per_day, updated_at")]
    before = [dump(v2, *t) for t in tables]
    with pytest.raises(SchemaMismatch, match="run.py migrate"):
        PgStore(v2)
    assert migrate(v2) == {"from": 2, "migrated": True}
    assert migrate(v2) == {"from": SCHEMA_VERSION, "migrated": False}
    assert [dump(v2, *t) for t in tables] == before
    store = PgStore(v2)
    assert store.preferences(2)["min_salary"] is None
    assert cli.rescore(store, cfg(), 2) == 1 and len(store.inbox(2)) == 1    # nothing is hidden
    store.close()


def test_version_2_failure_changes_nothing(v2, monkeypatch):
    monkeypatch.setitem(storage_pg.STEPS, 2, storage_pg.STEPS[2] + "; SELECT 1/0")
    with pytest.raises(psycopg.errors.DivisionByZero):
        migrate(v2)
    assert dump(v2, "schema_version", "version") == [(2,)]


@pytest.mark.parametrize("old", ["v1", "v2"])
def test_migrated_and_new_databases_are_identical(old, request):
    v1 = request.getfixturevalue(old)
    def structure():
        with psycopg.connect(v1) as c:
            return (c.execute("SELECT table_name, column_name, data_type, is_nullable, column_default "
                              "FROM information_schema.columns WHERE table_schema = 'public' "
                              "ORDER BY 1, ordinal_position").fetchall(),
                    c.execute("SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid) "
                              "FROM pg_constraint WHERE connamespace = 'public'::regnamespace "
                              "ORDER BY 1, 2").fetchall(),
                    c.execute("SELECT indexdef FROM pg_indexes WHERE schemaname = 'public' "
                              "ORDER BY 1").fetchall(),
                    c.execute("SELECT relname, relrowsecurity, reloptions FROM pg_class WHERE relkind "
                              "IN ('r', 'v') AND relnamespace = 'public'::regnamespace "
                              "ORDER BY 1").fetchall())
    migrate(v1)
    migrated = structure()
    with psycopg.connect(v1, autocommit=True) as c:
        c.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
    PgStore(v1).close()
    assert structure() == migrated


def test_old_code_starting_up_does_not_break_the_new_views(v1):
    """The deployed dashboard may restart between the migration and the deploy."""
    migrate(v1)
    with psycopg.connect(v1) as c:
        c.execute(V1)
    store = PgStore(v1)
    assert len(store.applications(OWNER_ID)) == 1
    store.close()


def test_migrate_command_asks_first(v1, tmp_path, monkeypatch, capsys):
    args = ["--config", str(ROOT / "config.toml"), "--db-url", v1]
    monkeypatch.setattr("builtins.input", lambda _: "no")
    assert cli.main([*args, "migrate"]) == 1
    with pytest.raises(SystemExit, match="run.py migrate"):
        cli.main([*args, "list"])
    monkeypatch.setattr("builtins.input", lambda _: "yes")
    assert cli.main([*args, "migrate"]) == 0
    assert "2 job statuses now belong to user 1" in capsys.readouterr().out
    assert cli.main([*args, "migrate", "--yes"]) == 0
    assert "nothing to migrate" in capsys.readouterr().out
