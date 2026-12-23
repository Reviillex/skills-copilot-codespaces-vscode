import json

import pytest

from carousel import cli
from carousel.pubmed import Paper
from carousel.schema import Review

from .test_cli import _sample_folder


def _review(n_slides, **overrides):
    data = {
        "slides": [{"slide": i, "verdict": "supported", "problem": "", "suggested_fix": ""}
                   for i in range(1, n_slides + 1)],
        "caption_problems": [], "omitted_points": [], "overall": "ready", "summary": "ok",
    }
    data.update(overrides)
    return Review.model_validate(data).model_dump_json()


@pytest.fixture
def folder(tmp_path):
    return _sample_folder(tmp_path)


@pytest.fixture
def n_slides(sample_carousel):
    return len(sample_carousel.slides)


def test_gate_passes_after_full_supported_review(folder, n_slides, capsys):
    assert cli.main(["prompt", "review", str(folder)]) == 0
    (folder / "review.json").write_text(_review(n_slides))
    assert cli.main(["gate", str(folder)]) == 0


def test_gate_blocks_without_review(folder, capsys):
    assert cli.main(["gate", str(folder)]) == 1
    assert "no fact-check" in capsys.readouterr().out


def test_gate_blocks_unsupported_slide_even_if_overall_ready(folder, n_slides, capsys):
    cli.main(["prompt", "review", str(folder)])
    review = json.loads(_review(n_slides))
    review["slides"][2].update(verdict="unsupported", problem="not in the source")
    (folder / "review.json").write_text(json.dumps(review))
    assert cli.main(["gate", str(folder)]) == 1
    assert "slide 3: unsupported" in capsys.readouterr().out


def test_gate_blocks_uncovered_slide_and_caption_problem(folder, n_slides, capsys):
    cli.main(["prompt", "review", str(folder)])
    (folder / "review.json").write_text(_review(n_slides - 1, caption_problems=["overclaims"]))
    assert cli.main(["gate", str(folder)]) == 1
    out = capsys.readouterr().out
    assert f"slide {n_slides}: not covered" in out and "caption: overclaims" in out


def test_edit_after_review_voids_it(folder, n_slides, capsys):
    cli.main(["prompt", "review", str(folder)])
    (folder / "review.json").write_text(_review(n_slides))
    data = json.loads((folder / "carousel.json").read_text(encoding="utf-8"))
    data["caption"] += " Tambahan."
    (folder / "carousel.json").write_text(json.dumps(data), encoding="utf-8")
    assert cli.main(["gate", str(folder)]) == 1
    assert "changed after the fact-check" in capsys.readouterr().out


def test_new_review_request_drops_old_verdict(folder, n_slides, capsys):
    cli.main(["prompt", "review", str(folder)])
    (folder / "review.json").write_text(_review(n_slides))
    cli.main(["prompt", "review", str(folder)])
    assert not (folder / "review.json").exists()


def test_render_require_review_blocks_even_with_force(folder, capsys):
    assert cli.main(["render", str(folder), "--require-review", "--force"]) == 1
    assert not (folder / "slides").exists()


def test_review_prompt_hides_drafter_quotes(folder, capsys):
    data = json.loads((folder / "carousel.json").read_text(encoding="utf-8"))
    data["slides"][0]["evidence"] = [{"quote": "QUOTE-MARKER"}]
    (folder / "carousel.json").write_text(json.dumps(data), encoding="utf-8")
    cli.main(["prompt", "review", str(folder)])
    out = capsys.readouterr().out
    assert "QUOTE-MARKER" not in out and 'file="review.json"' in out


def test_draft_prompt_contains_the_source(folder, capsys):
    assert cli.main(["prompt", "draft", str(folder)]) == 0
    assert Paper.load(folder / "paper.json").source_text() in capsys.readouterr().out
