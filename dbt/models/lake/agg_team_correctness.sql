{#
  Grain: one row per (game_year, location_basis, team_fielding_id) - the
  pitching team's exposure to ball/strike calls. Grouped by team_fielding
  rather than team_batting since strike-stealing/framing is conventionally
  attributed to the pitching/catching side.

  Partitioned on location_basis, never blended - CLAUDE.md fact #2: a
  front_plate-era accuracy rate and a mid_plate-era accuracy rate are not
  comparable numbers.

  we_impact_batting_total sums fct_called_pitch.we_impact_batting as-is
  (batting-team perspective, positive = helped the team at bat) rather than
  flipping the sign to a "cost to this fielding team" framing - that framing
  decision belongs to whatever reads this (the site labels/colors it), not
  the model. Left as a plain sum (not coalesced to 0) so a group with zero
  graded pitches reads as null - "not computed" - same rule as the source
  column. we_graded_pitches is the denominator: how many of this group's
  called_pitches actually got a we_impact_batting value (excludes PA-ending
  miscalls and thin dim_win_expectancy cells), since it's always << called_pitches
  and a raw average would otherwise look artificially small.
#}

select
    f.game_year,
    f.location_basis,
    f.team_fielding_id,
    t.team_name,
    count(*)                                                  as called_pitches,
    sum(case when f.is_correct then 1 else 0 end)             as correct_calls,
    sum(case when f.miscall_type = 'ball_called_strike' then 1 else 0 end) as pitches_ball_called_strike,
    sum(case when f.miscall_type = 'strike_called_ball' then 1 else 0 end) as pitches_strike_called_ball,
    sum(case when f.is_correct then 1 else 0 end)::double / count(*) as accuracy_rate,
    sum(case when f.we_impact_batting is not null then 1 else 0 end) as we_graded_pitches,
    sum(f.we_impact_batting)                                  as we_impact_batting_total

from {{ ref('fct_called_pitch') }} f
left join {{ ref('stg_team') }} t on t.team_id = f.team_fielding_id
group by 1, 2, 3, 4
