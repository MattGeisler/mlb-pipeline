{#
  Grain: one row per (batter, pitch_group, zone_region, balls, strikes) -
  108 cells per qualified batter, dense.

  The batter half of the matchup: given a pitch of this type, in this part
  of the zone, on this count, how often does this batter offer at it? This
  is the surface that gets convolved against a pitcher's arsenal, and the
  convolution IS the matchup (matchup-scorecard.md section 3.1) - it never
  needs the two players to have faced each other, which is the entire
  point, because they mostly have not (median head-to-head sample: 2 plate
  appearances).

  NO TIMES-THROUGH-ORDER DIMENSION HERE, deliberately. A batter averages
  roughly 8 pitches per (cell, time through) against a shrinkage strength
  of 150, so a per-batter TTO estimate would be the prior wearing the
  batter's name and the effect - which is real and large league-wide -
  would vanish. The league's TTO effect is transferred onto this estimate
  at projection time instead, on the odds scale. See
  matchup_odds_ratio_adjust.

  SHRINKAGE HIERARCHY, the one matchup-scorecard.md section 3.5 specifies:

      this cell  ->  this batter, this pitch type and zone  ->  league

  A batter with 12 pitches on 3-2 against breaking balls in the shadow
  zone does not get a 12-pitch estimate. They get their own well-observed
  behaviour against breaking balls in the shadow zone, tilted by what the
  league does on 3-2 versus overall, and then moved off that by whatever
  their 12 pitches actually support. Both stages are empirical Bayes, not
  a threshold switch, so the estimate moves smoothly as evidence arrives.

  Dense over the full grid (cross join onto the cell spine, unobserved
  cells carrying the prior) for the reason dim_matchup_cell's header
  gives: built from observed rows alone, this silently stops summing to
  one downstream.
#}

{{ config(materialized='table') }}

{% set k = var('matchup_batter_shrinkage_k') %}

with base as (
    -- Training period only. With no cutoff configured this is every row,
    -- which is the serving configuration.
    select * from {{ ref('int_matchup_pitch') }}
    where is_training
),

-- Batters with enough evidence to be worth estimating at all. Below this
-- the model has nothing to say that the league prior does not already
-- say, and the site must show "insufficient sample" rather than dress the
-- prior up as a projection.
qualified as (
    select
        batter,
        any_value(batter_name) as batter_name,
        any_value(stand)       as stand,
        count(*)               as batter_pitches
    from base
    group by batter
    having count(*) >= {{ var('matchup_min_batter_pitches') }}
),

-- The cell spine, without times-through-order.
cells as (
    select distinct pitch_group, zone_region, balls, strikes
    from {{ ref('dim_matchup_cell') }}
),

-- League behaviour by pitch type and zone, marginal over count. The top
-- of the hierarchy.
league_zone as (
    select
        pitch_group,
        zone_region,
        {{ matchup_event_tallies() }}
    from base
    group by 1, 2
),

-- League behaviour in the full cell, marginal over times through the
-- order - already computed and already dense.
league_cell as (
    select distinct
        pitch_group,
        zone_region,
        balls,
        strikes,
        p_swing_marginal
    from {{ ref('agg_league_pitch_rates') }}
),

-- Stage 1: this batter against this pitch type in this zone, shrunk
-- toward the league. Well observed - a regular has hundreds of pitches in
-- the fastball/in-zone cell - so this barely moves for a regular and
-- moves a lot for a September call-up, which is the intent.
batter_zone as (
    select
        b.batter,
        z.pitch_group,
        z.zone_region,
        coalesce(o.n_pitches, 0) as n_pitches,
        coalesce(o.n_swings, 0)  as n_swings,
        lz.n_swings::double / lz.n_pitches as league_p_swing,
        {{ matchup_shrink('o.n_swings', 'o.n_pitches',
                          'lz.n_swings::double / lz.n_pitches', k) }} as p_swing
    from qualified b
    cross join (select distinct pitch_group, zone_region from cells) z
    join league_zone lz
        on lz.pitch_group = z.pitch_group and lz.zone_region = z.zone_region
    left join (
        select batter, pitch_group, zone_region,
               count(*) as n_pitches,
               sum(case when swung then 1 else 0 end) as n_swings
        from base
        group by 1, 2, 3
    ) o on o.batter = b.batter
        and o.pitch_group = z.pitch_group
        and o.zone_region = z.zone_region
),

-- Stage 2: the full cell. The prior is the batter's own pitch-type/zone
-- behaviour, tilted by what the league does on THIS count relative to
-- that pitch type and zone overall.
observed_cell as (
    select
        batter, pitch_group, zone_region, balls, strikes,
        count(*) as n_pitches,
        sum(case when swung then 1 else 0 end) as n_swings
    from base
    group by 1, 2, 3, 4, 5
)

select
    q.batter,
    q.batter_name,
    q.stand,
    c.pitch_group,
    c.zone_region,
    c.balls,
    c.strikes,

    coalesce(o.n_pitches, 0) as n_pitches,

    -- How much of the published estimate is this batter's own evidence
    -- rather than the prior. matchup-scorecard.md section 3.5 requires
    -- this to be carried and shown: "a projection built on 19 pitches and
    -- one built on 710 should not look the same on the page."
    coalesce(o.n_pitches, 0)::double / (coalesce(o.n_pitches, 0) + {{ k }}) as evidence_weight,

    {% set cell_prior = matchup_odds_ratio_adjust(
        'lc.p_swing_marginal', 'bz.p_swing', 'bz.league_p_swing') %}

    {% set p_swing_expr = matchup_shrink('o.n_swings', 'o.n_pitches', cell_prior, k) %}
    {{ p_swing_expr }} as p_swing,

    -- This batter's swing rate as an odds ratio against the league rate
    -- for the same cell. Precomputed here, on 108 rows per batter, so the
    -- projection does not have to evaluate it across 10.3 million - see
    -- matchup_odds_ratio.
    {{ matchup_odds_ratio(p_swing_expr, 'lc.p_swing_marginal') }} as odds_ratio_swing

from qualified q
cross join cells c
join batter_zone bz
    on bz.batter = q.batter
    and bz.pitch_group = c.pitch_group
    and bz.zone_region = c.zone_region
join league_cell lc
    on lc.pitch_group = c.pitch_group
    and lc.zone_region = c.zone_region
    and lc.balls = c.balls
    and lc.strikes = c.strikes
left join observed_cell o
    on o.batter = q.batter
    and o.pitch_group = c.pitch_group
    and o.zone_region = c.zone_region
    and o.balls = c.balls
    and o.strikes = c.strikes
