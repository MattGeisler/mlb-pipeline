"""Runtime configuration.

Paths default to a local ``lake/`` directory for development. On the target
host (burrow) set ``MLB_LAKE_ROOT=/srv/mlb/lake`` to match the layout in
docs/architecture.md Appendix A.3.
"""
from __future__ import annotations

import os
from pathlib import Path


# .resolve() everywhere below: these paths get compared/opened across
# process boundaries with different cwds (e.g. the Dagster job runs the
# ods build from the repo root but dbt from dbt/ - a relative path here
# silently resolved to two different files and dbt failed with "schema
# ods does not exist" against a warehouse.duckdb file the ODS build op never
# touched). Absolute paths make cwd irrelevant.
LAKE_ROOT = Path(os.environ.get("MLB_LAKE_ROOT", "lake")).resolve()
BRONZE_ROOT = LAKE_ROOT / "bronze"

# DuckDB warehouse — ODS/Data Integration/Data Lake tables all live here.
# Defaults alongside the lake root's parent, e.g. /srv/mlb/warehouse.duckdb
# on burrow, matching docs/architecture.md Appendix A.3.
WAREHOUSE_PATH = Path(
    os.environ.get("MLB_WAREHOUSE_PATH", str(LAKE_ROOT.parent / "warehouse.duckdb"))
).resolve()
DUCKDB_TMP_DIR = Path(os.environ.get("MLB_DUCKDB_TMP", str(LAKE_ROOT.parent / "tmp"))).resolve()

# CLAUDE.md host section — must sit below the container memory cap (6G) or
# the kernel OOM-kills instead of DuckDB spilling to disk.
DUCKDB_MEMORY_LIMIT = os.environ.get("MLB_DUCKDB_MEMORY_LIMIT", "4GB")
DUCKDB_THREADS = int(os.environ.get("MLB_DUCKDB_THREADS", "2"))

# Orioles; StatsAPI team id. Only used as the manual CLI's --team-id
# default (mlb-ingest schedule/backfill/sync) for a convenient single-team
# pull - the automated Dagster jobs call sync.run_sync()/
# should_run_in_window() with no team_id, which defaults to None
# (league-wide) there, not to this constant.
DEFAULT_TEAM_ID = int(os.environ.get("MLB_TEAM_ID", "110"))

# Be polite to statsapi.mlb.com / baseballsavant.mlb.com — no published rate
# limit, but docs/data-sources.md recommends ~1 req/sec.
REQUEST_INTERVAL_SECONDS = float(os.environ.get("MLB_REQUEST_INTERVAL", "1.0"))

STATSAPI_BASE = "https://statsapi.mlb.com/api"
SAVANT_GF_URL = "https://baseballsavant.mlb.com/gf"
# Savant's search CSV, used ONLY per game_pk (one game is ~300 rows, far
# under the 25k truncation below). It is the one source carrying the full
# bat-tracking set - /gf has batSpeed alone. See ingest/savant_bat.py.
SAVANT_SEARCH_CSV_URL = "https://baseballsavant.mlb.com/statcast_search/csv"

# Signature of the silent statcast_search truncation bug (docs/data-sources.md
# section on the 25k cap). Not used by the /gf path directly, but any bulk
# CSV pull anywhere in this codebase must be checked against it.
TRUNCATION_ROW_COUNT = 24999

# --- live matchup cards (src/mlb_pipeline/livecards) ----------------------
# One directory per night's run: the frozen card bundle, the embedded-font
# CSS, and the rendered PNGs. .resolve()d for the same reason everything
# else here is - the watcher is started by cron from one cwd and renders
# through a container bind-mount from another.
CARDS_ROOT = Path(os.environ.get("MLB_CARDS_ROOT", str(LAKE_ROOT.parent / "cards"))).resolve()
CARDS_WORK_DIR = CARDS_ROOT / "work"
CARDS_FONTS_PATH = CARDS_ROOT / "fonts.css"

# Chromium lives in a throwaway container because burrow is headless: every
# Chromium system library is absent and cannot be installed
# there. Pin the image so a silent upstream change cannot alter how a card
# renders.
CARDS_CHROME_IMAGE = os.environ.get("MLB_CARDS_CHROME_IMAGE", "zenika/alpine-chrome:latest")

