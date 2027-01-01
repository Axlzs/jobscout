"""PostgreSQL store. Schema lives in schema_pg.sql.

Everything about a listing itself is shared; scores, statuses and the inbox
belong to a user, so those methods all take a user_id. It has no default on
purpose: forgetting it should be an error, not someone else's data.
"""
from __future__ import annotations

from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .models import Job
from .storage import _content_hash, fingerprint

SCHEMA_VERSION = 3
OWNER_ID = 1          # the first user; owns everything from before there were users
SCHEMA = (Path(__file__).parent / "schema_pg.sql").read_text(encoding="utf-8")

# One atomic statement: insert, or refresh the existing row. The CTE reads the
# row as it was *before* this statement, so we can tell whether the text changed.
UPSERT_JOB = """
WITH old AS (
    SELECT content_hash FROM jobs WHERE source = %(source)s AND source_id = %(source_id)s
)
INSERT INTO jobs (source, source_id, url, title, company, location, remote_type,
                  salary_from, salary_to, published_at, expires_at, description,
                  tags, raw, content_hash, fingerprint, first_run_id, last_run_id)
VALUES (%(source)s, %(source_id)s, %(url)s, %(title)s, %(company)s, %(location)s,
        %(remote_type)s, %(salary_from)s, %(salary_to)s, %(published_at)s,
        %(expires_at)s, %(description)s, %(tags)s, %(raw)s, %(content_hash)s,
        %(fingerprint)s, %(run_id)s, %(run_id)s)
ON CONFLICT (source, source_id) DO UPDATE SET
    url = EXCLUDED.url, title = EXCLUDED.title, company = EXCLUDED.company,
    location = EXCLUDED.location, remote_type = EXCLUDED.remote_type,
    salary_from = EXCLUDED.salary_from, salary_to = EXCLUDED.salary_to,
    published_at = EXCLUDED.published_at, expires_at = EXCLUDED.expires_at,
    description = EXCLUDED.description, tags = EXCLUDED.tags, raw = EXCLUDED.raw,
    fingerprint = EXCLUDED.fingerprint,
    last_seen_at = now(),
    last_run_id = EXCLUDED.last_run_id,
    last_changed_at = CASE WHEN jobs.content_hash = EXCLUDED.content_hash
                           THEN jobs.last_changed_at ELSE now() END,
    content_hash = EXCLUDED.content_hash
RETURNING id,
          (xmax = 0) AS inserted,                        -- xmax = 0 means a fresh row
          (SELECT content_hash FROM old) IS DISTINCT FROM content_hash AS changed
"""

UPSERT_SCORE = """
INSERT INTO job_scores (user_id, job_id, score, matched, is_relevant, filter_hash, scored_at)
VALUES (%(user_id)s, %(job_id)s, %(score)s, %(matched)s, %(relevant)s, %(filter_hash)s, now())
ON CONFLICT (user_id, job_id) DO UPDATE SET
    score = EXCLUDED.score, matched = EXCLUDED.matched,
    is_relevant = EXCLUDED.is_relevant, filter_hash = EXCLUDED.filter_hash,
    scored_at = now()
"""

SET_STATUS = """
INSERT INTO job_tracking (user_id, job_id, status, cv_file, applied_at, notes, updated_at)
VALUES (%(user_id)s, %(job_id)s, %(status)s, %(cv_file)s,
        CASE WHEN %(status)s = 'applied' THEN now() END, %(notes)s, now())
ON CONFLICT (user_id, job_id) DO UPDATE SET
    status     = EXCLUDED.status,
    cv_file    = COALESCE(EXCLUDED.cv_file, job_tracking.cv_file),
    applied_at = COALESCE(job_tracking.applied_at, EXCLUDED.applied_at),
    notes      = COALESCE(EXCLUDED.notes, job_tracking.notes),
    updated_at = now()
"""


def _email(address: str | None) -> str | None:
    return address.strip().lower() if address else None


