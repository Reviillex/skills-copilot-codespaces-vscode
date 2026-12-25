"""`carousel render` needs a current, fully supportive fact-check."""

import json
import re
from importlib import resources

import pytest

from carousel import cli, render
from carousel.gate import stamp
from carousel.schema import Review

from .test_cli import _sample_folder


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(render, "render", lambda *args, **kwargs: [])
    return _sample_folder(tmp_path)


def _review(folder, verdict="supported", **overrides):
    n = len(json.loads((folder / "carousel.json").read_text(encoding="utf-8"))["slides"])
    data = {
        "slides": [{"slide": i, "verdict": "supported", "problem": "", "suggested_fix": ""} for i in range(1, n + 1)],
        "caption_problems": [], "omitted_points": [], "overall": "ready", "summary": "ok", **overrides,
    }
    data["slides"][0]["verdict"] = verdict
    stamp(folder)
    (folder / "review.json").write_text(Review.model_validate(data).model_dump_json(), encoding="utf-8")


def test_render_after_supported_review(folder):
    _review(folder)
    assert cli.main(["render", str(folder)]) == 0


@pytest.mark.parametrize("force", [[], ["--force"]])
def test_render_blocked_without_review(folder, force, capsys):
    assert cli.main(["render", str(folder), *force]) == 1
    assert "no fact-check" in capsys.readouterr().out


@pytest.mark.parametrize("problem", [
    {"overall": "reject"}, {"overall": "needs-edits"}, {"verdict": "overstated"}, {"caption_problems": ["overclaims"]},
])
def test_render_blocked_by_negative_review(folder, problem):
    _review(folder, **problem)
    assert cli.main(["render", str(folder), "--force"]) == 1


def test_edit_after_review_blocks_render(folder, capsys):
    _review(folder)
    path = folder / "carousel.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["caption"] += " Tambahan."
    path.write_text(json.dumps(data), encoding="utf-8")
    assert cli.main(["render", str(folder)]) == 1
    assert "changed after the fact-check" in capsys.readouterr().out


def test_reference_heading_has_its_own_color():
    css = resources.files("carousel").joinpath("templates", "base.css").read_text(encoding="utf-8")
    assert re.search(r"\.slide--reference \.eyebrow \{ color: var\(--label-fg\)", css)
