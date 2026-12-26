"""CV.lv — uses the JSON search API that the site's own search page calls.

No HTML parsing needed: one request returns up to `limit` vacancies with the
full description text (`positionContent`), salary, remote type and the
employer's own keyword tags.

    GET https://www.cv.lv/api/v1/vacancy-search-service/search
        ?limit=50&offset=0&keywords[]=devops

Response (relevant parts):
    {"total": 22,
     "vacancies": [{"id", "positionTitle", "positionContent", "employerName",
                    "publishDate", "expirationDate", "salaryFrom", "salaryTo",
                    "hourlySalary", "remoteWorkType", "keywords", "townId", ...}]}

This is an undocumented endpoint, so it can change without notice. If it
breaks, open cv.lv search in a browser, DevTools > Network > Fetch/XHR, and
look at the request the page makes.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Iterator

from ..models import Job
from .base import Source

log = logging.getLogger(__name__)

API = "https://www.cv.lv/api/v1/vacancy-search-service/search"
VACANCY_URL = "https://www.cv.lv/lv/vacancy/{id}"
TOWNS = {543: "Rīga"}  # extend as you notice ids; unknown ids are left as "town:<id>"


def _dt(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


class CvLv(Source):
    name = "cv.lv"

    def fetch(self) -> Iterator[Job]:
        keywords: list[str] = self.options.get("keywords") or [""]   # "" = everything
        page_size: int = self.options.get("page_size", 50)
        max_pages: int = self.options.get("max_pages", 20)
        extra: dict = self.options.get("extra_params", {})          # e.g. raw API filters

        seen: set[int] = set()
        for kw in keywords:
            offset = 0
            kw_ids: set[int] = set()
            for _ in range(max_pages):
                params = {"limit": page_size, "offset": offset, **extra}
                if kw:
                    params["keywords[]"] = kw
                data = self.session.get_json(API, params=params)
                vacancies = data.get("vacancies") or []
                total = data.get("total", 0)
                log.info("cv.lv kw=%r offset=%d got=%d total=%d",
                         kw, offset, len(vacancies), total)

                page_ids = {v["id"] for v in vacancies}
                if page_ids and page_ids <= kw_ids:
                    break                        # API ignored offset: same page again
                kw_ids |= page_ids

                for v in vacancies:
                    if v["id"] in seen:          # same ad matched several keywords
                        continue
                    seen.add(v["id"])
                    yield self.parse(v)

                offset += len(vacancies)
                if not vacancies or offset >= total:
                    break
            else:
                log.warning("cv.lv kw=%r: stopped at max_pages=%d with %d of %d listings; "
                            "raise max_pages in config.toml", kw, max_pages, offset, total)

    @staticmethod
    def parse(v: dict) -> Job:
        town = v.get("townId")
        salary_from, salary_to = v.get("salaryFrom"), v.get("salaryTo")
        if v.get("hourlySalary"):   # normalise hourly -> rough monthly (168 h)
            salary_from = salary_from * 168 if salary_from else None
            salary_to = salary_to * 168 if salary_to else None
        return Job(
            source=CvLv.name,
            source_id=str(v["id"]),
            title=(v.get("positionTitle") or "").strip(),
            url=VACANCY_URL.format(id=v["id"]),
            company=v.get("employerName") or "",
            description=v.get("positionContent") or "",
            location=TOWNS.get(town, f"town:{town}") if town else "",
            salary_from=salary_from,
            salary_to=salary_to,
            remote=v.get("remoteWorkType") or "",
            published=_dt(v.get("publishDate")),
            expires=_dt(v.get("expirationDate")),
            tags=v.get("keywords") or [],
            # the text is already in `description`; storing it twice doubles the row
            raw={k: val for k, val in v.items() if k != "positionContent"},
        )
