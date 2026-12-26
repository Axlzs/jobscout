"""Who gets notified about what. Nothing here talks to Telegram."""
import pytest

import jobscout.telegram_bot as tg
import run as cli
from fakes import PAGE1, RELEVANT, cfg, load_all, vac
from jobscout.filtering import check_filter
from jobscout.notify import MAX_FAILURES
from jobscout.sources.cvlv import CvLv
from jobscout.storage_pg import OWNER_ID

OWNER_CHAT, FRIEND_CHAT = 4242, 777                    # 4242 is set in conftest


@pytest.fixture
def outbox(monkeypatch):
    """Collects (chat, title); put an exception in .errors[chat] to make sending fail."""
    class Outbox(list):
        errors = {}
        attempts = 0

    box = Outbox()
    box.errors = {}

    def send(r, chat):
        box.attempts += 1
        if chat in box.errors:
            raise box.errors[chat]
        box.append((chat, r["title"]))

    monkeypatch.setenv("TELEGRAM_TOKEN", "123456:TEST-TOKEN")
    monkeypatch.setattr(tg, "send_job", send)
    return box


@pytest.fixture
def friend(store):
    uid = store.add_user("friend")
    store.update_user(uid, telegram_chat_id=FRIEND_CHAT)
    store.save_preferences(uid, check_filter({"terms": {"windows": 5}}))
    return uid


def add_jobs(store, n, start=1, title="Python dev", content="devops python"):
    run = store.start_run("cv.lv")
    store.upsert_many([CvLv.parse(vac(start + i, f"{title} {start + i}", content))
                       for i in range(n)], run)
    store.commit()


def go(store, **config):
    cli.rescore_all(store, cfg())
    return cli.notify(store, cfg(**config))


def test_everyone_gets_their_own_jobs_once(store, friend, outbox):
    load_all(store)
    assert go(store) and go(store)
    assert outbox == [(OWNER_CHAT, RELEVANT[0]), (OWNER_CHAT, RELEVANT[1]),
                      (FRIEND_CHAT, "IT atbalsta speciālists")]


def test_a_user_who_blocked_the_bot_does_not_stop_the_others(store, friend, outbox):
    load_all(store)
    outbox.errors[OWNER_CHAT] = tg.TelegramError(403, "Forbidden: bot was blocked by the user")
    assert go(store)                                   # someone was reached: not a failed run
    assert outbox == [(FRIEND_CHAT, "IT atbalsta speciālists")]
    assert outbox.attempts == 2                        # gave up on the owner after one try


def test_outage_fails_the_run_and_is_retried_next_time(store, outbox):
    add_jobs(store, 6)
    outbox.errors[OWNER_CHAT] = ConnectionError("Telegram is down")
    assert not go(store)
    assert outbox.attempts == MAX_FAILURES             # doesn't hammer it for every job
    outbox.errors.clear()
    assert go(store)
    assert len(outbox) == 6


def test_one_bad_job_does_not_stop_the_next(store, outbox, monkeypatch):
    add_jobs(store, 3)

    def send(r, chat):
        if r["title"].endswith("2"):
            raise tg.TelegramError(400, "Bad Request: can't parse entities")
        outbox.append(r["title"])

    monkeypatch.setattr(tg, "send_job", send)
    assert go(store)
    assert sorted(outbox) == ["Python dev 1", "Python dev 3"]


def test_crash_halfway_does_not_repeat_what_was_sent(store, outbox, monkeypatch):
    add_jobs(store, 3)

    def send(r, chat):
        if len(outbox) == 2:
            raise KeyboardInterrupt
        outbox.append(r["id"])

    monkeypatch.setattr(tg, "send_job", send)
    with pytest.raises(KeyboardInterrupt):
        go(store)
    store.rollback()
    monkeypatch.setattr(tg, "send_job", lambda r, chat: outbox.append(r["id"]))
    go(store)
    assert len(outbox) == 3 == len(set(outbox))


def test_daily_limit_sends_the_best_and_continues_tomorrow(store, outbox):
    add_jobs(store, 5)
    add_jobs(store, 1, start=100, title="DevOps")      # scores highest
    limit = {"notifications": {"max_per_day": 4}}
    go(store, **limit)
    go(store, **limit)                                 # same day: nothing more
    assert len(outbox) == 4 and outbox[0] == (OWNER_CHAT, "DevOps 100")
    store.db.execute("UPDATE notifications SET sent_at = sent_at - interval '1 day'")
    go(store, **limit)
    assert len(outbox) == 6 == len(set(outbox))


def test_limit_of_one_user_does_not_use_up_anothers(store, friend, outbox):
    load_all(store)
    go(store, notifications={"max_per_day": 0})        # the owner's limit
    assert outbox == [(FRIEND_CHAT, "IT atbalsta speciālists")]


def test_new_user_is_not_sent_old_jobs(store, outbox):
    load_all(store)
    uid = store.add_user("late")
    store.update_user(uid, telegram_chat_id=1)
    store.save_preferences(uid, check_filter({"terms": {"python": 5}}))
    go(store)
    assert 1 not in [chat for chat, _ in outbox]
    assert len(store.inbox(uid)) == 2                  # but they are in the inbox
    add_jobs(store, 1)
    go(store)
    assert (1, "Python dev 1") in outbox


