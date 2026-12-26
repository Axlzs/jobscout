"""jobscout: gather listings from several boards into Postgres, keep the relevant ones.

    python run.py fetch                 # scrape all sources (this is what cron runs) and sends a telegram notification
    python run.py fetch --no-notify     # ...without Telegram, e.g. after adding a board
    python run.py list                  # relevant open jobs, from the DB, no network
    python run.py list --new 1          # ...only those first seen in the last 1 day
    python run.py list --csv out.csv
    python run.py mark 42 applied --cv my_CV_Indra.tex
    python run.py mark 17 hidden        # never show again
    python run.py rescore               # re-apply the filter after editing config.toml
    python run.py buttons               # process Telegram buttons
    python run.py migrate               # upgrade an older database (back it up first)
    python run.py resend                # top 3 relevant jobs
    python run.py resend --limit 1      # just one
    python run.py resend 812 845        # these two jobs
    python run.py resend --new 1 --limit 10

Running with no command does `fetch` and then lists what's new from that run.

Storage: Postgres. Give its URL via --db-url, the DATABASE_URL environment variable
(or .env file), or [database] url in config.toml.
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

import psycopg
from dotenv import load_dotenv
load_dotenv()

from jobscout.filtering import KeywordFilter
from jobscout.net import PoliteSession
from jobscout.sources import REGISTRY
from jobscout.storage import ts
from jobscout.storage_pg import OWNER_ID, PgStore, SchemaMismatch, migrate

log = logging.getLogger("jobscout")
STATUSES = ["seen", "saved", "applied", "interview", "offer", "rejected", "hidden"]
BATCH_SIZE = 200      # listings written per round trip; matches cv.lv's page size


def load_config(path: str) -> dict:
    with open(path, "rb") as f:
        return tomllib.load(f)

def _since(days):
    return ts(datetime.now(timezone.utc) - timedelta(days=days)) if days else None

def db_url(args, cfg: dict) -> str:
    url = args.db_url or os.environ.get("DATABASE_URL") or cfg.get("database", {}).get("url")
    if not url:
        sys.exit("no database configured: set DATABASE_URL (see .env.example) or pass --db-url")
    return url


def run_migration(url: str, yes: bool) -> int:
    info = psycopg.conninfo.conninfo_to_dict(url)
    print(f"database: {info.get('dbname')} on {info.get('host')}")
    if not yes and input("Have you backed it up? Type 'yes' to migrate: ").strip() != "yes":
        print("nothing changed")
        return 1
    r = migrate(url)
    if r["migrated"]:
        print(f"migrated: {r['scores']} scores and {r['tracking']} job statuses now belong to "
              f"user {OWNER_ID}")
    else:
        print(f"nothing to migrate (database version {r['from']})")
    return 0


def make_filter(cfg: dict) -> tuple[KeywordFilter, str]:
    fh = hashlib.sha1(json.dumps(cfg["filter"], sort_keys=True).encode()).hexdigest()[:12]
    return KeywordFilter(**cfg["filter"]), fh


def rescore(store: PgStore, cfg: dict) -> int:
    """Score every job that's unscored or was scored by an older filter config."""
    filt, fh = make_filter(cfg)
    scored = []
    for job_id, job in list(store.unscored(OWNER_ID, fh)):
        filt.score(job)
        scored.append((job_id, job, filt.keep(job)))
    store.save_scores(OWNER_ID, scored, fh)
    store.commit()
    return len(scored)

def buttons(store: PgStore):
    from jobscout.telegram_bot import process_buttons
    process_buttons(store)


def fetch(store: PgStore, cfg: dict) -> list[int]:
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
        batch = []

        def save_batch():
            nonlocal new
            jobs = batch[:]
            batch.clear()     # first, so a batch the database rejects isn't retried
            new += sum(is_new for _, is_new in store.upsert_many(jobs, run_id))
            store.commit()

        try:
            try:
                for job in source.fetch():
                    fetched += 1
                    batch.append(job)
                    if len(batch) >= BATCH_SIZE:
                        save_batch()
            finally:
                save_batch()  # the rest, also when the source failed partway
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

