import pytest

from fakes import PAGE1, PAGE2, RELEVANT, cfg
from jobscout.filtering import check_filter
from jobscout.preferences import format_terms, parse_terms
from jobscout.scoring import preview
from jobscout.sources.cvlv import CvLv


def test_words_and_points():
    terms = parse_terms(" Grāmatvedis = 3 \n\nci/cd=2,5\nc# = 1\nproject manager\n")
    assert terms == {"grāmatvedis": 3, "ci/cd": 2.5, "c#": 1, "project manager": 3}
    assert parse_terms(format_terms(terms)) == terms


@pytest.mark.parametrize("text, message", [
    ("python = lots", "end with a number"),
    ("python =", "end with a number"),
    ("= 3", "no word"),
    ("Python = 1\npython = 2", "twice"),
])
def test_mistakes_in_words(text, message):
    with pytest.raises(ValueError, match=message):
        parse_terms(text)


@pytest.mark.parametrize("points", ["nan", "inf", "-1"])
def test_impossible_points_are_refused(points):
    with pytest.raises(ValueError, match="must be a number"):
        check_filter({"terms": parse_terms(f"python = {points}")})


def test_filter_size_is_limited():
    with pytest.raises(ValueError, match="300 terms"):
        check_filter({"terms": {f"w{i}": 1 for i in range(301)}})
    with pytest.raises(ValueError, match="100 characters"):
        check_filter({"terms": {"x" * 101: 1}})


def test_preview_matches_what_would_be_shown():
    jobs = [CvLv.parse(v) for v in PAGE1 + PAGE2]
    found = preview(cfg()["filter"], jobs)
    assert {j.title for j in found} == set(RELEVANT)
    assert found[0].score >= found[1].score