def test_changed_filter_does_not_dig_up_old_jobs(store, friend, outbox):
    load_all(store)
    store.db.execute("UPDATE users SET notify_from = '2020-01-01'")
    store.db.execute("UPDATE jobs SET first_seen_at = now() - interval '4 days'")
    go(store)
    assert outbox == []


def test_handled_jobs_are_not_sent(store, outbox):
    load_all(store)
    cli.rescore(store, cfg(), OWNER_ID)
    a, b = [r["id"] for r in store.inbox(OWNER_ID)]
    store.set_status(OWNER_ID, a, "saved")
    store.set_status(OWNER_ID, b, "hidden")
    go(store)
    assert outbox == []


def test_paused_users_get_nothing_and_no_backlog_afterwards(store, friend, outbox):
    store.update_user(friend, is_active=False)
    load_all(store)
    go(store)
    store.update_user(friend, is_active=True)
    go(store)
    assert FRIEND_CHAT not in [chat for chat, _ in outbox]


def test_user_without_chat_or_filter_is_skipped(store, outbox):
    store.add_user("nothing set up")
    load_all(store)
    assert go(store)
    assert {chat for chat, _ in outbox} == {OWNER_CHAT}


def test_broken_filter_of_one_user_does_not_stop_the_others(store, friend, outbox):
    store.db.execute("UPDATE preferences SET terms = '[1, 2]' WHERE user_id = %s", (friend,))
    store.commit()
    load_all(store)
    assert go(store)
    assert len(outbox) == 2


# ---------------------------------------------------------------- filters and commands

@pytest.mark.parametrize("bad, message", [
    ({}, "at least one term"), ({"terms": {" ": 1}}, "can't be empty"),
    ({"terms": {"a": "high"}}, "weight of 'a'"), ({"terms": {"a": True}}, "weight of 'a'"),
    ({"terms": {"a": 1}, "min_score": 0}, "min_score"), ({"terms": {"a": 1}, "min_scor": 2}, "min_scor"),
    ({"terms": {"a": float("nan")}}, "weight of 'a'"),
    ({"terms": {"a": 1}, "exclude_in_title": "sales"}, "must be a list")])
def test_check_filter_rejects(bad, message):
    with pytest.raises(ValueError, match=message):
        check_filter(bad)


def test_saved_preferences_replace_config_and_survive_the_round_trip(store):
    load_all(store)
    f = check_filter({"terms": {"programmētājs": 1.5}, "exclude_in_title": ["analītiķis"], "min_score": 1})
    store.save_preferences(OWNER_ID, f, 7)
    assert cli.user_settings(store, cfg(), OWNER_ID) == (f, 7)
    store.save_preferences(OWNER_ID, f)                # limit not given: kept
    assert cli.user_settings(store, cfg(), OWNER_ID) == (f, 7)
    assert cli.rescore(store, cfg(), OWNER_ID) == 4
    assert cli.rescore(store, cfg(), OWNER_ID) == 0    # hash is stable
    assert [r["title"] for r in store.inbox(OWNER_ID)] == [RELEVANT[1]]


def test_user_commands(store, dsn, tmp_path, capsys):
    from conftest import ROOT
    load_all(store)
    base = ["--config", str(ROOT / "config.toml"), "--db-url", dsn]
    f = tmp_path / "anna.toml"
    f.write_text("min_score = 1\n[terms]\nwindows = 2\n")
    assert cli.main([*base, "user-add", "Anna", "--filter", str(f), "--chat", "55"]) == 0
    assert "4 listings scored, 1 relevant" in capsys.readouterr().out
    assert cli.main([*base, "--user", "2", "list"]) == 0
    assert "IT atbalsta" in capsys.readouterr().out
    assert cli.main([*base, "user-set", "2", "--max-per-day", "5", "--off"]) == 0
    assert cli.main([*base, "users"]) == 0
    owner, anna = capsys.readouterr().out.splitlines()[-2:]
    assert "Anna" in anna and "off" in anna and "1 terms" in anna and "max 5/day" in anna
    with pytest.raises(SystemExit, match="no user 99"):
        cli.main([*base, "user-set", "99", "--on"])
    with pytest.raises(SystemExit, match="config.toml"):
        cli.main([*base, "user-set", "1", "--max-per-day", "5"])
    with pytest.raises(SystemExit, match="already belongs"):
        cli.main([*base, "user-set", "1", "--chat", "55"])
    f.write_text("[terms]\ngrāmatvedis = 3\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="need quotes"):
        cli.main([*base, "user-add", "Bob", "--filter", str(f)])
    f.write_text("[terms]\n")
    with pytest.raises(SystemExit, match="at least one term"):
        cli.main([*base, "user-add", "Bob", "--filter", str(f)])
    store.commit()
    assert len(store.users(active_only=False)) == 2    # Bob wasn't half created
