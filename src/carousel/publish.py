"""Approve a rendered carousel, then post it through Instagram's official API.

Rules this module enforces:
- Nothing is planned or posted without approval.json, which is tied to the exact slides
  and caption by a digest. Any later edit voids the approval.
- publish is a dry run (no network) unless ``live`` is set.
- posted.csv gets a row only after Instagram confirms the post. publish.json remembers an
  unfinished attempt, so a rerun after a crash or timeout does not post twice.

API facts and the owner's setup steps: docs/instagram-setup.md
"""

from __future__ import annotations

import base64
import csv
import datetime as dt
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import Config, InstagramConfig
from .pubmed import Paper

GRAPH = "https://graph.instagram.com"
GITHUB_API = "https://api.github.com"
GITHUB_RAW = "https://raw.githubusercontent.com"

MAX_SLIDES = 10
MAX_BYTES = 8 * 1024 * 1024
MAX_CAPTION = 2200
MAX_HASHTAGS = 30
MAX_MENTIONS = 20
POLL_SECONDS = 60  # Meta: about once a minute, for no more than five minutes
POLL_TRIES = 6
POSTED_COLUMNS = ["date", "pmid", "doi", "title", "permalink"]


class PublishError(RuntimeError):
    """Stop with a message the person can act on."""


class ApiError(PublishError):
    """An HTTP call failed. ``ambiguous`` means the server may have acted on it anyway."""

    def __init__(self, message: str, ambiguous: bool):
        super().__init__(message)
        self.ambiguous = ambiguous


# --------------------------------------------------------------------------- the post


@dataclass
class Post:
    folder: Path
    slides: list[Path]
    caption: str
    digest: str
    paper: Paper | None


def jpeg_size(data: bytes) -> tuple[int, int]:
    """Width and height from a JPEG's frame header; ValueError if it is not a JPEG."""
    if data[:3] != b"\xff\xd8\xff":
        raise ValueError("not a JPEG file")
    i = 2
    while i + 9 <= len(data) and data[i] == 0xFF:
        marker = data[i + 1]
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            return int.from_bytes(data[i + 7 : i + 9]), int.from_bytes(data[i + 5 : i + 7])
        i += 2 + int.from_bytes(data[i + 2 : i + 4])
    raise ValueError("JPEG without a frame header")


def load_post(folder: Path) -> Post:
    """Read slides/slide-NN.jpg and slides/caption.txt; refuse anything Instagram would reject."""
    slides = sorted((folder / "slides").glob("slide-*.jpg"))
    caption_path = folder / "slides" / "caption.txt"
    problems: list[str] = []
    if not 2 <= len(slides) <= MAX_SLIDES:
        problems.append(f"{len(slides)} JPEG slides; a carousel needs 2 to {MAX_SLIDES} "
                        f"(render with: carousel render {folder} --format jpeg)")
    digest = hashlib.sha256()
    sizes = set()
    for path in slides:
        data = path.read_bytes()
        digest.update(f"{path.name}:{len(data)}:".encode() + data)
        if len(data) > MAX_BYTES:
            problems.append(f"{path.name} is over 8 MB")
        try:
            width, height = jpeg_size(data)
        except ValueError as e:
            problems.append(f"{path.name}: {e}")
            continue
        sizes.add((width, height))
        if not (width >= 320 and 0.8 <= width / height <= 1.91):
            problems.append(f"{path.name} is {width}x{height}; Instagram takes 4:5 to 1.91:1, at least 320 wide")
    if len(sizes) > 1:
        problems.append(f"slides differ in size {sorted(sizes)}; Instagram crops all to the first one")

    caption = caption_path.read_text(encoding="utf-8").strip() if caption_path.exists() else ""
    digest.update(b"caption:" + caption.encode())
    if not caption:
        problems.append("slides/caption.txt is missing or empty")
    for count, limit, name in (
        (len(caption), MAX_CAPTION, "characters"),
        (len(re.findall(r"#\w+", caption)), MAX_HASHTAGS, "hashtags"),
        (len(re.findall(r"(?<!\w)@\w+", caption)), MAX_MENTIONS, "@ mentions"),
    ):
        if count > limit:
            problems.append(f"caption has {count} {name}; Instagram allows {limit}")
    if problems:
        raise PublishError("Not publishable:\n" + "\n".join(f"- {p}" for p in problems))
    paper_path = folder / "paper.json"
    paper = Paper.load(paper_path) if paper_path.exists() else None
    return Post(folder, slides, caption, digest.hexdigest(), paper)


