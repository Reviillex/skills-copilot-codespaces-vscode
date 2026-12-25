import pytest

from carousel.pubmed import Paper, classify_design


@pytest.mark.parametrize("title", [
    "A non-randomized trial of walking",
    "A nonrandomised comparison of diets",
    "Walking and sleep: study protocol for a randomized trial",
    "Protocol for a systematic review of sleep",
])
def test_not_labelled_as_a_strong_design(title):
    assert classify_design([], title) == "other"


@pytest.mark.parametrize("design, title, abstract, expected", [
    ("rct", "A randomized trial", "", False),
    ("cohort", "A cohort study", "", True),
    ("other", "Sleep in UK Biobank", "", True),
    ("meta-analysis", "A meta-analysis of randomized controlled trials", "", False),
    ("meta-analysis", "Coffee and mortality", "We pooled 20 cohort studies.", True),
    ("meta-analysis", "Coffee and mortality", "We pooled 5 RCTs and 9 observational studies.", True),
    ("systematic-review", "Coffee and mortality", "We pooled non-randomized studies.", True),
    ("systematic-review", "Coffee and mortality", "We searched four databases.", True),
])
def test_needs_association_wording(design, title, abstract, expected):
    paper = Paper(pmid="1", title=title, abstract=abstract, journal="J", year="2026", design=design)
    assert paper.needs_association_wording is expected
