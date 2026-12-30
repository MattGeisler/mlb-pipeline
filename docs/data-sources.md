# MLB Data Source Scoping — Orioles Silver/Gold Pipeline

Scoped 2026-09-07. Every endpoint below was hit live during scoping; row counts, column
counts, null rates and failure modes are measured, not quoted.

---

## TL;DR

| Source | Role | Grain | Cadence | Volume | Risk |
|---|---|---|---|---|---|
| Savant `statcast_search/csv` | Primary bronze | pitch | ~15 min in-game, revised for days | ~800k rows/season league-wide | **Silent 25k truncation** |
| Savant `/gf?game_pk=` | Preferred bronze | pitch | same | ~1.9 MB/game JSON | JSON, undocumented |
| MLB StatsAPI `/schedule` | Ingest control table | game | live | tiny | none |
| MLB StatsAPI `/transactions` | SCD-2 roster driver | transaction | daily | ~35 rows/team/5 days | backdated `effectiveDate` |
| MLB StatsAPI `/feed/live` | Play/game context | play + event | live | ~620 KB/game | deeply nested |
| Savant leaderboards (CSV) | Gold reconciliation | player-season | daily | <100 KB each | recomputed daily |
| Retrosheet CSVs | History / conformance | play, game | **annual, ~Nov** | 1897–2025 | one season behind |
| Chadwick Register | ID crosswalk | person | irregular | ~15 MB | manual refresh |
| Lahman | Season-level dims | player-season | annual | ~30 MB | annual only |

**Recommended spine:** Savant `/gf` per `game_pk` for pitch-level bronze, StatsAPI
`/schedule` as the ingest control table, StatsAPI `/transactions` for the roster SCD-2,
Savant leaderboards as the gold-layer reconciliation target, Retrosheet + Chadwick for
history and identity.

---

## 1. Baseball Savant — Statcast

### 1a. `statcast_search/csv` (the well-known one)

```
https://baseballsavant.mlb.com/statcast_search/csv
  ?all=true&hfSea=2026|&player_type=pitcher
  &game_date_gt=YYYY-MM-DD&game_date_lt=YYYY-MM-DD
  &hfTeam=BAL|&type=details
```

- **Grain:** one row per pitch. **119 columns** as of 2026.
- **Natural key:** `(game_pk, at_bat_number, pitch_number)` — verified unique on the
  sample pulls. `sv_id` is documented as *non-unique* within a game; do not key on it.
- **Size:** ~682 bytes/row raw CSV.
  - Orioles-involved games, one season: ~48,600 rows ≈ 33 MB CSV
  - League-wide, one season: ~729k–800k rows ≈ 500 MB CSV (~50–80 MB Parquet)
  - League-wide, 2015→2026: ~8.7M rows ≈ 6 GB CSV
- **Volume/day:** ~4,400–4,600 pitches on a full 15-game slate; ~300 pitches/game.

> **⚠️ THE BIG ONE — silent 25,000-row truncation.**
> A pull of `2026-04-01` → `2026-04-30` league-wide returned **HTTP 200** and exactly
> 25,000 rows (header + 24,999). It did not error, warn, or paginate. It returned only
> **2026-04-24 → 04-30** — the endpoint sorts descending by date and truncates the tail,
> so a naive month pull *silently drops 23 days* and the earliest returned day is itself
> partial. Any pipeline that doesn't detect this will look healthy and be wrong.
>
> Mitigations: chunk by `game_pk` (best) or by single day; and add a hard bronze test —
> `assert row_count != 24999` plus a per-`game_pk` completeness check against the
> pitch count StatsAPI reports for that game.

**Deprecated / always-null columns** (measured 100% null across all 25k sampled rows) —
drop these at the staging boundary rather than carrying dead weight into silver:
`spin_dir`, `spin_rate_deprecated`, `break_angle_deprecated`, `break_length_deprecated`,
`tfs_deprecated`, `tfs_zulu_deprecated`, `umpire`, `sv_id`.

**Measured null rates (April 2026, league-wide, n=25,000).** These are *structural*, not
data problems — they're conditional on the event. Tests must be conditional or they'll
fire constantly:

