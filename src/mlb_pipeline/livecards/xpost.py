"""Post a card to X as the card's own account.

WHY OAUTH 2.0 AND NOT THE FOUR-KEY OAUTH 1.0a. X's media upload,
``POST /2/media/upload``, documents OAuth 2.0 user context (scope
``media.write``) only (docs.x.com/x-api/media/upload-media, checked
2026-09-23). A post without its card is not worth making, so the whole
path is OAuth 2.0: the account authorises the app once in a browser
(``mlb-ingest x authorize``), and from then on this module keeps the
token fresh itself.

TOKENS NEVER TOUCH THE REPO OR A LOG. They live in one JSON file outside
the repo (``config.X_TOKEN_PATH``, mode 0600), written by ``authorize``
and rewritten on every refresh. Nothing here prints a token, a secret or
an authorisation code - not on success, not in an error.

REFRESH TOKENS ROTATE. Each refresh returns a NEW refresh token and
invalidates the old one, so the new one must be saved before anything
else happens, or the next refresh fails and the account has to be
authorised again by hand. Refreshing is serialised with a lock, because
three watchers posting at once would otherwise race to spend the same
refresh token and two of them would lose.

POSTING IS NEVER THE DEFAULT. Every caller has to ask for it explicitly;
the CLI's default is a dry run that renders the card, confirms the token
belongs to the expected account, and prints exactly what would be posted.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

from .. import config

API = os.environ.get("MLB_X_API_BASE", "https://api.x.com")
AUTHORIZE_URL = os.environ.get("MLB_X_AUTHORIZE_URL", "https://x.com/i/oauth2/authorize")

# What the app asks the account for. offline.access is what makes a
# refresh token exist at all - without it the access token dies in two
# hours and nothing can renew it.
SCOPES = ("tweet.read", "tweet.write", "users.read", "media.write", "offline.access")

# Refresh this long before the access token actually expires, so a post
# never starts with a token that dies mid-request.
REFRESH_MARGIN_SECONDS = 300

_refresh_lock = threading.Lock()


class XError(RuntimeError):
    """An X API call failed. The message never carries a credential."""


# ---- token file ------------------------------------------------------------

def _token_path() -> Path:
    return Path(config.X_TOKEN_PATH)


def load_tokens(path: Path | None = None) -> dict:
    path = path or _token_path()
    if not path.exists():
        raise XError("no X credentials at %s - run `mlb-ingest x authorize` first" % path)
    return json.loads(path.read_text(encoding="utf-8"))


def save_tokens(tokens: dict, path: Path | None = None) -> None:
    """Write atomically with 0600: a half-written file loses the only
    valid refresh token, and the file must never be group-readable."""
    path = path or _token_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(tokens, fh)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:                                  # pragma: no cover - non-POSIX
        pass


# ---- HTTP ------------------------------------------------------------------

def _call(method: str, url: str, *, headers: dict | None = None,
          body: bytes | None = None, timeout: int = 30) -> dict:
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    req.add_header("User-Agent", "mlb-pipeline/matchupcard")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        # X's error body names the problem ("You are not permitted...",
        # "Unsupported Authentication") and never echoes the token, so it
        # is safe to surface - and it is the only useful part.
        detail = exc.read()[:400].decode("utf-8", "replace")
        raise XError("%s %s -> HTTP %d: %s"
                     % (method, url.split("?")[0], exc.code, detail)) from None
    return json.loads(raw) if raw else {}


def _client_auth(tokens: dict) -> dict:
    """Basic auth for a confidential client; a public client sends only its id."""
    if tokens.get("client_secret"):
        pair = "%s:%s" % (tokens["client_id"], tokens["client_secret"])
        return {"Authorization": "Basic " + base64.b64encode(pair.encode()).decode()}
    return {}


def _token_request(tokens: dict, form: dict) -> dict:
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    headers.update(_client_auth(tokens))
    form = dict(form, client_id=tokens["client_id"])
    return _call("POST", API + "/2/oauth2/token", headers=headers,
                 body=urllib.parse.urlencode(form).encode())


def _store_grant(tokens: dict, grant: dict, now: float) -> dict:
    tokens = dict(tokens)
    tokens["access_token"] = grant["access_token"]
    # A refresh response carries the rotated refresh token; keep the old
    # one only if, unusually, none came back.
    tokens["refresh_token"] = grant.get("refresh_token", tokens.get("refresh_token"))
    tokens["expires_at"] = now + float(grant.get("expires_in", 7200))
    tokens["scope"] = grant.get("scope", tokens.get("scope", ""))
    return tokens


def access_token(path: Path | None = None, clock=time.time) -> str:
    """A valid access token, refreshing - and saving the rotated refresh
    token - first if it is within REFRESH_MARGIN_SECONDS of expiring."""
    path = path or _token_path()
    with _refresh_lock:
        tokens = load_tokens(path)
        if tokens.get("expires_at", 0) - clock() > REFRESH_MARGIN_SECONDS:
            return tokens["access_token"]
        if not tokens.get("refresh_token"):
            raise XError("access token expired and there is no refresh token - "
                         "run `mlb-ingest x authorize` again")
        grant = _token_request(tokens, {"grant_type": "refresh_token",
                                        "refresh_token": tokens["refresh_token"]})
        tokens = _store_grant(tokens, grant, clock())
        save_tokens(tokens, path)                    # before anything can fail
        return tokens["access_token"]


def _bearer(path: Path | None = None) -> dict:
    return {"Authorization": "Bearer " + access_token(path)}


# ---- the three calls ---------------------------------------------------------

def whoami(path: Path | None = None) -> str:
    """The @handle the stored token posts as."""
    data = _call("GET", API + "/2/users/me", headers=_bearer(path)).get("data") or {}
    return data.get("username", "")


def upload_png(png: Path, path: Path | None = None) -> str:
    """Upload one PNG as a post image; returns its media id."""
    boundary = uuid.uuid4().hex
    parts = []
    for name, value in (("media_category", b"tweet_image"),):
        parts.append(b"--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                     % (boundary.encode(), name.encode(), value))
    parts.append(b"--%s\r\nContent-Disposition: form-data; name=\"media\"; filename=\"%s\"\r\n"
                 b"Content-Type: image/png\r\n\r\n" % (boundary.encode(), Path(png).name.encode()))
    body = b"".join(parts) + Path(png).read_bytes() + b"\r\n--%s--\r\n" % boundary.encode()
    headers = {"Content-Type": "multipart/form-data; boundary=" + boundary}
    headers.update(_bearer(path))
    data = _call("POST", API + "/2/media/upload", headers=headers, body=body,
                 timeout=60).get("data") or {}
    media_id = data.get("id")
    if not media_id:
        raise XError("media upload returned no id")
    return str(media_id)


def upload_video(mp4: Path, path: Path | None = None, *, clock=time.time,
                 sleep=time.sleep, timeout: float = 90) -> str:
    """Upload an MP4 in chunks and wait for X to finish processing it;
    returns its media id. The v2 chunked flow (docs.x.com, checked
    2026-09-30): initialize, append in segments of at most 5 MB,
    finalize, then poll the status until it succeeds."""
    data = Path(mp4).read_bytes()
    headers = {"Content-Type": "application/json"}
    headers.update(_bearer(path))
    init = _call("POST", API + "/2/media/upload/initialize", headers=headers,
                 body=json.dumps({"media_type": "video/mp4", "total_bytes": len(data),
                                  "media_category": "tweet_video"}).encode())
    media_id = str((init.get("data") or {}).get("id") or "")
    if not media_id:
        raise XError("video initialize returned no id")
    chunk = 4 * 1024 * 1024
    for index, start in enumerate(range(0, len(data), chunk)):
        boundary = uuid.uuid4().hex
        body = (b"--%s\r\nContent-Disposition: form-data; name=\"segment_index\"\r\n\r\n%d\r\n"
                b"--%s\r\nContent-Disposition: form-data; name=\"media\"; filename=\"c.mp4\"\r\n"
                b"Content-Type: application/octet-stream\r\n\r\n"
                % (boundary.encode(), index, boundary.encode())
                + data[start:start + chunk] + b"\r\n--%s--\r\n" % boundary.encode())
        h = {"Content-Type": "multipart/form-data; boundary=" + boundary}
        h.update(_bearer(path))
        _call("POST", API + "/2/media/upload/%s/append" % media_id, headers=h,
              body=body, timeout=120)
    fin = _call("POST", API + "/2/media/upload/%s/finalize" % media_id,
                headers=_bearer(path))
    info = (fin.get("data") or {}).get("processing_info") or {}
    deadline = clock() + timeout
    while info and info.get("state") in ("pending", "in_progress"):
        if clock() > deadline:
            raise XError("video still processing after %ds" % timeout)
        sleep(max(1, int(info.get("check_after_secs") or 1)))
        status = _call("GET", API + "/2/media/upload?command=STATUS&media_id=%s" % media_id,
                       headers=_bearer(path))
        info = (status.get("data") or {}).get("processing_info") or {}
    if info.get("state") == "failed":
        raise XError("video processing failed: %s" % info.get("error"))
    return media_id


def post(text: str, png: Path | None = None, path: Path | None = None, *,
         pngs: list[Path] | None = None, media_ids: list[str] | None = None,
         reply_to: str | None = None, quote_of: str | None = None) -> str:
    """Post ``text``; returns the post's URL.

    With a card (``png``), several cards (``pngs``, up to four - the
    pregame post) or media already uploaded (``media_ids`` - a video).
    ``reply_to`` makes it the next post in a thread; ``quote_of`` quotes
    one of the account's own posts (the postgame "called it"). Replies and
    quotes go only to this account's own posts: X's automation rules do
    not allow unsolicited automated replies or mentions.
    """
    ids = list(media_ids or [])
    for one in ([png] if png else []) + list(pngs or []):
        ids.append(upload_png(one, path))
    body: dict = {"text": text}
    if ids:
        body["media"] = {"media_ids": ids[:4]}
    if reply_to:
        body["reply"] = {"in_reply_to_tweet_id": str(reply_to)}
    if quote_of:
        body["quote_tweet_id"] = str(quote_of)
    headers = {"Content-Type": "application/json"}
    headers.update(_bearer(path))
    data = _call("POST", API + "/2/tweets", headers=headers,
                 body=json.dumps(body).encode()).get("data") or {}
    if not data.get("id"):
        raise XError("post returned no id")
    return "https://x.com/%s/status/%s" % (config.CARDS_HANDLE.lstrip("@") or "i", data["id"])


def can_post(path: Path | None = None) -> tuple[bool | None, str]:
    """Whether X will take a post from this account right now - without
    posting anything.

    It sends an EMPTY post, which X always refuses. How it refuses is the
    answer: a 400 about the text means the account may post; a 403 "not
    permitted to access this feature" means posting is blocked, which
    login and media upload do not reveal. (True|False|None, detail) - None
    when the answer is something else, such as an outage.
    """
    headers = {"Content-Type": "application/json"}
    headers.update(_bearer(path))
    try:
        _call("POST", API + "/2/tweets", headers=headers,
              body=json.dumps({"text": ""}).encode())
    except XError as exc:
        text = str(exc)
        if "HTTP 400" in text:
            return True, "open"
        if "HTTP 403" in text:
            return False, text.split(": ", 1)[-1][:160]
        return None, text[:160]
    return None, "X accepted an empty post"


def delete(post_id: str, path: Path | None = None) -> None:
    """Delete one of the account's own posts. Used only to replace a card
    the game made wrong (a reliever or pinch hitter after it went up)."""
    headers = dict(_bearer(path))
    data = _call("DELETE", API + "/2/tweets/%s" % post_id, headers=headers).get("data") or {}
    if not data.get("deleted"):
        raise XError("delete of %s not confirmed" % post_id)


def post_id(url: str) -> str:
    """The numeric id at the end of a post URL."""
    return url.rstrip("/").rsplit("/", 1)[-1]


# ---- the one-time browser authorisation ------------------------------------------

def pkce_pair() -> tuple[str, str]:
    """(verifier, S256 challenge) for the authorisation-code flow."""
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def authorize_url(client_id: str, redirect_uri: str, state: str, challenge: str) -> str:
    return AUTHORIZE_URL + "?" + urllib.parse.urlencode({
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": " ".join(SCOPES),
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })


def exchange_code(client_id: str, client_secret: str, code: str, redirect_uri: str,
                  verifier: str, path: Path | None = None, clock=time.time) -> None:
    """Trade the one-time code for tokens and save them. Prints nothing."""
    base = {"client_id": client_id, "client_secret": client_secret or ""}
    grant = _token_request(base, {"grant_type": "authorization_code", "code": code,
                                  "redirect_uri": redirect_uri, "code_verifier": verifier})
    save_tokens(_store_grant(base, grant, clock()), path)
