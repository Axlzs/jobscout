import pytest

from jobscout.filtering import KeywordFilter, check_filter
from jobscout.models import Job


def job(title, description="", tags=()):
    return Job(source="t", source_id="1", title=title, url="https://x", description=description,
               tags=list(tags))


def test_title_hits_count_multiplier_times_body_hits_once():
    f = KeywordFilter(terms={"devops": 4, "docker": 2}, title_multiplier=3)
    j = f.score(job("DevOps inženieris", "Docker, Kubernetes"))
    assert j.score == 4 * 3 + 2
    assert j.matched == ["devops", "docker"]


def test_term_in_title_and_body_is_counted_once():
    f = KeywordFilter(terms={"python": 1}, title_multiplier=3)
    assert f.score(job("Python developer", "We use Python and more Python")).score == 3


def test_board_tags_count_as_body():
    f = KeywordFilter(terms={"terraform": 4})
    j = f.score(job("Engineer", tags=["Terraform", "AWS"]))
    assert j.score == 4 and j.matched == ["terraform"]


def test_excluded_title_scores_minus_one_and_is_dropped():
    f = KeywordFilter(terms={"devops": 4}, exclude_in_title=["support"], min_score=4)
    j = f.score(job("DevOps Support Specialist", "devops devops devops"))
    assert j.score == -1 and j.matched == []
    assert not f.keep(j)


def test_exclude_only_looks_at_the_title():
    f = KeywordFilter(terms={"devops": 4}, exclude_in_title=["support"], min_score=4)
    assert f.keep(f.score(job("DevOps engineer", "24/7 support rotation")))


def test_word_boundaries():
    f = KeywordFilter(terms={"java": 1, "aws": 1, "ci/cd": 1, "c#": 1, ".net": 1, "k8s": 1},
                      title_multiplier=1)
    assert f.score(job("JavaScript developer")).matched == []          # not "java"
    assert f.score(job("x", "employment laws")).matched == []          # not "aws"
    assert f.score(job("x", "GitLab CI/CD, k8s.")).matched == ["ci/cd", "k8s"]
    assert f.score(job("C# / .NET developer")).matched == ["c#", ".net"]


def test_case_insensitive_and_latvian_letters():
    f = KeywordFilter(terms={"programmētājs": 2}, title_multiplier=1)
    assert f.score(job("VADOŠAIS PROGRAMMĒTĀJS")).score == 2
    assert f.score(job("programmētājam")).score == 0                   # different word


def test_rescoring_the_same_job_does_not_accumulate():
    f = KeywordFilter(terms={"devops": 4})
    j = job("DevOps")
    f.score(j)
    f.score(j)
    assert j.score == 12 and j.matched == ["devops"]


def test_min_score_is_inclusive():
    f = KeywordFilter(terms={"docker": 2}, min_score=2)
    assert f.keep(f.score(job("x", "docker")))
    assert not f.keep(f.score(job("x", "nothing relevant")))


@pytest.mark.parametrize("pay_from, pay_to, kept", [
    (2000, 3000, True),       # the top of the range counts
    (1500, 2499, False),
    (None, 2500, True),
    (2600, None, True),
    (1200, None, False),
    (None, None, True),       # says nothing
    (12, None, True),         # can't be monthly pay
])
def test_minimum_pay(pay_from, pay_to, kept):
    f = KeywordFilter(terms={"docker": 2}, min_score=2, min_salary=2500)
    job = Job(source="x", source_id="1", title="Docker", url="u",
              salary_from=pay_from, salary_to=pay_to)
    assert f.keep(f.score(job)) is kept
    assert KeywordFilter(terms={"docker": 2}, min_score=2).keep(job)


def test_minimum_pay_is_checked():
    assert check_filter({"terms": {"a": 1}})["min_salary"] is None
    assert check_filter({"terms": {"a": 1}, "min_salary": 2000})["min_salary"] == 2000
    for bad in (0, -5, "2000", True):
        with pytest.raises(ValueError, match="min_salary"):
            check_filter({"terms": {"a": 1}, "min_salary": bad})
