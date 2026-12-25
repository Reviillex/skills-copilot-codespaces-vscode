"""Settings loaded from carousel.toml, with defaults for every key."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

DEFAULT_CONFIG_PATH = Path("carousel.toml")


@dataclass
class BrandConfig:
    author: str = "dr. Nama Anda"
    handle: str = "@akunanda"
    theme: str = "clinical"  # templates/themes/<theme>.css holds colors, fonts, sizes


@dataclass
class WritingConfig:
    sapaan: str = "Anda"
    min_slides: int = 6
    max_slides: int = 9
    max_headline_words: int = 12
    max_body_words: int = 40
    max_hashtags: int = 5
    freeform_sapaan: str = "kamu"  # voice for hobby/opinion carousels drafted from YouTube ideas


@dataclass
class ModelConfig:
    name: str = "claude-opus-5"
    effort: str = "high"


@dataclass
class PubMedConfig:
    email: str = ""
    days: int = 7
    max_candidates: int = 20
    journals: list[str] = field(default_factory=list)
    topics: list[str] = field(default_factory=list)
    query: str = ""  # set by `discover --query`: replaces topics and journals


@dataclass
class ScoringConfig:
    """Weights for the 1-5 scores that rank articles; the total is their weighted mean."""

    relevance: float = 1.0
    evidence: float = 1.0
    audience: float = 1.0
    top: int = 3
    small_sample: int = 50  # primary studies below this lose one evidence point

    def __post_init__(self) -> None:
        weights = (self.relevance, self.evidence, self.audience)
        if min(weights) < 0 or sum(weights) == 0:
            raise ValueError("[scoring] weights must be zero or more, and at least one above zero")
        if self.top < 1:
            raise ValueError("[scoring] top must be at least 1")


@dataclass
class HistoryConfig:
    posted: Path = Path("posted.csv")

    def __post_init__(self) -> None:
        self.posted = Path(self.posted)


@dataclass
class YouTubeConfig:
    region: str = "ID"
    language: str = "id"
    days: int = 30
    max_videos: int = 15
    comments_per_video: int = 100
    summaries: int = 3  # top videos Gemini watches per scan (video tokens are the main cost)


@dataclass
class GeminiConfig:
    video_model: str = "gemini-3.5-flash"
    image_model: str = "gemini-3.1-flash-image"


@dataclass
class InstagramConfig:
    api_version: str = "v27.0"
    media_repo: str = ""  # public GitHub repository ("owner/name") that serves the images
    media_branch: str = "carousel-media"
    image_base_url: str = ""  # alternative: slides already hosted at <image_base_url>/slide-NN.jpg


@dataclass
class Config:
    output_dir: Path = Path("output")
    brand: BrandConfig = field(default_factory=BrandConfig)
    writing: WritingConfig = field(default_factory=WritingConfig)
    model: ModelConfig = field(default_factory=ModelConfig)
    pubmed: PubMedConfig = field(default_factory=PubMedConfig)
    scoring: ScoringConfig = field(default_factory=ScoringConfig)
    history: HistoryConfig = field(default_factory=HistoryConfig)
    youtube: YouTubeConfig = field(default_factory=YouTubeConfig)
    gemini: GeminiConfig = field(default_factory=GeminiConfig)
    instagram: InstagramConfig = field(default_factory=InstagramConfig)


def _fill(cls: type, data: dict[str, Any]) -> Any:
    known = {f.name for f in fields(cls)}
    unknown = set(data) - known
    if unknown:
        raise ValueError(f"Unknown keys for [{cls.__name__}]: {sorted(unknown)}")
    return cls(**data)


def load_config(path: Path | None = None) -> Config:
    """Load settings from ``path`` (default ./carousel.toml); missing file -> defaults."""
    path = path or DEFAULT_CONFIG_PATH
    if not path.exists():
        return Config()
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    return Config(
        output_dir=Path(raw.get("output_dir", "output")),
        brand=_fill(BrandConfig, raw.get("brand", {})),
        writing=_fill(WritingConfig, raw.get("writing", {})),
        model=_fill(ModelConfig, raw.get("model", {})),
        pubmed=_fill(PubMedConfig, raw.get("pubmed", {})),
        scoring=_fill(ScoringConfig, raw.get("scoring", {})),
        history=_fill(HistoryConfig, raw.get("history", {})),
        youtube=_fill(YouTubeConfig, raw.get("youtube", {})),
        gemini=_fill(GeminiConfig, raw.get("gemini", {})),
        instagram=_fill(InstagramConfig, raw.get("instagram", {})),
    )
