"""Keyword scoring. Deliberately simple; swap for something smarter later.

score = sum(weight for each term found)   # title hits count x title_multiplier
A listing is dropped if its *title* contains an exclude term, or if the score
is below min_score.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .models import Job


def _pattern(term: str) -> re.Pattern:
    # word-ish boundaries that still work for "ci/cd", "c#", ".net", "k8s"
    return re.compile(rf"(?<![\w]){re.escape(term.lower())}(?![\w])")


@dataclass
class KeywordFilter:
    terms: dict[str, float]                       # term -> weight
    exclude_in_title: list[str] = field(default_factory=list)
    title_multiplier: float = 3.0
    min_score: float = 4.0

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
        return job.score >= self.min_score
