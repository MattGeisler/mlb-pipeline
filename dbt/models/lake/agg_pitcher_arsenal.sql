{#
  Grain: one row per (pitcher, batter handedness, count, times through the
  order, pitch_group, zone_region). Dense, and p_mix sums to exactly 1
  over the nine pitch-group/zone cells within each
  (pitcher, stand, balls, strikes, times_through_order).

  The pitcher half of the matchup: a probability distribution over what
  this pitcher throws and where he puts it, given who is standing in and
  what the count is. Convolved against the batter's swing surface, this is
  the matchup - the integral of the two surfaces over pitch type and
  location (matchup-scorecard.md section 3.1). Neither side ever needs to
  have faced the other.

  THE SUM-TO-ONE PROPERTY IS THE WHOLE MODEL'S NORMALISATION, and it is
  where the prototype failed twice, quietly: a 9.8% projected strikeout
  rate, then 14.3%, against an actual 22.0%, with no error raised - mass
  draining out through arsenal cells a pitcher had never thrown, because
  the table was built by grouping observed rows instead of over a dense
  grid. Observed arsenal mixes ranged from 0.0096 to 1.0. Two defences,
  both here: the cross join onto the full grid so every cell exists, and
  an explicit renormalisation at the end so the published numbers sum to
  one even if a prior ever fails to. The dbt test on this model is the
  third, and it is a regression guard rather than the primary defence.

  SHRINKAGE HIERARCHY, matching agg_batter_swing_profile's:

      this cell  ->  this pitcher's overall mix vs this handedness  ->  league

  Shane Baz's 19 sinkers to left-handed batters do not get a 19-pitch
  estimate. They get his overall sinker usage against left-handers, tilted
  by what the league does on this count at this time through the order
  relative to overall, and then moved off that by whatever those 19
  pitches support.

  TIMES THROUGH THE ORDER is a real dimension on this side, not a
  borrowed league effect: measured league-wide in 2026, fastball share
  falls 56.9% -> 51.9% and offspeed share rises 13.3% -> 18.2% from the
  first time through to the third, while in-zone share falls 43.2% ->
  41.9%. A starter facing a lineup for the third time is throwing a
  different distribution, and a pitcher has enough pitches for it to
  survive shrinkage where a batter does not.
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
        any_value(p_throws)     as p_throws,
        count(*)                as pitcher_pitches
    from base
    group by pitcher
    having count(*) >= {{ var('matchup_min_pitcher_pitches') }}
),

-- The full dense grid this pitcher's distribution is defined over:
-- both batter handednesses x 12 counts x 3 times through x 9 cells.
grid as (
    select
        s.stand,
        c.balls,
        c.strikes,
        c.times_through_order,
        c.pitch_group,
        c.zone_region
    from {{ ref('dim_matchup_cell') }} c
    cross join (select unnest(['L', 'R']) as stand) s
),

-- League mix against this handedness overall - the denominator of the
-- count/TTO tilt applied below.
league_hand as (
    select
        stand, pitch_group, zone_region,
        count(*)::double / sum(count(*)) over (partition by stand) as p_mix
    from base
    group by 1, 2, 3
),

-- League mix in the full state, DENSE over the grid.
--
-- The density matters and was not free: built by grouping observed rows,
-- this table is missing any (handedness, count, time through, pitch group,
-- zone) combination the league never threw - and a 3-0 count to a
-- left-hander the third time through is a thin state. Those missing rows
-- then dropped cells out of the pitcher grid below through an inner join,
-- leaving 8 of 9 cells for some pitcher states. Measured before the fix:
-- min 8, max 9. The renormalisation at the end of this model HID it - the
-- published mix still summed to one, having quietly redistributed the
-- missing cell's mass across the other eight. That is the same class of
-- silent failure matchup-scorecard.md section 5.6 records from the
-- prototype, caught here only because the density check was run
-- explicitly rather than trusting the sum-to-one test.
--
-- So the league's own state mix is itself shrunk toward its handedness
-- marginal over a dense grid: a state with plenty of pitches is
-- essentially empirical, and a state with none falls back to what this
-- handedness sees overall rather than vanishing.
league_state_observed as (
    select
        stand, balls, strikes, times_through_order, pitch_group, zone_region,
        count(*) as n_pitches
    from base
    group by 1, 2, 3, 4, 5, 6
),

league_state_total as (
    select stand, balls, strikes, times_through_order, sum(n_pitches) as n_total
    from league_state_observed
    group by 1, 2, 3, 4
),

league_state as (
    select
        g.stand, g.balls, g.strikes, g.times_through_order,
        g.pitch_group, g.zone_region,
        {% set raw = matchup_shrink('o.n_pitches', 't.n_total', 'lh.p_mix',
                                    var('matchup_min_cell_pitches')) %}
        ({{ raw }}) / sum({{ raw }}) over (
            partition by g.stand, g.balls, g.strikes, g.times_through_order
        ) as p_mix
    from grid g
    join league_hand lh
        on lh.stand = g.stand
        and lh.pitch_group = g.pitch_group and lh.zone_region = g.zone_region
    left join league_state_observed o
        on o.stand = g.stand and o.balls = g.balls and o.strikes = g.strikes
        and o.times_through_order = g.times_through_order
        and o.pitch_group = g.pitch_group and o.zone_region = g.zone_region
    left join league_state_total t
        on t.stand = g.stand and t.balls = g.balls and t.strikes = g.strikes
        and t.times_through_order = g.times_through_order
),


