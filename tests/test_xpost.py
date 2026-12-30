"""Posting a card to X, exercised against a loopback stand-in for the API.

Nothing here reaches x.com. The stub records every request, so the tests
can check what was sent - and, as much, what was not: no post on a dry
run, no token in any output, and a rotated refresh token saved before
anything else.
"""
from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from click.testing import CliRunner

from mlb_pipeline import config
from mlb_pipeline.livecards import xpost

SECRET_BITS = ("acc-1", "acc-2", "ref-1", "ref-2", "shh")


class _XStub(BaseHTTPRequestHandler):
    seen: list = []
    username = "MatchupCard"
    refreshes = 0

    def _reply(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        _XStub.seen.append(("GET", self.path, dict(self.headers), b""))
        if self.path == "/2/users/me":
            self._reply(200, {"data": {"id": "1", "username": _XStub.username}})
        else:
            self._reply(404, {})

    def do_POST(self):  # noqa: N802
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        _XStub.seen.append(("POST", self.path, dict(self.headers), body))
        if self.path == "/2/oauth2/token":
            _XStub.refreshes += 1
            n = _XStub.refreshes + 1
            self._reply(200, {"access_token": "acc-%d" % n, "refresh_token": "ref-%d" % n,
                              "expires_in": 7200, "scope": " ".join(xpost.SCOPES)})
        elif self.path == "/2/media/upload":
            self._reply(200, {"data": {"id": "999", "media_key": "3_999"}})
        elif self.path == "/2/tweets":
            self._reply(201, {"data": {"id": "12345", "text": "ok"}})
        else:
            self._reply(404, {})

    def log_message(self, *args):
        pass


@pytest.fixture
def x_api(monkeypatch, tmp_path):
    _XStub.seen, _XStub.refreshes, _XStub.username = [], 0, "MatchupCard"
    server = HTTPServer(("127.0.0.1", 0), _XStub)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(xpost, "API", "http://127.0.0.1:%d" % server.server_port)
    token_path = tmp_path / "secrets" / "x_oauth.json"
    monkeypatch.setattr(config, "X_TOKEN_PATH", token_path)
    yield token_path
    server.shutdown()


def _tokens(path, expires_at, **extra):
    xpost.save_tokens(dict({"client_id": "cid", "client_secret": "shh",
                            "access_token": "acc-1", "refresh_token": "ref-1",
                            "expires_at": expires_at}, **extra), path)


def test_a_fresh_token_is_used_as_it_is(x_api):
    _tokens(x_api, expires_at=10_000)
    assert xpost.access_token(clock=lambda: 1_000) == "acc-1"
    assert _XStub.refreshes == 0


def test_a_rotated_refresh_token_is_saved_before_it_is_used(x_api):
    """Refresh tokens rotate: the old one dies when the new one is issued,
    so losing the new one means authorising again by hand."""
    _tokens(x_api, expires_at=1_100)                  # inside the margin
    assert xpost.access_token(clock=lambda: 1_000) == "acc-2"
    saved = json.loads(x_api.read_text())
    assert saved["refresh_token"] == "ref-2" and saved["access_token"] == "acc-2"
    assert saved["expires_at"] == pytest.approx(1_000 + 7200)
    method, path, headers, body = _XStub.seen[-1]
    assert path == "/2/oauth2/token" and b"grant_type=refresh_token" in body
    assert headers["Authorization"].startswith("Basic ")     # confidential client


def test_concurrent_posters_refresh_once(x_api):
    """Three watchers racing to refresh would spend the same refresh token
    twice, and every loser would be logged out."""
    _tokens(x_api, expires_at=0)
    results = []
    threads = [threading.Thread(target=lambda: results.append(xpost.access_token()))
               for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert _XStub.refreshes == 1 and set(results) == {"acc-2"}


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_the_token_file_is_private(x_api):
    _tokens(x_api, expires_at=0)
    assert oct(x_api.stat().st_mode & 0o777) == "0o600"


def test_post_uploads_the_card_then_posts_with_it(x_api, tmp_path):
    _tokens(x_api, expires_at=10**12)
    png = tmp_path / "card.png"
    png.write_bytes(b"\x89PNG fake")
    url = xpost.post("Judge whiffs 22% up and away.", png)
    assert url.endswith("/status/12345")
    upload = next(s for s in _XStub.seen if s[1] == "/2/media/upload")
    assert b'name="media_category"' in upload[3] and b"tweet_image" in upload[3]
    assert b"\x89PNG fake" in upload[3]
    tweet = next(s for s in _XStub.seen if s[1] == "/2/tweets")
    assert json.loads(tweet[3]) == {"text": "Judge whiffs 22% up and away.",
                                    "media": {"media_ids": ["999"]}}
    assert tweet[2]["Authorization"] == "Bearer acc-1"


def test_errors_never_carry_a_credential(x_api):
    _tokens(x_api, expires_at=10**12)
    with pytest.raises(xpost.XError) as exc:
        xpost._call("GET", xpost.API + "/2/nope", headers=xpost._bearer())
    assert not any(bit in str(exc.value) for bit in SECRET_BITS)


def test_the_authorize_link_asks_for_what_posting_needs():
    url = xpost.authorize_url("cid", "http://127.0.0.1:8765/callback", "st", "ch")
    for scope in ("tweet.write", "media.write", "offline.access", "users.read"):
        assert scope in url
    assert "code_challenge_method=S256" in url


# ---- the CLI: dry by default, refuses the wrong account ------------------------

@pytest.fixture
def rendered(monkeypatch, tmp_path):
    """Stand in for the card render so the CLI test needs no Chromium."""
    from mlb_pipeline.livecards import render, widecard
    png = tmp_path / "tweet.png"
    png.write_bytes(b"\x89PNG")
    bundle = {"cards": {"1_2": {"t": {"1": [20, 8, 20, 25, 20, 5, 2]}}}}
    monkeypatch.setattr(render, "load_bundle", lambda p: bundle)
    monkeypatch.setattr(render, "to_png", lambda *a, **k: png)
    monkeypatch.setattr(render, "commentary_for", lambda *a, **k: ("Model read.", "", "model"))
    monkeypatch.setattr(widecard, "build_html", lambda *a, **k: "<html></html>")
    fonts = tmp_path / "fonts.css"
    fonts.write_text("/* */")
    monkeypatch.setattr(config, "CARDS_FONTS_PATH", fonts)
    monkeypatch.setattr(config, "CARDS_WORK_DIR", tmp_path)
    return png


def _run(*args):
    from mlb_pipeline.cli import cli
    return CliRunner().invoke(cli, list(args))


def test_the_default_is_a_dry_run(x_api, rendered):
    _tokens(x_api, expires_at=10**12)
    result = _run("cards", "tweet", "1", "--batter", "1", "--pitcher", "2")
    assert result.exit_code == 0, result.output
    assert "X account: @MatchupCard" in result.output
    assert "text (11 chars): Model read." in result.output
    assert "dry run: nothing posted" in result.output
    assert not any(s[1] in ("/2/tweets", "/2/media/upload") for s in _XStub.seen)
    assert not any(bit in result.output for bit in SECRET_BITS)


def test_yes_posts(x_api, rendered):
    _tokens(x_api, expires_at=10**12)
    result = _run("cards", "tweet", "1", "--batter", "1", "--pitcher", "2",
                  "--text", "Test post from burrow.", "--yes")
    assert result.exit_code == 0, result.output
    assert "posted: https://x.com/MatchupCard/status/12345" in result.output


def test_it_refuses_to_post_as_the_wrong_account(x_api, rendered):
    _tokens(x_api, expires_at=10**12)
    _XStub.username = "SomebodyElse"
    result = _run("cards", "tweet", "1", "--batter", "1", "--pitcher", "2", "--yes")
    assert result.exit_code != 0
    assert "refusing" in result.output
    assert not any(s[1] == "/2/tweets" for s in _XStub.seen)


def test_every_process_finds_the_same_token_file(monkeypatch, tmp_path):
    """Not relative to the lake or the working directory: `x authorize`
    typed from ~ and the nightly job must resolve the same file."""
    import importlib
    monkeypatch.delenv("MLB_X_TOKEN_PATH", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MLB_LAKE_ROOT", str(tmp_path / "elsewhere"))
    fresh = importlib.reload(config)
    try:
        from pathlib import Path
        assert fresh.X_TOKEN_PATH == (Path.home() / ".config" / "matchupcard"
                                      / "x_oauth.json").resolve()
    finally:
        monkeypatch.delenv("MLB_LAKE_ROOT", raising=False)
        importlib.reload(config)
