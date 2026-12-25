import json

import pytest

from carousel import cli
from carousel.pubmed import Paper

META = {"articles": [{
    "identifiers": {"pmid": "11", "pmc": "PMC1", "doi": "10.1/x"},
    "title": "Walking and sleep: a randomized trial.", "abstract": "RESULTS: 49 331 women.",
    "journal": {"iso_abbreviation": "J Test"}, "authors": [{"last_name": "Sari"}, {"last_name": "Putri"}],
    "publication_date": {"year": "2026", "month": "Dec"}, "article_types": ["Journal Article"],
}]}
FULL = {"articles": [{"identifiers": {"pmid": "11", "pmcid": "PMC1"}, "title": "Walking and sleep",
                      "abstract": "Key Points", "full_text": "Introduction\n\nBody text."}]}


@pytest.fixture
def saved(tmp_path):
    (tmp_path / "meta.txt").write_text(json.dumps(META), encoding="utf-8")
    # Saved the way an MCP result is wrapped.
    (tmp_path / "full.txt").write_text(json.dumps([{"type": "text", "text": json.dumps(FULL)}]), encoding="utf-8")
    return tmp_path


def _run(saved, *extra):
    return cli.main(["import-source", "11", "--out", str(saved / "d"), "--records", str(saved / "meta.txt"), *extra])


def test_metadata_and_full_text_are_combined(saved):
    assert _run(saved, "--full-text", str(saved / "full.txt")) == 0
    paper = Paper.load(saved / "d" / "paper.json")
    assert paper.short_citation == "Sari dkk., J Test 2026"
    assert paper.abstract == "RESULTS: 49 331 women."  # PubMed's abstract, not the PMC one
    assert paper.full_text == "Introduction\n\nBody text."
    assert paper.design == "rct"


def test_missing_full_text_is_not_silently_ignored(saved, capsys):
    assert _run(saved, "--full-text", str(saved / "meta.txt")) == 1
    assert not (saved / "d").exists()


def test_does_not_replace_the_source_of_an_edited_draft(saved):
    (saved / "d").mkdir()
    (saved / "d" / "carousel.json").write_text("{}")
    assert _run(saved) == 1


def test_retracted_paper_is_not_imported(saved, monkeypatch, capsys):
    monkeypatch.setattr(Paper, "integrity_problem", property(lambda self: "retracted"))
    assert _run(saved) == 1
    assert "retracted" in capsys.readouterr().out and not (saved / "d").exists()
