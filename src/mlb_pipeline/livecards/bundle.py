"""Freeze one game's scorecards into a standalone JSON bundle.

Run once, before first pitch. Everything a card needs - both clubs' cards,
both clubs' season lines, the league line, each pitcher's arsenal, each
batter's contact surface, and (for the zone picture) each batter's 13-cell
surface with each pitcher's per-pitch-type location and break - is written
to a single file so the live poller never opens the warehouse.

A BUNDLE FROZEN BEFORE THE ZONE KEYS EXISTED still renders a card: the
render reads `zone`/`league_zone`/`arrows` defensively and draws an empty
box rather than raising. That is deliberate rather than tidy - the watcher
reads a file written hours earlier, sometimes across a deploy - but such a
bundle should be rebuilt, because the zone section is most of the card.

WHY A BUNDLE AND NOT A QUERY PER PITCH. DuckDB allows one writer or many
readers, and Dagster's in-window job takes the writer every two minutes
during a game. A poller holding a read connection would collide with it
(CLAUDE.md, "Operating the pipeline"). Freezing the data sidesteps the
lock entirely, and has the second virtue that a card cannot change
mid-game underneath the reader: what gets pushed in the 8th is what was
computed before first pitch, which is what "pregame scorecard" means.

BOTH DIRECTIONS are bundled - this club's batters against that club's
pitchers and the reverse - because agg_matchup_game_card already carries
both and narrowing here would mean rebuilding to watch the other half of
the game.
"""
from __future__ import annotations

import json
import time
from collections import defaultdict
from pathlib import Path

import duckdb

from .. import config
from . import statline

# The projection's seven outcome classes, in the order the bundle stores
# them. Positional rather than keyed: this array is repeated once per
# (pair, time-through-order) and the key names cost more than the numbers.
OUTCOMES = ["K", "BB", "GB", "AIR", "HIT", "HR", "HBP"]
_PROJ_COL = {
    "K": "p_strikeout", "BB": "p_walk", "GB": "p_ground_out",
    "AIR": "p_air_out", "HIT": "p_hit", "HR": "p_home_run",
    "HBP": "p_hit_by_pitch",
}

# HBP is not its own outcome_class in fct_plate_appearance (it falls in
# OTHER), so the season line digs it out of the event text instead.
_SEASON_LINE = """
select
    {key} as id,
    count(*) as pa,
    avg((outcome_class = 'K')::int)   as "K",
    avg((outcome_class = 'BB')::int)  as "BB",
    avg((outcome_class = 'GB')::int)  as "GB",
    avg((outcome_class = 'AIR')::int) as "AIR",
    avg((outcome_class = 'HIT')::int) as "HIT",
    avg((outcome_class = 'HR')::int)  as "HR",
    avg((events ilike '%hit by pitch%')::int) as "HBP"
from lake.fct_plate_appearance
where game_year = ?
group by 1
"""


def _connect_with_retry(warehouse: Path, attempts: int = 6,
                        delay: float = 20.0) -> duckdb.DuckDBPyConnection:
    """Open the warehouse read-only, waiting out a writer.

    read_only so this can never be the process that corrupts the warehouse
    — but read-only does not mean lock-free: DuckDB allows one writer OR
    many readers, so an in-window tick holding the writer refuses this
    outright. The tick runs every two minutes and takes seconds, so the
    collision is likely and brief. Failing on it would mean a pregame
    bundle build that has to be rerun by hand at the worst moment; waiting
    costs nothing.
    """
    last = None
    for attempt in range(attempts):
        try:
            return duckdb.connect(str(warehouse), read_only=True)
        except duckdb.IOException as exc:
            if "lock" not in str(exc).lower():
                raise
            last = exc
            if attempt < attempts - 1:
                print("[wait] warehouse is locked by a writer; retrying in %ds"
                      % delay, flush=True)
                time.sleep(delay)
    raise SystemExit(
        "could not open %s read-only after %d attempts — a writer (most "
        "likely a Dagster job) held it throughout. Last error: %s"
        % (warehouse, attempts, last))


