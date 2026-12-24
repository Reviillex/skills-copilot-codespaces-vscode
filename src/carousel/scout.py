"""Rank candidate papers for one day's carousel.

Exclusions and the evidence score are fixed rules. Relevance and audience
interest start from rules too, and an agent may replace them with a judgment
that states its reason.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

from pydantic import BaseModel, Field, TypeAdapter, model_validator

from .config import Config, ScoringConfig
from .history import Posted, normalize_doi
from .pubmed import Paper

EVIDENCE_BY_DESIGN = {
    "meta-analysis": 5,
    "systematic-review": 4,
    "rct": 4,
    "cohort": 3,
    "case-control": 2,
    "cross-sectional": 2,
    "other": 1,
}
RETRACTED_TYPES = {"retracted publication", "retraction of publication", "retraction notice"}
CONCERN_NOTICES = {"retraction", "expression of concern"}
RETRACTED_TITLE = re.compile(r"^\W*(retracted|retraction|withdrawn)\b", re.IGNORECASE)
PILOT = re.compile(r"\b(pilot|feasibility)\b", re.IGNORECASE)
PROTOCOL = re.compile(r"\bprotocol\b", re.IGNORECASE)
# Title words that signal a laboratory or specialist topic, not an everyday one.
TECHNICAL = re.compile(
    r"\b(biomarkers?|microbiome|metabolom\w+|proteom\w+|transcriptom\w+|genom\w+|hemodynamics?|haemodynamics?"
    r"|protein synthesis|enteral|parenteral|intensive care|critically ill|receptors?|pharmacokinetics?|mice|mouse|rats?)\b", re.IGNORECASE)

# Abstracts spell out a number that starts a sentence: "Thirty healthy adults ...".
UNITS = {w: i for i, w in enumerate("one two three four five six seven eight nine".split(), start=1)}
TENS = {w: i * 10 for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), start=2)}
SPELLED = rf"(?:{'|'.join(TENS)})(?:-(?:{'|'.join(UNITS)}))?"
SAMPLE_SIZE = re.compile(
    rf"\b(\d{{1,3}}(?:,\d{{3}})+|\d+|{SPELLED})\s+(?:[a-z-]+\s+){{0,5}}?"
    r"(?:participants|adults|patients|individuals|people|females|males|women|men|children|adolescents)\b",
    re.IGNORECASE)
RESULT_LABEL = re.compile(r"^[A-Z ,&/-]*\b(RESULTS?|FINDINGS)\b[A-Z ,&/-]*:\s*")
SECTION_LABEL = re.compile(r"^[A-Z][A-Z ,&/-]+:\s")
SENTENCE_END = re.compile(r"(?<=\.)\s+(?=[A-Z])")
STATISTIC = re.compile(
    r"\d\s?%|\bCIs?\b|\b[Pp]\s?[=<>≤]|\b(?:HR|RR|IRR|OR|SMD|MD|aHR|aRR|aOR)\b|\bdifference\b")
NUMBER = re.compile(r"(?<![\w.])[-−+]?(?:\d+(?:[.,]\d+)*|\.\d+)%?")
MAX_KEY_NUMBERS = 5


# --------------------------------------------------------------------------- inputs


class Lead(BaseModel):
    """An article found by web search. PubMed supplies its metadata, never the web page."""

    url: str
    title: str
    doi: str = ""
    pmid: str = ""

    @model_validator(mode="after")
    def _has_id(self) -> "Lead":
        if not self.doi and not self.pmid:
            raise ValueError("a web lead needs a doi or a pmid")
        return self

    def pubmed_term(self) -> str:
        return f"{self.pmid}[uid]" if self.pmid else f'"{normalize_doi(self.doi)}"[aid]'

    def matches(self, paper: Paper) -> bool:
        return self.pmid == paper.pmid or bool(self.doi and normalize_doi(self.doi) == normalize_doi(paper.doi))


class Judgment(BaseModel):
    pmid: str
    relevance: int = Field(ge=1, le=5)
    audience: int = Field(ge=1, le=5)
    reason: str = Field(min_length=1)


def load_leads(path: Path) -> list[Lead]:
    return TypeAdapter(list[Lead]).validate_json(path.read_text(encoding="utf-8"))


def load_judgments(path: Path) -> dict[str, Judgment]:
    return {j.pmid: j for j in TypeAdapter(list[Judgment]).validate_json(path.read_text(encoding="utf-8"))}


# --------------------------------------------------------------------------- output


class KeyNumber(BaseModel):
    quote: str  # verbatim from the abstract, so checks.py accepts it as evidence
    numbers: list[str]


class Scores(BaseModel):
    relevance: int = Field(ge=1, le=5)
    evidence: int = Field(ge=1, le=5)
    audience: int = Field(ge=1, le=5)
    total: float
    basis: str  # "rules", or "agent" when a judgment set relevance and audience
    reason: str


class Retraction(BaseModel):
    status: str = "no notice found"
    checked_via: str
    checked_on: dt.date


class Article(BaseModel):
    rank: int
    pmid: str
    doi: str = Field(min_length=1)
    title: str
    journal: str
    year: str
    published: str
    authors: list[str]
    pmcid: str
    design: str
    pub_types: list[str]
    abstract: str = Field(min_length=1)
    key_numbers: list[KeyNumber]
    scores: Scores
    retraction: Retraction
    found_via: list[str]

    @model_validator(mode="after")
    def _quotes_are_verbatim(self) -> "Article":
        for k in self.key_numbers:
            if k.quote not in self.abstract:
                raise ValueError(f"key number is not in the abstract: {k.quote[:80]}")
        return self


class Skipped(BaseModel):
    pmid: str = ""
    doi: str = ""
    title: str = ""
    reason: str


class ScoutResult(BaseModel):
    date: dt.date
    source: str
    window_days: int
    considered: int
    articles: list[Article]
    skipped: list[Skipped]


# --------------------------------------------------------------------------- rules


def exclusion_reason(paper: Paper, posted: Posted) -> str:
    """Why a paper cannot be used at all, or an empty string."""
    if RETRACTED_TYPES & {p.lower() for p in paper.pub_types} or RETRACTED_TITLE.search(paper.title):
        return "retracted"
    notices = CONCERN_NOTICES & set(paper.notices)
    if notices:
        return "retracted" if "retraction" in notices else "expression of concern"
    if paper in posted:
        return "already posted"
    if not paper.abstract:
        return "no abstract"
    if not paper.doi:
        return "no DOI"
    if PROTOCOL.search(paper.title):
        return "study protocol, no results"
    return ""


def _count(token: str) -> int:
    if token[0].isdigit():
        return int(token.replace(",", ""))
    tens, _, unit = token.lower().partition("-")
    return TENS[tens] + UNITS.get(unit, 0)


def sample_size(paper: Paper) -> int | None:
    """Largest participant count in the abstract, or None when none is found."""
    counts = [_count(n) for n in SAMPLE_SIZE.findall(paper.abstract)]
    return max(counts, default=None)


def score_evidence(paper: Paper, scoring: ScoringConfig) -> tuple[int, str]:
    score = EVIDENCE_BY_DESIGN[paper.design]
    reasons = [paper.design]
    if paper.design not in ("meta-analysis", "systematic-review"):
        size = sample_size(paper)
        if PILOT.search(f"{paper.title} {paper.abstract}"):
            score -= 1
            reasons.append("pilot or feasibility study")
        if size is not None and size < scoring.small_sample:
            score -= 1
            reasons.append(f"small sample ({size})")
    return max(score, 1), ", ".join(reasons)


def topics_in(text: str, topics: list[str]) -> list[str]:
    return [t for t in topics if re.search(rf"\b{re.escape(t)}(s|es)?\b", text, re.IGNORECASE)]


def score_relevance(paper: Paper, topics: list[str]) -> tuple[int, str]:
    in_title = topics_in(paper.title, topics)
    anywhere = topics_in(f"{paper.title} {paper.abstract}", topics)
    if in_title:
        return (5 if len(anywhere) > 1 else 4), f"title covers {', '.join(in_title)}"
    if anywhere:
        return (3 if len(anywhere) > 1 else 2), f"abstract mentions {', '.join(anywhere)}"
    return 1, "no configured topic"


def score_audience(paper: Paper, topics: list[str], on_web: bool) -> tuple[int, str]:
    score, reasons = 3, []
    if topics_in(paper.title, topics):
        score += 1
        reasons.append("everyday topic in title")
    if on_web:
        score += 1
        reasons.append("found by web search")
    technical = TECHNICAL.search(paper.title)
    if technical:
        score -= 2
        reasons.append(f"technical title ({technical.group(0).lower()})")
    return min(max(score, 1), 5), ", ".join(reasons) or "no audience signal"


def key_numbers(abstract: str) -> list[KeyNumber]:
    """Result sentences that report a statistic, copied verbatim from the abstract."""
    lines = [line.strip() for line in abstract.splitlines() if line.strip()]
    results = [RESULT_LABEL.sub("", line) for line in lines if RESULT_LABEL.match(line)]
    if not results:
        results = [line for line in lines if not SECTION_LABEL.match(line)]
    found = []
    for line in results:
        for sentence in SENTENCE_END.split(line):
            numbers = NUMBER.findall(sentence)
            if numbers and STATISTIC.search(sentence):
                found.append(KeyNumber(quote=sentence, numbers=numbers))
    return found[:MAX_KEY_NUMBERS]


def score(paper: Paper, cfg: Config, on_web: bool, judgment: Judgment | None) -> Scores:
    s, topics = cfg.scoring, cfg.pubmed.topics
    evidence, evidence_why = score_evidence(paper, s)
    if judgment:
        relevance, audience, basis, why = judgment.relevance, judgment.audience, "agent", judgment.reason
    else:
        relevance, relevance_why = score_relevance(paper, topics)
        audience, audience_why = score_audience(paper, topics, on_web)
        basis, why = "rules", f"Relevance: {relevance_why}. Audience: {audience_why}"
    weighted = relevance * s.relevance + evidence * s.evidence + audience * s.audience
    total = round(weighted / (s.relevance + s.evidence + s.audience), 2)
    return Scores(relevance=relevance, evidence=evidence, audience=audience, total=total, basis=basis,
                  reason=f"{why.rstrip('.')}. Evidence: {evidence_why}.")


def rank(papers: list[Paper], cfg: Config, date: dt.date, source: str, posted: Posted,
         leads: list[Lead] = (), judgments: dict[str, Judgment] | None = None,
         skipped: list[Skipped] = ()) -> ScoutResult:
    """Exclude, score and sort papers.

    Ties go to papers whose abstract reports result numbers, then stronger evidence, then the newer paper.
    """
    judgments = judgments or {}
    out = list(skipped)
    out += [Skipped(pmid=lead.pmid, doi=lead.doi, title=lead.title, reason="web lead with no PubMed record in the window")
            for lead in leads if not any(lead.matches(p) for p in papers)]
    scored = []
    for paper in papers:
        reason = exclusion_reason(paper, posted)
        if reason:
            out.append(Skipped(pmid=paper.pmid, doi=paper.doi, title=paper.title, reason=reason))
            continue
        on_web = any(lead.matches(paper) for lead in leads)
        scored.append((paper, score(paper, cfg, on_web, judgments.get(paper.pmid)), on_web))
    scored.sort(key=lambda x: (x[1].total, bool(key_numbers(x[0].abstract)), x[1].evidence, x[0].published),
                reverse=True)

    top = cfg.scoring.top
    out += [Skipped(pmid=p.pmid, doi=p.doi, title=p.title, reason=f"ranked {i}, score {s.total:.2f}")
            for i, (p, s, _) in enumerate(scored[top:], start=top + 1)]
    articles = [
        Article(
            rank=i, pmid=p.pmid, doi=p.doi, title=p.title, journal=p.journal, year=p.year, published=p.published,
            authors=p.authors, pmcid=p.pmcid, design=p.design, pub_types=p.pub_types, abstract=p.abstract,
            key_numbers=key_numbers(p.abstract), scores=s,
            retraction=Retraction(checked_via=source, checked_on=dt.date.today()),
            found_via=["PubMed"] + (["web"] if on_web else []),
        )
        for i, (p, s, on_web) in enumerate(scored[:top], start=1)
    ]
    return ScoutResult(date=date, source=source, window_days=cfg.pubmed.days, considered=len(papers),
                       articles=articles, skipped=out)
