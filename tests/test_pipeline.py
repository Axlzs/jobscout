"""Offline tests: fake HTTP session, real parsing/filter/storage code.

    python -m pytest tests/      (or: python tests/test_pipeline.py)
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

from jobscout.filtering import KeywordFilter
from jobscout.sources.cvlv import CvLv
from jobscout.sources.html_board import HtmlBoard
from jobscout.storage import Store

# Same shape as a real cv.lv API response (descriptions shortened)
def vac(id, title, content, tags=(), company="ACME", remote="HYBRID"):
    return {"id": id, "positionTitle": title, "positionContent": content,
            "employerName": company, "publishDate": "2026-10-16T10:54:11.432+00:00",
            "expirationDate": "2026-11-16T23:59:59.999+00:00", "salaryFrom": 3000.0,
            "salaryTo": None, "hourlySalary": False, "remoteWorkType": remote,
            "keywords": list(tags), "townId": 543}

PAGE1 = [vac(1670189, "DevOps Engineer(DevOps Inženieris)",
             "AWS, Terraform un Ansible, Docker, Kubernetes, Helm, GitLab CI/CD, Bash, Python.",
             tags=["devops", "Terraform", "Kubernetes"]),
         vac(1670152, "IS analītiķis/-e",
             "Biznesa procesu analīze, prasību dokumentēšana, Azure DevOps kā rīks.")]
PAGE2 = [vac(1655000, "IT atbalsta speciālists", "Lietotāju atbalsts, Windows, printeri."),
         vac(1655001, "Backend programmētājs (Python)",
             "Python, Docker, GitHub Actions, Supabase.")]


class FakeSession:
    """Serves PAGE1 then PAGE2 for every keyword; records requests."""
    def __init__(self):
        self.calls = []

    def get_json(self, url, params=None):
        self.calls.append(params)
        pages = [PAGE1, PAGE2]
        idx = params["offset"] // params["limit"]
        return {"total": 4, "vacancies": pages[idx] if idx < 2 else []}


FILTER = KeywordFilter(
    terms={"devops": 4, "terraform": 4, "kubernetes": 4, "ci/cd": 3, "docker": 2,
           "github actions": 3, "supabase": 2, "python": 1, "programmētājs": 2},
    exclude_in_title=["atbalsta", "support", "analītiķis", "analyst"],
    min_score=4,
)


def test_cvlv_paginates_and_dedupes():
    s = FakeSession()
    jobs = list(CvLv(s, keywords=["devops", "terraform"], page_size=2).fetch())
    assert len(jobs) == 4                              # second keyword adds no dupes
    assert [c["offset"] for c in s.calls] == [0, 2, 0, 2]
    assert s.calls[0]["keywords[]"] == "devops"
    j = jobs[0]
    assert j.url == "https://www.cv.lv/lv/vacancy/1670189"
    assert j.location == "Rīga" and j.remote == "HYBRID" and j.salary_from == 3000
    assert j.published.year == 2026


class OffsetIgnoringSession(FakeSession):
    def get_json(self, url, params=None):
        self.calls.append(params)
        return {"total": 999, "vacancies": PAGE1}


def test_cvlv_stops_if_api_ignores_offset():
    s = OffsetIgnoringSession()
    jobs = list(CvLv(s, keywords=["devops"], page_size=2, max_pages=20).fetch())
    assert len(jobs) == 2 and len(s.calls) == 2


def test_filter_keeps_only_relevant():
    jobs = list(CvLv(FakeSession(), keywords=["devops"], page_size=2).fetch())
    kept = [j.title for j in jobs if FILTER.keep(FILTER.score(j))]
    assert kept == ["DevOps Engineer(DevOps Inženieris)", "Backend programmētājs (Python)"]


def _store(d):
    return Store(os.path.join(d, "t.sqlite"))


def _cfg(min_score=4):
    return {"filter": {"terms": FILTER.terms, "exclude_in_title": FILTER.exclude_in_title,
                       "min_score": min_score}}


def test_store_reports_new_only_once():
    with tempfile.TemporaryDirectory() as d:
        store = _store(d)
        run = store.start_run("cv.lv")
        job = CvLv.parse(PAGE1[0])
        jid, new1 = store.upsert(job, run)
        jid2, new2 = store.upsert(job, run)
        assert (new1, new2) == (True, False) and jid == jid2
        raw = store.db.execute("SELECT raw FROM jobs").fetchone()[0]
        assert '"positionTitle"' in raw              # original record kept


def _load_all(store):
    run = store.start_run("cv.lv")
    for v in PAGE1 + PAGE2:
        store.upsert(CvLv.parse(v), run)
    store.finish_run(run, 4, 4)
    return run


def test_inbox_and_rescore_on_config_change():
    import run as cli
    with tempfile.TemporaryDirectory() as d:
        store = _store(d)
        _load_all(store)
        assert cli.rescore(store, _cfg()) == 4
        assert cli.rescore(store, _cfg()) == 0       # nothing stale
        titles = [r["title"] for r in store.inbox()]
        assert titles == ["DevOps Engineer(DevOps Inženieris)", "Backend programmētājs (Python)"]
        assert cli.rescore(store, _cfg(min_score=20)) == 4   # config changed -> all re-scored
        assert [r["title"] for r in store.inbox()] == ["DevOps Engineer(DevOps Inženieris)"]


def test_hidden_and_applied_leave_inbox():
    import run as cli
    with tempfile.TemporaryDirectory() as d:
        store = _store(d)
        _load_all(store)
        cli.rescore(store, _cfg())
        ids = [r["id"] for r in store.inbox()]
        store.set_status(ids[0], "applied", cv_file="my_CV_Indra.tex")
        store.set_status(ids[1], "saved")
        rows = store.inbox()
        assert [r["status"] for r in rows] == ["saved"]
        app = store.db.execute("SELECT * FROM v_applications").fetchone()
        assert app["cv_file"] == "my_CV_Indra.tex" and app["applied_at"]


def test_expired_and_cross_board_duplicates():
    import run as cli
    with tempfile.TemporaryDirectory() as d:
        store = _store(d)
        _load_all(store)
        # same DevOps ad on a second board, company written differently
        dup = CvLv.parse(PAGE1[0]); dup.source, dup.source_id = "otherboard", "x1"
        dup.company = 'SIA "ACME"'
        # an expired relevant ad
        old = CvLv.parse(vac(1, "DevOps inženieris", "Terraform, Kubernetes"))
        old.expires = old.expires.replace(year=2025)
        run = store.start_run("otherboard")
        store.upsert(dup, run); store.upsert(old, run)
        cli.rescore(store, _cfg())
        titles = [r["title"] for r in store.inbox()]
        assert titles.count("DevOps Engineer(DevOps Inženieris)") == 1
        assert "DevOps inženieris" not in titles


def test_edited_listing_gets_rescored():
    import run as cli
    with tempfile.TemporaryDirectory() as d:
        store = _store(d)
        _load_all(store)
        cli.rescore(store, _cfg())
        edited = CvLv.parse(PAGE2[1]); edited.description += " Kubernetes, Terraform."
        store.upsert(edited, store.start_run("cv.lv"))
        assert cli.rescore(store, _cfg()) == 1


HTML = """<html><body>
<article class="vacancy"><h2><a href="/v/1">Senior DevOps inženieris</a></h2>
  <span class="employer">Foo SIA</span><p class="excerpt">Terraform, Kubernetes</p></article>
<article class="vacancy"><h2><a href="/v/2">Satura veidotājs</a></h2>
  <span class="employer">Bar</span><p class="excerpt">Content writing</p></article>
</body></html>"""


class FakeHtmlSession:
    def get_html(self, url):
        return HTML if "page=1" in url else "<html></html>"


def test_html_board():
    src = HtmlBoard(FakeHtmlSession(), name="example",
                    list_url="https://example.lv/jobs?q={query}&page={page}",
                    queries=["devops"], item="article.vacancy", title="h2 a",
                    link="h2 a", company=".employer", snippet=".excerpt")
    jobs = list(src.fetch())
    assert [j.url for j in jobs] == ["https://example.lv/v/1", "https://example.lv/v/2"]
    assert jobs[0].company == "Foo SIA"
    assert FILTER.keep(FILTER.score(jobs[0])) and not FILTER.keep(FILTER.score(jobs[1]))


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn(); print("ok", name)
