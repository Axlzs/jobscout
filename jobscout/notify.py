"""Who gets told about which jobs. telegram_bot.py does the actual sending."""
from __future__ import annotations

import logging
import os

from .storage_pg import OWNER_ID

log = logging.getLogger(__name__)
MAX_FAILURES = 3      # in a row, then give up on that user until the next run


def chat_for(user: dict) -> int | None:
    """The user's Telegram chat. The owner's may still come from the environment."""
    if user["telegram_chat_id"]:
        return user["telegram_chat_id"]
    env = os.environ.get("TELEGRAM_CHAT_ID")
    return int(env) if user["id"] == OWNER_ID and env else None


def notify_user(store, user: dict, max_per_day: int) -> tuple[int, int]:
    """Send this user their unsent jobs, best first. Returns (sent, failed)."""
    from .telegram_bot import TelegramError, send_job    # needs TELEGRAM_TOKEN
    chat = chat_for(user)
    if chat is None:
        log.info("user %s has no Telegram chat, skipping", user["id"])
        return 0, 0
    sent = failed = in_a_row = 0
    for r in store.to_notify(user["id"], max_per_day):
        try:
            send_job(r, chat)
        except Exception as e:
            failed += 1
            in_a_row += 1
            log.warning("user %s, job %s not sent: %s", user["id"], r["id"], e)
            if (isinstance(e, TelegramError) and e.unreachable) or in_a_row >= MAX_FAILURES:
                log.warning("giving up on user %s for this run", user["id"])
                break
            continue
        store.mark_notified(user["id"], r["id"])     # right away: a crash can't cause repeats
        sent += 1
        in_a_row = 0
    return sent, failed


def notify_all(store, max_per_day) -> bool:
    """Notify every active user; `max_per_day(user_id)` gives their daily limit.

    What couldn't be sent stays unsent in the database, so the next run retries it.
    Returns False if there was something to send but nobody could be reached: then
    the problem is ours (bad token, Telegram down), not one user who left the bot.
    """
    total_sent = total_failed = 0
    for user in store.users():
        try:
            sent, failed = notify_user(store, user, max_per_day(user["id"]))
        except Exception:                             # one user can't stop the others
            log.exception("notifying user %s failed", user["id"])
            store.rollback()
            sent, failed = 0, 1
        log.info("user %s: %d sent, %d failed", user["id"], sent, failed)
        total_sent += sent
        total_failed += failed
    return total_sent > 0 or total_failed == 0
