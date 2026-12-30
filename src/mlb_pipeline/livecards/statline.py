"""The standard season line - the numbers a broadcast puts beside a name.

The card's own season line is rates (K% / BB% / HR% per PA), which is what
the projection compares against. A fan reads a hitter as AVG / HR / RBI /
OPS and a pitcher as ERA / W-L / WHIP / K, and none of ERA, RBI or a
decision can be derived from this warehouse (no earned runs, no scoring
attribution). So these come from StatsAPI itself, once per bundle, in one
request for every player in the game - the official figures, matching what
the broadcast shows.

Regular season only: StatsAPI's "season" stat type is gameType R unless
told otherwise, which is what a postseason graphic shows too.

Fetched when the bundle is built and frozen into it, like everything else
the watcher reads. A failure here costs the tile and nothing else - the
bundle still builds and the card renders without it.
"""

from __future__ import annotations

import json
import urllib.request

from .. import config

URL = (config.STATSAPI_BASE + "/v1/people?personIds=%s"
       "&hydrate=stats(group=[hitting,pitching],type=[season],season=%d)")

# StatsAPI accepts long id lists, but a game's two rosters are ~60 ids and
# a URL that long is already plenty.
_CHUNK = 100


def _get(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "mlb-pipeline/livecards"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def _season_split(splits: list[dict]) -> dict | None:
    """The whole-season stat for one group.

    A player traded mid-season gets one split per club plus a combined one;
    the combined split is the one without a "team". With a single split
    there is nothing to choose.
    """
    if not splits:
        return None
    if len(splits) == 1:
        return splits[0].get("stat")
    for s in splits:
        if "team" not in s:
            return s.get("stat")
    return None                      # traded, and no total: show nothing


def fetch(ids, season: int, get=None) -> dict[int, dict]:
    """{player id: {"hitting": stat, "pitching": stat}} for whoever has them."""
    get = get or _get
    ids = sorted({int(i) for i in ids})
    out: dict[int, dict] = {}
    for start in range(0, len(ids), _CHUNK):
        chunk = ids[start:start + _CHUNK]
        payload = get(URL % (",".join(str(i) for i in chunk), season))
        for person in payload.get("people", []):
            groups = {}
            for block in person.get("stats", []):
                group = (block.get("group") or {}).get("displayName")
                stat = _season_split(block.get("splits") or [])
                if group and stat:
                    groups[group] = stat
            if groups:
                out[int(person["id"])] = groups
    return out


def batting(stat: dict | None) -> dict | None:
    """Four cells for a hitter, or None when he has no season to show."""
    if not stat or not stat.get("plateAppearances"):
        return None
    return dict(v1=stat.get("avg", "-"), l1="AVG",
                v2=str(stat.get("homeRuns", 0)), l2="HR",
                v3=str(stat.get("rbi", 0)), l3="RBI",
                v4=stat.get("ops", "-"), l4="OPS")


def pitching(stat: dict | None) -> dict | None:
    """Four cells for a pitcher. A closer shows saves where a starter shows
    his record - W-L is close to meaningless for a reliever, and saves are
    what his line is read by."""
    if not stat or not stat.get("battersFaced"):
        return None
    games = int(stat.get("gamesPitched") or 0)
    starts = int(stat.get("gamesStarted") or 0)
    saves = int(stat.get("saves") or 0)
    if starts * 2 < games and saves >= 3:
        record, record_label = str(saves), "SV"
    else:
        record, record_label = "%s-%s" % (stat.get("wins", 0), stat.get("losses", 0)), "W-L"
    return dict(v1=stat.get("era", "-"), l1="ERA",
                v2=record, l2=record_label,
                v3=stat.get("whip", "-"), l3="WHIP",
                v4=str(stat.get("strikeOuts", 0)), l4="K")
