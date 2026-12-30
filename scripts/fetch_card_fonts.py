"""Download the matchup card's two faces and emit a self-contained CSS block.

Run once per host. The card is rendered inside a ``--network none``
container during a live game, so both faces have to be inline base64; a
link to fonts.googleapis.com would silently fall back to a system font at
exactly the moment nobody is watching the output.

    python scripts/fetch_card_fonts.py /srv/mlb/cards/fonts.css
"""
from __future__ import annotations

import base64
import pathlib
import re
import sys
import urllib.request

# Google Fonts serves woff2 only to a browser-shaped UA; the default
# urllib agent gets ttf, which is roughly four times the bytes.
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/120 Safari/537.36"}
FAMILIES = [
    ("Archivo", "wght@400;500;600;700;800"),
    ("IBM Plex Mono", "wght@400;500;600;700"),
]


def _get(url: str) -> bytes:
    return urllib.request.urlopen(
        urllib.request.Request(url, headers=UA), timeout=45).read()


def build() -> str:
    blocks = []
    for family, axis in FAMILIES:
        css = _get("https://fonts.googleapis.com/css2?family=%s:%s&display=swap"
                   % (family.replace(" ", "+"), axis)).decode()
        # Latin only. The card has no other script and every extra subset is
        # dead weight in a PNG rendered a hundred times a night.
        for chunk in css.split("/*"):
            if not chunk.startswith(" latin "):
                continue
            for m in re.finditer(r"@font-face\s*{[^}]*}", "/*" + chunk):
                face = m.group(0)
                weight = re.search(r"font-weight:\s*(\d+)", face)
                url = re.search(r"url\((https://[^)]+\.woff2)\)", face)
                if not (weight and url):
                    continue
                data = base64.b64encode(_get(url.group(1))).decode()
                blocks.append(
                    "@font-face{font-family:'%s';font-style:normal;"
                    "font-weight:%s;font-display:block;"
                    "src:url(data:font/woff2;base64,%s) format('woff2');}"
                    % (family, weight.group(1), data))
                print("  %-16s %s" % (family, weight.group(1)), file=sys.stderr)
    return "\n".join(blocks)


if __name__ == "__main__":
    out = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "fonts.css")
    css = build()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(css)
    print("%s: %d faces, %d bytes" % (out, css.count("@font-face"), len(css)))
