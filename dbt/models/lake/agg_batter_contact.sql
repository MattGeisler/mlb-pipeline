{#
  Grain: one row per (batter, pitch_group, zone_region) - 9 cells per
  qualified batter, dense.

  What happens once the batter has decided to swing: does he miss, foul it
  off, or put it in play, and when he puts it in play, what kind of batted
  ball is it? agg_batter_swing_profile answers whether he swings; this
  answers what the swing produces. Together they are the batter half of
  the convolution.

  COARSER THAN THE SWING PROFILE, on purpose. Swing decision is estimated
  per count because it is strongly count-dependent and a batter has enough
  pitches to support it. Contact is estimated only per pitch type and zone,
  because conditioning on a swing throws away half the sample before the
  count is even considered - a regular has a few thousand swings, which is
  108 count cells' worth of nothing. The count and times-through-order
  dependence of whiff rate is real and is carried by the LEAGUE rates
  instead, transferred onto this estimate on the odds scale at projection
  time (see matchup_odds_ratio_adjust). Identity from the player, effect
  from the league.

  The four batted-ball classes shrink against a shared denominator toward
  a prior that itself sums to one, so they sum to one by construction:
  (sum of class counts + k * 1) / (classified balls in play + k). That is
  only true because the denominator is n_bip_classified rather than
  n_in_play - see the tally macro. The sum-to-one dbt test on this model
  is a regression guard on exactly that.

  Batted-ball mix carries no count or times-through-order adjustment.
  Measured, the TTO effect on batted-ball outcomes is small (hit rate
  18.0% -> 19.6% across the three times through, home run rate 3.2% ->
  3.3%) next to its effect on whiff rate, and most of what it does move
  arrives through the pitcher's arsenal shifting instead - which
  agg_pitcher_arsenal does model per time through. Left as a known,
  documented simplification rather than a silent one.
#}

{{ config(materialized='table') }}

{% set k = var('matchup_batter_shrinkage_k') %}

with base as (
    -- Training period only. With no cutoff configured this is every row,
    -- which is the serving configuration.
    select * from {{ ref('int_matchup_pitch') }}
    where is_training
),

qualified as (
    select
        batter,
        any_value(batter_name) as batter_name,
        any_value(stand)       as stand
    from base
    group by batter
    having count(*) >= {{ var('matchup_min_batter_pitches') }}
),

zones as (
    select distinct pitch_group, zone_region
    from {{ ref('dim_matchup_cell') }}
),

-- The league prior at this grain. Taken from the zone-marginal columns of
-- the league model for miss and foul so the divisor used at projection
-- time is the identical number; batted-ball mix is aggregated here since
-- it needs no separate marginal.
league as (
    select distinct
        pitch_group,
        zone_region,
        p_miss_given_swing_zone as p_miss,
        p_foul_given_swing_zone as p_foul
    from {{ ref('agg_league_pitch_rates') }}
),

league_bip as (
    select
        pitch_group,
        zone_region,
        sum(case when bip_class = 'GB' then 1 else 0 end)::double
            / nullif(sum(case when bip_class is not null then 1 else 0 end), 0) as p_ground,
        sum(case when bip_class = 'AIR' then 1 else 0 end)::double
            / nullif(sum(case when bip_class is not null then 1 else 0 end), 0) as p_air,
        sum(case when bip_class = 'HIT' then 1 else 0 end)::double
            / nullif(sum(case when bip_class is not null then 1 else 0 end), 0) as p_hit,
        sum(case when bip_class = 'HR' then 1 else 0 end)::double
            / nullif(sum(case when bip_class is not null then 1 else 0 end), 0) as p_home_run
    from base
    group by 1, 2
),

observed as (
    select
        batter,
        pitch_group,
        zone_region,
        sum(case when swung then 1 else 0 end)                     as n_swings,
        sum(case when swung and swinging_strike then 1 else 0 end) as n_miss,
        sum(case when swung and fouled then 1 else 0 end)          as n_foul,
        sum(case when bip_class is not null then 1 else 0 end)     as n_bip,
        sum(case when bip_class = 'GB' then 1 else 0 end)          as n_ground,
        sum(case when bip_class = 'AIR' then 1 else 0 end)         as n_air,
        sum(case when bip_class = 'HIT' then 1 else 0 end)         as n_hit,
        sum(case when bip_class = 'HR' then 1 else 0 end)          as n_home_run
    from base
    group by 1, 2, 3
)

select
    q.batter,
    q.batter_name,
    q.stand,
    z.pitch_group,
    z.zone_region,

    coalesce(o.n_swings, 0) as n_swings,
    coalesce(o.n_bip, 0)    as n_balls_in_play,

    coalesce(o.n_swings, 0)::double / (coalesce(o.n_swings, 0) + {{ k }}) as swing_evidence_weight,
    coalesce(o.n_bip, 0)::double / (coalesce(o.n_bip, 0) + {{ k }})       as contact_evidence_weight,

    {{ matchup_shrink('o.n_miss', 'o.n_swings', 'l.p_miss', k) }} as p_miss_given_swing,
    {{ matchup_shrink('o.n_foul', 'o.n_swings', 'l.p_foul', k) }} as p_foul_given_swing,

    {{ matchup_shrink('o.n_ground', 'o.n_bip', 'lb.p_ground', k) }}     as p_ground_given_in_play,
    {{ matchup_shrink('o.n_air', 'o.n_bip', 'lb.p_air', k) }}           as p_air_given_in_play,
    {{ matchup_shrink('o.n_hit', 'o.n_bip', 'lb.p_hit', k) }}           as p_hit_given_in_play,
    {{ matchup_shrink('o.n_home_run', 'o.n_bip', 'lb.p_home_run', k) }} as p_home_run_given_in_play,

    -- The league rates this batter's estimate is a deviation from. Carried
    -- so the projection divides by exactly the number that was used as the
    -- prior, rather than re-deriving it and risking a mismatch.
    l.p_miss as league_p_miss_given_swing,
    l.p_foul as league_p_foul_given_swing,

    -- Precomputed odds ratios / rate ratios against the league rates above.
    -- The projection multiplies these instead of re-deriving them across
    -- 10.3 million rows - see matchup_odds_ratio for the measurement that
    -- motivated it. Same arithmetic, regrouped.
    {{ matchup_odds_ratio(matchup_shrink('o.n_miss', 'o.n_swings', 'l.p_miss', k), 'l.p_miss') }} as odds_ratio_miss,
    {{ matchup_odds_ratio(matchup_shrink('o.n_foul', 'o.n_swings', 'l.p_foul', k), 'l.p_foul') }} as odds_ratio_foul,
    {% for cls, prior in [('ground', 'lb.p_ground'), ('air', 'lb.p_air'),
                          ('hit', 'lb.p_hit'), ('home_run', 'lb.p_home_run')] %}
    ({{ matchup_shrink('o.n_' ~ cls, 'o.n_bip', prior, k) }}) / nullif({{ prior }}, 0) as rate_ratio_{{ cls }}
    {%- if not loop.last %},{% endif %}
    {% endfor %}

from qualified q
cross join zones z
join league l on l.pitch_group = z.pitch_group and l.zone_region = z.zone_region
join league_bip lb on lb.pitch_group = z.pitch_group and lb.zone_region = z.zone_region
left join observed o
    on o.batter = q.batter
    and o.pitch_group = z.pitch_group
    and o.zone_region = z.zone_region