def _thresholds() -> dict:
    """The dbt vars that decide whether a player gets a projection.

    Read from dbt_project.yml rather than restated here: a number that
    drifts from the model it describes is worse than no number, and this
    one ends up in a notification a human reads mid-game. Returns empty if
    PyYAML is absent (it arrives with dbt, not with the base install), and
    every caller treats that as "threshold unknown" rather than guessing.
    """
    try:
        import yaml
    except ImportError:
        return {}
    path = Path(__file__).resolve().parents[3] / "dbt" / "dbt_project.yml"
    try:
        variables = yaml.safe_load(path.read_text()).get("vars", {})
    except (OSError, AttributeError, yaml.YAMLError):
        return {}
    return {k: variables[k] for k in
            ("matchup_min_batter_pitches", "matchup_min_pitcher_pitches")
            if k in variables}


def _rows(con, sql, params=None):
    cur = con.execute(sql, params or [])
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def _pct(v) -> float:
    return round((v or 0.0) * 100, 2)


def build(game_pk: int, season: int, out_path: Path,
          warehouse: Path | None = None) -> dict:
    """Write the bundle for ``game_pk`` and return it."""
    warehouse = warehouse or config.WAREHOUSE_PATH
    con = _connect_with_retry(warehouse)

    cards = _rows(con, """
        select batter, batter_name, stand, batter_pitches, batting_team_id,
               batting_team_name, pitcher, pitcher_name, p_throws,
               pitcher_pitches, fielding_team_id, fielding_team_name,
               head_to_head_pa, has_sufficient_evidence, by_times_through
        from lake.agg_matchup_game_card
        where game_pk = ?
    """, [game_pk])
    if not cards:
        raise SystemExit(
            f"no precomputed cards for game_pk {game_pk}. The game may be "
            f"outside matchup_schedule_lookahead_days, already Final, or the "
            f"matchup models may not have been built since it was scheduled."
        )

    bat_line = {r["id"]: r for r in _rows(con, _SEASON_LINE.format(key="batter"), [season])}
    pit_line = {r["id"]: r for r in _rows(con, _SEASON_LINE.format(key="pitcher"), [season])}
    league = _rows(con, _SEASON_LINE.format(key="1"), [season])[0]

    # Starter vs reliever, used only to label the card. Deliberately a
    # weak claim - "has started in 2026" - because is_vs_starter muddles
    # openers and bulk relievers, and a wrong confident label on a card is
    # worse than an honest vague one.
    roles = {r["id"]: r for r in _rows(con, """
        select pitcher as id,
               count(distinct case when is_vs_starter then game_pk end) as gs,
               count(distinct game_pk) as g,
               count(*) as bf
        from lake.fct_plate_appearance
        where game_year = ? and pitcher in (
            select distinct pitcher from lake.agg_matchup_game_card where game_pk = ?)
        group by 1
    """, [season, game_pk])}

    # How much each outcome normally moves between matchups, in percentage
    # points - the spread the card standardises its headline against. Taken
    # across the whole slate, not this game, so one team's cards cannot
    # move the scale they are judged on.
    spread = _rows(con, """
        with exploded as (
            select gc.batter, unnest(gc.by_times_through) as trip
            from lake.agg_matchup_game_card gc
        ),
        first_trip as (
            select batter, trip.p_strikeout, trip.p_walk, trip.p_ground_out,
                   trip.p_air_out, trip.p_hit, trip.p_home_run
            from exploded where trip.times_through_order = 1
        ),
        season as (
            select batter as id,
                   avg((outcome_class='K')::int)   as k,
                   avg((outcome_class='BB')::int)  as bb,
                   avg((outcome_class='GB')::int)  as gb,
                   avg((outcome_class='AIR')::int) as air,
                   avg((outcome_class='HIT')::int) as hit,
                   avg((outcome_class='HR')::int)  as hr
            from lake.fct_plate_appearance where game_year = ? group by 1
        )
        select stddev_samp(f.p_strikeout - s.k)   * 100 as "K",
               stddev_samp(f.p_walk      - s.bb)  * 100 as "BB",
               stddev_samp(f.p_ground_out- s.gb)  * 100 as "GB",
               stddev_samp(f.p_air_out   - s.air) * 100 as "AIR",
               stddev_samp(f.p_hit       - s.hit) * 100 as "HIT",
               stddev_samp(f.p_home_run  - s.hr)  * 100 as "HR"
        from first_trip f join season s on s.id = f.batter
    """, [season])[0]

    # Pitcher mix per cell, weighted by how often he is actually IN each
    # count/trip state. A flat mean over the twelve count states overstates
    # fastballs by about five points - enough to invert a card's headline.
    arsenal = _rows(con, """
        with p as (
            select distinct pitcher from lake.agg_matchup_game_card where game_pk = ?
        ),
        w as (
            select pitcher, stand, balls, strikes, times_through_order,
                   any_value(n_state_pitches) as wt
            from lake.agg_pitcher_arsenal where pitcher in (select pitcher from p)
            group by 1,2,3,4,5
        ),
        mix as (
            select a.pitcher, a.stand, a.pitch_group, a.zone_region,
                   sum(a.p_mix * w.wt) / nullif(sum(w.wt), 0) as p_mix
            from lake.agg_pitcher_arsenal a
            join w on w.pitcher = a.pitcher and w.stand = a.stand
                  and w.balls = a.balls and w.strikes = a.strikes
                  and w.times_through_order = a.times_through_order
            where a.pitcher in (select pitcher from p)
            group by 1,2,3,4
        )
        select m.pitcher, m.stand, m.pitch_group, m.zone_region, m.p_mix,
               pc.p_miss_given_swing as p_whiff,
               pc.league_p_miss_given_swing as lg_whiff
        from mix m
        left join lake.agg_pitcher_contact pc
               on pc.pitcher = m.pitcher and pc.pitch_group = m.pitch_group
              and pc.zone_region = m.zone_region
    """, [game_pk])

    bat_cell = _rows(con, """
        select batter, pitch_group, zone_region,
               p_miss_given_swing as b_whiff,
               league_p_miss_given_swing as lg_whiff
        from lake.agg_batter_contact
        where batter in (select distinct batter from lake.agg_matchup_game_card
                         where game_pk = ?)
    """, [game_pk])

    # THE ZONE PICTURE. Two queries, one per side of it: the hitter's
    # 13-cell surface and the pitcher's per-pitch-type arrows. Both come
    # from the display-grid models, which partition the plate 13 ways
    # rather than the projection's 3 - see agg_batter_zone_cell's header
    # for why those grains must not be mixed. Nothing here feeds a
    # number on the outcome strip; it is the picture and the commentary
    # built from it.
    zone = _rows(con, """
        select z.batter, z.zone_cell, z.n_swings, z.has_read,
               z.share_of_pitches_seen, z.p_swing, z.p_miss_given_swing,
               z.xba_on_contact, z.p_barrel_given_swing,
               z.league_p_swing, z.league_p_miss_given_swing,
               z.league_xba_on_contact
        from lake.agg_batter_zone_cell z
        where z.batter in (select distinct batter from lake.agg_matchup_game_card
                           where game_pk = ?)
    """, [game_pk])

    # spin_rate (for the video's ball) arrived 2026-09-30; until the next
    # nightly rebuild adds the column, build without it rather than fail
    # the whole bundle and lose the night's cards.
    spin_col = "s.spin_rate" if "spin_rate" in {
        r["column_name"] for r in _rows(con, """
            select column_name from information_schema.columns
            where table_schema = 'lake' and table_name = 'agg_pitcher_zone_shape'""")}         else "null as spin_rate"
    # Each pitch's own release point (agg_pitcher_release, 2026-09-30).
    # Absent until the nightly rebuild first creates the table: then the
    # card falls back to the league point for the hand, as before.
    have_release = bool(_rows(con, """
        select 1 from information_schema.tables
        where table_schema = 'lake' and table_name = 'agg_pitcher_release'"""))
    release_cols = ("r.release_x_ft, r.release_z_ft" if have_release
                    else "null as release_x_ft, null as release_z_ft")
    release_join = ("left join lake.agg_pitcher_release r on r.pitcher = s.pitcher "
                    "and r.stand = s.stand and r.pitch_type = s.pitch_type"
                    if have_release else "")
    arrows = _rows(con, """
        select s.pitcher, s.stand, s.pitch_type, s.pitch_group, s.n_pitches,
               s.share_of_pitches, s.centre_norm_x, s.centre_norm_z,
               s.break_norm_x, s.break_norm_z, s.spread_norm_x, s.spread_norm_z,
               s.velo, s.p_in_zone, s.p_miss_given_swing,
               s.league_p_miss_given_swing, """ + spin_col + ", " + release_cols + """
        from lake.agg_pitcher_zone_shape s
        """ + release_join + """
        where s.pitcher in (select distinct pitcher from lake.agg_matchup_game_card
                            where game_pk = ?)
        order by s.pitcher, s.stand, s.n_pitches desc
    """, [game_pk])

    # Pitch-type display names, so the card can label an arrow "Sweeper"
    # rather than "ST". Read from the data rather than hardcoded: the
    # mapping is the source's own, and a type that appears without a name
    # here should show its code rather than be silently relabelled.
    pitch_names = {r["pitch_type"]: r["pitch_name"] for r in _rows(con, """
        select distinct pitch_type, pitch_name
        from di.stg_pitch
        where game_year = ? and pitch_type is not null and pitch_name is not null
    """, [season])}

    # WHO THIS GAME WILL NOT HAVE A CARD FOR, and why, recorded now while
    # the warehouse is open. Without this the watcher can only say "no
    # card" and guess at the cause - it guessed wrong on 2026-09-15,
    # blaming the roster snapshot for a reliever who was on it and simply
    # had 90 pitches against a 200-pitch bar. A projection is dropped for
    # exactly one reason once a player is rostered: too little evidence.
    uncovered = _rows(con, """
        with clubs as (
            select distinct batting_team_id as team_id
            from lake.agg_matchup_game_card where game_pk = ?
            union
            select distinct fielding_team_id
            from lake.agg_matchup_game_card where game_pk = ?
        ),
        rostered as (
            select r.player_id, r.player_name, r.role, r.team_id, r.last_appeared
            from lake.int_matchup_roster r
            join clubs c on c.team_id = r.team_id
        ),
        projected as (
            select distinct batter as player_id, 'batter' as role
            from lake.fct_matchup_projection
            union
            select distinct pitcher, 'pitcher' from lake.fct_matchup_projection
        )
        select r.player_id, r.player_name, r.role, r.team_id, r.last_appeared
        from rostered r
        left join projected p
               on p.player_id = r.player_id and p.role = r.role
        where p.player_id is null
        order by r.team_id, r.role, r.player_name
    """, [game_pk, game_pk])

    # Their pitch counts, which is the number that explains the exclusion.
    counts = {}
    if uncovered:
        ids = [r["player_id"] for r in uncovered]
        marks = ",".join("?" * len(ids))
        for role, column in (("batter", "batter"), ("pitcher", "pitcher")):
            for row in _rows(con, f"""
                select {column} as player_id, count(*) as pitches
                from di.stg_pitch
                where game_year = ? and {column} in ({marks})
                group by 1
            """, [season, *ids]):
                counts[(row["player_id"], role)] = int(row["pitches"])

    # LEVERAGE INDEX by starting state, the same table for every game, so
    # the watcher can choose high-leverage at-bats without the warehouse.
    # Best effort: before agg_leverage_index's first nightly build the
    # table does not exist, and every at-bat then reads as unknown.
    try:
        leverage = {
            "%s|%d|%d|%d|%d" % (r["half_inning"], r["inning_bucket"], r["outs"],
                                r["base_state"], r["score_diff"]): round(r["leverage_index"], 2)
            for r in _rows(con, """
                select half_inning, inning_bucket, outs, base_state, score_diff,
                       leverage_index
                from lake.agg_leverage_index""")}
    except Exception as exc:                              # noqa: BLE001
        print("[bundle] no leverage index: %s" % exc, flush=True)
        leverage = {}
    con.close()

    batters, pitchers, card_map = {}, {}, {}
    for c in cards:
        bl = bat_line.get(c["batter"], {})
        batters.setdefault(c["batter"], dict(
            id=c["batter"], name=c["batter_name"], stand=c["stand"],
            team=c["batting_team_id"], team_name=c["batting_team_name"],
            pitches=int(c["batter_pitches"]), pa=int(bl.get("pa", 0)),
            line={k: _pct(bl.get(k)) for k in OUTCOMES}))
        pl = pit_line.get(c["pitcher"], {})
        rl = roles.get(c["pitcher"], {})
        pitchers.setdefault(c["pitcher"], dict(
            id=c["pitcher"], name=c["pitcher_name"], throws=c["p_throws"],
            team=c["fielding_team_id"], team_name=c["fielding_team_name"],
            pitches=int(c["pitcher_pitches"]), bf=int(pl.get("pa", 0)),
            gs=int(rl.get("gs", 0)), g=int(rl.get("g", 0)),
            pen=int(rl.get("gs", 0)) == 0,
            line={k: _pct(pl.get(k)) for k in OUTCOMES}))
        card_map["%d_%d" % (c["batter"], c["pitcher"])] = dict(
            t={str(b["times_through_order"]): [_pct(b[_PROJ_COL[k]]) for k in OUTCOMES]
               for b in c["by_times_through"]},
            h2h=int(c["head_to_head_pa"]),
            ok=bool(c["has_sufficient_evidence"]))

    ars = defaultdict(list)
    for a in arsenal:
        ars["%d_%s" % (a["pitcher"], a["stand"])].append([
            a["pitch_group"], a["zone_region"], _pct(a["p_mix"]),
            _pct(a["p_whiff"]), _pct(a["lg_whiff"])])
    for key in ars:
        ars[key].sort(key=lambda x: -x[2])

    bcell = defaultdict(dict)
    for b in bat_cell:
        bcell[str(b["batter"])]["%s/%s" % (b["pitch_group"], b["zone_region"])] = \
            [_pct(b["b_whiff"]), _pct(b["lg_whiff"])]

    # The hitter's surface, keyed batter -> cell. The LEAGUE half of each
    # row is identical for every batter (it is the prior they all shrink
    # toward), so it is lifted out once instead of being repeated 13
    # times per player - the bundle is read back by a phone-side process
    # and there is no reason to ship the same thirteen numbers thirty
    # times over.
    zone_map: dict = defaultdict(dict)
    league_zone: dict = {}
    for z in zone:
        zone_map[str(z["batter"])][z["zone_cell"]] = dict(
            swings=int(z["n_swings"]),
            read=bool(z["has_read"]),
            seen=_pct(z["share_of_pitches_seen"]),
            swing=_pct(z["p_swing"]),
            whiff=_pct(z["p_miss_given_swing"]),
            xba=round(z["xba_on_contact"] or 0.0, 3),
            barrel=_pct(z["p_barrel_given_swing"]),
        )
        league_zone.setdefault(z["zone_cell"], dict(
            swing=_pct(z["league_p_swing"]),
            whiff=_pct(z["league_p_miss_given_swing"]),
            xba=round(z["league_xba_on_contact"] or 0.0, 3),
        ))

    # The arrows, keyed "<pitcher>_<batter stand>" to match how the
    # arsenal is already keyed. Geometry stays in the normalised zone
    # coordinates the models publish - the render scales them to pixels
    # and does no sign or frame arithmetic of its own, because
    # agg_pitcher_zone_shape has already put break_norm_x in the
    # catcher's frame (CLAUDE.md fact #21).
    arrow_map: dict = defaultdict(list)
    for a in arrows:
        arrow_map["%d_%s" % (a["pitcher"], a["stand"])].append(dict(
            type=a["pitch_type"],
            name=pitch_names.get(a["pitch_type"], a["pitch_type"]),
            group=a["pitch_group"],
            n=int(a["n_pitches"]),
            mix=_pct(a["share_of_pitches"]),
            cx=round(a["centre_norm_x"], 3),
            cz=round(a["centre_norm_z"], 3),
            bx=round(a["break_norm_x"], 3),
            bz=round(a["break_norm_z"], 3),
            sdx=round(a["spread_norm_x"] or 0.0, 3),
            sdz=round(a["spread_norm_z"] or 0.0, 3),
            velo=round(a["velo"] or 0.0, 1),
            spin=round(a.get("spin_rate") or 0),
            # Release point in feet, or None for the league point by hand.
            rx=round(a["release_x_ft"], 3) if a.get("release_x_ft") is not None else None,
            rz=round(a["release_z_ft"], 3) if a.get("release_z_ft") is not None else None,
            inzone=_pct(a["p_in_zone"]),
            # Nullable by design upstream: too few swings with this pitch
            # to support a rate. Stays null here rather than becoming a
            # zero, which would draw as "never missed".
            whiff=_pct(a["p_miss_given_swing"]) if a["p_miss_given_swing"] is not None else None,
            lg_whiff=_pct(a["league_p_miss_given_swing"])
            if a["league_p_miss_given_swing"] is not None else None,
        ))

    # Keyed by "<id>_<role>": a two-way player can be covered as one and
    # not the other, and the watcher asks about whichever he is doing now.
    coverage = {
        "%d_%s" % (r["player_id"], r["role"]): {
            "name": r["player_name"], "role": r["role"], "team": r["team_id"],
            "pitches": counts.get((r["player_id"], r["role"]), 0),
            # str(), not the date itself: this bundle is JSON, and the
            # whole point of it is that the watcher reads it back hours
            # later with nothing else loaded.
            "last_appeared": str(r["last_appeared"]) if r["last_appeared"] else None,
        }
        for r in uncovered
    }

    # The broadcast line beside each name (statline.py). Best effort: a
    # StatsAPI failure costs the tile, never the bundle.
    try:
        std = statline.fetch(list(batters) + list(pitchers), season)
    except Exception as exc:                              # noqa: BLE001
        print("[bundle] no season stat line: %s" % exc, flush=True)
        std = {}
    for pid, b in batters.items():
        b["std"] = statline.batting(std.get(pid, {}).get("hitting"))
    for pid, p in pitchers.items():
        p["std"] = statline.pitching(std.get(pid, {}).get("pitching"))

    out = dict(
        game_pk=game_pk, season=season,
        league={k: _pct(league.get(k)) for k in OUTCOMES},
        spread={k: round(spread[k], 2) for k in ["K", "BB", "GB", "AIR", "HIT", "HR"]},
        batters=batters, pitchers=pitchers, cards=card_map,
        arsenal=dict(ars), batcell=dict(bcell),
        zone=dict(zone_map), league_zone=league_zone, arrows=dict(arrow_map),
        uncovered=coverage, thresholds=_thresholds(), leverage=leverage)

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, separators=(",", ":")))
    return out
