import datetime as dt
import json

import pytest

from carousel import cli, scout
from carousel.config import Config, PubMedConfig, ScoringConfig
from carousel.connector import MAX_OPERATORS, connector_queries, load_records
from carousel.history import COLUMNS, Posted, append_posted, load_posted
from carousel.pubmed import Paper, parse_pubmed_xml

from .conftest import FIXTURES, ROOT

CONNECTOR = FIXTURES / "pubmed_connector.json"
DAY = dt.date(2026, 12, 23)


def make(pmid="1", **kw) -> Paper:
    base = dict(title="Sleep in adults: a randomized trial", abstract="RESULTS: Risk fell 10% in 500 adults.",
                journal="BMJ", year="2026", doi=f"10.1/{pmid}", design="rct")
    return Paper(pmid=pmid, **{**base, **kw})


def config(**scoring) -> Config:
    return Config(pubmed=PubMedConfig(topics=["sleep", "coffee", "tea"]), scoring=ScoringConfig(**scoring))


def run(papers, cfg=None, posted=None, **kw):
    return scout.rank(papers, cfg or config(), DAY, "test", posted or Posted(), **kw)


# ----------------------------------------------------------------- connector


def test_connector_records_become_papers():
    walk, coffee = load_records([CONNECTOR])
    assert (walk.pmid, walk.doi, walk.pmcid) == ("33333333", "10.1001/example.2026.3", "PMC8888888")
    assert walk.authors == ["Wijaya", "WALK Team"]
    assert walk.design == "rct"
    assert walk.published == "2026-12-05"
    assert coffee.notices == ["retraction"]
    assert coffee.published == "2026"


def test_connector_text_wrapping_and_folders(tmp_path):
    (tmp_path / "a.json").write_text(json.dumps([{"type": "text", "text": CONNECTOR.read_text()}]))
    (tmp_path / "b.json").write_text(CONNECTOR.read_text())
    assert len(load_records([tmp_path])) == 2


def test_connector_rejects_other_json(tmp_path):
    (tmp_path / "a.json").write_text('{"pmids": ["1"]}')
    with pytest.raises(ValueError, match="not PubMed connector"):
        load_records([tmp_path])


def test_connector_queries_fit_the_operator_limit_and_cover_every_pair():
    cfg = PubMedConfig(topics=[f"t{i}" for i in range(20)], journals=[f"j{i}" for i in range(20)])
    queries = connector_queries(cfg)
    for q in queries:
        assert q.count(" OR ") + q.count(" AND ") <= MAX_OPERATORS
    for t in cfg.topics:
        for j in cfg.journals:
            assert any(f'"{t}"[tiab]' in q and f'"{j}"[ta]' in q for q in queries)
    assert len(connector_queries(PubMedConfig(topics=["sleep"]))) == 1


# ----------------------------------------------------------------- exclusions


@pytest.mark.parametrize("change, reason", [
    ({"pub_types": ["Retracted Publication"]}, "retracted"),
    ({"notices": ["retraction"]}, "retracted"),
    ({"title": "RETRACTED: Sleep in adults"}, "retracted"),
    ({"notices": ["expression of concern"]}, "expression of concern"),
    ({"abstract": ""}, "no abstract"),
    ({"doi": ""}, "no DOI"),
    ({"title": "Sleep: protocol for a randomized trial"}, "study protocol, no results"),
    ({"notices": ["erratum"]}, ""),
])
def test_exclusions(change, reason):
    assert scout.exclusion_reason(make(**change), Posted()) == reason


def test_api_records_carry_retraction_notices():
    xml = (FIXTURES / "pubmed_efetch.xml").read_text().replace(
        '</Article>\n    </MedlineCitation>',
        '</Article><CommentsCorrectionsList><CommentsCorrections RefType="RetractionIn"/>'
        '</CommentsCorrectionsList>\n    </MedlineCitation>', 1)
    first, second = parse_pubmed_xml(xml.encode())
    assert first.notices == ["retraction"] and second.notices == []
    assert first.published == "2026-09"


