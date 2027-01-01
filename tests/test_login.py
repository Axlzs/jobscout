"""Who gets in, and that the page only ever shows and changes their own data.
Google's part is replaced by setting what it would say about the visitor."""
import pytest
from streamlit.testing.v1 import AppTest

import run as cli
from conftest import ROOT
from fakes import RELEVANT, cfg, load_all
from jobscout import login
from jobscout.filtering import check_filter
from jobscout.storage_pg import OWNER_ID

OWNER, FRIEND = "owner@example.com", "friend@example.com"


@pytest.fixture
def open_as(store, dsn, monkeypatch):
    """open_as(email) loads the dashboard as that Google account; None = not signed in."""
    monkeypatch.setenv("DATABASE_URL", dsn)
    load_all(store)
    store.update_user(OWNER_ID, email=OWNER)
    cli.rescore(store, cli.load_config(ROOT / "config.toml"), OWNER_ID)

    def open_as(email, verified=True, setup=True):
        profile = email and {"email": email, "email_verified": verified}
        monkeypatch.setattr(login, "signed_in", lambda: profile)
        at = AppTest.from_file(str(ROOT / "dashboard.py"), default_timeout=20)
        if setup:
            at.secrets["auth"] = {"client_id": "x"}
        at.run()
        assert not at.exception
        return at
    return open_as


@pytest.fixture
def friend(store):
    uid = store.add_user("Friend", FRIEND)
    store.save_preferences(uid, check_filter({"terms": {"windows": 2}, "min_score": 1}))
    cli.rescore(store, cfg(), uid)
    return uid


def page_text(at) -> str:
    parts = [e.value for kind in ("title", "markdown", "warning", "error", "caption", "subheader")
             for e in getattr(at, kind)]
    return "\n".join([*parts, *(d.value.to_string() for d in at.dataframe)])


def assert_locked_out(at):
    assert not at.dataframe and not at.tabs and not at.number_input
    assert not any(t in page_text(at) for t in RELEVANT)


def test_visitor_only_sees_the_login_button(open_as):
    at = open_as(None)
    assert_locked_out(at)
    assert [b.label for b in at.button] == ["Log in with Google"]
    assert "(/privacy)" in page_text(at)


def test_privacy_policy_is_public():
    from starlette.applications import Starlette
    from starlette.testclient import TestClient
    from jobscout.privacy import ROUTES
    r = TestClient(Starlette(routes=ROUTES)).get("/privacy")
    assert r.status_code == 200 and "privacy policy" in r.text


def test_uninvited_account_is_refused(open_as):
    at = open_as("stranger@example.com")
    assert_locked_out(at)
    assert "stranger@example.com isn't invited" in page_text(at)


def test_unverified_email_is_refused(open_as):
    for verified in (False, None, "false"):
        assert_locked_out(open_as(OWNER, verified=verified))


def test_page_stays_closed_when_login_is_not_set_up(open_as):
    at = open_as(OWNER, setup=False)
    assert_locked_out(at)
    assert "Login isn't set up" in page_text(at)


def test_email_case_does_not_matter(open_as):
    assert open_as("Owner@Example.com").tabs


def test_switching_someone_off_locks_an_open_page(open_as, store, friend):
    at = open_as(FRIEND)
    assert at.tabs
    store.update_user(friend, is_active=False)
    assert_locked_out(at.run())


def test_everyone_sees_and_changes_only_their_own_jobs(open_as, store, friend):
    owners, friends = open_as(OWNER), open_as(FRIEND)
    assert "IT atbalsta" in page_text(friends) and "IT atbalsta" not in page_text(owners)
    assert RELEVANT[0] in page_text(owners) and RELEVANT[0] not in page_text(friends)

    job_id = store.inbox(friend)[0]["id"]
    friends = open_as(FRIEND)          # the current visitor is the friend again
    friends.number_input(key="inbox_id").set_value(job_id)
    friends.selectbox(key="inbox_status").set_value("applied")
    friends.button(key="inbox_mark").click().run()
    store.commit()
    assert [r["id"] for r in store.applications(friend)] == [job_id]
    assert store.applications(OWNER_ID) == []


def test_unknown_job_id_is_explained(open_as):
    at = open_as(OWNER)
    at.number_input(key="inbox_id").set_value(999999)
    at.button(key="inbox_mark").click().run()
    assert not at.exception and "There is no job 999999" in page_text(at)


def button(at, label):
    return next(b for b in at.button if b.label == label)


