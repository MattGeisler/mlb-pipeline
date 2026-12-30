{#
  The phase-2 gate from matchup-scorecard.md section 6, as a standing test
  rather than a one-off check: weighted by the plate appearances that
  actually occurred, the projected outcome mix must reproduce the observed
  one.

  PA-WEIGHTED, and that matters. An unweighted average over matchup rows
  answers a different question - it treats a pair that met once and a pair
  that met twenty times as equal evidence, and it silently overweights
  thin, heavily-shrunk matchups. The prototype's reported 1.8pp strikeout
  overshoot was computed that way. Weighted by real plate appearances,
  this build sits within half a point on every class.

  Measured on the 2026 build, projected against actual:

      K    21.23 / 21.71      AIR  24.77 / 24.62
      BB    8.42 /  8.29      HIT  19.07 / 18.88
      GB   22.28 / 21.92      HR    3.15 /  3.24

  Tolerance is 1.5 percentage points per class - loose enough not to fire
  on ordinary season-to-season drift, tight enough to catch a component
  that has stopped normalising. WARN, not error: this is a model-quality
  gate, and a real calibration drift should be investigated and published
  (matchup-scorecard.md section 4.3 treats a negative finding as a
  legitimate result), not used to block a build.

  Hit-by-pitch is excluded from the comparison because the actual side's
  residual class carries a further ~0.3% of plate appearances the model
  does not represent at all - catcher interference, and at-bats ended by a
  runner being retired mid-PA. Comparing a modelled HBP against that mixed
  bucket would fail for a reason that is documented rather than wrong.
#}

{{ config(severity='warn') }}

{% set tolerance_pct = 1.5 %}

with actual as (
    select
        batter,
        pitcher,
        times_through_order,
        count(*)                                             as n_pa,
        count(*) filter (where outcome_class = 'K')          as a_strikeout,
        count(*) filter (where outcome_class = 'BB')         as a_walk,
        count(*) filter (where outcome_class = 'GB')         as a_ground_out,
        count(*) filter (where outcome_class = 'AIR')        as a_air_out,
        count(*) filter (where outcome_class = 'HIT')        as a_hit,
        count(*) filter (where outcome_class = 'HR')         as a_home_run
    from {{ ref('fct_plate_appearance') }}
    where game_year = {{ var('matchup_season') }}
        and is_vs_starter
    group by 1, 2, 3
),

joined as (
    select a.*, p.* exclude (batter, pitcher, times_through_order)
    from actual a
    join {{ ref('fct_matchup_projection') }} p
        on p.batter = a.batter
        and p.pitcher = a.pitcher
        and p.times_through_order = a.times_through_order
),

compared as (
    {% for outcome in ['strikeout', 'walk', 'ground_out', 'air_out', 'hit', 'home_run'] %}
    select
        '{{ outcome }}'                                                  as outcome_class,
        round(100.0 * sum(n_pa * p_{{ outcome }}) / sum(n_pa), 3)         as projected_pct,
        round(100.0 * sum(a_{{ outcome }}) / sum(n_pa), 3)                as actual_pct,
        sum(n_pa)                                                        as n_pa
    from joined
    {% if not loop.last %}union all{% endif %}
    {% endfor %}
)

select *, abs(projected_pct - actual_pct) as gap_pct
from compared
where abs(projected_pct - actual_pct) > {{ tolerance_pct }}
