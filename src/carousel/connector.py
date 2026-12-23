"""PubMed through the Claude connector, for environments where the NCBI API is blocked.

An agent runs the searches and fetches the metadata; this module writes the
queries and reads the connector's get_article_metadata output unedited.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterator

from .config import PubMedConfig
from .pubmed import Paper, build_query, classify_design, iso_date

# The connector rejects queries with more boolean operators than this.
MAX_OPERATORS = 20
DESIGN_CLAUSE = ('("randomized controlled trial"[pt] OR meta-analysis[ti] OR "systematic review"[ti]'
                 " OR randomized[ti] OR randomised[ti])")


def _chunks(items: list[str], size: int) -> list[list[str]]:
    return [items[i:i + size] for i in range(0, len(items), size)] or [[]]


def connector_queries(cfg: PubMedConfig) -> list[str]:
    """Split the topic x journal search into as few queries as the operator limit allows."""
    if cfg.query:
        return [build_query(cfg)]
    base = f"{DESIGN_CLAUSE} AND english[la]"
    room = MAX_OPERATORS - base.count(" OR ") - base.count(" AND ")
    # n topics and m journals cost (n - 1) + (m - 1) ORs plus one AND each, i.e. n + m.
    splits = []
    for n in range(1, room):
        topics, journals = _chunks(cfg.topics, n), _chunks(cfg.journals, room - n)
        splits.append((len(topics) * len(journals), topics, journals))
    _, topics, journals = min(splits, key=lambda s: s[0])

    queries = []
    for t in topics:
        for j in journals:
            clauses = [base]
            if t:
                clauses.append("(" + " OR ".join(f'"{x}"[tiab]' for x in t) + ")")
            if j:
                clauses.append("(" + " OR ".join(f'"{x}"[ta]' for x in j) + ")")
            queries.append(" AND ".join(clauses))
    return queries


def _articles(data: Any) -> Iterator[dict]:
    """Yield article records from connector JSON, with or without its MCP text wrapping."""
    if isinstance(data, str):
        yield from _articles(json.loads(data))
    elif isinstance(data, list):
        for item in data:
            yield from _articles(item)
    elif isinstance(data, dict):
        if "identifiers" in data:
            yield data
        elif "articles" in data:
            yield from _articles(data["articles"])
        elif "content" in data:
            yield from _articles(data["content"])
        elif data.get("type") == "text":
            yield from _articles(data["text"])
        else:
            raise ValueError("not PubMed connector article metadata")
    else:
        raise ValueError("not PubMed connector article metadata")


def to_paper(record: dict) -> Paper:
    ids = record["identifiers"]
    journal = record.get("journal", {})
    issue = record.get("publication_date", {})
    date = record.get("electronic_publication_date") or issue
    title = record.get("title", "")
    pub_types = record.get("article_types", [])
    authors = [a.get("last_name") or a.get("collective_name", "") for a in record.get("authors", [])]
    return Paper(
        pmid=ids["pmid"],
        title=title,
        abstract=record.get("abstract", ""),
        journal=journal.get("iso_abbreviation") or journal.get("title", ""),
        year=issue.get("year") or date.get("year", ""),
        authors=[a for a in authors if a],
        doi=ids.get("doi", ""),
        pmcid=ids.get("pmc", ""),
        pub_types=pub_types,
        design=classify_design(pub_types, title),
        published=iso_date(date.get("year", ""), date.get("month", ""), date.get("day", "")),
        notices=[n["type"].replace("_", " ").lower() for n in record.get("notices", [])],
    )


def load_records(paths: list[Path]) -> list[Paper]:
    """Read connector output files, or every .json file in a folder, dropping duplicates.

    When a paper appears twice, the most recently written file wins, so a
    retraction notice added later is not hidden by an older copy.
    """
    files = [f for p in paths for f in (p.glob("*.json") if p.is_dir() else [p])]
    papers: dict[str, Paper] = {}
    for file in sorted(files, key=lambda f: f.stat().st_mtime):
        try:
            for record in _articles(json.loads(file.read_text(encoding="utf-8"))):
                paper = to_paper(record)
                papers[paper.pmid] = paper
        except (ValueError, KeyError) as e:
            raise ValueError(f"{file}: {e}") from e
    return list(papers.values())