-- Stage 1: this pitcher's own arsenal against this handedness, marginal
-- over count and time through the order, shrunk toward the league.
pitcher_hand_observed as (
    select
        pitcher, stand, pitch_group, zone_region,
        count(*) as n_pitches
    from base
    group by 1, 2, 3, 4
),

pitcher_hand_total as (
    select pitcher, stand, sum(n_pitches) as n_total
    from pitcher_hand_observed
    group by 1, 2
),

pitcher_hand as (
    select
        q.pitcher,
        h.stand,
        h.pitch_group,
        h.zone_region,
        {{ matchup_shrink('o.n_pitches', 't.n_total', 'h.p_mix', k) }} as p_mix
    from qualified q
    cross join league_hand h
    left join pitcher_hand_observed o
        on o.pitcher = q.pitcher
        and o.stand = h.stand
        and o.pitch_group = h.pitch_group
        and o.zone_region = h.zone_region
    left join pitcher_hand_total t
        on t.pitcher = q.pitcher and t.stand = h.stand
),

-- Stage 2 prior: the pitcher's own arsenal, tilted by how the league's
-- mix in THIS count and time through differs from its mix against this
-- handedness overall. Renormalised over the nine cells, because a product
-- of a distribution and a ratio is not itself a distribution.
cell_prior as (
    select
        g.stand, g.balls, g.strikes, g.times_through_order,
        g.pitch_group, g.zone_region,
        ph.pitcher,
        (ph.p_mix * ls.p_mix / nullif(lh.p_mix, 0))
            / nullif(sum(ph.p_mix * ls.p_mix / nullif(lh.p_mix, 0)) over (
                partition by ph.pitcher, g.stand, g.balls, g.strikes, g.times_through_order
            ), 0) as p_prior
    from grid g
    join league_state ls
        on ls.stand = g.stand and ls.balls = g.balls and ls.strikes = g.strikes
        and ls.times_through_order = g.times_through_order
        and ls.pitch_group = g.pitch_group and ls.zone_region = g.zone_region
    join league_hand lh
        on lh.stand = g.stand
        and lh.pitch_group = g.pitch_group and lh.zone_region = g.zone_region
    join pitcher_hand ph
        on ph.stand = g.stand
        and ph.pitch_group = g.pitch_group and ph.zone_region = g.zone_region
),

observed_state as (
    select
        pitcher, stand, balls, strikes, times_through_order,
        pitch_group, zone_region,
        count(*) as n_pitches
    from base
    group by 1, 2, 3, 4, 5, 6, 7
),

observed_state_total as (
    select pitcher, stand, balls, strikes, times_through_order,
           sum(n_pitches) as n_total
    from observed_state
    group by 1, 2, 3, 4, 5
),

posterior as (
    select
        cp.pitcher,
        cp.stand,
        cp.balls,
        cp.strikes,
        cp.times_through_order,
        cp.pitch_group,
        cp.zone_region,
        coalesce(o.n_pitches, 0) as n_pitches,
        coalesce(t.n_total, 0)   as n_state_pitches,
        {{ matchup_shrink('o.n_pitches', 't.n_total', 'cp.p_prior', k) }} as p_unnormalised
    from cell_prior cp
    left join observed_state o
        on o.pitcher = cp.pitcher and o.stand = cp.stand
        and o.balls = cp.balls and o.strikes = cp.strikes
        and o.times_through_order = cp.times_through_order
        and o.pitch_group = cp.pitch_group and o.zone_region = cp.zone_region
    left join observed_state_total t
        on t.pitcher = cp.pitcher and t.stand = cp.stand
        and t.balls = cp.balls and t.strikes = cp.strikes
        and t.times_through_order = cp.times_through_order
)

select
    p.pitcher,
    q.pitcher_name,
    q.p_throws,
    p.stand,
    p.balls,
    p.strikes,
    p.times_through_order,
    p.pitch_group,
    p.zone_region,
    p.n_pitches,
    p.n_state_pitches,

    p.n_state_pitches::double / (p.n_state_pitches + {{ k }}) as evidence_weight,

    -- Explicit renormalisation. Mathematically redundant when every prior
    -- already sums to one over the grid, and kept anyway: this is the one
    -- invariant whose failure produces publishable-looking nonsense rather
    -- than an error, and it cost the prototype two silent wrong answers.
    p.p_unnormalised / sum(p.p_unnormalised) over (
        partition by p.pitcher, p.stand, p.balls, p.strikes, p.times_through_order
    ) as p_mix

from posterior p
join qualified q on q.pitcher = p.pitcher