| Column | Null % | Why |
|---|---|---|
| `launch_speed`, `launch_angle` | 67.1% | balls in play only |
| `hit_distance_sc` | 67.4% | balls in play only |
| `estimated_woba_using_speedangle` | 74.7% | BIP with valid EV/LA only |
| `bat_speed`, `swing_length`, `attack_angle` | 54.9% | swings only (bat tracking, 2023+) |
| `miss_distance` | 89.7% | swinging strikes only |
| `arm_angle` | 3.2% | genuinely missing tracking |
| `pitch_type`, `spin_axis`, `release_spin_rate` | 0.7–0.8% | genuinely missing |
| `if_fielding_alignment` | 2.8% | genuinely missing |

`pitch_type` blanks cluster on `intent_walk` (non-pitch events) plus a residue of
unclassified pitches — worth a `pitch_type IS NULL AND events <> 'intent_walk'` warn test.

**`player_name` is the pitcher**, not the batter, when `player_type=pitcher` — verified.
It's `"Last, First"` format. Don't use it as a join key; use the `pitcher`/`batter`
MLBAM integer IDs.

### 1b. `/gf?game_pk=` — the better ingest unit

```
https://baseballsavant.mlb.com/gf?game_pk=824807
```

~1.9 MB JSON per game. Keyed lists `team_home` / `team_away` hold one object per pitch
with **~115 fields** — a superset of the CSV in several respects:

- `play_id` — a real stable UUID per pitch (the CSV has no such thing)
- `is_abs_challenge` — ABS challenge flag, not in the CSV export
- `catcher` / `catcher_name`, `isSword`, `contextMetrics`, `savantIsInZone`
- full break decomposition (`breakXInches`, `inducedBreakZ`, `pfxZWithGravity`, …)

**This is the better bronze source for an incremental pipeline:** it's naturally
partitioned by `game_pk`, it sidesteps the 25k cap entirely, it gives you a stable
`play_id` for merge keys, and re-pulling a single game to pick up corrections is cheap.
Cost: it's an undocumented internal endpoint, so schema drift is on you — land the raw
JSON in bronze and parse in staging so a new field never breaks ingest.

### 1c. Leaderboard CSVs (append `&csv=true`)

Verified working: `expected_statistics`, `bat-tracking`, `catcher-framing`,
`outs_above_average`. Verified **not** CSV-able with that param (returns HTML):
`custom`, `pitch-arsenal-stats`, `statcast-park-factors` — those need different params or
JSON scraping.

Best use: **gold-layer reconciliation**. Your gold `fct_batter_season` xwOBA should
reproduce Savant's `expected_statistics` xwOBA within tolerance. That's a far better dbt
test than any row-count check, and it's exactly the "does the presentation layer agree
with the source of truth" pattern you'd build at work.

Caveat: these are **recomputed daily from current (revised) data**, so they're a moving
target. Snapshot them with an `as_of_date` rather than truncate-and-load.

---

## 2. MLB StatsAPI (`statsapi.mlb.com`)

Free, no key, no rate limit published (be polite — ~1 req/sec).

### `/api/v1/schedule?sportId=1&teamId=110&startDate=&endDate=`
Returns `gamePk`, `gameType`, `officialDate`, `status.detailedState` (`Final`,
`In Progress`, `Postponed`, …), teams and scores. **Use this as the ingest control
table** — it's how you know which `game_pk`s exist, which are final, and which need
re-pulling. Also the only clean way to handle postponements, suspended games and
doubleheaders (which reuse a date but get distinct `gamePk`s).

### `/api/v1/transactions?teamId=110&startDate=&endDate=`
34 rows for BAL over a 5-day window. Fields: `person.id`, `fromTeam`, `toTeam`, `date`,
`effectiveDate`, `typeCode` (`OUT`, `SFA`, `TR`, `CU`, `RE`, `SC`, `DES`, `OPT`, `SE`…),
`description`.

