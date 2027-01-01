"""Common data model every source converts its listings into."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime


@dataclass
class Job:
    source: str                 # e.g. "cv.lv"
    source_id: str              # the board's own id, used for dedupe
    title: str
    url: str
    company: str = ""
    description: str = ""       # full text if the board gives it, else a snippet
    location: str = ""
    salary_from: float | None = None
    salary_to: float | None = None
    remote: str = ""            # "ON_SITE" / "HYBRID" / "FULLY_REMOTE" / ""
    published: datetime | None = None
    expires: datetime | None = None
    tags: list[str] = field(default_factory=list)  # board-supplied keywords/skills
    raw: dict | None = field(default=None, repr=False)  # board's original record

    # Filled in by the filtering step, not by sources
    score: float = 0.0
    matched: list[str] = field(default_factory=list)

    @property
    def key(self) -> tuple[str, str]:
        return (self.source, self.source_id)

    def as_row(self) -> dict:
        d = asdict(self)
        d.pop("raw", None)
        d["tags"] = ", ".join(self.tags)
        d["matched"] = ", ".join(self.matched)
        for k in ("published", "expires"):
            d[k] = d[k].isoformat() if d[k] else ""
        return d


def format_pay(lo, hi) -> str:
    """3000-4500 / from 3000 / up to 4500 / "" (no salary given)."""
    if lo and hi:
        return f"{lo:.0f}-{hi:.0f}"
    if lo:
        return f"from {lo:.0f}"
    if hi:
        return f"up to {hi:.0f}"
    return ""