# --- the card's written commentary ---------------------------------------
# An OpenAI-compatible chat-completions endpoint, which is what
# llama.cpp's llama-server exposes. Kept as a URL and a model name rather
# than a vendor SDK so the model is configuration: a local open-weight
# model, a different local model, or a hosted API are all the same code
# path.
#
# WHY LOCAL IS THE DEFAULT SHAPE HERE. burrow has two GTX 1070s (8 GB
# each, driver 580) that nothing else in this project uses, and a CPU
# that cannot do this work at all - an i7-2600K with AVX1 only, no AVX2
# and no FMA. So inference belongs on the GPU, and a 7-8B model at
# Q4_K_M runs a ~150-token card comment in a few seconds there.
#
# Two constraints if this is ever rebuilt (both verified on the host):
#   - CUDA 12.x, never 13. CUDA 13 dropped Pascal (compute 6.1).
#   - No nvidia-container-toolkit is installed, so
#     llama-server runs on the bare host rather than in a container the
#     way Chromium does.
#
# EMPTY URL DISABLES IT. The card then uses the derived fallback prose,
# which is not a degraded mode so much as the floor: see comment.py.
CARDS_COMMENT_URL = os.environ.get("MLB_CARDS_COMMENT_URL", "").strip()
CARDS_COMMENT_MODEL = os.environ.get("MLB_CARDS_COMMENT_MODEL", "qwen3-8b")

# Deliberately short. A plate appearance lasts minutes, but the card
# should be on the phone before the first pitch of it, and a hung
# endpoint must cost the card nothing - the fallback is always ready.
CARDS_COMMENT_TIMEOUT = float(os.environ.get("MLB_CARDS_COMMENT_TIMEOUT", "20"))

# The clubs whose games get live cards: Orioles, Yankees, Dodgers by
# default. Every game any of them plays is covered, once - a Yankees-Orioles
# game is one watcher, not two. The pregame cards already exist for every
# regular-season game (agg_matchup_game_card is not team-filtered), so
# adding a club here costs a bundle and a watcher, nothing upstream.
CARDS_TEAM_IDS = [int(t) for t in
                  os.environ.get("MLB_CARDS_TEAMS", "110,147,119,143").split(",") if t.strip()]

# The account the card is posted from, printed where the design had the
# words "Matchup Scorecard" - a card screenshotted and reposted keeps its
# credit only if the credit is in the pixels. Set EMPTY to go back to the
# wordmark.
#
# The default lives here rather than in cards_daily.sh's environment on
# purpose: a watcher started any other way (a manual restart, `cards
# post`) inherits none of that script's exports, and would silently post
# unbranded cards.
CARDS_HANDLE = os.environ.get("MLB_CARDS_HANDLE", "@MatchupCard").strip()

# The X account's OAuth 2.0 tokens, written by `mlb-ingest x authorize`
# and rewritten on every refresh. OUTSIDE the repo, mode 0600: the deploy
# does `git reset --hard` in the repo, and a token in a tracked tree is one
# careless `git add` from being public.
#
# In the HOME directory, not beside the lake: LAKE_ROOT defaults to a path
# relative to wherever the command runs, so `x authorize` typed from ~ and
# the nightly job (which sets MLB_LAKE_ROOT) resolved two different files
# and would never have found each other. Every process here runs as the
# same user, so home is the one location they all agree on.
# The post's writer (livecards/writer.py): Claude, chosen 2026-10-01. Set
# MLB_CARDS_WRITER=look to post the fixed-format read with no API call at
# all. The key file sits beside the X tokens, outside the repo, mode 0600;
# ANTHROPIC_API_KEY wins if set. No key means THE LOOK, not a failure.
# "local" (default since 2026-10-03, account owner: Sonnet added little over
# the local model), "claude", or "look" for no model at all.
CARDS_WRITER = os.environ.get("MLB_CARDS_WRITER", "local").strip().lower()
# The local writer's endpoint: burrow's llama-server, loopback only. A
# default here rather than only in cards_daily.sh, so a watcher restarted by
# hand still reaches it (CLAUDE.md: a bare restart once ran a whole night on
# the fallback because MLB_CARDS_COMMENT_URL was unset).
CARDS_WRITER_URL = os.environ.get("MLB_CARDS_WRITER_URL", "http://127.0.0.1:8080").strip()
# Sonnet 5.5, not Haiku 4.5 (2026-10-03): in live tests Haiku invented
# claims in words (a left-hander called "the righty", "his best stuff
# tonight", a taken strike read as a chase); Sonnet stayed faithful.
CARDS_WRITER_MODEL = os.environ.get("MLB_CARDS_WRITER_MODEL", "claude-sonnet-5-5").strip()
CARDS_WRITER_TIMEOUT = float(os.environ.get("MLB_CARDS_WRITER_TIMEOUT", "10"))
ANTHROPIC_KEY_PATH = Path(os.environ.get(
    "MLB_ANTHROPIC_KEY_PATH",
    str(Path.home() / ".config" / "matchupcard" / "anthropic_key"))).resolve()

