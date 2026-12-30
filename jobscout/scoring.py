"""Whose filter applies, and scoring the stored listings with it."""
import hashlib
import json
import logging

from .filtering import KeywordFilter
from .models import Job
from .storage_pg import OWNER_ID, PgStore

log = logging.getLogger(__name__)


def make_filter(settings: dict) -> tuple[KeywordFilter, str]:
    """A filter and its hash, from the settings in a [filter] section."""
    fh = hashlib.sha1(json.dumps(settings, sort_keys=True).encode()).hexdigest()[:12]
    return KeywordFilter(**settings), fh


def user_settings(store: PgStore, cfg: dict, user_id: int) -> tuple[dict | None, int]:
    """A user's (filter settings, max notifications per day). Saved preferences win;
    without any, the owner uses config.toml and anyone else has no filter yet (None)."""
    prefs = store.preferences(user_id)
    if prefs:
        limit = prefs.pop("max_per_day")
        return prefs, limit
    limit = cfg.get("notifications", {}).get("max_per_day", 20)
    return (cfg["filter"] if user_id == OWNER_ID else None), limit


def rescore(store: PgStore, cfg: dict, user_id: int) -> int:
    """Score every job that's unscored for this user or was scored by an older filter."""
    settings, _ = user_settings(store, cfg, user_id)
    if settings is None:
        log.info("user %s has no filter yet, nothing to score", user_id)
        return 0
    filt, fh = make_filter(settings)
    scored = []
    for job_id, job in store.unscored(user_id, fh):
        filt.score(job)
        scored.append((job_id, job, filt.keep(job)))
    store.save_scores(user_id, scored, fh)
    store.commit()
    return len(scored)


def rescore_all(store: PgStore, cfg: dict) -> None:
    for user in store.users():
        try:
            log.info("user %s: scored %d listings", user["id"], rescore(store, cfg, user["id"]))
        except Exception:           # one user's broken filter shouldn't stop the others
            log.exception("scoring for user %s failed", user["id"])
            store.rollback()


def preview(settings: dict, jobs: list[Job]) -> list[Job]:
    """The jobs a filter would show, best first. Nothing is saved."""
    filt, _ = make_filter(settings)
    return sorted((j for j in map(filt.score, jobs) if filt.keep(j)), key=lambda j: -j.score)
