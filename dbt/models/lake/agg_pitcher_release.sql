{#
  Grain: one row per (pitcher, batter side, pitch type) - where he lets
  that pitch go. For the card video's pitch paths only (video.py via the
  bundle); no model component reads it.

  WHY ITS OWN MODEL, NOT TWO stg_pitch COLUMNS. x0/z0 sit in the Savant
  blob beside everything stg_pitch extracts, but stg_pitch's ~60
  json_extracts already make its full refresh the warehouse's memory
  ceiling (CLAUDE.md, "stg_pitch is a TABLE now"), and adding columns there
  "gets worse, not better". This reads only the five fields it needs, for
  one season, and joins to int_matchup_pitch for every filter the card's
  other pitch models use. Measured read-only on burrow 2026-09-30: 22s,
  2.3 GB peak at 2 threads / 4GB.

  x0/z0 are Statcast's position at y = 50 ft, the standard stand-in for
  release; x0 is in the SAME frame as plate_x (catcher's view, a
  right-hander on the third-base side) - verified, see zoneplot.RELEASE_FT.

  Before this, every right-hander was drawn from one league-average point
  (x0 -1.71, z0 5.62) and every left-hander from its mirror. That was a
  foot wide of Sonny Gray (-0.55) and four feet above Tyler Rogers' submarine
  slot (z0 1.66).

  A full aggregate: rebuilt nightly, never on the in-window tick
  (orchestration MATCHUP_FULL_AGGREGATE_MODELS).
#}

{{ config(materialized='table') }}

with release as (
    select
        p.game_pk,
        (p.pitch ->> '$.ab_number')::bigint    as at_bat_number,
        (p.pitch ->> '$.pitch_number')::bigint as pitch_number,
        (p.pitch ->> '$.x0')::double           as x0,
        (p.pitch ->> '$.z0')::double           as z0
    from {{ source('ods', 'savant_gf_pitch') }} as p
    where (p.pitch ->> '$.year')::bigint = {{ var('matchup_season') }}
        and (p.pitch ->> '$.pitch_number') is not null
)

select
    m.pitcher,
    m.stand,
    m.pitch_type,
    count(*)              as n_pitches,
    avg(r.x0)             as release_x_ft,
    avg(r.z0)             as release_z_ft
from {{ ref('int_matchup_pitch') }} as m
join release as r using (game_pk, at_bat_number, pitch_number)
where m.is_training
    and m.game_year = {{ var('matchup_season') }}
    and r.x0 is not null
    and r.z0 is not null
group by 1, 2, 3