# The ntfy topic the phone subscribes to. A topic is a shared secret (anyone
# who knows the name can read it AND publish to it), so it is never in the
# repo: MLB_NTFY_CARD_TOPIC if set, else the file beside the X tokens. Unset
# means no phone pushes - logged, never fatal - and X posting carries on.
NTFY_TOPIC_PATH = Path(os.environ.get(
    "MLB_NTFY_TOPIC_PATH",
    str(Path.home() / ".config" / "matchupcard" / "ntfy_topic"))).resolve()


def _read_secret(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


NTFY_CARD_TOPIC = (os.environ.get("MLB_NTFY_CARD_TOPIC", "").strip()
                   or _read_secret(NTFY_TOPIC_PATH))

X_TOKEN_PATH = Path(os.environ.get(
    "MLB_X_TOKEN_PATH",
    str(Path.home() / ".config" / "matchupcard" / "x_oauth.json"))).resolve()

# The clubs whose games are ALSO posted to X, every at-bat from both
# sides, as the card's account. Orioles from 2026-09-26 (their last game
# was rained out); Yankees and Dodgers added 2026-09-29 for the
# postseason. A subset of CARDS_TEAM_IDS. EMPTY turns posting off
# everywhere.
#
# Default here, not in cards_daily.sh, for the CARDS_HANDLE reason: a
# watcher restarted by hand mid-game must keep posting, not go quiet.
# Post the Zone card to X as a short video (pitches arriving one at a
# time) rather than a still. Any failure falls back to the still.
CARDS_X_VIDEO = os.environ.get("MLB_CARDS_X_VIDEO", "1").strip() not in ("", "0", "false")

# The postgame "Pitch plans tonight: N of M played out" post. OFF until
# the account owner decides: on 2026-09-30 the plans played out in 5 of 40
# at-bats by the strict test (12.5%). MLB_CARDS_X_RECAP=1 turns it on.
CARDS_X_RECAP = os.environ.get("MLB_CARDS_X_RECAP", "0").strip() in ("1", "true", "yes")

CARDS_TWEET_TEAM_IDS = [int(t) for t in
                        os.environ.get("MLB_CARDS_TWEET_TEAMS", "110,147,119,143").split(",") if t.strip()]

# How cards go to X (2026-10-01). Defaults: every card a STANDALONE post, the no-story
# rule (widecard.thin_reason) still applying. The thread and the selection
# (xthread) are kept as switches, not deleted:
#   MLB_CARDS_X_THREAD=1    one thread per game, cards as replies
#   MLB_CARDS_X_SELECT=key  only at-bats with a reason (xthread.reasons)
#   MLB_CARDS_X_MAX_POSTS=N a cap per game, paced by inning (0 = none)
# THREAD + FEATURED (account owner, 2026-10-03): every at-bat goes into
# the game's thread, and the few that matter most ALSO go out at the top
# level as a quote of their thread post (xthread.featured) - the thread is
# the record, the featured posts are the reach. MLB_CARDS_X_THREAD=0 goes
# back to every card standalone; MLB_CARDS_X_FEATURE=0 keeps the thread
# with no featured posts.
# THREAD OFF (account owner, 2026-10-03). Cards post standalone, and only the at-bats
# that matter (CARDS_X_SELECT=leverage).
CARDS_X_THREAD = os.environ.get("MLB_CARDS_X_THREAD", "0").strip() in ("1", "true", "yes")
CARDS_X_FEATURE = os.environ.get("MLB_CARDS_X_FEATURE", "1").strip() in ("1", "true", "yes")
# "Called it": quote a card when its chase pitch got the strikeout
# (Watcher._called_it). MLB_CARDS_X_CALLED=0 turns it off.
CARDS_X_CALLED = os.environ.get("MLB_CARDS_X_CALLED", "1").strip() in ("1", "true", "yes")
# Big moments: quote a card the moment its at-bat ends in a home run or a
# hit that ties the game or takes the lead (Watcher._big_moments).
# MLB_CARDS_X_MOMENTS=0 turns it off.
CARDS_X_MOMENTS = os.environ.get("MLB_CARDS_X_MOMENTS", "1").strip() in ("1", "true", "yes")
# Build each at-bat's card when the one before it ENDS, from the feed's
# due-up hitters, rather than when it begins (watch.Watcher._up_next; goal
# 2026-10-03: a card within 10s of the previous at-bat ending).
# MLB_CARDS_UP_NEXT=0 goes back to building on the at-bat's own start.
CARDS_UP_NEXT = os.environ.get("MLB_CARDS_UP_NEXT", "1").strip() in ("1", "true", "yes")
# Which at-bats post to X: "leverage" (default since 2026-10-03) posts an
# at-bat whose starting state has a leverage index of at least
# CARDS_X_MIN_LEVERAGE (lake.agg_leverage_index; 1.0 is an average at-bat);
# "key" uses xthread.reasons; "all" posts every at-bat.
CARDS_X_SELECT = os.environ.get("MLB_CARDS_X_SELECT", "leverage").strip().lower()
# 2.0, FanGraphs' usual "high leverage" line: about 9% of plate
# appearances (lake.agg_leverage_index, 2025-26), six or seven a game. At
# 1.5 it is 20% - fifteen a game - and the per-game cap would then hold
# back exactly the late, highest-leverage at-bats.
CARDS_X_MIN_LEVERAGE = float(os.environ.get("MLB_CARDS_X_MIN_LEVERAGE", "2.0"))
# Account-wide posts per rolling hour, across every game's watcher. With
# all of MLB watched, a busy evening can bunch late-inning leverage in
# many games at once; this keeps the posting rate steady.
CARDS_X_MAX_PER_HOUR = int(os.environ.get("MLB_CARDS_X_MAX_PER_HOUR", "30"))
# DUE UP (2026-10-06, account owner): at each third out, one post naming
# the next half's three hitters against the pitcher, each with the one
# thing that matters most in his at-bat (livecards/dueup.py). Games of a
# listed club and every postseason game; outside the per-game and hourly
# caps. MLB_CARDS_X_DUE_UP=0 turns it off.
CARDS_X_DUE_UP = os.environ.get("MLB_CARDS_X_DUE_UP", "1").strip() in ("1", "true", "yes")
# EVERY MLB GAME (2026-10-03): watch the whole schedule and post its
# high-leverage at-bats. CARDS_TEAM_IDS stays the list of clubs whose every
# card also goes to the phone over ntfy (and gets the pregame post); other
# games never render or call the model unless an at-bat clears the bar.
# MLB_CARDS_ALL_GAMES=0 goes back to the listed clubs only.
CARDS_ALL_GAMES = os.environ.get("MLB_CARDS_ALL_GAMES", "1").strip() in ("1", "true", "yes")

# Which card the live push sends: "zone" (the approved 1600x900
# design, templates/zone_card.html) or "tall" (the five-section
# card). Both are built from the same bundle and the same models;
# the difference is shape and how much survives the cut.
CARDS_FORMAT = os.environ.get("MLB_CARDS_FORMAT", "zone").strip().lower()


def cards_bundle_path(game_pk: int) -> Path:
    """Where one game's frozen card bundle lives."""
    return CARDS_ROOT / f"{game_pk}.json"
