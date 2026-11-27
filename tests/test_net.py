import pytest
import requests

from jobscout import net
from jobscout.net import PoliteSession, RobotsDisallowed


class Resp:
    def __init__(self, status=200, text="", json=None, encoding="utf-8"):
        self.status_code, self.text, self._json, self.encoding = status, text, json, encoding
        self.ok = status < 400
        self.apparent_encoding = "windows-1257"

    def json(self):
        return self._json

    def raise_for_status(self):
        if not self.ok:
            raise requests.HTTPError(f"{self.status_code}")


@pytest.fixture
def clock(monkeypatch):
    """Fake monotonic clock; sleeping advances it."""
    state = {"now": 1000.0, "slept": []}

    def sleep(sec):
        state["slept"].append(sec)
        state["now"] += sec

    monkeypatch.setattr(net.time, "monotonic", lambda: state["now"])
    monkeypatch.setattr(net.time, "sleep", sleep)
    return state


def session(routes: dict, **kw) -> tuple[PoliteSession, list]:
    """PoliteSession whose underlying requests.Session serves `routes` (url -> Resp)."""
    ps, calls = PoliteSession(**kw), []

    def get(url, **kwargs):
        calls.append((url, kwargs))
        r = routes.get(url, Resp(404))
        if isinstance(r, Exception):
            raise r
        return r

    ps.s.get = get
    return ps, calls


def test_robots_disallow_blocks_the_request(clock):
    ps, calls = session({"https://b.lv/robots.txt": Resp(text="User-agent: *\nDisallow: /private")})
    with pytest.raises(RobotsDisallowed):
        ps.get("https://b.lv/private/jobs")
    assert [u for u, _ in calls] == ["https://b.lv/robots.txt"]


def test_robots_is_fetched_once_per_host(clock):
    ps, calls = session({"https://b.lv/robots.txt": Resp(text=""),
                         "https://b.lv/a": Resp(), "https://b.lv/b": Resp()})
    ps.get("https://b.lv/a")
    ps.get("https://b.lv/b")
    assert [u for u, _ in calls].count("https://b.lv/robots.txt") == 1


@pytest.mark.parametrize("robots", [Resp(404), requests.ConnectionError("down")])
def test_missing_or_unreachable_robots_means_allowed(clock, robots):
    ps, _ = session({"https://b.lv/robots.txt": robots, "https://b.lv/a": Resp(text="hi")})
    assert ps.get("https://b.lv/a").text == "hi"


def test_robots_can_be_turned_off(clock):
    ps, calls = session({"https://b.lv/a": Resp()}, respect_robots=False)
    ps.get("https://b.lv/a")
    assert [u for u, _ in calls] == ["https://b.lv/a"]


def test_throttles_per_host(clock):
    ps, _ = session({"https://a.lv/1": Resp(), "https://a.lv/2": Resp(),
                     "https://b.lv/1": Resp()}, min_delay=1.5, respect_robots=False)
    ps.get("https://a.lv/1")
    ps.get("https://b.lv/1")          # other host: no wait
    assert clock["slept"] == []
    clock["now"] += 0.5
    ps.get("https://a.lv/2")          # same host 0.5 s later: waits the remaining 1.0 s
    assert clock["slept"] == [pytest.approx(1.0)]


def test_http_errors_raise(clock):
    ps, _ = session({}, respect_robots=False)
    with pytest.raises(requests.HTTPError):
        ps.get("https://b.lv/missing")


def test_get_json_and_get_html(clock):
    ps, calls = session({"https://b.lv/api": Resp(json={"total": 0}),
                         "https://b.lv/page": Resp(text="<p>Rīga</p>", encoding=None)},
                        respect_robots=False, timeout=7)
    assert ps.get_json("https://b.lv/api", params={"q": 1}) == {"total": 0}
    assert calls[0][1] == {"timeout": 7, "headers": {"Accept": "application/json"},
                           "params": {"q": 1}}
    assert ps.get_html("https://b.lv/page") == "<p>Rīga</p>"


def test_retries_on_rate_limit_and_server_errors():
    ps = PoliteSession(user_agent="me/1.0")
    retry = ps.s.get_adapter("https://x.lv").max_retries
    assert set(retry.status_forcelist) == {429, 500, 502, 503, 504}
    assert retry.total == 4 and retry.respect_retry_after_header
    assert ps.s.headers["User-Agent"] == "me/1.0"