class SchemaMismatch(RuntimeError):
    """The database was made by an older or newer version of this code."""


def db_version(db) -> int:
    """0 = empty database, 1 = from before there were users."""
    r = db.execute("SELECT to_regclass('public.schema_version') IS NOT NULL AS versioned, "
                   "to_regclass('public.jobs') IS NOT NULL AS has_jobs").fetchone()
    if r["versioned"]:
        return db.execute("SELECT version FROM schema_version").fetchone()["version"]
    return 1 if r["has_jobs"] else 0


# What to run on a database of each version to bring it to the next one. Version 1
# isn't here: migrate() rebuilds it straight from SCHEMA.
STEPS = {
    2: "ALTER TABLE preferences ADD COLUMN min_salary integer CHECK (min_salary > 0)",
}


def migrate(dsn: str) -> dict:
    """Bring an older database up to date. Scores and statuses from version 1 go to
    the owner. One transaction: it either all happens or nothing does."""
    with psycopg.connect(dsn, row_factory=dict_row) as db:     # commits, or rolls back on error
        db.execute("SELECT pg_advisory_xact_lock(hashtext('jobscout-schema'))")
        version = db_version(db)
        if version == 0 or version >= SCHEMA_VERSION:
            return {"from": version, "migrated": False}
        if version > 1:
            for v in range(version, SCHEMA_VERSION):
                db.execute(STEPS[v])
            db.execute("UPDATE schema_version SET version = %s", (SCHEMA_VERSION,))
            return {"from": version, "migrated": True}
        db.execute("LOCK TABLE jobs, job_scores, job_tracking IN ACCESS EXCLUSIVE MODE")
        db.execute("""
            CREATE TEMP TABLE old_scores   ON COMMIT DROP AS TABLE job_scores;
            CREATE TEMP TABLE old_tracking ON COMMIT DROP AS TABLE job_tracking;
            DROP VIEW IF EXISTS v_inbox, v_applications;
            DROP TABLE job_scores, job_tracking;
        """)
        db.execute(SCHEMA)
        scores = db.execute(
            "INSERT INTO job_scores (user_id, job_id, score, matched, is_relevant, filter_hash, "
            "scored_at) SELECT %s, job_id, score, matched, is_relevant, filter_hash, scored_at "
            "FROM old_scores", (OWNER_ID,)).rowcount
        tracking = db.execute(
            "INSERT INTO job_tracking (user_id, job_id, status, cv_file, applied_at, notes, "
            "updated_at) SELECT %s, job_id, status, cv_file, applied_at, notes, updated_at "
            "FROM old_tracking", (OWNER_ID,)).rowcount
        return {"from": 1, "migrated": True, "scores": scores, "tracking": tracking}


