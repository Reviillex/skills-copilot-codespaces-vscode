"""Full text for a draft, read from saved get_full_text_article results of the PubMed connector.

Metadata comes from ``connector.load_records``. Both read what the connector
returned, so the text that quotes are checked against is never a model's copy.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterator


def _records(node: Any) -> Iterator[dict]:
    """Article records inside a tool result, whatever wrapping it was saved with."""
    if isinstance(node, str) and node.lstrip()[:1] in ("{", "["):
        try:
            yield from _records(json.loads(node))
        except json.JSONDecodeError:
            return
    elif isinstance(node, list):
        for item in node:
            yield from _records(item)
    elif isinstance(node, dict):
        if isinstance(node.get("identifiers"), dict) and "full_text" in node:
            yield node
        else:
            for value in node.values():
                yield from _records(value)


def saved_full_text(pmid: str, paths: list[Path]) -> str:
    """Newest saved full text for ``pmid``, or "" if there is none. Unreadable files are skipped."""
    files = [f for p in paths for f in (p.iterdir() if p.is_dir() else [p]) if f.is_file()]
    found = ""
    for f in sorted(files, key=lambda f: f.stat().st_mtime_ns):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        for record in _records(data):
            if str(record["identifiers"].get("pmid", "")) == pmid and record["full_text"]:
                found = record["full_text"]
    return found