def test_posted_papers_are_skipped_by_pmid_or_doi(tmp_path):
    path = tmp_path / "posted.csv"
    row = {"title": "Tea, coffee", "media_id": "9", "permalink": "", "posted_at": "2026-12-01T06:00:00+07:00"}
    append_posted(path, pmid="1", doi="", **row)
    append_posted(path, pmid="", doi="https://doi.org/10.1/ABC", **row)
    assert path.read_text().splitlines()[0] == ",".join(COLUMNS)
    result = run([make("1"), make("2", doi="10.1/abc"), make("3")], posted=load_posted(path))
    assert [a.pmid for a in result.articles] == ["3"]
    assert [s.reason for s in result.skipped] == ["already posted"] * 2


def test_posted_history_errors(tmp_path):
    path = tmp_path / "posted.csv"
    assert make() not in load_posted(path)  # missing file: nothing posted yet
    path.write_text("pmid,title\n1,x\n")
    with pytest.raises(ValueError, match="expected the columns"):
        load_posted(path)
    path.write_text(",".join(COLUMNS) + "\n2026-12-01,,,x,,\n")
    with pytest.raises(ValueError, match="needs a pmid or a doi"):
        load_posted(path)


def test_example_history_has_the_current_columns():
    load_posted(ROOT / "posted.example.csv")


# ----------------------------------------------------------------- scores


@pytest.mark.parametrize("change, expected", [
    ({"design": "meta-analysis"}, 5),
    ({}, 4),
    ({"abstract": "A pilot trial in 500 adults."}, 3),
    ({"abstract": "Of 40 older adults, 10% improved."}, 3),
    ({"abstract": "A pilot trial in 20 adults."}, 2),
    ({"design": "cross-sectional", "abstract": "A pilot survey of 20 adults."}, 1),
    ({"design": "meta-analysis", "abstract": "One trial had 20 participants."}, 5),
])
def test_evidence_score(change, expected):
    assert scout.score_evidence(make(**change), ScoringConfig())[0] == expected


def test_sample_size_reads_thousands_and_takes_the_largest():
    assert scout.sample_size(make(abstract="Among 10,512 participants, 51 adults left.")) == 10512
    assert scout.sample_size(make(abstract="Thirty-five generally healthy adults took part.")) == 35
    assert scout.sample_size(make(abstract="Adults took part.")) is None


def test_relevance_matches_whole_words():
    topics = ["tea", "sleep"]
    assert scout.score_relevance(make(title="A team approach", abstract="Teams."), topics)[0] == 1
    assert scout.score_relevance(make(title="Teas", abstract="x"), topics)[0] == 4
    assert scout.score_relevance(make(title="Tea and sleep", abstract="x"), topics)[0] == 5


def test_hospital_topics_score_low_for_a_general_audience():
    assert scout.score_audience(make(title="Enteral nutrition in critically ill adults"), ["nutrition"], False)[0] == 2


def test_judgment_replaces_relevance_and_audience_but_not_evidence():
    judgment = scout.Judgment(pmid="1", relevance=1, audience=2, reason="Too narrow")
    s = run([make()], judgments={"1": judgment}).articles[0].scores
    assert (s.relevance, s.evidence, s.audience, s.basis) == (1, 4, 2, "agent")
    assert s.reason.startswith("Too narrow. Evidence: rct")


def test_weights_change_the_ranking():
    strong = make("1", design="meta-analysis", title="Statins", abstract="RESULTS: Risk fell 10%.")
    topical = make("2", design="cross-sectional", title="Coffee and sleep")
    assert run([strong, topical]).articles[0].pmid == "2"
    assert run([strong, topical], config(relevance=0, audience=0)).articles[0].pmid == "1"


def test_top_three_and_the_rest_listed():
    result = run([make(str(i)) for i in range(5)])
    assert [a.rank for a in result.articles] == [1, 2, 3]
    assert [s.reason.split(",")[0] for s in result.skipped] == ["ranked 4", "ranked 5"]


# ----------------------------------------------------------------- key numbers


