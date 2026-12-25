"""approve and publish against a local HTTP server that plays Instagram and GitHub."""

import base64
import csv
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from importlib import resources
from urllib.parse import parse_qs, urlsplit

import pytest

from carousel import cli, publish

TOKEN = "secret-token-value"


def jpeg(width=1080, height=1350, filler=b"x"):
    sof = b"\xff\xc0\x00\x0b\x08" + height.to_bytes(2) + width.to_bytes(2) + b"\x01\x01\x11\x00"
    return b"\xff\xd8\xff\xe0\x00\x04\x00\x00" + sof + b"\xff\xda" + filler + b"\xff\xd9"


class FakeServer:
    """State and switches the tests read and set."""

    def __init__(self):
        self.calls, self.files, self.containers, self.media = [], {}, {}, []
        self.username, self.quota_used, self.private = "akunanda", 0, False
        self.branch_exists = False
        self.publish_mode = "ok"  # ok | lost (published, answer lost) | down (not published, 500) | denied (400)
        self.container_status = "FINISHED"

    def count(self, method, suffix):
        return sum(m == method and p.endswith(suffix) for m, p in self.calls)

    def handle(self, method, path, params, body, headers):
        self.calls.append((method, path))
        if path.startswith("/raw/"):
            name = path.split("/sha-1/", 1)[1]
            return (200, self.files[name]) if name in self.files else (404, b"")
        if path.startswith("/gh/"):
            return self.github(method, path.removeprefix("/gh/repos/me/pics"), body, headers)
        return self.instagram(method, path.removeprefix("/ig/v27.0/"), params)

    def github(self, method, path, body, headers):
        assert headers["Authorization"] == "Bearer gh-token"
        if path == "":
            return 200, {"private": self.private}
        if path == "/commits/HEAD":
            return 200, {"sha": "root"}
        if path == "/git/refs":
            self.branch_exists = True
            return 201, {}
        if path.startswith("/git/ref/heads/"):
            return (200, {"object": {"sha": "sha-1"}}) if self.branch_exists else (404, {})
        name = path.removeprefix("/contents/")
        if method == "GET":
            return (200, {}) if name in self.files else (404, {})
        assert body["branch"] == "carousel-media"
        self.files[name] = base64.b64decode(body["content"])
        return 201, {}

    def instagram(self, method, path, params):
        assert params["access_token"] == TOKEN
        if path == "me":
            return 200, {"user_id": "42", "username": self.username}
        if path == "42/content_publishing_limit":
            return 200, {"data": [{"quota_usage": self.quota_used, "config": {"quota_total": 50}}]}
        if path == "42/media" and method == "POST":
            cid = f"c{len(self.containers) + 1}"
            self.containers[cid] = {"params": params, "status": self.container_status}
            return 200, {"id": cid}
        if path == "42/media":
            return 200, {"data": self.media}
        if path == "42/media_publish":
            if self.publish_mode == "denied":
                return 400, {"error": {"message": f"bad token {TOKEN}"}}
            if self.publish_mode == "down":
                return 500, {"error": {"message": "try later"}}
            container = self.containers[params["creation_id"]]
            container["status"] = "PUBLISHED"
            self.media.append({"id": "m1", "caption": container["params"]["caption"], "permalink": "https://ig/p/1"})
            return (502, {}) if self.publish_mode == "lost" else (200, {"id": "m1"})
        if path in self.containers:
            return 200, {"status_code": self.containers[path]["status"]}
        if path == "m1":
            return 200, {"id": "m1", "permalink": "https://ig/p/1"}
        return 404, {}


