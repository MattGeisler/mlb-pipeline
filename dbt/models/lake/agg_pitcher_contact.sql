{#
  Grain: one row per (pitcher, pitch_group, zone_region) - 9 cells per
  qualified pitcher, dense. The mirror of agg_batter_contact.

  WHAT THIS FIXES, and it was a real hole rather than a refinement.
  agg_pitcher_arsenal says what a pitcher throws and where. On its own
  that is the pitcher's entire contribution to the matchup - meaning two
  pitchers with the same pitch-group and zone mix produce identical
  projections however different their stuff is, because a 3x3 grid cannot
  tell 99 mph from 89.

  Measured on the build before this model existed: the correlation between
  a pitcher's projected strikeout rate and his actual one was 0.09, and
  the projected spread across pitchers was 0.52 percentage points against
  an actual 4.88. The batter side was working (r = 0.86). The pitcher side
  was inert, in a model whose entire subject is the interaction of the two.

  So the pitcher gets his own rates for what happens once the batter
  offers - whiff, foul, and the batted-ball mix he allows - and
  fct_matchup_projection combines both players' deviations from the league
  on the odds scale (matchup_odds_ratio_combine). Velocity, movement and
  deception are still not modelled explicitly; they reach the projection
  through their observed effect on these rates, which is as far as the
  fields currently extracted into stg_pitch allow. Explicit pitch-shape
  modelling from the release and trajectory fields is phase 5 of
  matchup-scorecard.md.

  p_swing_against is included because a pitcher genuinely moves it -
  deception and pitch shape change how often a batter offers at the same
  nominal location - and because leaving swing rate to the batter alone
  would put the whole burden of the interaction on contact quality.

  Contact-management is a weaker and noisier signal than whiff (the
  long-standing finding that pitchers control batted-ball outcomes much
  less than they control strikeouts), so the batted-ball mix here shrinks
  hard toward league and should be expected to contribute little. It is
  carried rather than assumed away, and the shrinkage strength is a
  phase-3 parameter like all the others.
#}

{{ config(materialized='table') }}

{% set k = var('matchup_pitcher_shrinkage_k') %}

with base as (
    -- Training period only. With no cutoff configured this is every row,
    -- which is the serving configuration.
    select * from {{ ref('int_matchup_pitch') }}
    where is_training
),

qualified as (
    select
        pitcher,
        any_value(pitcher_name) as pitcher_name,
        any_value(p_throws)     as p_throws
    from base
    group by pitcher
    having count(*) >= {{ var('matchup_min_pitcher_pitches') }}
),

zones as (
    select distinct pitch_group, zone_region
    from {{ ref('dim_matchup_cell') }}
),

-- The same league zone-level rates agg_batter_contact shrinks toward and
-- the projection divides out. Taken from the shared model rather than
-- re-aggregated, so both sides of the combination measure their deviation
-- against an identical number.
-- Only the _zone columns belong in this distinct. p_swing_marginal is
-- marginal over times-through-order but STILL carries a count dimension,
-- so selecting it here made this CTE 12 rows per cell instead of one, and
-- that fanned every downstream join out twelvefold - 65,556 rows in this
-- model instead of 5,463, a per-pitch distribution summing to 12 instead
-- of 1, and a count chain dividing by a negative number. Caught by the
-- sum-to-one and range tests, which is exactly the failure mode they
-- exist for; the model still built cleanly and looked plausible from the
-- row counts alone.
league as (
    select distinct
        pitch_group,
        zone_region,
        p_miss_given_swing_zone as p_miss,
        p_foul_given_swing_zone as p_foul
    from {{ ref('agg_league_pitch_rates') }}
),

-- The league swing rate at the zone grain this pitcher is estimated at.
league_swing_zone as (
    select
        pitch_group,
        zone_region,
        sum(case when swung then 1 else 0 end)::double / count(*) as p_swing
    from base
    group by 1, 2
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
        pitcher,
        pitch_group,
        zone_region,
        count(*)                                                   as n_pitches,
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
    q.pitcher,
    q.pitcher_name,
    q.p_throws,
    z.pitch_group,
    z.zone_region,

    coalesce(o.n_pitches, 0) as n_pitches,
    coalesce(o.n_swings, 0)  as n_swings,
    coalesce(o.n_bip, 0)     as n_balls_in_play,

    coalesce(o.n_swings, 0)::double / (coalesce(o.n_swings, 0) + {{ k }}) as swing_evidence_weight,

    {{ matchup_shrink('o.n_swings', 'o.n_pitches', 'lsz.p_swing', k) }} as p_swing_against,
    {{ matchup_shrink('o.n_miss', 'o.n_swings', 'l.p_miss', k) }}       as p_miss_given_swing,
    {{ matchup_shrink('o.n_foul', 'o.n_swings', 'l.p_foul', k) }}       as p_foul_given_swing,

    {{ matchup_shrink('o.n_ground', 'o.n_bip', 'lb.p_ground', k) }}     as p_ground_given_in_play,
    {{ matchup_shrink('o.n_air', 'o.n_bip', 'lb.p_air', k) }}           as p_air_given_in_play,
    {{ matchup_shrink('o.n_hit', 'o.n_bip', 'lb.p_hit', k) }}           as p_hit_given_in_play,
    {{ matchup_shrink('o.n_home_run', 'o.n_bip', 'lb.p_home_run', k) }} as p_home_run_given_in_play,

    -- The league rates these are deviations from, carried so the
    -- projection divides by exactly the number used as the prior.
    lsz.p_swing as league_p_swing,
    l.p_miss    as league_p_miss_given_swing,
    l.p_foul    as league_p_foul_given_swing,

    -- Precomputed odds ratios / rate ratios against the league rates above.
    -- The projection multiplies these instead of re-deriving them across
    -- 10.3 million rows - see matchup_odds_ratio for the measurement that
    -- motivated it. Same arithmetic, regrouped.
    {{ matchup_odds_ratio(matchup_shrink('o.n_swings', 'o.n_pitches', 'lsz.p_swing', k), 'lsz.p_swing') }} as odds_ratio_swing,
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
join league_swing_zone lsz on lsz.pitch_group = z.pitch_group and lsz.zone_region = z.zone_region
join league_bip lb on lb.pitch_group = z.pitch_group and lb.zone_region = z.zone_region
left join observed o
    on o.pitcher = q.pitcher
    and o.pitch_group = z.pitch_group
    and o.zone_region = z.zone_region
