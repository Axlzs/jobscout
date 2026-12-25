import pytest

from fakes import FILTER, PAGE1, FakeCvLvSession, FakeHtmlSession, vac
from jobscout.sources import REGISTRY
from jobscout.sources.base import Source
from jobscout.sources.cvlv import CvLv
from jobscout.sources.html_board import HtmlBoard


def test_registry_maps_config_types_to_sources():
    assert REGISTRY == {"cvlv": CvLv, "html": HtmlBoard}
    assert all(issubclass(cls, Source) for cls in REGISTRY.values())


# ---------------------------------------------------------------- cv.lv

def test_cvlv_paginates_and_dedupes():
    s = FakeCvLvSession()
    jobs = list(CvLv(s, keywords=["devops", "terraform"], page_size=2).fetch())
    assert len(jobs) == 4                              # second keyword adds no dupes
    assert [c["offset"] for c in s.calls] == [0, 2, 0, 2]
    assert [c["keywords[]"] for c in s.calls] == ["devops", "devops", "terraform", "terraform"]
    j = jobs[0]
    assert j.url == "https://www.cv.lv/lv/vacancy/1670189"
    assert j.location == "Rīga" and j.remote == "HYBRID" and j.salary_from == 3000
    assert j.published.tzinfo is not None


def test_cvlv_stops_if_api_ignores_offset():
    class OffsetIgnoring(FakeCvLvSession):
        def get_json(self, url, params=None):
            self.calls.append(params)
            return {"total": 999, "vacancies": PAGE1}

    s = OffsetIgnoring()
    jobs = list(CvLv(s, keywords=["devops"], page_size=2, max_pages=20).fetch())
    assert len(jobs) == 2 and len(s.calls) == 2


def test_cvlv_respects_max_pages(caplog):
    class Endless(FakeCvLvSession):
        def get_json(self, url, params=None):
            self.calls.append(params)
            o = params["offset"]
            return {"total": 10**6,
                    "vacancies": [vac(o + i, "x", "") for i in range(params["limit"])]}

    s = Endless()
    assert len(list(CvLv(s, keywords=["devops"], page_size=5, max_pages=3).fetch())) == 15
    assert len(s.calls) == 3
    assert "stopped at max_pages=3 with 15 of 1000000" in caplog.text


def test_cvlv_without_keywords_searches_everything_with_extra_params():
    s = FakeCvLvSession(pages=[PAGE1], total=2)
    list(CvLv(s, keywords=[], page_size=2, extra_params={"towns[]": 543}).fetch())
    assert s.calls == [{"limit": 2, "offset": 0, "towns[]": 543}]   # no keywords[] at all


def test_cvlv_complete_scrape_does_not_warn(caplog):
    list(CvLv(FakeCvLvSession(), keywords=[], page_size=2, max_pages=2).fetch())
    assert "max_pages" not in caplog.text


def test_cvlv_stops_on_empty_page():
    s = FakeCvLvSession(pages=[], total=50)
    assert list(CvLv(s, keywords=["devops"]).fetch()) == []
    assert len(s.calls) == 1


def test_cvlv_parse_hourly_salary_becomes_monthly():
    j = CvLv.parse(vac(1, "x", "", hourlySalary=True, salaryFrom=10.0, salaryTo=None))
    assert j.salary_from == 1680 and j.salary_to is None


@pytest.mark.parametrize("town, expected", [(543, "Rīga"), (999, "town:999"), (None, "")])
def test_cvlv_parse_location(town, expected):
    assert CvLv.parse(vac(1, "x", "", townId=town)).location == expected


def test_cvlv_parse_tolerates_missing_and_bad_fields():
    j = CvLv.parse({"id": 7, "positionTitle": "  Tester  ", "publishDate": "not a date",
                    "expirationDate": "2026-12-01T00:00:00Z"})
    assert j.source_id == "7" and j.title == "Tester"
    assert j.company == "" and j.description == "" and j.tags == [] and j.remote == ""
    assert j.published is None and j.expires.year == 2026
    assert j.raw["id"] == 7                            # original record kept


