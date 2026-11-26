"""Generic HTML job-board scraper driven by CSS selectors from config.

For boards with no JSON API. You describe the board in config.toml:

    [[sources]]
    type = "html"
    name = "someboard"
    list_url = "https://example.lv/jobs?q={query}&page={page}"
    queries = ["devops", "programmētājs"]
    max_pages = 5
    first_page = 1
    item = "div.job-card"              # one element per listing
    title = "h2 a"                     # text = title
    link = "h2 a"                      # href = listing url
    company = ".company"               # optional
    location = ".location"             # optional
    snippet = ".excerpt"               # optional
    fetch_details = true               # open each listing for the full text
    detail_body = "div.job-description"

How to find the selectors: open the results page, right-click a listing >
Inspect, and pick classes that look stable (avoid auto-generated ones like
`css-1x2y3z`). Before writing an HTML scraper, check DevTools > Network >
Fetch/XHR first: many "HTML" sites actually load results from a JSON API,
which is far more robust (that's what cv.lv does).
"""
from __future__ import annotations

import hashlib
import logging
from typing import Iterator
from urllib.parse import quote_plus, urljoin

from bs4 import BeautifulSoup

from ..models import Job
from .base import Source

log = logging.getLogger(__name__)


def _text(el, sel: str | None) -> str:
    if not sel:
        return ""
    found = el.select_one(sel)
    return found.get_text(" ", strip=True) if found else ""


class HtmlBoard(Source):
    name = "html"

    def __init__(self, session, **options):
        super().__init__(session, **options)
        self.name = options.get("name", "html")

    def fetch(self) -> Iterator[Job]:
        o = self.options
        seen: set[str] = set()
        for query in o.get("queries") or [""]:
            first = o.get("first_page", 1)
            for page in range(first, first + o.get("max_pages", 5)):
                url = o["list_url"].format(query=quote_plus(query), page=page)
                soup = BeautifulSoup(self.session.get_html(url), "html.parser")
                items = soup.select(o["item"])
                log.info("%s q=%r page=%d items=%d", self.name, query, page, len(items))
                if not items:
                    break
                new_on_page = 0
                for it in items:
                    job = self._parse_item(it, url)
                    if job is None or job.source_id in seen:
                        continue
                    seen.add(job.source_id)
                    new_on_page += 1
                    if o.get("fetch_details"):
                        self._add_details(job)
                    yield job
                if new_on_page == 0:   # pagination looped back / ignored page param
                    break

    def _parse_item(self, it, page_url: str) -> Job | None:
        o = self.options
        link_el = it.select_one(o.get("link") or "a")
        if not link_el or not link_el.get("href"):
            return None
        url = urljoin(page_url, link_el["href"])
        title = _text(it, o.get("title")) or link_el.get_text(" ", strip=True)
        return Job(
            source=self.name,
            source_id=hashlib.sha1(url.encode()).hexdigest()[:16],
            title=title,
            url=url,
            company=_text(it, o.get("company")),
            location=_text(it, o.get("location")),
            description=_text(it, o.get("snippet")),
        )

    def _add_details(self, job: Job) -> None:
        try:
            soup = BeautifulSoup(self.session.get_html(job.url), "html.parser")
            body = _text(soup, self.options.get("detail_body"))
            if body:
                job.description = body
        except Exception as e:  # one bad page shouldn't kill the run
            log.warning("%s: detail fetch failed for %s: %s", self.name, job.url, e)
