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
    python run.py users                 # who uses this, and their limits
    python run.py user-add Anna --filter anna.toml --chat 12345
    python run.py user-set 2 --filter anna.toml --max-per-day 10
    python run.py user-set 2 --off      # pause someone (--on to resume)
    python run.py --user 2 list         # list, mark, rescore and resend as someone else
    python run.py migrate               # upgrade an older database (back it up first)
    python run.py resend                # top 3 relevant jobs
    python run.py resend --limit 1      # just one
    python run.py resend 812 845        # these two jobs
    python run.py resend --new 1 --limit 10

A filter file for --filter looks like the [filter] section of config.toml.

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

from jobscout.filtering import KeywordFilter, check_filter
from jobscout.notify import chat_for, notify_all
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
    rescore_all(store, cfg)
    return run_ids

def notify(store, cfg) -> bool:
    """Send every user their new jobs. False if nobody could be reached."""
    if not os.environ.get("TELEGRAM_TOKEN"):
        log.info("TELEGRAM_TOKEN not set, skipping Telegram notifications")
        return True
    return notify_all(store, lambda user_id: user_settings(store, cfg, user_id)[1])


def load_filter(path: str) -> dict:
    """Read a filter file: either a whole config.toml or just its [filter] part."""
    try:
        data = load_config(path)
        return check_filter(data.get("filter", data))
    except tomllib.TOMLDecodeError as e:
        sys.exit(f'{path}: {e}\n(words with Latvian letters, spaces or symbols need quotes: '
                 '"grāmatvedis" = 3)')
    except (OSError, ValueError) as e:
        sys.exit(f"{path}: {e}")


def save_user(store, cfg, args) -> None:
    """user-add and user-set."""
    filt = load_filter(args.filter) if args.filter else None     # check before writing
    if args.cmd == "user-set" and args.id not in [u["id"] for u in store.users(active_only=False)]:
        sys.exit(f"there is no user {args.id}")
    if args.max_per_day is not None:
        if args.max_per_day < 0:
            sys.exit("--max-per-day can't be negative")
        if filt is None:                    # both live in the same row, keep the filter
            uid = args.id if args.cmd == "user-set" else None
            if uid == OWNER_ID and store.preferences(uid) is None:
                sys.exit("your settings are in config.toml: change max_per_day there")
            filt = user_settings(store, cfg, uid)[0]
            if filt is None:
                sys.exit("give them a filter first (--filter)")
            filt = check_filter(filt)
    user_id = store.add_user(args.name) if args.cmd == "user-add" else args.id
    try:
        store.update_user(user_id, args.chat, getattr(args, "active", None))
    except psycopg.errors.UniqueViolation:
        store.rollback()
        sys.exit(f"user {user_id}: chat {args.chat} already belongs to someone else")
    if filt is not None:
        store.save_preferences(user_id, filt, args.max_per_day)
        print(f"user {user_id}: filter saved, {rescore(store, cfg, user_id)} listings scored, "
              f"{len(store.inbox(user_id))} relevant")
        if user_id == OWNER_ID:
            print("note: your [filter] in config.toml is not used anymore")
    print(f"user {user_id} saved")


def show_users(store, cfg) -> None:
    for u in store.users(active_only=False):
        settings, limit = user_settings(store, cfg, u["id"])
        terms = f"{len(settings['terms'])} terms" if settings else "none"
        print(f"#{u['id']:<3} {u['name']:<20} {'on ' if u['is_active'] else 'off'}  "
              f"telegram: {'yes' if chat_for(u) else 'no ':<3}  "
              f"filter: {terms:<9}  "
              f"max {limit}/day  {len(store.inbox(u['id']))} relevant")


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

def resend(store, cfg, user_id, ids, limit, days) -> int:
    """Send inbox jobs to Telegram again, for testing. Doesn't count as a notification."""
    from jobscout.telegram_bot import send_job      # needs the TELEGRAM_* variables
    user = next((u for u in store.users(active_only=False) if u["id"] == user_id), None)
    chat = chat_for(user) if user else None
    if chat is None:
        sys.exit(f"user {user_id} has no Telegram chat")
    rescore(store, cfg, user_id)
    rows = store.inbox(user_id, _since(days))
    if ids:
        wanted = set(ids)
        rows = [r for r in rows if r["id"] in wanted]   # explicit ids: no limit
    else:
        rows = rows[:limit]                             # top-scored first
    sent, failed = 0, []
    for r in rows:
        try:
            send_job(r, chat)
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
    ap.add_argument("--user", type=int, default=OWNER_ID, metavar="ID",
                    help="who list, mark, rescore and resend are for (default: you)")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("fetch", help="scrape all sources into the DB")
    p.add_argument("--no-notify", action="store_true",
                   help="never send Telegram messages for the jobs known after this run")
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
    sub.add_parser("users", help="list users")
    add = sub.add_parser("user-add", help="add a user")
    add.add_argument("name")
    change = sub.add_parser("user-set", help="change a user")
    change.add_argument("id", type=int)
    change.add_argument("--on", dest="active", action="store_true", default=None)
    change.add_argument("--off", dest="active", action="store_false")
    for p in (add, change):
        p.add_argument("--filter", metavar="FILE", help="TOML file with their filter")
        p.add_argument("--chat", type=int, help="their Telegram chat id")
        p.add_argument("--max-per-day", type=int, help="most notifications in one day")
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
        fetch(store, cfg)
        if args.no_notify:
            store.skip_notifications()
            log.info("--no-notify: nobody will be notified about the jobs known so far")
        elif not notify(store, cfg):
            log.error("no notification could be sent, they will be retried on the next run")
            return 1              # shows up as a failed run on GitHub
    elif args.cmd == "list":
        rescore(store, cfg, args.user)       # cheap; picks up config edits automatically
        since = _since(args.new)
        show(store.inbox(args.user, since), args.csv)
    elif args.cmd == "mark":
        store.set_status(args.user, args.job_id, args.status, args.cv, args.notes)
        print(f"job #{args.job_id} -> {args.status}")
    elif args.cmd == "rescore":
        print(f"re-scored {rescore(store, cfg, args.user)} listings")
    elif args.cmd == "buttons":
        buttons(store)
    elif args.cmd == "users":
        show_users(store, cfg)
    elif args.cmd in ("user-add", "user-set"):
        save_user(store, cfg, args)
    elif args.cmd == "resend":
        print(f"sent {resend(store, cfg, args.user, args.ids, args.limit, args.new)} cards")
    else:                          # no command: fetch, then show what's new
        show(store.inbox(OWNER_ID, run_ids=fetch(store, cfg)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
