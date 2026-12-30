{#
  Grain: one row per (team, player, role) - who has recently appeared for
  each club, as a stand-in for the active roster.

  Derived from appearances rather than from StatsAPI's roster endpoint,
  which this pipeline does not ingest. That is a deliberate trade: it costs
  one join against data already in the warehouse instead of a new source,
  and the approximation is good enough for its purpose, which is deciding
  which matchups are worth precomputing.

  Where it is wrong, and in which direction:

  - A player injured or optioned in the last fortnight still appears here.
    Harmless - it produces a projection nobody reads.
  - A call-up who has not yet debuted for this club is missing. This is the
    real gap, and it is small in practice: such a player almost never
    clears var('matchup_min_batter_pitches'), so the card would read
    "insufficient sample" even if he were listed.

  Measured on a 14-day window: 15.1 batters and 16.4 pitchers per club.
  A 30-day window gives 16.6 and 19.3 - more complete, more stale. Fourteen
  days is roughly a roster cycle.

  Scoped to the modelled season so a window spanning the offseason cannot
  drag last year's roster into this year's card.
#}

{{ config(materialized='table') }}

with latest as (
    select max(official_date) as as_of
    from {{ ref('fct_plate_appearance') }}
    where game_year = {{ var('matchup_season') }}
),

recent as (
    select pa.*
    from {{ ref('fct_plate_appearance') }} pa
    cross join latest l
    where pa.game_year = {{ var('matchup_season') }}
        and pa.official_date >= l.as_of - interval '{{ var('matchup_roster_window_days') }} days'
),

appearances as (
    select
        team_batting_id as team_id,
        batter          as player_id,
        any_value(batter_name) as player_name,
        'batter'        as role,
        count(*)        as plate_appearances,
        max(official_date) as last_appeared
    from recent
    group by 1, 2

    union all

    select
        team_fielding_id,
        pitcher,
        any_value(pitcher_name),
        'pitcher',
        count(*),
        max(official_date)
    from recent
    group by 1, 2
)

select
    a.*,
    l.as_of
from appearances a
cross join latest l
