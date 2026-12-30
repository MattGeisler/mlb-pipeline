{#
  Grain: one row per (batter, zone_cell) - 13 cells per qualified batter,
  dense. The hitter's own zone picture: where he offers, where he misses,
  and where he does damage.

  THIS MODEL FEEDS A PICTURE, NOT THE PROJECTION. Nothing downstream of
  fct_matchup_projection reads it, and it must never be joined into that
  chain - it partitions space 13 ways where the projection partitions it
  3 ways, and mixing the two grains is exactly the silent-mismatch
  failure macros/matchup.sql exists to prevent. Its consumer is the live
  card's zone box (livecards/render.py) and the commentary built from it.

  2026 ONLY, where the projection's components pool 2025+2026.
  Deliberately different, and the difference is the whole argument of
  CLAUDE.md fact #2. The coarse IN/SH/CH partition survives pooling
  because a three-region split is wider than the coordinate shift;
  plate_x/plate_z moved from front-of-plate to middle-of-plate at the ABS
  boundary, which is a displacement of a few inches - invisible against a
  region nearly three feet wide, and a whole cell's worth of error on a
  grid whose in-zone cells are about 6.6 inches across. Vertical
  normalisation by this batter's own sz_bot/sz_top absorbs the zone-height
  change; nothing absorbs the horizontal one. So the fine grid takes the
  single-season sample and says so, rather than drawing a picture whose
  cells mean two different things.

  THE COST OF THAT is thin cells, and this model is built around it.
  Median 2026 batter: 847 tracked pitches, ~91 per cell, ~53 swings per
  cell, and the nine in-zone cells are thinner than that average because
  the four-band ring holds 57% of all pitches. A raw whiff rate on 53
  swings carries roughly +-6pp of noise, which on a colour ramp is the
  difference between "he cannot touch this" and "average". Two defences,
  both necessary:

    1. Shrinkage toward the league rate for the SAME cell, so an unusual
       cell has to earn its colour against how the league fares there.
    2. A hard floor - has_read - below which the render draws the cell as
       unknown rather than shading it. Shrinkage alone would return a
       number that looks like a measurement; the floor is what stops a
       12-swing cell being painted at all.

  THE SHRINKAGE STRENGTH IS NOT THE FITTED ONE. matchup_batter_shrinkage_k
  is 5, fitted against held-out log loss for the projection's 9-cell
  contact model, where a regular has hundreds of swings per cell and
  barely needs pulling. At 53 swings on a 13-cell grid, k=5 leaves the
  estimate essentially raw. This model uses its own
  matchup_zone_display_shrinkage_k, chosen for legibility rather than
  fitted to anything - an honest statement about a display parameter,
  since there is no held-out loss to fit a picture against.
#}

{{ config(materialized='table') }}

{% set k = var('matchup_zone_display_shrinkage_k') %}
{% set cells = matchup_zone_grid_cells() %}

with base as (
    select *
    from {{ ref('int_matchup_pitch') }}
    where is_training
        and game_year = {{ var('matchup_season') }}
),

qualified as (
    select
        batter,
        any_value(batter_name) as batter_name,
        any_value(stand)       as stand,
        count(*)               as n_pitches_tracked
    from base
    group by batter
    having count(*) >= {{ var('matchup_min_batter_pitches') }}
),

grid as (
    {% for cell in cells %}
    select '{{ cell }}' as zone_cell
    {%- if not loop.last %} union all {% endif %}
    {% endfor %}
),

-- The league's own surface, cell by cell. This is both the prior the
-- player estimate shrinks toward AND the comparison the card shows: a
-- 30% whiff cell means nothing until you know the league whiffs 24%
-- there.
league as (
    select
        zone_cell,
        sum(case when swung then 1 else 0 end)::double
            / nullif(count(*), 0)                              as p_swing,
        sum(case when swung and swinging_strike then 1 else 0 end)::double
            / nullif(sum(case when swung then 1 else 0 end), 0) as p_miss,
        sum(case when bip_class is not null then 1 else 0 end)::double
            / nullif(sum(case when swung then 1 else 0 end), 0) as p_contact,
        sum(coalesce(estimated_ba, 0))
            / nullif(sum(case when estimated_ba is not null then 1 else 0 end), 0)
                                                               as xba_on_contact,
        sum(case when coalesce(is_barrel, false) then 1 else 0 end)::double
            / nullif(sum(case when swung then 1 else 0 end), 0) as p_barrel
    from base
    group by 1
),

observed as (
    select
        batter,
        zone_cell,
        count(*)                                                   as n_pitches,
        sum(case when swung then 1 else 0 end)                     as n_swings,
        sum(case when swung and swinging_strike then 1 else 0 end)  as n_miss,
        sum(case when bip_class is not null then 1 else 0 end)      as n_contact,
        sum(case when estimated_ba is not null then 1 else 0 end)   as n_xba,
        sum(coalesce(estimated_ba, 0))                              as sum_xba,
        sum(case when coalesce(is_barrel, false) then 1 else 0 end) as n_barrel
    from base
    group by 1, 2
)

select
    q.batter,
    q.batter_name,
    q.stand,
    g.zone_cell,

    coalesce(o.n_pitches, 0) as n_pitches,
    coalesce(o.n_swings, 0)  as n_swings,
    coalesce(o.n_contact, 0) as n_balls_in_play,

    -- Share of everything thrown to him that arrives in this cell. Not
    -- shrunk: it is a property of how he has been pitched, measured on
    -- every pitch rather than conditioned on a swing, so the sample is
    -- the batter's whole season and there is nothing to pull it toward.
    coalesce(o.n_pitches, 0)::double
        / nullif(q.n_pitches_tracked, 0) as share_of_pitches_seen,

    {{ matchup_shrink('o.n_swings', 'o.n_pitches', 'l.p_swing', k) }} as p_swing,
    {{ matchup_shrink('o.n_miss', 'o.n_swings', 'l.p_miss', k) }}     as p_miss_given_swing,
    {{ matchup_shrink('o.n_barrel', 'o.n_swings', 'l.p_barrel', k) }} as p_barrel_given_swing,

    -- A shrunk MEAN rather than a shrunk proportion - same estimator,
    -- with the sum of xBA as the numerator instead of a count. Falls
    -- back to the league cell mean when he has put nothing in play here,
    -- which is the correct reading of "no evidence" and is why this is
    -- not simply avg(estimated_ba).
    {{ matchup_shrink('o.sum_xba', 'o.n_xba', 'l.xba_on_contact', k) }} as xba_on_contact,

    -- The league numbers this row is a deviation from, carried so the
    -- card compares against exactly the prior that was used rather than
    -- re-deriving it and risking a mismatch - same discipline as
    -- agg_batter_contact.
    l.p_swing        as league_p_swing,
    l.p_miss         as league_p_miss_given_swing,
    l.p_barrel       as league_p_barrel_given_swing,
    l.xba_on_contact as league_xba_on_contact,

    -- WHETHER THIS CELL MAY BE DRAWN AT ALL. The render shades on whiff
    -- rate, whose denominator is swings, so the floor is a swing count
    -- and not a pitch count - a cell can hold 40 pitches he never
    -- offered at and still have nothing to say about his swing.
    coalesce(o.n_swings, 0) >= {{ var('matchup_zone_min_cell_swings') }} as has_read

from qualified q
cross join grid g
join league l on l.zone_cell = g.zone_cell
left join observed o
    on o.batter = q.batter
    and o.zone_cell = g.zone_cell
