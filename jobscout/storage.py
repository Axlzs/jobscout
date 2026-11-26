"""SQLite store. Schema lives in schema.sql next to this file."""
from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .models import Job

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1
SCHEMA = (Path(__file__).parent / "schema_sqlite.sql").read_text(encoding="utf-8")

_LEGAL = re.compile(r"\b(sia|as|vsia|ltd|oy|ab|gmbh|latvijas filiāle|filiāle)\b")


def ts(dt: datetime | None = None) -> str:
    """UTC timestamp as sortable text: 2026-10-28T15:04:05Z."""
    dt = dt or datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fingerprint(company: str, title: str) -> str:
    """'SIA "Foo"' + 'DevOps inženieris/-e' -> 'foo|devops inženieris'."""
    def norm(s: str) -> str:
        s = s.lower()
        s = re.sub(r"/-?\w{1,3}\b", "", s)          # gender suffixes: /-e, /-a
        s = _LEGAL.sub(" ", s)
        s = re.sub(r"[^\w]+", " ", s)
        return " ".join(s.split())
    return f"{norm(company)}|{norm(title)}"


def _content_hash(job: Job) -> str:
    parts = [job.title, job.company, job.description, str(job.salary_from),
             str(job.salary_to), job.remote, ts(job.expires) if job.expires else ""]
    return hashlib.sha1("\x1f".join(parts).encode()).hexdigest()


class Store:
    def __init__(self, path: str = "jobs.sqlite"):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self._migrate()

    def _migrate(self) -> None:
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            cols = {r[1] for r in self.db.execute("PRAGMA table_info(jobs)")}
            if cols and "fingerprint" not in cols:   # file from the first draft
                log.warning("old jobs table found, renaming it to jobs_legacy")
                self.db.execute("ALTER TABLE jobs RENAME TO jobs_legacy")
        self.db.executescript(SCHEMA)
        self.db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        self.db.commit()

    # ---------------------------------------------------------- runs
    def start_run(self, source: str) -> int:
        cur = self.db.execute(
            "INSERT INTO scrape_runs (source, started_at) VALUES (?, ?)", (source, ts()))
        self.db.commit()
        return cur.lastrowid

    def finish_run(self, run_id: int, fetched: int, new: int, error: str | None = None):
        self.db.execute(
            "UPDATE scrape_runs SET finished_at=?, status=?, fetched=?, new=?, error=? "
            "WHERE id=?",
            (ts(), "failed" if error else "ok", fetched, new, error, run_id))
        self.db.commit()

    # ---------------------------------------------------------- jobs
    def upsert(self, job: Job, run_id: int) -> tuple[int, bool]:
        """Insert or refresh a listing. Returns (job_id, is_new)."""
        now = ts()
        raw = job.raw
        h = _content_hash(job)
        fields = dict(
            url=job.url, title=job.title, company=job.company, location=job.location,
            remote_type=job.remote, salary_from=job.salary_from, salary_to=job.salary_to,
            published_at=ts(job.published) if job.published else None,
            expires_at=ts(job.expires) if job.expires else None,
            description=job.description, tags=json.dumps(job.tags, ensure_ascii=False),
            raw=json.dumps(raw, ensure_ascii=False) if raw is not None else None,
            content_hash=h, fingerprint=fingerprint(job.company, job.title),
        )
        row = self.db.execute(
            "SELECT id, content_hash FROM jobs WHERE source=? AND source_id=?",
            job.key).fetchone()

        if row is None:
            cols = ["source", "source_id", *fields, "first_seen_at", "last_seen_at",
                    "last_changed_at", "first_run_id", "last_run_id"]
            vals = [*job.key, *fields.values(), now, now, now, run_id, run_id]
            cur = self.db.execute(
                f"INSERT INTO jobs ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                vals)
            return cur.lastrowid, True

        job_id, old_hash = row["id"], row["content_hash"]
        sets = ", ".join(f"{c}=?" for c in fields)
        changed = ", last_changed_at=?" if old_hash != h else ""
        extra = [now] if changed else []
        self.db.execute(
            f"UPDATE jobs SET {sets}, last_seen_at=?, last_run_id=?{changed} WHERE id=?",
            [*fields.values(), now, run_id, *extra, job_id])
        if changed:   # text changed -> force a re-score
            self.db.execute("DELETE FROM job_scores WHERE job_id=?", (job_id,))
        return job_id, False

    # ---------------------------------------------------------- scores
    def save_score(self, job_id: int, job: Job, relevant: bool, filter_hash: str):
        self.db.execute(
            "INSERT INTO job_scores (job_id, score, matched, is_relevant, filter_hash, scored_at) "
            "VALUES (?,?,?,?,?,?) ON CONFLICT(job_id) DO UPDATE SET "
            "score=excluded.score, matched=excluded.matched, is_relevant=excluded.is_relevant, "
            "filter_hash=excluded.filter_hash, scored_at=excluded.scored_at",
            (job_id, job.score, json.dumps(job.matched, ensure_ascii=False),
             int(relevant), filter_hash, ts()))

    def unscored(self, filter_hash: str):
        """Jobs never scored, or scored with an older version of the filter."""
        for r in self.db.execute(
                "SELECT j.* FROM jobs j LEFT JOIN job_scores s ON s.job_id = j.id "
                "WHERE s.job_id IS NULL OR s.filter_hash != ?", (filter_hash,)):
            yield r["id"], Job(source=r["source"], source_id=r["source_id"],
                               title=r["title"], url=r["url"], company=r["company"] or "",
                               description=r["description"] or "",
                               tags=json.loads(r["tags"] or "[]"))

    # ---------------------------------------------------------- reading
    def inbox(self, only_new_since: str | None = None,
              run_ids: list[int] | None = None) -> list[sqlite3.Row]:
        """Relevant open jobs. Narrow to first seen after a time, or in given runs."""
        sql, args = "SELECT * FROM v_inbox WHERE 1=1", []
        if only_new_since:
            sql += " AND first_seen_at >= ?"
            args.append(only_new_since)
        if run_ids is not None:
            sql += (" AND id IN (SELECT id FROM jobs WHERE first_run_id IN (%s))"
                    % ",".join("?" * len(run_ids)) if run_ids else " AND 0")
            args += run_ids
        return self.db.execute(sql, args).fetchall()

    def set_status(self, job_id: int, status: str, cv_file: str | None = None,
                   notes: str | None = None):
        now = ts()
        self.db.execute(
            "INSERT INTO job_tracking (job_id, status, cv_file, applied_at, notes, updated_at) "
            "VALUES (?,?,?,?,?,?) ON CONFLICT(job_id) DO UPDATE SET status=excluded.status, "
            "cv_file=COALESCE(excluded.cv_file, cv_file), "
            "applied_at=COALESCE(applied_at, excluded.applied_at), "
            "notes=COALESCE(excluded.notes, notes), updated_at=excluded.updated_at",
            (job_id, status, cv_file, now if status == "applied" else None, notes, now))
        self.db.commit()

    def commit(self):
        self.db.commit()
