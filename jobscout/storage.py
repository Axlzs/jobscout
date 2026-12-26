"""Helpers for storing listings. The store itself is storage_pg.PgStore."""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone

from .models import Job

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