# --------------------------------------------------------------------------- approval


def write_approval(post: Post, digest: str) -> Path:
    """Write the marker, but only for the version the person saw (``digest`` they were shown)."""
    if len(digest) < 12 or not post.digest.startswith(digest):
        raise PublishError(f"Digest does not match the current slides and caption ({post.digest[:12]}). "
                           "Look at them again before approving.")
    path = post.folder / "approval.json"
    _save(path, {"digest": post.digest, "approved_at": _now()})
    return path


def require_approval(post: Post) -> None:
    path = post.folder / "approval.json"
    if not path.exists():
        raise PublishError(f"Not approved. Review the slides, then run: carousel approve {post.folder}")
    if _read(path).get("digest") != post.digest:
        raise PublishError("The slides or caption changed after approval. Review and approve again.")


# --------------------------------------------------------------------------- posted.csv


def posted_path() -> Path:
    return Path(os.environ.get("CAROUSEL_POSTED") or "posted.csv")


def find_posted(path: Path, paper: Paper | None) -> dict | None:
    if paper is None or not path.exists():
        return None
    with path.open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            same_doi = paper.doi and (row.get("doi") or "").strip().lower() == paper.doi.lower()
            if (row.get("pmid") or "").strip() == paper.pmid or same_doi:
                return row
    return None


def append_posted(path: Path, row: dict[str, str]) -> None:
    """Append by column name, so extra columns in an existing file are left blank, not shifted."""
    columns = POSTED_COLUMNS
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if text.strip():
        columns = next(csv.reader(text.splitlines()))
        if missing := {"pmid", "doi"} - set(columns):
            raise PublishError(f"{path} has no column {sorted(missing)}; fix its header, then rerun.")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="") as f:
        if text and not text.endswith("\n"):
            f.write("\n")
        writer = csv.DictWriter(f, columns, extrasaction="ignore", lineterminator="\n")
        if not text.strip():
            writer.writeheader()
        writer.writerow(row)


# --------------------------------------------------------------------------- HTTP


def _request(method: str, url: str, *, params: dict | None = None, body: dict | None = None,
             headers: dict | None = None, secret: str = "", timeout: int = 60) -> bytes:
    """One HTTP call. Errors never include the URL or the secret."""
    where = f"{method} {urllib.parse.urlsplit(url).netloc}{urllib.parse.urlsplit(url).path}"
    data = None
    headers = {"User-Agent": "carousel-pipeline", **(headers or {})}
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    elif params and method == "POST":
        data = urllib.parse.urlencode(params).encode()
    elif params:
        url += "?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data, headers, method=method), timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:600]
        ambiguous = e.code >= 500
        reason = f"HTTP {e.code}: {detail}"
    except (urllib.error.URLError, OSError) as e:
        ambiguous = True
        reason = str(getattr(e, "reason", e))
    if secret:
        reason = reason.replace(secret, "[hidden]")
    raise ApiError(f"{where} failed: {reason}", ambiguous)