**This is your slowly-changing-dimension driver.** Roster state is derivable as an SCD-2
from transaction events keyed on `(person.id, effectiveDate)`. Note `date` and
`effectiveDate` differ — options and IL placements are routinely backdated, which is a
genuine late-arriving-dimension problem, not a synthetic one. Also note the minor-league
affiliates appear (Norfolk Tides, id 568), so filter on `toTeam.id`/`fromTeam.id` = 110
if you only want the 40-man picture, or keep them for an org-depth dimension.

### `/api/v1.1/game/{gamePk}/feed/live`
~620 KB/game. `liveData.plays.allPlays` (51 PAs in the sampled game), each with
`playEvents[]` (pitch-level), `matchup`, `runners`, `count`. `gameData` carries
`venue`, `weather` (`{condition, temp, wind}`), `officialScorer`, `probablePitchers`,
`moundVisits`, and — new for 2026 — **`absChallenges`**.

Use it for anything Savant doesn't give you: weather, venue, umpire crew, mound visits,
substitutions, and the ABS challenge log. Don't use it as your pitch source — Savant is
cleaner for that.

**Licensing:** every response carries the MLBAM copyright notice. The terms
(`gdx.mlb.com/components/copyright.txt`) permit *"individual, non-commercial, non-bulk
use"* only. A personal portfolio project is fine; publishing a redistributable dataset or
a commercial dashboard is not. Worth a line in your README — showing you noticed is itself
a signal.

---

## 3. Retrosheet

- **Coverage:** 1897–2025 play-by-play; AL/NL complete 1908–2025.
- **Cadence:** annual. Latest release **2025-11-27**, covering the 2025 season. You are
  always one season behind — Retrosheet is *not* a current-season source.
- **Files** (`retrosheet.org/downloads/othercsvs.html` — grab exact filenames from that
  page; several guessed paths 404): `plays.csv`, `gameinfo.csv`, `allplayers.csv`,
  `batting.csv`, `pitching.csv`, `fielding.csv`, `teamstats.csv`. Verified live:
  `/downloads/gameinfo.zip`, `/downloads/allplayers.zip`, `/BIOFILE.TXT`.
- **Quality:** Retrosheet claims "no known errors" but **revises prior seasons** as
  volunteers correct old games. Treat each annual drop as a **full-refresh snapshot with
  an `as_of` version**, not an append — a diff of last year's file against this year's is
  a genuinely interesting freshness/drift check.
- **Value here:** deep history for anything pre-2015, and an independent cross-check on
  Savant's game-level outcomes for overlapping seasons (2015–2025). Retrosheet uses its
  own player IDs — see Chadwick below.

---

## 4. Identity: Chadwick Register + Lahman

- **Chadwick Bureau Register** — `github.com/chadwickbureau/register`, `data/people-*.csv`
  (verified 200). The crosswalk: `key_mlbam` ↔ `key_retro` ↔ `key_bbref` ↔ `key_fangraphs`.
  **You cannot join Savant to Retrosheet without it.** Updated irregularly; pin a commit
  SHA and refresh deliberately rather than pulling `master` on every run.
- **Lahman** — season-level batting/pitching/fielding, teams, franchises, parks, awards,
  salaries. Annual. Good for `dim_player` biographical attributes and season context;
  useless for anything within-season.

---

## 5. Data quality risks, ranked

1. **Silent 25k truncation on `statcast_search`** (§1a). Highest-severity because it fails
   *successfully*. Mitigate by chunking on `game_pk` and asserting per-game completeness.

2. **🔴 2026 ABS discontinuity — breaks year-over-year comparability.**
   Savant's own field docs state: `plate_x`/`plate_z` were **front-of-plate through 2025**
   and are **middle-of-plate from 2026 on**, to align with ABS. And `sz_top`/`sz_bot` were
   operator-set through 2025 but are the **ABS-defined zone from 2026 on**. The ABS
   challenge system went league-wide for 2026.
   Consequence: any zone/location/edge metric computed across the 2025→2026 boundary is
   comparing two different coordinate systems. Your silver layer needs an explicit
   `location_basis` column (`front_plate` / `mid_plate`) and gold aggregates must either
   partition on it or apply a translation. This is the single most interesting modeling
   problem in the dataset right now — and it's exactly the kind of upstream definition
   change that makes a validation layer earn its keep.

