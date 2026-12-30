"""Push a card to a phone via ntfy.

A PNG goes up as an ntfy attachment (HTTP PUT of the raw bytes), which is
the only way the real card - rather than a text approximation of it -
arrives on a phone. The title and body still carry the headline, so the
notification is readable in the shade without opening the image.

ON TOPIC PRIVACY: an ntfy.sh topic is a shared secret, not an account.
Anyone who knows or guesses the name can subscribe and read what is sent,
and publish to it. Nothing sent here is sensitive - it is public baseball
data - but the name is kept out of the repo (config.NTFY_CARD_TOPIC) so a
stranger cannot push to the phone, and this transport is not reused for
anything that is sensitive.
"""
from __future__ import annotations

import base64
import os
import urllib.error
import urllib.request
from pathlib import Path

from mlb_pipeline import config

NTFY_BASE = os.environ.get("MLB_NTFY_BASE", "https://ntfy.sh")
# No topic configured is not an error: the push is skipped and says so.
NO_TOPIC = (0, b"no ntfy topic configured")


def _header(value: str) -> str:
    """A header value that survives HTTP with its accents intact.

    Headers cross the wire as latin-1, so a raw "José" is either an
    encoding error or - folded to ASCII, as this used to do - "Jos?". That
    was harmless in a title and is not in the body, which since the Zone
    card is the post's own text, ready to copy. ntfy decodes RFC 2047
    encoded-words in any header (documented at docs.ntfy.sh/publish), so
    anything non-ASCII goes as one; plain ASCII goes as it is.

    A LINE BREAK goes as one too. A header cannot carry a raw newline -
    urllib refuses it ("Invalid header value") - and the post's read has
    been several lines since THE LOOK (2026-10-01), which dropped nine
    phone cards in an inning before this. The base64 inside an encoded-word
    carries the newline intact; the same night's accented names (Acuña,
    Dubón) had been going through that way all along.
    """
    if "\n" in value or "\r" in value:
        return "=?UTF-8?B?%s?=" % base64.b64encode(value.encode("utf-8")).decode("ascii")
    try:
        value.encode("ascii")
        return value
    except UnicodeEncodeError:
        return "=?UTF-8?B?%s?=" % base64.b64encode(value.encode("utf-8")).decode("ascii")


def _request(url: str, data: bytes, headers: dict, timeout: int = 45):
    req = urllib.request.Request(url, data=data, headers=headers, method="PUT")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read(128)


def push_png(png: Path, title: str, message: str, topic: str | None = None,
             tags: str = "baseball", priority: str = "default") -> tuple[int, bytes]:
    """PUT the PNG to ntfy as an attachment."""
    topic = topic or config.NTFY_CARD_TOPIC
    if not topic:
        return NO_TOPIC
    png = Path(png)
    # Header values cross an HTTP boundary as latin-1; a name like
    # "Dedniel Núñez" raw is a UnicodeEncodeError at send time, which would
    # kill the push for exactly the matchups most worth seeing. See _header.
    headers = {
        "Title": _header(title),
        "Message": _header(message),
        "Filename": png.name,
        "Tags": tags,
        "Priority": priority,
        "Content-Type": "image/png",
    }
    return _request("%s/%s" % (NTFY_BASE, topic), png.read_bytes(), headers)


def push_text(title: str, message: str, topic: str | None = None,
              tags: str = "warning", priority: str = "default") -> tuple[int, bytes]:
    """Text-only push, for the cases a card cannot be built."""
    topic = topic or config.NTFY_CARD_TOPIC
    if not topic:
        return NO_TOPIC
    headers = {
        "Title": _header(title),
        "Tags": tags,
        "Priority": priority,
        "Content-Type": "text/plain; charset=utf-8",
    }
    return _request("%s/%s" % (NTFY_BASE, topic),
                    message.encode("utf-8"), headers)
