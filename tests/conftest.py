"""Shared pytest setup.

Runs before any test module imports run.py or telegram_bot.py. Both call
load_dotenv() on import, which would pull the real Supabase URL and bot token
from a local .env. load_dotenv() never overrides a variable that is already
set, so pinning them here keeps every test away from production.
"""
import os
import socket
from pathlib import Path

os.environ["DATABASE_URL"] = ""                 # -> run.py refuses to start without --db-url
os.environ["TELEGRAM_TOKEN"] = "123456:TEST-TOKEN"
os.environ["TELEGRAM_CHAT_ID"] = "4242"

import pytest
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent
PG_DSN = os.environ.get("JOBSCOUT_TEST_DSN")

if PG_DSN and PG_DSN == dotenv_values(ROOT / ".env").get("DATABASE_URL"):
    pytest.exit("JOBSCOUT_TEST_DSN is your real DATABASE_URL; the Postgres tests "
                "drop all tables, point it at a throwaway database instead", returncode=2)

PG_RESET = """
SELECT pg_terminate_backend(pid) FROM pg_stat_activity
 WHERE datname = current_database() AND pid <> pg_backend_pid();
DROP VIEW  IF EXISTS v_inbox, v_applications, v_user_inbox, v_user_applications;
DROP TABLE IF EXISTS notifications, job_tracking, job_scores, preferences, users,
                     jobs, scrape_runs, schema_version CASCADE;
"""


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """Fail loudly if a test reaches for the internet. Local Postgres is fine
    (psycopg talks through libpq, not Python sockets, anyway)."""
    local = {"127.0.0.1", "::1", "localhost"}
    real_getaddrinfo, real_connect = socket.getaddrinfo, socket.socket.connect

    def getaddrinfo(host, *a, **kw):
        if host not in local:
            raise RuntimeError(f"test tried to resolve {host!r}; mock the network")
        return real_getaddrinfo(host, *a, **kw)

    def connect(self, address):
        if self.family != socket.AF_UNIX and address[0] not in local:
            raise RuntimeError(f"test tried to connect to {address!r}; mock the network")
        return real_connect(self, address)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket.socket, "connect", connect)
    # run.notify() only sends when this is set; tests that want it set it themselves
    monkeypatch.delenv("TELEGRAM_TOKEN", raising=False)


@pytest.fixture
def dsn():
    """URL of an emptied test database, or skip when there isn't one."""
    if not PG_DSN:
        if os.environ.get("CI"):
            pytest.fail("JOBSCOUT_TEST_DSN must be set in CI so Postgres tests run")
        pytest.skip("JOBSCOUT_TEST_DSN not set")
    import psycopg
    with psycopg.connect(PG_DSN, autocommit=True) as c:
        c.execute(PG_RESET)
    return PG_DSN


@pytest.fixture
def store(dsn):
    from jobscout.storage_pg import PgStore
    s = PgStore(dsn)
    yield s
    s.close()          # an open transaction would block the next test's DROP TABLE