class PgStore:
    def __init__(self, dsn: str):
        self.db = psycopg.connect(dsn, row_factory=dict_row)
        try:
            self._check_schema()
        except BaseException:
            self.db.close()
            raise

    def _check_schema(self):
        version = db_version(self.db)
        if version == 0:              # empty database: create everything
            self.db.execute("SELECT pg_advisory_xact_lock(hashtext('jobscout-schema'))")
            if db_version(self.db) == 0:       # nobody else did it while we waited
                self.db.execute(SCHEMA)
            version = db_version(self.db)
        self.db.commit()
        if version < SCHEMA_VERSION:
            raise SchemaMismatch(f"the database is at version {version}, this code needs "
                                 f"{SCHEMA_VERSION}. Back it up, then run: python run.py migrate")
        if version > SCHEMA_VERSION:
            raise SchemaMismatch(f"the database is at version {version}, newer than this code "
                                 f"({SCHEMA_VERSION}). Update the code.")

    def close(self):
        self.db.close()

    # ---------------------------------------------------------- users
    def users(self, active_only: bool = True) -> list[dict]:
        return self.db.execute(
            "SELECT * FROM users WHERE is_active OR %(all)s ORDER BY id",
            {"all": not active_only}).fetchall()

    def user_by_email(self, email: str) -> dict | None:
        """The active user who logs in with this address."""
        return self.db.execute("SELECT * FROM users WHERE email = %(email)s AND is_active",
                               {"email": _email(email)}).fetchone()

    def add_user(self, name: str, email: str | None = None,
                 telegram_chat_id: int | None = None) -> int:
        user_id = self.db.execute(
            "INSERT INTO users (name, email, telegram_chat_id) "
            "VALUES (%(name)s, %(email)s, %(chat)s) RETURNING id",
            {"name": name, "email": _email(email), "chat": telegram_chat_id}).fetchone()["id"]
        self.db.commit()
        return user_id

    def update_user(self, user_id: int, telegram_chat_id: int | None = None,
                    is_active: bool | None = None, email: str | None = None) -> bool:
        """Change what's given, keep the rest. False if there's no such user.
        Someone who is switched back on isn't sent what they missed."""
        row = self.db.execute(
            "UPDATE users SET telegram_chat_id = COALESCE(%(chat)s, telegram_chat_id), "
            "email = COALESCE(%(email)s, email), "
            "notify_from = CASE WHEN %(active)s::boolean AND NOT is_active THEN now() "
            "                   ELSE notify_from END, "
            "is_active = COALESCE(%(active)s, is_active) WHERE id = %(id)s RETURNING id",
            {"id": user_id, "chat": telegram_chat_id, "active": is_active,
             "email": _email(email)}).fetchone()
        self.db.commit()
        return row is not None

    def preferences(self, user_id: int) -> dict | None:
        """The user's filter and daily limit, or None if they never saved any."""
        return self.db.execute(
            "SELECT terms, exclude_in_title, title_multiplier, min_score, min_salary, "
            "max_per_day FROM preferences WHERE user_id = %(user_id)s", {"user_id": user_id}).fetchone()

    def save_preferences(self, user_id: int, filt: dict, max_per_day: int | None = None):
        """`filt` as returned by filtering.check_filter()."""
        self.db.execute(
            "INSERT INTO preferences (user_id, terms, exclude_in_title, title_multiplier, "
            "min_score, min_salary, max_per_day) VALUES (%(user_id)s, %(terms)s, %(exclude_in_title)s, "
            "%(title_multiplier)s, %(min_score)s, %(min_salary)s, COALESCE(%(max)s, 20)) "
            "ON CONFLICT (user_id) DO UPDATE SET terms = EXCLUDED.terms, "
            "exclude_in_title = EXCLUDED.exclude_in_title, "
            "title_multiplier = EXCLUDED.title_multiplier, min_score = EXCLUDED.min_score, "
            "min_salary = EXCLUDED.min_salary, "
            "max_per_day = COALESCE(%(max)s, preferences.max_per_day), updated_at = now()",
            {**filt, "terms": Jsonb(filt["terms"]), "user_id": user_id, "max": max_per_day})
        self.db.commit()

    # ---------------------------------------------------------- notifications
    def to_notify(self, user_id: int, max_per_day: int) -> list[dict]:
        """New jobs this user hasn't been told about, best first, up to what is left
        of today's limit. Only from the last 3 days: enough to retry after a failure,
        without a changed filter digging up everything older."""
        rows = self.db.execute("""
            SELECT i.* FROM v_user_inbox i JOIN users u ON u.id = i.user_id
            WHERE i.user_id = %(user_id)s AND i.status = 'new'
              AND i.first_seen_at >= GREATEST(u.notify_from, now() - interval '3 days')
              AND NOT EXISTS (SELECT 1 FROM notifications n
                              WHERE n.user_id = i.user_id AND n.job_id = i.id)
            ORDER BY i.score DESC, i.id
            LIMIT GREATEST(0, %(max)s - (
                SELECT count(*) FROM notifications n WHERE n.user_id = %(user_id)s
                AND n.sent_at >= date_trunc('day', now(), 'Europe/Riga')))
        """, {"user_id": user_id, "max": max_per_day}).fetchall()
        self.db.commit()          # sending takes a while, don't sit in a transaction
        return rows

    def mark_notified(self, user_id: int, job_id: int):
        self.db.execute("INSERT INTO notifications (user_id, job_id) VALUES (%(u)s, %(j)s) "
                        "ON CONFLICT DO NOTHING", {"u": user_id, "j": job_id})
        self.db.commit()

    def skip_notifications(self):
        """Never notify anyone about the jobs known so far."""
        self.db.execute("UPDATE users SET notify_from = clock_timestamp()")
        self.db.commit()

    # ---------------------------------------------------------- runs
    def start_run(self, source: str) -> int:
        run_id = self.db.execute(
            "INSERT INTO scrape_runs (source) VALUES (%(source)s) RETURNING id",
            {"source": source}).fetchone()["id"]
        self.db.commit()          # visible as 'running' even if the scrape crashes
        return run_id

    def finish_run(self, run_id: int, fetched: int, new: int, error: str | None = None):
        self.db.execute(
            "UPDATE scrape_runs SET finished_at = now(), status = %(status)s, "
            "fetched = %(fetched)s, new = %(new)s, error = %(error)s WHERE id = %(id)s",
            {"status": "failed" if error else "ok", "fetched": fetched, "new": new,
             "error": error, "id": run_id})
        self.db.commit()

    # ---------------------------------------------------------- jobs
    # The *_many methods pipeline their statements: a batch costs about one network
    # round trip instead of one per row, which matters with a remote database.
    def upsert_many(self, jobs: list[Job], run_id: int) -> list[tuple[int, bool]]:
        """Insert or refresh listings. Returns (job_id, is_new) for each, in order."""
        if not jobs:
            return []
        rows = []
        with self.db.cursor() as cur:
            cur.executemany(UPSERT_JOB, [self._job_params(j, run_id) for j in jobs],
                            returning=True)
            while True:                              # one result set per listing
                rows.append(cur.fetchone())
                if not cur.nextset():
                    break
        stale = [r["id"] for r in rows if r["changed"] and not r["inserted"]]
        if stale:                       # text changed -> force a re-score for everyone
            self.db.execute("DELETE FROM job_scores WHERE job_id = ANY(%(ids)s)",
                            {"ids": stale})
        return [(r["id"], bool(r["inserted"])) for r in rows]

    def upsert(self, job: Job, run_id: int) -> tuple[int, bool]:
        """Insert or refresh one listing. Returns (job_id, is_new)."""
        return self.upsert_many([job], run_id)[0]

    @staticmethod
    def _job_params(job: Job, run_id: int) -> dict:
        return {
            "source": job.source, "source_id": job.source_id, "url": job.url,
            "title": job.title, "company": job.company or None,
            "location": job.location or None, "remote_type": job.remote or None,
            "salary_from": job.salary_from, "salary_to": job.salary_to,
            "published_at": job.published, "expires_at": job.expires,
            "description": job.description or None, "tags": list(job.tags),
            "raw": Jsonb(job.raw) if job.raw is not None else None,
            "content_hash": _content_hash(job),
            "fingerprint": fingerprint(job.company, job.title),
            "run_id": run_id,
        }

    # ---------------------------------------------------------- scores
    def save_scores(self, user_id: int, scored: list[tuple[int, Job, bool]],
                    filter_hash: str):
        """Save (job_id, scored job, is_relevant) triples for one user."""
        with self.db.cursor() as cur:
            cur.executemany(UPSERT_SCORE, [
                {"user_id": user_id, "job_id": job_id, "score": job.score,
                 "matched": list(job.matched), "relevant": relevant,
                 "filter_hash": filter_hash}
                for job_id, job, relevant in scored])

    def save_score(self, user_id: int, job_id: int, job: Job, relevant: bool,
                   filter_hash: str):
        self.save_scores(user_id, [(job_id, job, relevant)], filter_hash)

    def unscored(self, user_id: int, filter_hash: str):
        """Jobs never scored for this user, or scored with an older version of their filter."""
        rows = self.db.execute(
            "SELECT j.id, j.source, j.source_id, j.title, j.url, j.company, j.description, j.tags, "
            "j.salary_from, j.salary_to "
            "FROM jobs j "
            "LEFT JOIN job_scores s ON s.job_id = j.id AND s.user_id = %(user_id)s "
            "WHERE s.job_id IS NULL OR s.filter_hash <> %(fh)s",
            {"user_id": user_id, "fh": filter_hash}).fetchall()
        for r in rows:
            yield r["id"], self._job(r)

    def open_jobs(self) -> list[Job]:
        """Every open listing, for trying out a filter. Nothing in it is per user."""
        return [self._job(r) for r in self.db.execute(
            "SELECT source, source_id, title, url, company, description, tags, "
            "salary_from, salary_to FROM jobs "
            "WHERE (expires_at IS NULL OR expires_at >= now()) "
            "AND last_seen_at >= now() - interval '7 days'").fetchall()]

    @staticmethod
    def _job(r: dict) -> Job:
        return Job(source=r["source"], source_id=r["source_id"], title=r["title"], url=r["url"],
                   company=r["company"] or "", description=r["description"] or "",
                   tags=list(r["tags"] or []),
                   salary_from=r["salary_from"], salary_to=r["salary_to"])

    # ---------------------------------------------------------- reading
    def inbox(self, user_id: int, only_new_since: str | None = None,
              run_ids: list[int] | None = None) -> list[dict]:
        """Relevant open jobs. Narrow to first seen after a time, or in given runs."""
        sql, args = "SELECT * FROM v_user_inbox WHERE user_id = %(user_id)s", {"user_id": user_id}
        if only_new_since:
            sql += " AND first_seen_at >= %(since)s::timestamptz"
            args["since"] = only_new_since
        if run_ids is not None:
            if not run_ids:
                return []
            sql += " AND id IN (SELECT id FROM jobs WHERE first_run_id = ANY(%(runs)s))"
            args["runs"] = list(run_ids)
        return self.db.execute(sql + " ORDER BY score DESC", args).fetchall()

    def applications(self, user_id: int) -> list[dict]:
        """What this user applied to and where it stands, newest first."""
        return self.db.execute("SELECT * FROM v_user_applications WHERE user_id = %(user_id)s "
                               "ORDER BY applied_at DESC", {"user_id": user_id}).fetchall()

    def semi_relevant(self, user_id: int) -> list[dict]:
        """Open jobs this user hasn't marked that match at least one filter term, even if they
        score below min_score. Without this limit it would be all of cv.lv."""
        return self.db.execute("""
            SELECT j.id, j.title, j.company, j.remote_type, j.salary_from, j.salary_to,
                j.url, j.expires_at, s.score, s.is_relevant, s.matched
            FROM jobs j
            LEFT JOIN job_tracking t ON t.job_id = j.id AND t.user_id = %(user_id)s
            JOIN job_scores s ON s.job_id = j.id AND s.user_id = %(user_id)s
                             AND s.score > 0   -- 0 = no term, -1 = excluded title
            WHERE t.job_id IS NULL                                  -- never marked = "new"
            AND (j.expires_at IS NULL OR j.expires_at >= now())   -- open, or no expiry date
            AND j.last_seen_at >= now() - interval '7 days'       -- still listed on the board
            ORDER BY j.salary_from DESC NULLS LAST
        """, {"user_id": user_id}).fetchall()

    def set_status(self, user_id: int, job_id: int, status: str,
                   cv_file: str | None = None, notes: str | None = None):
        self.db.execute(SET_STATUS, {"user_id": user_id, "job_id": job_id, "status": status,
                                     "cv_file": cv_file, "notes": notes})
        self.db.commit()

    def commit(self):
        self.db.commit()

    def rollback(self):
        self.db.rollback()