class Instagram:
    """The few calls of the Instagram API with Instagram Login that a carousel needs."""

    def __init__(self, token: str, version: str):
        self.token, self.version = token, version

    def call(self, method: str, path: str, **params: str) -> dict[str, Any]:
        raw = _request(method, f"{GRAPH}/{self.version}/{path}", params={**params, "access_token": self.token},
                       secret=self.token)
        try:
            return json.loads(raw)
        except ValueError:
            raise ApiError(f"{method} {path}: Instagram did not answer with JSON", ambiguous=True) from None

    def account(self) -> dict:
        me = self.call("GET", "me", fields="user_id,username")
        return me["data"][0] if isinstance(me.get("data"), list) else me

    def check_quota(self, user_id: str) -> None:
        data = self.call("GET", f"{user_id}/content_publishing_limit", fields="config,quota_usage").get("data") or [{}]
        used, total = data[0].get("quota_usage", 0), (data[0].get("config") or {}).get("quota_total")
        if total and used >= total:
            raise PublishError(f"Instagram's limit is reached: {used} of {total} API posts in 24 hours. Try later.")

    def status(self, container: str) -> str:
        return self.call("GET", container, fields="status_code").get("status_code", "")

    def wait(self, container: str, until: str) -> str:
        """Poll until ``until`` or a final state; return the last status seen."""
        status = ""
        for attempt in range(POLL_TRIES):
            if attempt:
                time.sleep(POLL_SECONDS)
            try:
                status = self.status(container)
            except ApiError as e:
                if not e.ambiguous:
                    raise
                continue
            if status in (until, "PUBLISHED", "ERROR", "EXPIRED"):
                break
        return status

    def create_carousel(self, user_id: str, urls: list[str], caption: str) -> str:
        children = [self.call("POST", f"{user_id}/media", image_url=u, is_carousel_item="true")["id"] for u in urls]
        for child in children:
            self._require_finished(child)
        parent = self.call("POST", f"{user_id}/media", media_type="CAROUSEL", children=",".join(children),
                           caption=caption)["id"]
        self._require_finished(parent)
        return parent

    def _require_finished(self, container: str) -> None:
        status = self.wait(container, "FINISHED")
        if status != "FINISHED":
            raise PublishError(f"Instagram did not accept the media (status {status or 'unknown'}). Nothing was posted.")

    def find_media(self, user_id: str, caption: str) -> dict:
        """The recent post with this caption, for when Instagram published but its answer got lost."""
        recent = self.call("GET", f"{user_id}/media", fields="id,caption,permalink", limit="10").get("data", [])
        return next((m for m in recent if (m.get("caption") or "").strip() == caption), {})


# --------------------------------------------------------------------------- public image URLs


def _verify_public(url: str, path: Path) -> None:
    """Instagram downloads each image itself, so prove an anonymous client gets the approved bytes."""
    for attempt in range(4):
        if attempt:
            time.sleep(3 * attempt)
        try:
            if _request("GET", url) == path.read_bytes():
                return
            problem = "the URL returns different content"
        except ApiError as e:
            problem = str(e)
    raise PublishError(f"{path.name} is not publicly reachable at {url}: {problem}")


def host_images(post: Post, ig: InstagramConfig) -> list[str]:
    """Public URL per slide: files you host yourself (image_base_url) or a public GitHub repository."""
    if ig.image_base_url:
        base = ig.image_base_url.rstrip("/")
    else:
        base = _upload_to_github(post, ig.media_repo, ig.media_branch)
    urls = [f"{base}/{p.name}" for p in post.slides]
    for url, path in zip(urls, post.slides):
        _verify_public(url, path)
    return urls


