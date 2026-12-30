{#
  Aggregation shouldn't lose or duplicate rows: sum(called_pitches) across
  every (game_year, location_basis, team_fielding_id) group must equal the
  total row count in fct_called_pitch.
#}
select
    (select sum(called_pitches) from {{ ref('agg_team_correctness') }}) as agg_total,
    (select count(*) from {{ ref('fct_called_pitch') }}) as fact_total
where agg_total != fact_total
