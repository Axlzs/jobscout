"""Keyword scoring. Deliberately simple; swap for something smarter later.

score = sum(weight for each term found)   # title hits count x title_multiplier
A listing is dropped if its *title* contains an exclude term, or if the score
is below min_score, or it pays less than min_salary.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .models import Job


# A lower monthly pay than this is a typo, or hourly pay entered as monthly
MIN_REAL_PAY = 100


def _pattern(term: str) -> re.Pattern:
    # word-ish boundaries that still work for "ci/cd", "c#", ".net", "k8s"
    return re.compile(rf"(?<![\w]){re.escape(term.lower())}(?![\w])")


@dataclass
class KeywordFilter:
    terms: dict[str, float]                       # term -> weight
    exclude_in_title: list[str] = field(default_factory=list)
    title_multiplier: float = 3.0
    min_score: float = 4.0
    min_salary: float | None = None               # EUR / month, gross

    def __post_init__(self):
        self._terms = [(t, w, _pattern(t)) for t, w in self.terms.items()]
        self._excl = [_pattern(t) for t in self.exclude_in_title]

    def score(self, job: Job) -> Job:
        title = job.title.lower()
        body = " ".join([job.description, " ".join(job.tags)]).lower()
        job.score, job.matched = 0.0, []
        if any(p.search(title) for p in self._excl):
            job.score = -1
            return job
        for term, weight, pat in self._terms:
            if pat.search(title):
                job.score += weight * self.title_multiplier
                job.matched.append(term)
            elif pat.search(body):
                job.score += weight
                job.matched.append(term)
        return job

    def keep(self, job: Job) -> bool:
        return job.score >= self.min_score and self.pays_enough(job)

    def pays_enough(self, job: Job) -> bool:
        """Compares the most the job offers. Unknown pay isn't held against it."""
        most = max(job.salary_from or 0, job.salary_to or 0)
        if self.min_salary is None or most < MIN_REAL_PAY:
            return True
        return most >= self.min_salary


def check_filter(f: dict) -> dict:
    """Validate a filter written by a person and fill in the defaults.
    Raises ValueError with a message that can be shown to them."""
    def number(name, v, minimum, maximum=1000):
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not minimum <= v <= maximum:
            raise ValueError(f"{name} must be a number from {minimum} to {maximum}, not {v!r}")
        return float(v)

    unknown = set(f) - {"terms", "exclude_in_title", "title_multiplier", "min_score",
                        "min_salary"}
    if unknown:
        raise ValueError(f"unknown filter settings: {', '.join(sorted(unknown))}")
    terms, exclude = f.get("terms"), f.get("exclude_in_title", [])
    if not isinstance(terms, dict) or not terms:
        raise ValueError("the filter needs at least one term")
    if not isinstance(exclude, list):
        raise ValueError("exclude_in_title must be a list")
    for t in [*terms, *exclude]:
        if not isinstance(t, str) or not t.strip():   # "" would match every job
            raise ValueError("terms can't be empty")
        if len(t) > 100:
            raise ValueError(f"{t[:20]!r}... is longer than 100 characters")
    if len(terms) + len(exclude) > 300:              # scoring time grows with every term
        raise ValueError("a filter can have at most 300 terms")
    min_salary = f.get("min_salary")
    return {"terms": {t.strip(): number(f"weight of {t!r}", w, 0) for t, w in terms.items()},
            "exclude_in_title": [t.strip() for t in exclude],
            "title_multiplier": number("title_multiplier", f.get("title_multiplier", 3), 0),
            # at 0 or below, every job would count as relevant
            "min_score": number("min_score", f.get("min_score", 4), 0.1),
            "min_salary": None if min_salary is None
                          else round(number("min_salary", min_salary, 1, 100_000))}