3. **Retroactive revision of "final" data.** Savant restates pitch classifications, exit
   velocity and xwOBA for days after a game as MLBAM reprocesses Hawk-Eye. A pitch you
   ingested Tuesday may have different values Friday.
   Implication: **do not use `append`-only incremental models.** Use dbt
   `incremental_strategy='merge'` on `(game_pk, at_bat_number, pitch_number)` with a
   lookback window (re-pull the last ~7 days every run), and keep a bronze snapshot so you
   can quantify the drift. Measuring "how much does Statcast change after the fact" is a
   genuinely novel dbt test and a great portfolio talking point.

4. **Structural nulls read as data quality failures.** 67% null `launch_speed` is correct
   behavior. All null tests must be conditional on event type (§1a table) or your test
   suite will cry wolf and you'll stop reading it.

5. **Late-arriving / backdated roster transactions.** `effectiveDate` < `date` is routine.
   Your SCD-2 must handle a transaction arriving today that changes roster state as of two
   weeks ago — i.e. retroactive interval splitting, not just `valid_from = now()`.

6. **Hawk-Eye version and park-level tracking changes.** Camera systems get upgraded
   mid-season and per-park; bat tracking only exists from 2023, arm angle from 2023-ish,
   and older seasons are PitchFX-derived (pre-2017 `release_speed`) rather than Statcast.
   Any multi-year model needs a `tracking_era` dimension. Don't trend a metric across a
   system change without flagging it.

7. **Cross-source ID and name mismatch.** Savant `player_name` is `"Last, First"`, StatsAPI
   is `fullName`, Retrosheet uses its own IDs, accents are inconsistently applied.
   Join on integer IDs only, via Chadwick; treat every name field as display-only.

8. **Game-type contamination.** `game_type` = `R`/`S`/`E`/`F`/`D`/`L`/`W`. Spring training
   is in there. Filter explicitly in staging or your season aggregates will be quietly wrong.

9. **Doubleheaders, suspended and postponed games.** Same `game_date`, distinct `game_pk`.
   Never key or partition on date alone. Suspended games resume days later and can carry
   pitches with an earlier `game_date` — a real late-arriving-fact case.

10. **`pybaseball` is stale.** Latest PyPI release is **2.2.7, September 2023** — three
    seasons behind a schema that has since added bat tracking, arm angle and the ABS
    changes. Don't build ingest on it. Hit the HTTP endpoints directly; it's ~30 lines and
    you control the failure modes. (Reading its source for URL construction is still useful.)

---

## 6. Suggested layout

**Bronze** — raw, immutable, partitioned by `game_pk`, schema-on-read:
`savant_gf_raw` (JSON), `statsapi_schedule`, `statsapi_transactions`,
`statsapi_feed_live` (JSON), `savant_leaderboards` (snapshotted with `as_of_date`),
`retrosheet_*` (annual snapshot with `as_of` version), `chadwick_register` (pinned SHA).

**Silver** — typed, deduped, conformed:
`stg_pitch` (merge on `play_id` / `(game_pk, at_bat_number, pitch_number)`, deprecated
columns dropped, `location_basis` and `tracking_era` attached), `stg_game`,
`stg_transaction`, `dim_player_scd2`, `dim_roster_scd2`, `xwalk_player_id`.

**Gold** — `fct_pitcher_game`, `fct_batter_game`, `fct_pitch_arsenal`,
`agg_pitcher_season`, `agg_batter_season`.

**Orchestration** — schedule ~15 min during the game window, plus a nightly full
reconciliation with a 7-day lookback merge to absorb revisions. Freshness check against
StatsAPI `/schedule`: every `Final` game in the last N days must have a matching
`game_pk` in `stg_pitch` with a plausible pitch count.

**Highest-value tests, in order:**
1. Per-`game_pk` pitch-count completeness vs. StatsAPI (catches the 25k truncation)
2. Gold season aggregates reconcile to Savant leaderboards within tolerance
3. Revision drift: bronze snapshot vs. current pull for the last 7 days
4. `location_basis` never mixed within a gold aggregate
5. SCD-2 integrity: no overlapping validity intervals per player