def test_key_numbers_are_verbatim_result_sentences():
    walk = load_records([CONNECTOR])[0]
    found = scout.key_numbers(walk.abstract)
    assert [k.quote[:14] for k in found] == ["Sleep improved", "Insomnia fell "]
    assert found[0].numbers == ["-1.5", "95%", "-2.1", "-0.9", ".001"]
    assert found[1].numbers == ["12.5%", "4%"]
    assert all(k.quote in walk.abstract for k in found)


def test_key_numbers_from_a_combined_methods_and_findings_section():
    text = "BACKGROUND: Half of 50% care.\n\nMETHODS AND FINDINGS: We ran a trial. Calories fell (95% CI: -3.75 to 1.72)."
    assert [k.quote for k in scout.key_numbers(text)] == ["Calories fell (95% CI: -3.75 to 1.72)."]


def test_ordinary_words_are_not_statistics():
    assert scout.key_numbers("We gave 55 adults 20 g of soy or casein.") == []


def test_ties_prefer_papers_with_result_numbers():
    vague = make("1", abstract="RESULTS: Sleep improved in 500 adults.", published="2026-12-22")
    assert [a.pmid for a in run([vague, make("2", published="2026-12-01")]).articles] == ["2", "1"]


# ----------------------------------------------------------------- command


def scout_cmd(tmp_path, *extra):
    config_file = tmp_path / "c.toml"
    config_file.write_text(f'output_dir = "{tmp_path.as_posix()}/out"\n[pubmed]\ntopics = ["sleep", "walking"]\n')
    return cli.main(["--config", str(config_file), "scout", "--date", "2026-12-23",
                     "--posted", str(tmp_path / "posted.csv"), *extra])


def test_scout_from_connector_records(tmp_path):
    leads = tmp_path / "leads.json"
    leads.write_text(json.dumps([
        {"url": "https://example.org/a", "title": "Walking", "doi": "https://doi.org/10.1001/EXAMPLE.2026.3"},
        {"url": "https://example.org/b", "title": "Preprint", "doi": "10.1/preprint"}]))
    assert scout_cmd(tmp_path, "--records", str(CONNECTOR), "--web", str(leads), "--pmids", "44444444,5") == 0
    result = scout.ScoutResult.model_validate_json((tmp_path / "out/2026-12-23/articles.json").read_text())
    assert [a.pmid for a in result.articles] == ["33333333"]
    article = result.articles[0]
    assert article.found_via == ["PubMed", "web"]
    assert article.retraction.status == "no notice found"
    assert {s.reason for s in result.skipped} == {
        "retracted", "no PubMed record supplied", "web lead with no PubMed record in the window"}


def test_scout_from_the_api_resolves_web_leads(tmp_path, monkeypatch):
    papers = parse_pubmed_xml((FIXTURES / "pubmed_efetch.xml").read_bytes())
    asked = []
    monkeypatch.setattr(cli, "search", lambda cfg: ["22222222"])
    monkeypatch.setattr(cli, "find_recent", lambda term, cfg: ["11111111"])
    monkeypatch.setattr(cli, "fetch_papers", lambda pmids, cfg: asked.extend(pmids) or papers)
    leads = tmp_path / "leads.json"
    leads.write_text('[{"url": "https://example.org", "title": "Coffee", "doi": "10.1001/example.2026.1"}]')
    assert scout_cmd(tmp_path, "--web", str(leads)) == 0
    assert asked == ["22222222", "11111111"]


def test_scout_reports_when_nothing_is_usable(tmp_path, capsys):
    assert scout_cmd(tmp_path, "--records", str(CONNECTOR), "--pmids", "44444444") == 1
    assert "No usable article" in capsys.readouterr().out


def test_scout_rejects_out_of_range_judgments(tmp_path, capsys):
    path = tmp_path / "j.json"
    path.write_text('[{"pmid": "33333333", "relevance": 9, "audience": 3, "reason": "x"}]')
    assert scout_cmd(tmp_path, "--records", str(CONNECTOR), "--judgments", str(path)) == 1
    assert "Could not read the scout inputs" in capsys.readouterr().out
