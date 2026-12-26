import html, json, logging, os, time, requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from dotenv import load_dotenv
from .notify import chat_for
load_dotenv()

log = logging.getLogger(__name__)

API = f"https://api.telegram.org/bot{os.environ['TELEGRAM_TOKEN']}"
STATUSES = {"saved", "applied", "hidden"}


_session = requests.Session()          # one connection, reused for every call
_session.mount("https://", HTTPAdapter(max_retries=Retry(
    total=4, backoff_factor=1,         # waits 1 s, 2 s, 4 s between tries
    allowed_methods=None,              # None = also retry POST
    status_forcelist=(500, 502, 503, 504))))


class TelegramError(RuntimeError):
    def __init__(self, code: int, description: str):
        super().__init__(f"Telegram {code}: {description}")
        # blocked the bot, deleted their account or never pressed Start
        self.unreachable = code == 403 or "chat not found" in (description or "")


def _call(method: str, payload: dict):
    """Call a Telegram Bot API method; waits out flood control if told to."""
    for _ in range(3):
        resp = _session.post(f"{API}/{method}", json=payload, timeout=20)
        if resp.status_code == 429:                       # Telegram says: slow down
            wait = resp.json().get("parameters", {}).get("retry_after", 5)
            time.sleep(wait + 1)
            continue
        if not resp.ok:
            raise TelegramError(resp.status_code, resp.json().get("description"))
        return resp.json()["result"]
    raise RuntimeError(f"Telegram {method}: still rate-limited after 3 tries")


def send_job(r, chat_id: int):
    text = (f"<b>{html.escape(r['title'])}</b>\n"
            f"{html.escape(r['company'] or '')} · {r['remote_type'] or ''}\n"
            f"matched: {', '.join(r['matched'])}\n"
            f"salary: € {r['salary_from'] or ''} - {r['salary_to'] or ''}\n"
            f"<a href=\"{r['url']}\">Open listing</a>")
    buttons = [[{"text": "⭐ Save",    "callback_data": f"m:{r['id']}:saved"},
                {"text": "✅ Applied", "callback_data": f"m:{r['id']}:applied"},
                {"text": "🙈 Hide",    "callback_data": f"m:{r['id']}:hidden"}]]
    _call("sendMessage", {             # raises on any Telegram error
        "chat_id": chat_id, "text": text, "parse_mode": "HTML",
        "reply_markup": {"inline_keyboard": buttons},
        "disable_web_page_preview": True})
    time.sleep(1.1)        # Telegram asks for at most ~1 message/second per chat


def process_buttons(store):
    """
    Handles telegram button presses
    It is also tied to a github action buttons.yml
    The idea is that when you tap "✅ Applied" at 14:00, 
    Telegram stores the press and waits for someone to
    collect it, because nothing is running by default. 
    process_buttons is the collector, and it needs 
    its own schedule because presses arrive at random times. 
    Every 3 hours means a tap is picked up within 3 hours.
    """
    resp = requests.get(f"{API}/getUpdates", timeout=20, params={
        "allowed_updates": json.dumps(["callback_query"])})
    data = resp.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram error {resp.status_code}: {data.get('description')}")
    updates = data["result"]
    user_by_chat = {chat_for(u): u["id"] for u in store.users()}
    user_by_chat.pop(None, None)

    for u in updates:
        q = u.get("callback_query")
        user_id = user_by_chat.get(q["from"]["id"]) if q else None
        if user_id is None:                           # not one of our users
            continue
        parts = q["data"].split(":")
        if len(parts) != 3 or parts[0] != "m" or parts[2] not in STATUSES:
            continue
        try:
            store.set_status(user_id, int(parts[1]), parts[2])
        except Exception:      # skip it, or it would block everyone's presses forever
            log.exception("button press %r from user %s failed", q["data"], user_id)
            store.rollback()
            continue
        requests.post(f"{API}/editMessageReplyMarkup", timeout=20, json={
            "chat_id": q["message"]["chat"]["id"],
            "message_id": q["message"]["message_id"],
            "reply_markup": {"inline_keyboard": [[
                {"text": f"✔ {parts[2]}", "callback_data": "done"}]]}})
    if updates:   # tell Telegram these are handled so they aren't returned again
        requests.get(f"{API}/getUpdates", timeout=20,
                     params={"offset": updates[-1]["update_id"] + 1})
