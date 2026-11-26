"""A 'polite' HTTP session shared by all sources.

- retries with backoff on 429/5xx
- a minimum delay between requests to the same host
- respects robots.txt (cached per host)
"""
from __future__ import annotations

import logging
import time
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

log = logging.getLogger(__name__)

DEFAULT_UA = "jobscout/0.1 (personal job-search script)"


class RobotsDisallowed(Exception):
    pass


class PoliteSession:
    def __init__(self, user_agent: str = DEFAULT_UA, min_delay: float = 1.5,
                 timeout: float = 20, respect_robots: bool = True):
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": user_agent,
                               "Accept-Language": "lv,en;q=0.8"})
        retry = Retry(total=4, backoff_factor=1.5,
                      status_forcelist=(429, 500, 502, 503, 504),
                      allowed_methods=("GET",), respect_retry_after_header=True)
        self.s.mount("https://", HTTPAdapter(max_retries=retry))
        self.s.mount("http://", HTTPAdapter(max_retries=retry))
        self.min_delay = min_delay
        self.timeout = timeout
        self.respect_robots = respect_robots
        self._last_hit: dict[str, float] = {}
        self._robots: dict[str, RobotFileParser | None] = {}

    # --- internals -------------------------------------------------------
    def _throttle(self, host: str) -> None:
        wait = self._last_hit.get(host, 0) + self.min_delay - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._last_hit[host] = time.monotonic()

    def _allowed(self, url: str) -> bool:
        if not self.respect_robots:
            return True
        parts = urlsplit(url)
        base = f"{parts.scheme}://{parts.netloc}"
        if base not in self._robots:
            rp = RobotFileParser()
            try:
                r = self.s.get(base + "/robots.txt", timeout=self.timeout)
                rp.parse(r.text.splitlines() if r.ok else [])
            except requests.RequestException:
                rp.parse([])  # unreachable robots.txt -> treat as allow-all
            self._robots[base] = rp
        return self._robots[base].can_fetch(self.s.headers["User-Agent"], url)

    # --- public ----------------------------------------------------------
    def get(self, url: str, **kw) -> requests.Response:
        if not self._allowed(url):
            raise RobotsDisallowed(url)
        self._throttle(urlsplit(url).netloc)
        log.debug("GET %s %s", url, kw.get("params", ""))
        r = self.s.get(url, timeout=self.timeout, **kw)
        r.raise_for_status()
        return r

    def get_json(self, url: str, **kw):
        return self.get(url, headers={"Accept": "application/json"}, **kw).json()

    def get_html(self, url: str, **kw) -> str:
        r = self.get(url, **kw)
        r.encoding = r.encoding or r.apparent_encoding
        return r.text
