{#
  Grain: one row per cell of dim_matchup_cell (pitch group x zone region x
  count x times-through-order). 324 rows, dense by construction.

  The league prior every player-level component shrinks toward, and the
  fallback every projection uses when a player has no estimate of their
  own. Because it is the bottom of the hierarchy it must be COMPLETE - a
  null here propagates into a null probability downstream and breaks the
  sum-to-one invariant rather than merely degrading an estimate. Hence the
  cross join onto the dense grid and the level-by-level fallback.

  Each ratio picks its own level independently, using its own denominator.
  That matters: a cell can hold thousands of pitches and only a handful of
  balls in play, and the right answer there is this cell's swing rate
  alongside the league's batted-ball mix, not a wholesale retreat to the
  coarser cell for both.

  The rates are conditional, in the order the pitch actually resolves:

      swing?  -> yes: miss / foul / in play -> ground, air, hit, home run
              -> no:  called strike / hit by pitch / ball

  Kept conditional rather than pre-multiplied into per-pitch marginals
  because the batter and the pitcher own different pieces of this chain.
  Whether a batter swings is the batter's; what the pitch is and where it
  goes is the pitcher's. The projection multiplies them together - see
  fct_matchup_projection.

  TIMES THROUGH THE ORDER is a cell dimension here, not a post-hoc
  adjustment, because it is measurably not one. League-wide in 2026,
  whiff-per-swing falls 23.6% -> 21.7% -> 21.0% across the three times
  through, and in-zone it falls 13.8% -> 11.7% -> 11.1%. That is the
  mechanism behind the 4.7pp strikeout-rate decline in
  matchup-scorecard.md section 4.5, and it is larger than the entire
  matchup effect the model exists to detect.
#}

{{ config(materialized='table') }}

{% set min_n = var('matchup_min_cell_pitches') %}

with base as (
    -- Training period only. With no cutoff configured this is every row,
    -- which is the serving configuration.
    select * from {{ ref('int_matchup_pitch') }}
    where is_training
),

-- Level 1: the full cell.
lvl1 as (
    select
        pitch_group, zone_region, balls, strikes, times_through_order,
        {{ matchup_event_tallies() }}
    from base
    group by 1, 2, 3, 4, 5
),

-- Level 2: marginal over times-through-order.
lvl2 as (
    select
        pitch_group, zone_region, balls, strikes,
        {{ matchup_event_tallies() }}
    from base
    group by 1, 2, 3, 4
),

-- Level 3: marginal over the count as well - what this pitch, in this
-- part of the zone, does in general.
lvl3 as (
    select
        pitch_group, zone_region,
        {{ matchup_event_tallies() }}
    from base
    group by 1, 2
),

-- Level 4: the league. Never null, so the fallback always terminates.
lvl4 as (
    select {{ matchup_event_tallies() }}
    from base
)

select
    c.pitch_group,
    c.zone_region,
    c.balls,
    c.strikes,
    c.times_through_order,

    -- Evidence behind this cell, carried so downstream consumers and the
    -- site can tell a well-observed cell from a backfilled one.
    coalesce(l1.n_pitches, 0)  as n_pitches,
    coalesce(l1.n_swings, 0)   as n_swings,
    coalesce(l1.n_in_play, 0)  as n_in_play,

    -- P(swing)
    {{ matchup_hierarchical_rate('n_swings', 'n_pitches', min_n) }} as p_swing,

    -- Given a take: called strike, hit by pitch, and the remainder is a ball.
    {{ matchup_hierarchical_rate('n_take_called_strike', 'n_takes', min_n) }} as p_called_strike_given_take,
    {{ matchup_hierarchical_rate('n_take_hit_by_pitch', 'n_takes', min_n) }}  as p_hit_by_pitch_given_take,

    -- Given a swing: miss, foul, and the remainder is a ball in play.
    {{ matchup_hierarchical_rate('n_swing_miss', 'n_swings', min_n) }} as p_miss_given_swing,
    {{ matchup_hierarchical_rate('n_swing_foul', 'n_swings', min_n) }} as p_foul_given_swing,

    -- Given a ball in play: the four batted-ball classes.
    {{ matchup_hierarchical_rate('n_bip_ground', 'n_bip_classified', min_n) }}   as p_ground_given_in_play,
    {{ matchup_hierarchical_rate('n_bip_air', 'n_bip_classified', min_n) }}      as p_air_given_in_play,
    {{ matchup_hierarchical_rate('n_bip_hit', 'n_bip_classified', min_n) }}      as p_hit_given_in_play,
    {{ matchup_hierarchical_rate('n_bip_home_run', 'n_bip_classified', min_n) }} as p_home_run_given_in_play,

    -- The same rates marginalised over times-through-order. These are what
    -- the player-level components shrink toward, and what
    -- matchup_odds_ratio_adjust divides out when transferring the league's
    -- TTO effect onto a player's own rate - a player estimated without a
    -- TTO dimension is estimated against this, so this is the baseline
    -- their deviation is measured from. Carried here rather than computed
    -- in three downstream models so the numerator and denominator of that
    -- ratio can never come from different definitions.
    {% set marginal = ['l2', 'l3', 'l4'] %}
    {{ matchup_hierarchical_rate('n_swings', 'n_pitches', min_n, marginal) }} as p_swing_marginal,
    {{ matchup_hierarchical_rate('n_swing_miss', 'n_swings', min_n, marginal) }} as p_miss_given_swing_marginal,
    {{ matchup_hierarchical_rate('n_swing_foul', 'n_swings', min_n, marginal) }} as p_foul_given_swing_marginal,

    -- And marginalised over the count as well, i.e. this pitch type in
    -- this zone overall. agg_batter_contact estimates its rates at that
    -- grain (a batter has nowhere near enough swings to estimate whiff
    -- rate per count per time through), so this is the divisor when its
    -- deviation is transferred onto the count- and TTO-specific rate above.
    {% set zone_marginal = ['l3', 'l4'] %}
    {{ matchup_hierarchical_rate('n_swing_miss', 'n_swings', min_n, zone_marginal) }} as p_miss_given_swing_zone,
    {{ matchup_hierarchical_rate('n_swing_foul', 'n_swings', min_n, zone_marginal) }} as p_foul_given_swing_zone,

    -- Batted-ball mix at the same zone grain. Both the batter's and the
    -- pitcher's batted-ball mixes are estimated per pitch type and zone,
    -- so this is the league term their Log5 combination divides out.
    {{ matchup_hierarchical_rate('n_bip_ground', 'n_bip_classified', min_n, zone_marginal) }}   as p_ground_given_in_play_zone,
    {{ matchup_hierarchical_rate('n_bip_air', 'n_bip_classified', min_n, zone_marginal) }}      as p_air_given_in_play_zone,
    {{ matchup_hierarchical_rate('n_bip_hit', 'n_bip_classified', min_n, zone_marginal) }}      as p_hit_given_in_play_zone,
    {{ matchup_hierarchical_rate('n_bip_home_run', 'n_bip_classified', min_n, zone_marginal) }} as p_home_run_given_in_play_zone

from {{ ref('dim_matchup_cell') }} c
left join lvl1 l1
    on l1.pitch_group = c.pitch_group
    and l1.zone_region = c.zone_region
    and l1.balls = c.balls
    and l1.strikes = c.strikes
    and l1.times_through_order = c.times_through_order
left join lvl2 l2
    on l2.pitch_group = c.pitch_group
    and l2.zone_region = c.zone_region
    and l2.balls = c.balls
    and l2.strikes = c.strikes
left join lvl3 l3
    on l3.pitch_group = c.pitch_group
    and l3.zone_region = c.zone_region
cross join lvl4 l4
