{#
  Same reconciliation as assert_agg_team_correctness_reconciles, for the
  umpire rollup: sum(called_pitches) must equal fct_called_pitch's total
  row count.
#}
select
    (select sum(called_pitches) from {{ ref('agg_umpire_correctness') }}) as agg_total,
    (select count(*) from {{ ref('fct_called_pitch') }}) as fact_total
where agg_total != fact_total
