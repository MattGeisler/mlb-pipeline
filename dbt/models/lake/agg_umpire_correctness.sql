{#
  Grain: one row per (game_year, location_basis, home_plate_umpire_id) -
  the umpire's own ball/strike accuracy record. This is the metric the
  whole project exists to compute; the team-level rollup is a secondary
  view of the same underlying calls.

  Partitioned on location_basis, never blended - CLAUDE.md fact #2: a
  front_plate-era accuracy rate and a mid_plate-era accuracy rate are not
  comparable numbers.

  we_impact_batting_total sums fct_called_pitch.we_impact_batting as-is
  (batting-team perspective, positive = this umpire's misses net helped the
  team at bat) - same null-preservation and we_graded_pitches denominator
  rationale as agg_team_correctness.
#}

select
    game_year,
    location_basis,
    home_plate_umpire_id,
    home_plate_umpire_name,
    count(*)                                                  as called_pitches,
    count(distinct game_pk)                                   as games_worked,
    sum(case when is_correct then 1 else 0 end)               as correct_calls,
    sum(case when miscall_type = 'ball_called_strike' then 1 else 0 end) as pitches_ball_called_strike,
    sum(case when miscall_type = 'strike_called_ball' then 1 else 0 end) as pitches_strike_called_ball,
    sum(case when is_correct then 1 else 0 end)::double / count(*) as accuracy_rate,
    sum(case when we_impact_batting is not null then 1 else 0 end) as we_graded_pitches,
    sum(we_impact_batting)                                    as we_impact_batting_total

from {{ ref('fct_called_pitch') }}
group by 1, 2, 3, 4
