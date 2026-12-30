{#
  Grain: one row per (game_pk, batter, pitcher) the model should precompute
  a projection for - every plausible matchup in every upcoming game.

  THE POINT OF THIS MODEL is that a pregame scorecard does not need the
  lineup. Lineups only post once a game reaches Pre-Game, which is far too
  late to be the trigger for building anything. Projecting the full cross
  product of both clubs' recent rosters instead means the work is done days
  ahead, and the lineup - or the reader picking a probable starter - is
  applied afterwards as a filter on results that already exist.

  About 495 pairs per game across both directions, so roughly 7,000 a day
  at a typical 15-game slate. Against the 95,000 projections the season
  backtest already computes, this is nothing.

  Both directions are generated: this club's batters against that club's
  pitchers, and the reverse. Which of the two a reader wants depends on
  which side they follow, and agg_matchup_card already carries that as
  `side`.

  Regular-season and postseason games (F/D/L/W) that have not finished.
  Postseason was added 2026-09-29: with 'R' only, the Wild Card opener
  had no cards at all. The components still TRAIN on 'R' only (see
  int_matchup_pitch); this is only which games get a projection. A
  Division Series game whose clubs are not yet decided has no team ids,
  joins no roster and simply produces no pairs until they are. A game already Final
  has its real matchups in fct_plate_appearance and needs no projection.
#}

{{ config(materialized='table') }}

with as_of as (
    select max(as_of) as as_of from {{ ref('int_matchup_roster') }}
),

upcoming as (
    select
        g.game_pk,
        g.official_date,
        g.game_date,
        g.home_team_id,
        g.away_team_id,
        g.status
    from {{ ref('stg_game') }} g
    cross join as_of a
    where g.game_type in ('R', 'F', 'D', 'L', 'W')
        and g.official_date >= a.as_of
        and g.official_date <= a.as_of + interval '{{ var('matchup_schedule_lookahead_days') }} days'
        -- A finished game is history, not a forecast.
        and g.status not in ('Final', 'Completed Early')
        and g.status not like 'Cancelled%'
),

roster as (
    select * from {{ ref('int_matchup_roster') }}
),

pairs as (
    -- Away club batting against home club pitching.
    select
        u.game_pk, u.official_date, u.game_date, u.status,
        u.home_team_id, u.away_team_id,
        b.player_id as batter,
        p.player_id as pitcher,
        b.team_id   as batting_team_id,
        p.team_id   as fielding_team_id
    from upcoming u
    join roster b on b.team_id = u.away_team_id and b.role = 'batter'
    join roster p on p.team_id = u.home_team_id and p.role = 'pitcher'

    union all

    -- Home club batting against away club pitching.
    select
        u.game_pk, u.official_date, u.game_date, u.status,
        u.home_team_id, u.away_team_id,
        b.player_id, p.player_id, b.team_id, p.team_id
    from upcoming u
    join roster b on b.team_id = u.home_team_id and b.role = 'batter'
    join roster p on p.team_id = u.away_team_id and p.role = 'pitcher'
)

select * from pairs