def test_preferences_are_saved_for_the_current_user_only(open_as, store, friend):
    before = store.preferences(friend)
    at = open_as(OWNER)
    at.text_area(key="prefs_exclude_0").set_value("DevOps\n\n  ")
    button(at, "Preview").click().run()
    assert store.preferences(OWNER_ID) is None         # looking doesn't save
    store.commit()

    button(at, "Save").click().run()
    assert not at.exception
    prefs = store.preferences(OWNER_ID)
    assert prefs["exclude_in_title"] == ["devops"]
    assert prefs["terms"]["terraform"] == 4            # started from config.toml
    assert store.preferences(friend) == before
    assert RELEVANT[0] not in [r["title"] for r in store.inbox(OWNER_ID)]
    assert at.text_area(key="prefs_exclude_1").value == "devops"


def test_minimum_pay_hides_jobs_only_for_that_user(open_as, store, friend):
    friends_jobs, job_id = store.inbox(friend), store.inbox(OWNER_ID)[0]["id"]
    store.db.execute("UPDATE jobs SET salary_from = 1000, salary_to = 1500 WHERE id = %s", (job_id,))
    store.commit()
    at = open_as(OWNER)
    assert at.number_input(key="prefs_salary_0").value == 0
    at.number_input(key="prefs_salary_0").set_value(2000)
    button(at, "Save").click().run()
    assert not at.exception and at.number_input(key="prefs_salary_1").value == 2000
    assert job_id not in [r["id"] for r in store.inbox(OWNER_ID)]
    assert len(store.inbox(OWNER_ID)) >= 1
    assert store.inbox(friend) == friends_jobs

    store.commit()
    at.number_input(key="prefs_salary_1").set_value(0)             # and back to any pay
    button(at, "Save").click().run()
    assert job_id in [r["id"] for r in store.inbox(OWNER_ID)]
    assert store.preferences(OWNER_ID)["min_salary"] is None


def test_new_user_starts_with_the_preferences(open_as, store):
    uid = store.add_user("New", "new@example.com")
    at = open_as("new@example.com")
    assert "Welcome" in page_text(at) and not at.tabs
    button(at, "Save").click().run()
    assert "at least one term" in page_text(at)
    store.commit()
    assert store.preferences(uid) is None
    at.text_area(key="prefs_terms_0").set_value("Windows = 5")
    button(at, "Preview").click().run()
    assert "**1** of 4 open listings" in page_text(at) and "IT atbalsta" in page_text(at)
    button(at, "Save").click().run()
    assert not at.exception and len(at.tabs) == 4
    assert [r["title"] for r in store.inbox(uid)] == ["IT atbalsta speciālists"]
    at.text_area(key="prefs_terms_1").set_value("nothing matches this")
    button(at, "Save").click().run()
    assert not at.exception and len(at.tabs) == 4      # empty lists don't crash the page


def test_dashboard_reconnects(open_as, store):
    at = open_as(OWNER)
    store.db.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                     "WHERE datname = current_database() AND pid <> pg_backend_pid()")
    store.commit()
    assert at.run().tabs and not at.exception


def test_invite_commands(store, dsn, capsys):
    base = ["--config", str(ROOT / "config.toml"), "--db-url", dsn]
    assert cli.main([*base, "user-add", "Anna", "--email", " Anna@Example.com "]) == 0
    assert cli.main([*base, "user-set", "1", "--email", OWNER]) == 0
    assert store.user_by_email("anna@example.COM")["name"] == "Anna"
    assert store.user_by_email(OWNER)["id"] == OWNER_ID
    store.commit()
    assert cli.main([*base, "users"]) == 0
    assert "anna@example.com" in capsys.readouterr().out
    for args in (["user-add", "Bob", "--email", OWNER], ["user-set", "2", "--email", OWNER]):
        with pytest.raises(SystemExit, match="already belongs"):
            cli.main([*base, *args])
    with pytest.raises(SystemExit, match="not an email"):
        cli.main([*base, "user-add", "Bob", "--email", "bob"])
    assert len(store.users(active_only=False)) == 2
    assert cli.main([*base, "user-set", "2", "--off"]) == 0      # keeps the address...
    store.commit()
    assert store.user_by_email("anna@example.com") is None       # ...but can't get in


def test_login_settings(monkeypatch):
    for name in ("APP_URL", "FLY_APP_NAME", "OIDC_METADATA_URL", "GOOGLE_CLIENT_SECRET"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "id")
    monkeypatch.setenv("COOKIE_SECRET", "s" * 32)
    assert login.auth_secrets() == {}                            # half set up = not set up
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "secret")
    assert login.auth_secrets()["auth"]["redirect_uri"] == "http://localhost:8501/oauth2callback"
    monkeypatch.setenv("FLY_APP_NAME", "my-app")
    assert login.auth_secrets()["auth"]["redirect_uri"] == "https://my-app.fly.dev/oauth2callback"
    monkeypatch.setenv("COOKIE_SECRET", "short")
    with pytest.raises(SystemExit, match="32 random"):
        login.auth_secrets()
