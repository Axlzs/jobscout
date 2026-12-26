"""telegram_bot.py with the Telegram API faked out (conftest sets chat id 4242)."""
from types import SimpleNamespace

import pytest

import jobscout.telegram_bot as tg
import run as cli
from fakes import cfg, load_all
from jobscout.storage_pg import OWNER_ID

CHAT = 4242


class Resp:
    def __init__(self, status=200, body=None):
        self.status_code, self.ok = status, status < 400
        self._body = body if body is not None else {"ok": True, "result": {"message_id": 1}}

    def json(self):
        return self._body


class FakeTelegram:
    def __init__(self):
        self.calls, self.queued, self.updates, self.slept = [], [], [], []

    def post(self, url, json=None, timeout=None):
        self.calls.append((url.rsplit("/", 1)[1], json))
        return self.queued.pop(0) if self.queued else Resp()

    def get(self, url, params=None, timeout=None):
        self.calls.append((url.rsplit("/", 1)[1], params))
        if self.queued:
            return self.queued.pop(0)
        return Resp(body={"ok": True, "result": [] if "offset" in params else self.updates})

    def sent(self, method):
        return [payload for m, payload in self.calls if m == method]


@pytest.fixture
def api(monkeypatch):
    fake = FakeTelegram()
    monkeypatch.setattr(tg._session, "post", fake.post)
    monkeypatch.setattr(tg, "requests", SimpleNamespace(get=fake.get, post=fake.post))
    monkeypatch.setattr(tg.time, "sleep", fake.slept.append)
    return fake


@pytest.fixture
def inbox_store(store):
    load_all(store)
    cli.rescore(store, cfg(), OWNER_ID)
    return store


ROW = {"id": 12, "title": "DevOps <Lead> & Co", "company": 'SIA "A&B"',
       "remote_type": "HYBRID", "matched": ["devops", "aws"], "salary_from": 3000,
       "salary_to": None, "url": "https://www.cv.lv/lv/vacancy/12"}


# ---------------------------------------------------------------- send_job

def test_send_job_builds_card_with_buttons(api):
    tg.send_job(ROW, CHAT)
    [msg] = api.sent("sendMessage")
    assert msg["chat_id"] == CHAT and msg["parse_mode"] == "HTML"
    assert "<b>DevOps &lt;Lead&gt; &amp; Co</b>" in msg["text"]
    assert "SIA &quot;A&amp;B&quot;" in msg["text"]
    assert "matched: devops, aws" in msg["text"]
    assert '<a href="https://www.cv.lv/lv/vacancy/12">' in msg["text"]
    buttons = [b["callback_data"] for b in msg["reply_markup"]["inline_keyboard"][0]]
    assert buttons == ["m:12:saved", "m:12:applied", "m:12:hidden"]
    assert api.slept and api.slept[-1] >= 1                  # stays under 1 msg/s


def test_send_job_from_a_database_row(api, inbox_store):
    tg.send_job(inbox_store.inbox(OWNER_ID)[0], CHAT)                   
    [msg] = api.sent("sendMessage")
    assert "matched: devops, terraform" in msg["text"]


def test_send_job_raises_on_telegram_error(api):
    api.queued = [Resp(400, {"ok": False, "description": "Bad Request: chat not found"})]
    with pytest.raises(RuntimeError, match="chat not found"):
        tg.send_job(ROW, CHAT)


def test_waits_out_flood_control(api):
    api.queued = [Resp(429, {"ok": False, "parameters": {"retry_after": 3}})]
    tg.send_job(ROW, CHAT)
    assert len(api.sent("sendMessage")) == 2
    assert api.slept[0] == 4


def test_gives_up_after_three_rate_limits(api):
    api.queued = [Resp(429, {"ok": False, "parameters": {"retry_after": 1}})] * 3
    with pytest.raises(RuntimeError, match="rate-limited"):
        tg.send_job(ROW, CHAT)


# ---------------------------------------------------------------- buttons

def press(update_id, data, user=CHAT, message_id=77):
    return {"update_id": update_id, "callback_query": {
        "from": {"id": user}, "data": data,
        "message": {"chat": {"id": CHAT}, "message_id": message_id}}}


def test_process_buttons_applies_only_valid_presses_from_you(api, inbox_store):
    top, second = [r["id"] for r in inbox_store.inbox(OWNER_ID)]
    api.updates = [
        press(10, f"m:{top}:hidden"),
        press(11, f"m:{second}:hidden", user=999),          # someone else
        press(12, "done"),                                   # the "✔ hidden" button
        press(13, f"m:{second}:deleted"),                    # unknown status
        press(14, f"x:{second}:hidden"),
        {"update_id": 15, "message": {"text": "hi"}},        # not a button
    ]
    tg.process_buttons(inbox_store)

    assert [r["id"] for r in inbox_store.inbox(OWNER_ID)] == [second]
    [edit] = api.sent("editMessageReplyMarkup")
    assert edit["message_id"] == 77
    assert edit["reply_markup"]["inline_keyboard"][0][0]["text"] == "✔ hidden"
    assert api.sent("getUpdates")[-1] == {"offset": 16}      # all acknowledged


def test_presses_go_to_whoever_tapped(api, inbox_store):
    friend = inbox_store.add_user("friend")
    inbox_store.update_user(friend, telegram_chat_id=999)
    top, second = [r["id"] for r in inbox_store.inbox(OWNER_ID)]
    api.updates = [press(10, f"m:{top}:applied", user=999), press(11, f"m:{second}:applied")]
    tg.process_buttons(inbox_store)
    assert [r["id"] for r in inbox_store.applications(friend)] == [top]
    assert [r["id"] for r in inbox_store.applications(OWNER_ID)] == [second]


def test_one_impossible_press_does_not_block_the_rest(api, inbox_store):
    top = inbox_store.inbox(OWNER_ID)[0]["id"]
    api.updates = [press(10, "m:999999:saved"), press(11, "m:abc:saved"), press(12, f"m:{top}:applied")]
    tg.process_buttons(inbox_store)
    assert [r["id"] for r in inbox_store.applications(OWNER_ID)] == [top]
    assert api.sent("getUpdates")[-1] == {"offset": 13}


def test_process_buttons_with_nothing_pending(api, inbox_store):
    tg.process_buttons(inbox_store)
    assert len(api.calls) == 1                               # no acknowledge call


def test_process_buttons_raises_on_api_error(api, inbox_store):
    api.queued = [Resp(401, {"ok": False, "description": "Unauthorized"})]
    with pytest.raises(RuntimeError, match="Unauthorized"):
        tg.process_buttons(inbox_store)
