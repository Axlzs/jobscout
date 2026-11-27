import html, json, os, time, requests
from dotenv import load_dotenv
load_dotenv()

API = f"https://api.telegram.org/bot{os.environ['TELEGRAM_TOKEN']}"
CHAT_ID = int(os.environ["TELEGRAM_CHAT_ID"])     # your own chat with the bot
STATUSES = {"saved", "applied", "hidden"}

def send_job(r):
    text = (f"<b>{html.escape(r['title'])}</b>\n"
            f"{html.escape(r['company'] or '')} · {r['remote_type'] or ''}\n"
            f"matched: {', '.join(r['matched'])}\n"
            f"salary: € {r['salary_from'] or ''} - {r['salary_to'] or ''}\n"
            f"<a href=\"{r['url']}\">Open listing</a>")
    buttons = [[{"text": "⭐ Save",    "callback_data": f"m:{r['id']}:saved"},
                {"text": "✅ Applied", "callback_data": f"m:{r['id']}:applied"},
                {"text": "🙈 Hide",    "callback_data": f"m:{r['id']}:hidden"}]]
    resp = requests.post(f"{API}/sendMessage", timeout=20, json={
        "chat_id": CHAT_ID, "text": text, "parse_mode": "HTML",
        "reply_markup": {"inline_keyboard": buttons},
        "disable_web_page_preview": True})
    if not resp.ok:
        raise RuntimeError(f"Telegram {resp.status_code}: {resp.json().get('description')}")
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

    for u in updates:
        q = u.get("callback_query")
        if not q or q["from"]["id"] != CHAT_ID:       # ignore anyone but you
            continue
        parts = q["data"].split(":")
        if len(parts) != 3 or parts[0] != "m" or parts[2] not in STATUSES:
            continue
        store.set_status(int(parts[1]), parts[2])
        requests.post(f"{API}/editMessageReplyMarkup", timeout=20, json={
            "chat_id": q["message"]["chat"]["id"],
            "message_id": q["message"]["message_id"],
            "reply_markup": {"inline_keyboard": [[
                {"text": f"✔ {parts[2]}", "callback_data": "done"}]]}})
    if updates:   # tell Telegram these are handled so they aren't returned again
        requests.get(f"{API}/getUpdates", timeout=20,
                     params={"offset": updates[-1]["update_id"] + 1})
