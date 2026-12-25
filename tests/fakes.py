"""Test data and fake HTTP sessions shared by the test modules."""
from datetime import datetime, timedelta, timezone

from jobscout.filtering import KeywordFilter
from jobscout.sources.cvlv import CvLv


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="milliseconds")       # 2026-10-16T10:54:11.432+00:00


# Same shape as a real cv.lv API response (descriptions shortened). Dates are
# relative to today so the listings never quietly expire out of v_inbox.
def vac(id, title, content, tags=(), company="ACME", remote="HYBRID", **override):
    now = datetime.now(timezone.utc)
    v = {"id": id, "positionTitle": title, "positionContent": content,
         "employerName": company, "publishDate": _iso(now - timedelta(days=3)),
         "expirationDate": _iso(now + timedelta(days=30)), "salaryFrom": 3000.0,
         "salaryTo": None, "hourlySalary": False, "remoteWorkType": remote,
         "keywords": list(tags), "townId": 543}
    v.update(override)
    return v


PAGE1 = [vac(1670189, "DevOps Engineer(DevOps Inženieris)",
             "AWS, Terraform un Ansible, Docker, Kubernetes, Helm, GitLab CI/CD, Bash, Python.",
             tags=["devops", "Terraform", "Kubernetes"]),
         vac(1670152, "IS analītiķis/-e",
             "Biznesa procesu analīze, prasību dokumentēšana, Azure DevOps kā rīks.")]
PAGE2 = [vac(1655000, "IT atbalsta speciālists", "Lietotāju atbalsts, Windows, printeri."),
         vac(1655001, "Backend programmētājs (Python)",
             "Python, Docker, GitHub Actions, Supabase.")]
RELEVANT = ["DevOps Engineer(DevOps Inženieris)", "Backend programmētājs (Python)"]

FILTER = KeywordFilter(
    terms={"devops": 4, "terraform": 4, "kubernetes": 4, "ci/cd": 3, "docker": 2,
           "github actions": 3, "supabase": 2, "python": 1, "programmētājs": 2},
    exclude_in_title=["atbalsta", "support", "analītiķis", "analyst"],
    min_score=4,
)


def cfg(min_score=4, **extra) -> dict:
    """A config dict shaped like a loaded config.toml."""
    return {"filter": {"terms": FILTER.terms, "exclude_in_title": FILTER.exclude_in_title,
                       "min_score": min_score}, **extra}


def load_all(store) -> int:
    """Store PAGE1 + PAGE2 as one finished cv.lv run; returns the run id."""
    run = store.start_run("cv.lv")
    for v in PAGE1 + PAGE2:
        store.upsert(CvLv.parse(v), run)
    store.finish_run(run, 4, 4)
    store.commit()
    return run


class FakeCvLvSession:
    """Serves PAGE1 then PAGE2 for every keyword; records request params."""
    def __init__(self, pages=(PAGE1, PAGE2), total=4):
        self.pages, self.total, self.calls = list(pages), total, []

    def get_json(self, url, params=None):
        self.calls.append(params)
        idx = params["offset"] // params["limit"]
        return {"total": self.total,
                "vacancies": self.pages[idx] if idx < len(self.pages) else []}


class FakeHtmlSession:
    """url -> html; unknown urls get an empty page (or raise, if set as the value)."""
    def __init__(self, pages: dict):
        self.pages, self.calls = pages, []

    def get_html(self, url):
        self.calls.append(url)
        page = self.pages.get(url, "<html></html>")
        if isinstance(page, Exception):
            raise page
        return page


def add_user(store, name: str) -> int:
    uid = store.db.execute("INSERT INTO users (name) VALUES (%s) RETURNING id",
                           (name,)).fetchone()["id"]
    store.commit()
    return uid
