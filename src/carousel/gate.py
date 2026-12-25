"""The fact-check gate: a draft is rendered only if every slide was reviewed and supported."""

from __future__ import annotations

import hashlib
from pathlib import Path

from pydantic import ValidationError

from .checks import Issue
from .schema import Carousel, Review

STAMP = "reviewed.sha256"


def _digest(folder: Path) -> str:
    h = hashlib.sha256()
    for name in ("paper.json", "carousel.json"):
        h.update((folder / name).read_bytes() + b"\0")
    return h.hexdigest()


def stamp(folder: Path) -> None:
    """Record which source and draft the reviewer is being shown, and drop any older verdict."""
    (folder / "review.json").unlink(missing_ok=True)
    (folder / STAMP).write_text(_digest(folder) + "\n", encoding="utf-8")


def gate_issues(folder: Path) -> list[Issue]:
    """Reasons to block. Empty list = passed."""
    review_path, stamp_path = folder / "review.json", folder / STAMP
    if not review_path.exists() or not stamp_path.exists():
        return [Issue("error", "review", "no fact-check for this draft")]
    if stamp_path.read_text(encoding="utf-8").strip() != _digest(folder):
        return [Issue("error", "review", "draft or source changed after the fact-check; review it again")]
    try:
        review = Review.model_validate_json(review_path.read_text(encoding="utf-8"))
    except ValidationError as e:
        return [Issue("error", "review", f"review.json does not match the schema ({e.error_count()} errors)")]

    carousel = Carousel.model_validate_json((folder / "carousel.json").read_text(encoding="utf-8"))
    issues: list[Issue] = []
    seen = {r.slide for r in review.slides}
    for n in range(1, len(carousel.slides) + 1):
        if n not in seen:
            issues.append(Issue("error", f"slide {n}", "not covered by the fact-check"))
    for r in review.slides:
        if r.verdict != "supported":
            issues.append(Issue("error", f"slide {r.slide}", f"{r.verdict}: {r.problem}"))
    issues += [Issue("error", "caption", p) for p in review.caption_problems]
    if review.overall != "ready" and not issues:
        issues.append(Issue("error", "review", f"overall verdict is {review.overall}: {review.summary}"))
    return issues