def _upload_to_github(post: Post, repo: str, branch: str) -> str:
    token = _env("GITHUB_TOKEN")

    def gh(method: str, path: str, body: dict | None = None) -> dict:
        raw = _request(method, f"{GITHUB_API}/repos/{repo}{path}", body=body, secret=token,
                       headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
        return json.loads(raw)

    def missing_ok(path: str) -> dict | None:
        try:
            return gh("GET", path)
        except ApiError as e:
            if "HTTP 404" in str(e):
                return None
            raise

    if gh("GET", "").get("private"):
        raise PublishError(f"{repo} is private, so Instagram cannot read images from it. Use a public repository.")
    if missing_ok(f"/git/ref/heads/{branch}") is None:
        head = gh("GET", "/commits/HEAD")["sha"]
        gh("POST", "/git/refs", {"ref": f"refs/heads/{branch}", "sha": head})
    folder = f"media/{post.digest[:16]}"  # content-addressed: a rerun finds its own files
    for path in post.slides:
        if missing_ok(f"/contents/{folder}/{path.name}?ref={urllib.parse.quote(branch)}") is None:
            gh("PUT", f"/contents/{folder}/{path.name}",
               {"message": f"Add {path.name}", "branch": branch, "content": base64.b64encode(path.read_bytes()).decode()})
    # A commit URL, not a branch URL: raw.githubusercontent.com caches branch URLs for minutes.
    sha = gh("GET", f"/git/ref/heads/{branch}")["object"]["sha"]
    return f"{GITHUB_RAW}/{repo}/{sha}/{folder}"


# --------------------------------------------------------------------------- publish


def publish(folder: Path, cfg: Config, live: bool = False) -> str:
    """Dry run by default. With ``live``, post once and record it. Returns a summary to print."""
    post = load_post(folder)
    require_approval(post)
    ig = cfg.instagram
    state_path = folder / "publish.json"
    state = _read(state_path) if state_path.exists() else {}
    posted = posted_path()

    if state.get("media") is not None:  # posted earlier; at most the CSV row is missing
        if live and not state.get("recorded"):
            _record(post, state, state_path, posted)
        return f"Already posted: {state['media'].get('permalink') or 'link unknown'}"
    if not state and (row := find_posted(posted, post.paper)):
        raise PublishError(f"This paper is already in {posted} ({row.get('permalink') or row.get('date')}).")

    if not live:
        host = ig.image_base_url or (f"github.com/{ig.media_repo}, branch {ig.media_branch}" if ig.media_repo else
                                     "NOT SET (see docs/instagram-setup.md)")
        return "\n".join([
            f"DRY RUN: nothing was sent. Approved version {post.digest[:12]}.",
            f"Account:  {cfg.brand.handle}",
            f"Slides:   {len(post.slides)} ({post.slides[0].name} to {post.slides[-1].name})",
            f"Images:   {host}",
            f"Token:    INSTAGRAM_ACCESS_TOKEN is {'set' if os.environ.get('INSTAGRAM_ACCESS_TOKEN') else 'NOT SET'}",
            f"Record:   {posted}",
            f"Caption ({len(post.caption)} characters):", "", post.caption, "",
            "To post it: add --live",
        ])

    if not (ig.image_base_url or ig.media_repo):
        raise PublishError("No image host. Set media_repo or image_base_url under [instagram] in carousel.toml.")
    api = Instagram(_env("INSTAGRAM_ACCESS_TOKEN"), ig.api_version)
    me = api.account()
    if me.get("username", "").lower() != cfg.brand.handle.lstrip("@").lower():
        raise PublishError(f"The token belongs to @{me.get('username')}, but carousel.toml says {cfg.brand.handle}.")
    user_id = str(me["user_id"])

    container = state.get("container", "")
    if container:  # an earlier run may have published this without hearing back
        status = api.status(container)
        if status == "PUBLISHED":
            return _finish(api, user_id, post, state, state_path, posted, media_id="")
        if status not in ("FINISHED", "ERROR", "EXPIRED"):
            raise PublishError(f"An earlier attempt is still open (status {status or 'unknown'}). "
                               "Check the Instagram profile, then rerun in a few minutes.")
        if status != "FINISHED" or state.get("digest") != post.digest:
            container = ""
    if not container:
        api.check_quota(user_id)
        container = api.create_carousel(user_id, host_images(post, ig), post.caption)
        state = {"digest": post.digest, "container": container, "started_at": _now()}
        _save(state_path, state)  # saved before publishing: this is what prevents a double post

    try:
        media_id = api.call("POST", f"{user_id}/media_publish", creation_id=container).get("id", "")
    except ApiError as e:
        if not e.ambiguous:
            raise
        media_id = ""
    if not media_id and api.wait(container, "PUBLISHED") != "PUBLISHED":
        raise PublishError("Instagram did not confirm the post, so nothing was recorded. Check the Instagram profile, "
                           "then rerun the same command: it asks Instagram about this attempt before posting.")
    return _finish(api, user_id, post, state, state_path, posted, media_id)


def _finish(api: Instagram, user_id: str, post: Post, state: dict, state_path: Path, posted: Path,
            media_id: str) -> str:
    """Instagram confirmed the post. A failed link lookup must not lose that fact."""
    media = {"id": media_id}
    try:
        media |= api.call("GET", media_id, fields="id,permalink") if media_id else api.find_media(user_id, post.caption)
    except ApiError as e:
        print(f"Posted, but the link lookup failed: {e}")
    state = {**state, "posted_at": _now(), "media": {"id": media.get("id", ""), "permalink": media.get("permalink", "")}}
    _save(state_path, state)
    _record(post, state, state_path, posted)
    return f"Posted: {state['media']['permalink'] or 'link unknown'}\nRecorded in {posted}"


def _record(post: Post, state: dict, state_path: Path, posted: Path) -> None:
    paper = post.paper
    append_posted(posted, {
        "date": state["posted_at"][:10], "pmid": paper.pmid if paper else "", "doi": paper.doi if paper else "",
        "title": paper.title if paper else post.folder.name, "permalink": state["media"]["permalink"],
    })
    _save(state_path, {**state, "recorded": True})


# --------------------------------------------------------------------------- small helpers


def _now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        raise PublishError(f"{path} is damaged; look at it before going on.") from None


def _save(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(path)


def _env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise PublishError(f"{name} is not set. See docs/instagram-setup.md.")
    return value
