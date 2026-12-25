"""Slides that reuse real numbers and quotes but claim something the source does not say."""

from decimal import Decimal

import pytest

from carousel.checks import check_carousel, english_number_values, has_errors
from carousel.schema import Evidence

from .test_checks import W, messages


def _slide_issues(carousel, paper, level, index=3, **changes):
    for name, value in changes.items():
        setattr(carousel.slides[index], name, value)
    return messages(check_carousel(carousel, paper, W), level)


@pytest.mark.parametrize("label", ["Meta-analisis 99 RCT", "Meta-analisis 12 RCT, 250.000 peserta"])
def test_invented_cover_label_number_is_an_error(sample_carousel, sample_paper, label):
    sample_carousel.evidence_label = label
    assert has_errors(check_carousel(sample_carousel, sample_paper, W))


def test_numbers_spelled_out_in_the_source_are_recognised(sample_carousel, sample_paper):
    assert english_number_values("Twenty-four trials, sixty sites, nine countries") == {Decimal(24), Decimal(60), Decimal(9)}
    sample_paper.abstract += " Twenty-four sites took part."
    sample_carousel.evidence_label = "Meta-analisis 12 RCT, 24 lokasi"
    assert check_carousel(sample_carousel, sample_paper, W) == []


def test_wrong_time_unit(sample_carousel, sample_paper):
    assert any("'9 jam' but the slide's quotes give 9 in minutes" in m
               for m in _slide_issues(sample_carousel, sample_paper, "error", index=2, big_number="9 jam"))


def test_unit_mismatch_outside_the_quotes_is_a_warning(sample_carousel, sample_paper):
    sample_carousel.caption = "Jalan kaki selama 12 bulan."
    issues = check_carousel(sample_carousel, sample_paper, W)
    assert not has_errors(issues)
    assert any("'12 bulan' but the source gives 12 in weeks" in m for m in messages(issues, "warning"))


def test_confidence_level_is_not_a_result(sample_carousel, sample_paper):
    assert any("95% is only a confidence level" in m
               for m in _slide_issues(sample_carousel, sample_paper, "error", headline="**95%** peserta membaik"))
    assert not _slide_issues(sample_carousel, sample_paper, "error", headline="Interval kepercayaan 95%")


def test_opposite_direction_is_flagged(sample_carousel, sample_paper):
    warnings = _slide_issues(sample_carousel, sample_paper, "warning", index=2, headline="lebih lambat tertidur")
    assert any("opposite directions" in m for m in warnings)


@pytest.mark.parametrize("body, expected", [
    ("Tidur dua kali lipat lebih nyenyak.", "'dua kali lipat' cannot be matched"),
    ("Separuh peserta membaik.", "'separuh' cannot be matched"),
    ("Hentikan obat tidur Anda.", "medication advice"),
    ("Jalan kaki menyembuhkan insomnia.", "overclaiming word 'menyembuhkan'"),
])
def test_claims_without_digits_are_flagged(sample_carousel, sample_paper, body, expected):
    assert any(expected in m for m in _slide_issues(sample_carousel, sample_paper, "warning", body=body))


def test_warning_against_stopping_medication_is_fine(sample_carousel, sample_paper):
    assert not _slide_issues(sample_carousel, sample_paper, "warning", body="Jangan hentikan obat tanpa bicara dengan dokter.")


def test_short_quote_is_an_error(sample_carousel, sample_paper):
    assert any("too short" in m
               for m in _slide_issues(sample_carousel, sample_paper, "error", evidence=[Evidence(quote="a")]))


def test_invented_caption_number_is_an_error(sample_carousel, sample_paper):
    sample_carousel.caption = "Insomnia turun 87%."
    assert any("number 87" in m for m in messages(check_carousel(sample_carousel, sample_paper, W), "error"))


def test_retracted_paper_is_an_error(sample_carousel, sample_paper):
    sample_paper.pub_types.append("Retracted Publication")
    assert any("retracted" in m for m in messages(check_carousel(sample_carousel, sample_paper, W), "error"))


def test_causal_wording_flagged_for_meta_analysis_of_cohorts(sample_carousel, sample_paper):
    sample_paper.title = "Walking and sleep: a meta-analysis of prospective cohort studies"
    assert any("causal word 'mencegah'" in m for m in _slide_issues(
        sample_carousel, sample_paper, "warning", body="Jalan kaki mencegah insomnia."))


def test_negated_causal_word_is_fine(sample_carousel, sample_paper):
    sample_paper.design = "cohort"
    assert not _slide_issues(sample_carousel, sample_paper, "warning", body="Manfaatnya belum terbukti.")