def test_cvlv_raw_leaves_out_the_description():
    v = vac(1, "x", "long text")
    j = CvLv.parse(v)
    assert j.description == "long text"
    assert "positionContent" not in j.raw and j.raw["positionTitle"] == "x"
    assert v["positionContent"] == "long text"         # the API response isn't modified


# ---------------------------------------------------------------- HTML boards

HTML = """<html><body>
<article class="vacancy"><h2><a href="/v/1">Senior DevOps inženieris</a></h2>
  <span class="employer">Foo SIA</span><p class="excerpt">Terraform, Kubernetes</p></article>
<article class="vacancy"><h2><a href="/v/2">Satura veidotājs</a></h2>
  <span class="employer">Bar</span><p class="excerpt">Content writing</p></article>
</body></html>"""
PAGE_2 = """<article class="vacancy"><h2><a href="https://other.lv/v/3">Python dev</a></h2>
</article>"""
LIST = "https://example.lv/jobs?q={query}&page={page}"


def board(session, **over):
    opts = dict(name="example", list_url=LIST, queries=["devops"], item="article.vacancy",
                title="h2 a", link="h2 a", company=".employer", snippet=".excerpt")
    return HtmlBoard(session, **{**opts, **over})


def test_html_board_parses_listings():
    src = board(FakeHtmlSession({LIST.format(query="devops", page=1): HTML}))
    jobs = list(src.fetch())
    assert [j.url for j in jobs] == ["https://example.lv/v/1", "https://example.lv/v/2"]
    assert jobs[0].source == "example" and src.name == "example"
    assert jobs[0].company == "Foo SIA" and jobs[0].description == "Terraform, Kubernetes"
    assert len({j.source_id for j in jobs}) == 2
    assert FILTER.keep(FILTER.score(jobs[0])) and not FILTER.keep(FILTER.score(jobs[1]))


def test_html_board_follows_pages_until_empty():
    s = FakeHtmlSession({LIST.format(query="devops", page=1): HTML,
                         LIST.format(query="devops", page=2): PAGE_2})
    jobs = list(board(s, max_pages=5).fetch())
    assert [j.url for j in jobs][-1] == "https://other.lv/v/3"
    assert len(s.calls) == 3                           # page 3 was empty -> stop


def test_html_board_stops_when_site_ignores_page_param():
    s = FakeHtmlSession({LIST.format(query="devops", page=p): HTML for p in range(1, 6)})
    assert len(list(board(s, max_pages=5).fetch())) == 2
    assert len(s.calls) == 2


def test_html_board_dedupes_across_queries_and_encodes_them():
    s = FakeHtmlSession({LIST.format(query=q, page=1): HTML
                         for q in ("devops", "ci%2Fcd", "programm%C4%93t%C4%81js")})
    jobs = list(board(s, queries=["devops", "ci/cd", "programmētājs"]).fetch())
    assert len(jobs) == 2
    assert s.calls == [LIST.format(query="devops", page=1), LIST.format(query="devops", page=2),
                       LIST.format(query="ci%2Fcd", page=1),
                       LIST.format(query="programm%C4%93t%C4%81js", page=1)]


def test_html_board_skips_items_without_link_and_falls_back_to_link_text():
    html = """<div class="job"><a>no href</a></div>
              <div class="job"><a href="/v/9">Linux admin</a><b class="t"></b></div>"""
    s = FakeHtmlSession({LIST.format(query="", page=1): html})
    jobs = list(board(s, queries=[], item="div.job", title=".missing", link="a").fetch())
    assert [(j.title, j.url) for j in jobs] == [("Linux admin", "https://example.lv/v/9")]


def test_html_board_detail_pages():
    s = FakeHtmlSession({
        LIST.format(query="devops", page=1): HTML,
        "https://example.lv/v/1": '<div class="desc">Full text: Kubernetes, Helm</div>',
        "https://example.lv/v/2": ConnectionError("boom"),   # one bad page
    })
    jobs = list(board(s, fetch_details=True, detail_body=".desc").fetch())
    assert jobs[0].description == "Full text: Kubernetes, Helm"
    assert jobs[1].description == "Content writing"    # failure keeps the snippet
