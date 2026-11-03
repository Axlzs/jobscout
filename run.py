"""jobscout: gather listings from several boards into SQLite, keep the relevant ones.

    python run.py fetch               # scrape all sources (this is what cron runs)
    python run.py list                # relevant open jobs, from the DB, no network
    python run.py list --new 1        # ...only those first seen in the last 1 day
    python run.py list --csv out.csv
    python run.py mark 42 applied --cv my_CV_Indra.tex
    python run.py mark 17 hidden      # never show again
    python run.py rescore             # re-apply the filter after editing config.toml

Running with no command does `fetch` and then lists what's new from that run.

Storage: SQLite file (--db) by default. To use Postgres instead, give a URL via
--db-url, the DATABASE_URL environment variable, or [database] url in config.toml.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import logging
import os
import sys
import tomllib
from datetime import datetime, timedelta, timezone

from jobscout.filtering import KeywordFilter
from jobscout.net import PoliteSession
from jobscout.sources import REGISTRY
from jobscout.storage import Store, ts

log = logging.getLogger("jobscout")
STATUSES = ["seen", "saved", "applied", "interview", "offer", "rejected", "hidden"]


def load_config(path: str) -> dict:
    with open(path, "rb") as f:
        return tomllib.load(f)


def open_store(args, cfg: dict):
    """Supports both slqlite3 and postgreSQL. Defaults to sqlite3"""

    url = args.db_url or os.environ.get("DATABASE_URL") or cfg.get("database", {}).get("url")
    if url:
        from jobscout.storage_pg import PgStore   # only needs psycopg if you use it
        return PgStore(url)
    return Store(args.db)


def _matched(value) -> list[str]:
    """SQLite stores matched terms as JSON text, Postgres as a real array."""
    return json.loads(value) if isinstance(value, str) else list(value or [])


def make_filter(cfg: dict) -> tuple[KeywordFilter, str]:
    fh = hashlib.sha1(json.dumps(cfg["filter"], sort_keys=True).encode()).hexdigest()[:12]
    return KeywordFilter(**cfg["filter"]), fh


def rescore(store: Store, cfg: dict) -> int:
    """Score every job that's unscored or was scored by an older filter config."""
    filt, fh = make_filter(cfg)
    n = 0
    for job_id, job in list(store.unscored(fh)):
        filt.score(job)
        store.save_score(job_id, job, filt.keep(job), fh)
        n += 1
    store.commit()
    return n


def fetch(store: Store, cfg: dict) -> list[int]:
    """Scrape every enabled source. Returns the scrape_runs ids of this fetch."""
    run_ids: list[int] = []
    http = cfg.get("http", {})
    session = PoliteSession(user_agent=http.get("user_agent", "jobscout/0.1"),
                            min_delay=http.get("min_delay", 1.5),
                            respect_robots=http.get("respect_robots", True))
    # Loads [[sources]] from config
    for src_cfg in cfg.get("sources", []):
        """
        Breaks reference to cfg, because dict() builds a brand new dict obj. 
        This way the cfg is not changed
        """
        src_cfg = dict(src_cfg) 
        if not src_cfg.pop("enabled", True):
            continue
        source = REGISTRY[src_cfg.pop("type")](session, **src_cfg) # Obtain the correct class from ../sources
        run_id = store.start_run(source.name)
        run_ids.append(run_id)
        fetched = new = 0
        error = None
        try:
            for job in source.fetch():
                fetched += 1
                _, is_new = store.upsert(job, run_id)
                new += is_new
                if fetched % 100 == 0:
                    store.commit()
        except Exception as e:     # one broken source shouldn't stop the others
            log.exception("source %s failed after %d listings", source.name, fetched)
            error = f"{type(e).__name__}: {e}"
        store.commit()
        store.finish_run(run_id, fetched, new, error)
        log.info("%s: %d fetched, %d new%s", source.name, fetched, new,
                 " (FAILED)" if error else "")
    scored = rescore(store, cfg)
    log.info("scored %d listings", scored)
    return run_ids


def format_pay(lo, hi) -> str:
    """3000-4500 / from 3000 / up to 4500 / "" (no salary given)."""
    if lo and hi:
        return f"{lo:.0f}-{hi:.0f}"
    if lo:
        return f"from {lo:.0f}"
    if hi:
        return f"up to {hi:.0f}"
    return ""


def show(rows, csv_path: str | None = None) -> None:
    print(f"\n{len(rows)} relevant open jobs\n")
    for r in rows:
        pay = ""
        if r["salary_from"] or r["salary_to"]:
            pay = format_pay(r["salary_from"], r["salary_to"]) if r["salary_to"] \
                else f"from {r['salary_from']:.0f}"
        star = "*" if r["status"] == "saved" else " "
        print(f"{star}#{r['id']:<6} [{r['score']:5.1f}] {r['title'][:55]:<55} "
              f"{(r['company'] or '')[:26]:<26} {pay:<11} {r['remote_type'] or '':<12}")
        print(f"         {r['url']}   matched: {', '.join(_matched(r['matched']))}")
    if csv_path:
        with open(csv_path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            keys = list(rows[0].keys()) if rows else []
            w.writerow(keys)
            for r in rows:
                w.writerow([", ".join(_matched(r[k])) if k == "matched" else r[k]
                            for k in keys])
        print(f"\nwrote {csv_path}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default="config.toml")
    ap.add_argument("--db", default="jobs.sqlite", help="SQLite file (default)")
    ap.add_argument("--db-url", help="Postgres URL, e.g. postgresql://user@host/jobscout")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd")

    sub.add_parser("fetch", help="scrape all sources into the DB")
    p = sub.add_parser("list", help="show relevant open jobs from the DB")
    p.add_argument("--new", type=float, metavar="DAYS", help="only first seen in last DAYS")
    p.add_argument("--csv")
    p = sub.add_parser("mark", help="set your status on a job")
    p.add_argument("job_id", type=int)
    p.add_argument("status", choices=STATUSES)
    p.add_argument("--cv", help="which CV file you sent")
    p.add_argument("--notes")
    sub.add_parser("rescore", help="re-apply the filter after editing config.toml")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config(args.config)
    store = open_store(args, cfg)

    if args.cmd == "fetch":
        fetch(store, cfg)
    elif args.cmd == "list":
        rescore(store, cfg)       # cheap; picks up config edits automatically
        since = ts(datetime.now(timezone.utc) - timedelta(days=args.new)) if args.new else None
        show(store.inbox(since), args.csv)
    elif args.cmd == "mark":
        store.set_status(args.job_id, args.status, args.cv, args.notes)
        print(f"job #{args.job_id} -> {args.status}")
    elif args.cmd == "rescore":
        print(f"re-scored {rescore(store, cfg)} listings")
    else:                          # no command: fetch, then show what's new
        show(store.inbox(run_ids=fetch(store, cfg)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