def notify(store, run_ids):
    """Send a Telegram card for each new relevant job from these runs."""
    log.info(f"notifying there are {len(run_ids)} new openings")
    if not os.environ.get("TELEGRAM_TOKEN"):
        log.info("TELEGRAM_TOKEN not set, skipping Telegram notifications")
        return
    from jobscout.telegram_bot import send_job
    for r in store.inbox(OWNER_ID, run_ids=run_ids):
        send_job(r)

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
        print(f"         {r['url']}   matched: {', '.join(r['matched'])}")
    if csv_path:
        with open(csv_path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            keys = list(rows[0].keys()) if rows else []
            w.writerow(keys)
            for r in rows:
                w.writerow([", ".join(r[k]) if k == "matched" else r[k]
                            for k in keys])
        print(f"\nwrote {csv_path}")

def resend(store, cfg, ids, limit, days) -> int:
    """Send inbox jobs to Telegram again, e.g."""
    from jobscout.telegram_bot import send_job      # needs the TELEGRAM_* variables
    rescore(store, cfg)
    rows = store.inbox(OWNER_ID, _since(days))
    if ids:
        wanted = set(ids)
        rows = [r for r in rows if r["id"] in wanted]   # explicit ids: no limit
    else:
        rows = rows[:limit]                             # top-scored first
    sent, failed = 0, []
    for r in rows:
        try:
            send_job(r)
            sent += 1
        except Exception as e:
            log.warning("job %s not sent: %s", r["id"], e)
            failed.append(r["id"])
    if failed:
        print("not sent:", " ".join(map(str, failed)))   # paste into: run.py resend <ids>
    return sent


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default="config.toml")
    ap.add_argument("--db-url", help="Postgres URL, e.g. postgresql://user@host/jobscout")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("fetch", help="scrape all sources into the DB")
    p.add_argument("--no-notify", action="store_true",
                   help="don't send Telegram messages for this run's new jobs")
    p = sub.add_parser("list", help="show relevant open jobs from the DB")
    p.add_argument("--new", type=float, metavar="DAYS", help="only first seen in last DAYS")
    p.add_argument("--csv")
    p = sub.add_parser("mark", help="set your status on a job")
    p.add_argument("job_id", type=int)
    p.add_argument("status", choices=STATUSES)
    p.add_argument("--cv", help="which CV file you sent")
    p.add_argument("--notes")
    sub.add_parser("rescore", help="re-apply the filter after editing config.toml")
    sub.add_parser("buttons", help="for telegram bot: process Telegram buttons")
    p = sub.add_parser("migrate", help="upgrade an older database to the current schema")
    p.add_argument("--yes", action="store_true", help="don't ask for confirmation")
    p = sub.add_parser("resend", help="send relevant jobs to Telegram again (for testing)")
    p.add_argument("ids", nargs="*", type=int, help="specific job ids (default: top jobs)")
    p.add_argument("--limit", type=int, default=3, help="max cards when no ids are given")
    p.add_argument("--new", type=float, metavar="DAYS", help="only first seen in last DAYS")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config(args.config)
    url = db_url(args, cfg)
    if args.cmd == "migrate":
        return run_migration(url, args.yes)
    try:
        store = PgStore(url)
    except SchemaMismatch as e:
        sys.exit(str(e))

    if args.cmd == "fetch":
        run_ids = fetch(store, cfg)
        if args.no_notify:
            log.info("--no-notify: not sending Telegram messages for this run")
        else:
            notify(store, run_ids)
    elif args.cmd == "list":
        rescore(store, cfg)       # cheap; picks up config edits automatically
        since = _since(args.new)
        show(store.inbox(OWNER_ID, since), args.csv)
    elif args.cmd == "mark":
        store.set_status(OWNER_ID, args.job_id, args.status, args.cv, args.notes)
        print(f"job #{args.job_id} -> {args.status}")
    elif args.cmd == "rescore":
        print(f"re-scored {rescore(store, cfg)} listings")
    elif args.cmd == "buttons":
        buttons(store)
    elif args.cmd == "resend":
        print(f"sent {resend(store, cfg, args.ids, args.limit, args.new)} cards")
    else:                          # no command: fetch, then show what's new
        show(store.inbox(OWNER_ID, run_ids=fetch(store, cfg)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
