"""Posting history (posted.csv): which papers already became a carousel."""

from __future__ import annotations

import csv
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from .config import Config
from .pubmed import Paper

COLUMNS = ["posted_at", "pmid", "doi", "title", "media_id", "permalink"]


def normalize_doi(doi: str) -> str:
    return re.sub(r"^(https?://(dx\.)?doi\.org/|doi:\s*)", "", doi.strip().lower())


@dataclass
class Posted:
    pmids: set[str] = field(default_factory=set)
    dois: set[str] = field(default_factory=set)

    def __contains__(self, paper: Paper) -> bool:
        return paper.pmid in self.pmids or normalize_doi(paper.doi) in self.dois


def posted_path(cfg: Config, override: Path | None = None) -> Path:
    return override or Path(os.environ.get("CAROUSEL_POSTED") or cfg.history.posted)


def _check_header(header: list[str] | None, path: Path) -> None:
    if header != COLUMNS:
        raise ValueError(f"{path}: expected the columns {','.join(COLUMNS)}")


def load_posted(path: Path) -> Posted:
    """Read the history; a missing file means nothing was posted yet."""
    posted = Posted()
    if not path.exists():
        return posted
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        _check_header(reader.fieldnames, path)
        for row in reader:
            pmid, doi = (row["pmid"] or "").strip(), normalize_doi(row["doi"] or "")
            if not pmid and not doi:
                raise ValueError(f"{path}, line {reader.line_num}: needs a pmid or a doi")
            posted.pmids |= {pmid} - {""}
            posted.dois |= {doi} - {""}
    return posted


def append_posted(path: Path, *, posted_at: str, pmid: str, doi: str, title: str, media_id: str,
                  permalink: str) -> None:
    """Add one published carousel, creating the file with its header if needed."""
    if not pmid and not doi:
        raise ValueError("a posted row needs a pmid or a doi")
    text = path.read_text(encoding="utf-8-sig") if path.exists() else ""
    if text:
        _check_header(next(csv.reader([text.splitlines()[0]])), path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="") as f:
        if text and not text.endswith("\n"):
            f.write("\n")
        writer = csv.writer(f, lineterminator="\n")
        if not text:
            writer.writerow(COLUMNS)
        writer.writerow([posted_at, pmid, doi, title, media_id, permalink])