@pytest.fixture
def server(monkeypatch):
    fake = FakeServer()

    class Handler(BaseHTTPRequestHandler):
        def respond(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            url = urlsplit(self.path)
            is_json = "json" in (self.headers.get("Content-Type") or "")
            form = "" if is_json else raw.decode()
            params = {k: v[0] for k, v in parse_qs(url.query or form).items()}
            code, out = fake.handle(self.command, url.path, params, json.loads(raw) if is_json else None, self.headers)
            out = out if isinstance(out, bytes) else json.dumps(out).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        do_GET = do_POST = do_PUT = respond

        def log_message(self, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_port}"
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setattr(publish, "GRAPH", f"{base}/ig")
    monkeypatch.setattr(publish, "GITHUB_API", f"{base}/gh")
    monkeypatch.setattr(publish, "GITHUB_RAW", f"{base}/raw")
    monkeypatch.setattr(publish.time, "sleep", lambda s: None)
    monkeypatch.setenv("INSTAGRAM_ACCESS_TOKEN", TOKEN)
    monkeypatch.setenv("GITHUB_TOKEN", "gh-token")
    yield fake
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def folder(tmp_path, monkeypatch):
    out = tmp_path / "output" / "2026-12-23"
    (out / "slides").mkdir(parents=True)
    for i in range(1, 4):
        (out / "slides" / f"slide-{i:02d}.jpg").write_bytes(jpeg(filler=bytes([i])))
    (out / "slides" / "caption.txt").write_text("Judul\n\nSumber: contoh\n\n#tidur\n", encoding="utf-8")
    sample = resources.files("carousel").joinpath("sample", "paper.json")
    (out / "paper.json").write_text(sample.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CAROUSEL_POSTED", raising=False)
    (tmp_path / "carousel.toml").write_text('[instagram]\nmedia_repo = "me/pics"\n')
    return out


def approve(folder):
    digest = publish.load_post(folder).digest[:12]
    assert cli.main(["approve", str(folder), "--digest", digest]) == 0


def rows(folder):
    path = folder.parent.parent / "posted.csv"
    return list(csv.DictReader(path.open(encoding="utf-8"))) if path.exists() else []


# --------------------------------------------------------------------------- approval


@pytest.mark.parametrize("flags", [[], ["--live"]])
def test_refuses_without_approval(folder, server, capsys, flags):
    assert cli.main(["publish", str(folder), *flags]) == 1
    assert "Not approved" in capsys.readouterr().out
    assert server.calls == []


@pytest.mark.parametrize("target", ["slide-02.jpg", "caption.txt"])
def test_edit_after_approval_voids_it(folder, server, capsys, target):
    approve(folder)
    new = jpeg(filler=b"other") if target.endswith("jpg") else b"Teks lain"
    (folder / "slides" / target).write_bytes(new)
    assert cli.main(["publish", str(folder), "--live"]) == 1
    assert "changed after approval" in capsys.readouterr().out
    assert server.calls == []


def test_approve_without_digest_or_terminal_writes_nothing(folder, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False, raising=False)
    assert cli.main(["approve", str(folder)]) == 1
    assert "Not approved yet" in capsys.readouterr().out
    assert cli.main(["approve", str(folder), "--digest", "0" * 12]) == 1
    assert not (folder / "approval.json").exists()


@pytest.mark.parametrize("answer, code", [("approve", 0), ("yes", 1)])
def test_approve_at_a_terminal_needs_the_word(folder, monkeypatch, answer, code):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda prompt: answer)
    assert cli.main(["approve", str(folder)]) == code
    assert (folder / "approval.json").exists() == (code == 0)


@pytest.mark.parametrize("name, data, message", [
    ("slide-01.jpg", b"\x89PNG....", "not a JPEG"),
    ("slide-01.jpg", jpeg(1080, 1920), "Instagram takes 4:5"),
    ("slide-01.jpg", jpeg(1080, 1080), "differ in size"),
    ("caption.txt", b"a" * 2201, "2201 characters"),
    ("caption.txt", b"#a " * 31, "31 hashtags"),
    ("caption.txt", b"", "missing or empty"),
])
def test_unpublishable_folders_are_refused(folder, name, data, message):
    (folder / "slides" / name).write_bytes(data)
    with pytest.raises(publish.PublishError, match=message):
        publish.load_post(folder)


def test_paper_with_a_retraction_notice_is_refused_even_if_approved(folder, server, capsys):
    approve(folder)
    paper = json.loads((folder / "paper.json").read_text(encoding="utf-8"))
    (folder / "paper.json").write_text(json.dumps({**paper, "notices": ["retraction"]}), encoding="utf-8")
    assert cli.main(["publish", str(folder), "--live"]) == 1
    assert "retracted" in capsys.readouterr().out
    assert server.calls == []


def test_approve_warns_when_the_draft_has_no_fact_check(folder, capsys):
    sample = resources.files("carousel").joinpath("sample", "carousel.json")
    (folder / "carousel.json").write_text(sample.read_text(encoding="utf-8"), encoding="utf-8")
    approve(folder)
    assert "no fact-check for this draft" in capsys.readouterr().out


def test_eleven_slides_are_refused(folder):
    for i in range(4, 12):
        (folder / "slides" / f"slide-{i:02d}.jpg").write_bytes(jpeg())
    with pytest.raises(publish.PublishError, match="11 JPEG slides"):
        publish.load_post(folder)


# --------------------------------------------------------------------------- dry run and live


def test_dry_run_is_the_default_and_sends_nothing(folder, server, capsys):
    approve(folder)
    assert cli.main(["publish", str(folder)]) == 0
    out = capsys.readouterr().out
    assert "DRY RUN" in out and "Sumber: contoh" in out and TOKEN not in out
    assert server.calls == [] and rows(folder) == []


def test_live_posts_once_and_records_it(folder, server, capsys):
    approve(folder)
    assert cli.main(["publish", str(folder), "--live"]) == 0
    children = [c["params"] for c in server.containers.values() if "image_url" in c["params"]]
    assert [c["image_url"].rsplit("/", 1)[1] for c in children] == ["slide-01.jpg", "slide-02.jpg", "slide-03.jpg"]
    assert all(c["is_carousel_item"] == "true" for c in children)
    parent = server.containers["c4"]["params"]
    assert parent["media_type"] == "CAROUSEL" and parent["children"] == "c1,c2,c3"
    assert parent["caption"].startswith("Judul\n\nSumber")
    [row] = rows(folder)
    assert (row["pmid"], row["media_id"], row["permalink"]) == ("00000000", "m1", "https://ig/p/1")

    assert cli.main(["publish", str(folder), "--live"]) == 0  # rerun
    assert "Already posted" in capsys.readouterr().out
    assert server.count("POST", "media_publish") == 1 and len(rows(folder)) == 1


def test_image_base_url_skips_github(folder, server):
    for p in (folder / "slides").glob("*.jpg"):
        server.files[f"own/{p.name}"] = p.read_bytes()
    (folder.parent.parent / "carousel.toml").write_text(
        f'[instagram]\nimage_base_url = "{publish.GITHUB_RAW}/x/sha-1/own/"\n')
    approve(folder)
    assert cli.main(["publish", str(folder), "--live"]) == 0
    assert not any(p.startswith("/gh/") for _, p in server.calls)


def test_wrong_bytes_at_the_public_url_stop_the_post(folder, server, capsys):
    name = f"media/{publish.load_post(folder).digest[:16]}/slide-01.jpg"
    server.files[name] = b"something else"
    approve(folder)
    assert cli.main(["publish", str(folder), "--live"]) == 1
    assert "different content" in capsys.readouterr().out
    assert server.containers == {}


@pytest.mark.parametrize("change, message", [
    ({"username": "someone_else"}, "belongs to @someone_else"),
    ({"quota_used": 50}, "limit is reached"),
    ({"private": True}, "is private"),
    ({"container_status": "ERROR"}, "did not accept the media"),
    ({"container_status": "IN_PROGRESS"}, "did not accept the media"),
])
def test_stops_before_publishing(folder, server, capsys, change, message):
    vars(server).update(change)
    approve(folder)
    assert cli.main(["publish", str(folder), "--live"]) == 1
    assert message in capsys.readouterr().out
    assert server.count("POST", "media_publish") == 0 and rows(folder) == []


def test_missing_token(folder, server, monkeypatch, capsys):
    monkeypatch.delenv("INSTAGRAM_ACCESS_TOKEN")
    approve(folder)
    assert cli.main(["publish", str(folder), "--live"]) == 1
    assert "INSTAGRAM_ACCESS_TOKEN is not set" in capsys.readouterr().out


def test_paper_already_in_history(folder, server, capsys):
    (folder.parent.parent / "posted.csv").write_text(
        "posted_at,pmid,doi,title,media_id,permalink\n2026-01-01,00000000,,x,1,y\n")
    approve(folder)
    assert cli.main(["publish", str(folder), "--live"]) == 1
    assert "already in posted.csv" in capsys.readouterr().out
    assert server.calls == []


# --------------------------------------------------------------------------- failures while publishing


def test_refused_publish_records_nothing_and_hides_the_token(folder, server, capsys):
    server.publish_mode = "denied"
    approve(folder)
    assert cli.main(["publish", str(folder), "--live"]) == 1
    out = capsys.readouterr().out
    assert "HTTP 400" in out and "[hidden]" in out and TOKEN not in out
    assert rows(folder) == []


def test_lost_answer_is_resolved_by_asking_instagram(folder, server):
    server.publish_mode = "lost"
    approve(folder)
    assert cli.main(["publish", str(folder), "--live"]) == 0
    assert server.count("POST", "media_publish") == 1
    assert rows(folder)[0]["permalink"] == "https://ig/p/1"


def test_unconfirmed_attempt_is_checked_before_retrying(folder, server, capsys):
    server.publish_mode = "down"
    approve(folder)
    assert cli.main(["publish", str(folder), "--live"]) == 1
    assert "did not confirm" in capsys.readouterr().out and rows(folder) == []
    # It went through after all: the rerun must record it, not post again.
    server.containers["c4"]["status"] = "PUBLISHED"
    server.media.append({"id": "m1", "caption": server.containers["c4"]["params"]["caption"], "permalink": "https://ig/p/1"})
    assert cli.main(["publish", str(folder), "--live"]) == 0
    assert server.count("POST", "media_publish") == 1 and len(rows(folder)) == 1


def test_retry_after_failure_reuses_the_same_container(folder, server):
    server.publish_mode = "down"
    approve(folder)
    assert cli.main(["publish", str(folder), "--live"]) == 1
    server.publish_mode = "ok"
    assert cli.main(["publish", str(folder), "--live"]) == 0
    assert len(server.containers) == 4 and len(rows(folder)) == 1


def test_damaged_history_stops_before_posting(folder, server, capsys):
    (folder.parent.parent / "posted.csv").write_text("wrong,header\n")
    approve(folder)
    assert cli.main(["publish", str(folder), "--live"]) == 1
    assert "expected the columns" in capsys.readouterr().out
    assert server.calls == []


def test_failed_history_write_is_repaired_without_posting_again(folder, server, monkeypatch, capsys):
    def disk_full(*args, **kwargs):
        raise OSError("disk full")

    approve(folder)
    with monkeypatch.context() as m:
        m.setattr(publish, "append_posted", disk_full)
        assert cli.main(["publish", str(folder), "--live"]) == 1
    assert "Posted to Instagram, but" in capsys.readouterr().out and rows(folder) == []
    assert cli.main(["publish", str(folder), "--live"]) == 0
    assert server.count("POST", "media_publish") == 1 and len(rows(folder)) == 1


def test_freeform_carousel_posts_without_a_history_row(folder, server):
    (folder / "paper.json").unlink()
    approve(folder)
    assert cli.main(["publish", str(folder), "--live"]) == 0
    assert server.count("POST", "media_publish") == 1 and rows(folder) == []
