{#
  The verdict. One row per scored slice, comparing the model against the
  three baselines on proper scoring rules over the held-out plate
  appearances in fct_matchup_score.

  Slices: 'overall', one per outcome class, and one per time through the
  order. The per-class rows are where a bias shows up as something other
  than a number getting slightly worse - matchup-scorecard.md section 4.4
  expects any real effect to be concentrated in strikeouts and walks and
  to be roughly nil on home runs, and the per-class breakdown is what
  makes that checkable rather than assumed.

  HOW TO READ IT. log_loss_model against log_loss_b2 is the whole
  question. B2 blends the two players' season rates and knows nothing
  about the interaction between them, so:

    - model beats B2  ->  the interaction carries information, and the
                          premise of the product is supported
    - model ties B2   ->  the components are reproducing the two season
                          lines and nothing more
    - model loses     ->  the extra machinery is costing accuracy, and the
                          honest response is to publish that finding
                          rather than ship the projections anyway

  improvement_vs_b2_pct is that comparison as a percentage reduction in
  log loss. matchup-scorecard.md section 4.4 sets the honest expectation
  at low single digits; anything dramatic should be treated as a bug until
  proven otherwise, because an effect that large would have been found by
  someone else long ago.

  A POINT ESTIMATE IS NOT A RESULT, which is why paired_se and the
  confidence interval are here. The comparison is paired - the same plate
  appearance is scored by both the model and B2 - so the right standard
  error is of the per-PA DIFFERENCE, not of either mean separately. That
  is a far tighter test than comparing two independent means, and it is
  what section 4.5 asks for. If the interval straddles zero, the result is
  "no detectable difference on this sample", whatever the point estimate
  says.

  Empty by default: fct_matchup_score is empty unless a backtest cutoff is
  configured. See that model's header.
#}

{{ config(materialized='table') }}

{% set classes = ['K', 'BB', 'GB', 'AIR', 'HIT', 'HR', 'HBP'] %}

with scored as (
    select * from {{ ref('fct_matchup_score') }}
),

sliced as (
    select 'overall' as slice_type, 'all' as slice_value, * from scored
    union all
    select 'outcome_class', scored_class, * from scored
    union all
    select 'times_through_order', times_through_order::varchar, * from scored
),

aggregated as (
    select
        slice_type,
        slice_value,
        count(*) as n_plate_appearances,

        {% for source in ['p', 'b0', 'b1', 'b2'] %}
        avg(-ln(p_actual_{{ source }})) as log_loss_{{ 'model' if source == 'p' else source }},
        avg(brier_{{ source }})         as brier_{{ 'model' if source == 'p' else source }},
        {% endfor %}

        -- Paired difference, per plate appearance: how much better (positive)
        -- or worse (negative) the model did than B2 on this exact PA.
        avg(-ln(p_actual_b2) - -ln(p_actual_p))    as mean_paired_gain_vs_b2,
        stddev(-ln(p_actual_b2) - -ln(p_actual_p)) as sd_paired_gain_vs_b2
    from sliced
    group by 1, 2
)

select
    slice_type,
    slice_value,
    n_plate_appearances,

    log_loss_model,
    log_loss_b0,
    log_loss_b1,
    log_loss_b2,

    brier_model,
    brier_b0,
    brier_b1,
    brier_b2,

    mean_paired_gain_vs_b2,

    -- Standard error of the paired difference, and the 95% interval around
    -- it. Normal approximation, which is fine at these counts (tens of
    -- thousands of plate appearances even in the thinner slices).
    sd_paired_gain_vs_b2 / sqrt(n_plate_appearances)        as paired_se,
    mean_paired_gain_vs_b2
        - 1.96 * sd_paired_gain_vs_b2 / sqrt(n_plate_appearances) as gain_ci_low,
    mean_paired_gain_vs_b2
        + 1.96 * sd_paired_gain_vs_b2 / sqrt(n_plate_appearances) as gain_ci_high,

    100.0 * mean_paired_gain_vs_b2 / nullif(log_loss_b2, 0)  as improvement_vs_b2_pct,

    -- The single field to read first. "better"/"worse" only when the
    -- confidence interval excludes zero - a point estimate on the right
    -- side of zero with an interval straddling it is not a finding.
    case
        when mean_paired_gain_vs_b2
             - 1.96 * sd_paired_gain_vs_b2 / sqrt(n_plate_appearances) > 0 then 'better than B2'
        when mean_paired_gain_vs_b2
             + 1.96 * sd_paired_gain_vs_b2 / sqrt(n_plate_appearances) < 0 then 'worse than B2'
        else 'no detectable difference'
    end as verdict_vs_b2

from aggregated
