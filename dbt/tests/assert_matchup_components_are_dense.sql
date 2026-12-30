{#
  THE MOST IMPORTANT TEST IN THIS PRODUCT.

  Every component must be dense over its full cell grid - a batter has all
  108 (pitch group, zone, count) cells, and a pitcher has all 9 pitch
  group/zone cells in every (handedness, count, time through) state.

  matchup-scorecard.md section 5.6 records why: shrinkage of the form
  (n + prior*k)/(total + k) only normalises when every cell of a group is
  present, and a component built from observed rows alone silently stops
  summing to one. In the prototype this produced a 9.8% projected
  strikeout rate, then a 14.3%, against an actual 22.0% - plausible-looking
  numbers, no error, no warning, with probability mass draining out through
  arsenal cells a pitcher had simply never thrown.

  It recurred during this build, in a form the sum-to-one test could not
  see: a league state with no observations at all dropped a cell out of the
  pitcher grid through an inner join, leaving 8 of 9 cells - and the
  explicit renormalisation in agg_pitcher_arsenal then redistributed the
  missing cell's mass across the survivors, so the published mix still
  summed to one. Sum-to-one is necessary and not sufficient. This test is
  the one that catches it.
#}

with batter_cells as (
    select
        'agg_batter_swing_profile' as model_name,
        batter::varchar             as group_key,
        count(*)                    as n_cells,
        108                         as expected_cells
    from {{ ref('agg_batter_swing_profile') }}
    group by batter
),

batter_zone_cells as (
    select
        'agg_batter_contact',
        batter::varchar,
        count(*),
        9
    from {{ ref('agg_batter_contact') }}
    group by batter
),

pitcher_zone_cells as (
    select
        'agg_pitcher_contact',
        pitcher::varchar,
        count(*),
        9
    from {{ ref('agg_pitcher_contact') }}
    group by pitcher
),

arsenal_cells as (
    select
        'agg_pitcher_arsenal',
        pitcher::varchar || '/' || stand || '/' || balls::varchar || '-'
            || strikes::varchar || '/tto' || times_through_order::varchar,
        count(*),
        9
    from {{ ref('agg_pitcher_arsenal') }}
    group by pitcher, stand, balls, strikes, times_through_order
),

league_cells as (
    select 'agg_league_pitch_rates', 'league', count(*), 324
    from {{ ref('agg_league_pitch_rates') }}
),

-- The card's display grid. Not part of the projection, but density
-- matters here for a different reason: the render draws a fixed 13-cell
-- picture, and a missing cell would be drawn as a hole in the zone box
-- rather than raising anything.
batter_display_cells as (
    select
        'agg_batter_zone_cell',
        batter::varchar,
        count(*),
        {{ matchup_zone_grid_cells() | length }}
    from {{ ref('agg_batter_zone_cell') }}
    group by batter
)

select * from (
    select * from batter_cells
    union all select * from batter_zone_cells
    union all select * from pitcher_zone_cells
    union all select * from arsenal_cells
    union all select * from league_cells
    union all select * from batter_display_cells
)
where n_cells != expected_cells
