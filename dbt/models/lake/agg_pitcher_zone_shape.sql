{#
  Grain: one row per (pitcher, batter handedness, pitch_type) that clears
  the sample floor. What he throws to this side of the plate, where it
  ends up, how it moves to get there, and how hard.

  This is the other half of the card's zone picture: agg_batter_zone_cell
  shades the grid, this draws the lines over it. Like that model it feeds
  a PICTURE ONLY and must never be joined into the projection chain - see
  its header for why the two grains cannot mix.

  PER PITCH TYPE, not per pitch group. The projection groups FF/SI/FC/FA
  into one FB cell, which is right for a convolution that would otherwise
  halve every cell - and wrong for a picture. A 97 mph sinker running in
  on a right-hander's hands and an 90 mph cutter going the other way are
  one cell to the model and two entirely different problems to a hitter.
  The whole point of drawing this is to show the difference the model's
  cells deliberately blur.

  EVERYTHING IS IN NORMALISED ZONE COORDINATES, matching
  agg_batter_zone_cell exactly: x in zone half-widths (+-1 is the
  called-strike edge) and z as a fraction of the batter's own zone height
  (0 = sz_bot, 1 = sz_top). Normalising the pitcher's location against
  each batter's own zone is not a distortion - it is the question. "Where
  does he put it relative to the zone" is what a hitter needs, and an
  absolute height in feet answers it differently for every batter he
  faces.

  THE BREAK VECTOR IS SIGN-CORRECTED HERE, once, and this is the trap the
  whole model exists to contain. pfx_x is recorded in the PITCHER's
  reference frame while plate_x is in the catcher's, so the two columns
  give opposite signs to the same physical direction (CLAUDE.md fact
  #21). Verified rather than assumed: a right-hander's fastball reads
  pfx_x +0.855 ft while the right-handed batter he runs it in on stands
  at plate_x -1.92. Arm-side run must move the ball TOWARD that batter,
  so the sign has to flip. Left un-flipped, every pitch on the card
  breaks the wrong way and the picture still looks entirely plausible -
  which is why this is done in SQL, once, in a column whose name states
  its frame, rather than in the drawing code.

  break_norm_x/z are therefore a displacement in the SAME frame and units
  as centre_norm_x/z, so the arrow is drawn tail-to-head with no further
  arithmetic:

      tail = (centre_norm_x - break_norm_x, centre_norm_z - break_norm_z)
      head = (centre_norm_x, centre_norm_z)

  i.e. the head is where the pitch actually arrives, and the tail is
  where it would have arrived carrying no movement at all.
#}

{{ config(materialized='table') }}

{% set min_n = var('matchup_zone_min_pitch_type_pitches') %}

with base as (
    select
        *,
        {{ matchup_zone_norm_x('plate_x') }} as norm_x,
        {{ matchup_zone_norm_z('plate_z', 'sz_bot', 'sz_top') }} as norm_z,
        -- The flip. Horizontal break into the catcher's frame, scaled to
        -- zone half-widths; vertical break as a fraction of this
        -- batter's zone height, so both components land in the same
        -- coordinate system the location does.
        -{{ matchup_zone_norm_x('pfx_x') }} as norm_break_x,
        pfx_z / nullif(sz_top - sz_bot, 0) as norm_break_z
    from {{ ref('int_matchup_pitch') }}
    where is_training
        and game_year = {{ var('matchup_season') }}
        and pfx_x is not null
        and pfx_z is not null
),

-- Denominator over EVERY pitch he threw to this side, including types
-- that will not clear the floor below. A share computed only over the
-- surviving types would sum to 100% and quietly overstate each one; this
-- way the shares sum to slightly under 1 and the card can say so.
totals as (
    select pitcher, stand, count(*) as n_to_side
    from base
    group by 1, 2
),

league as (
    select
        pitch_type,
        stand,
        sum(case when swung and swinging_strike then 1 else 0 end)::double
            / nullif(sum(case when swung then 1 else 0 end), 0) as p_miss,
        avg(start_speed)                                        as velo
    from base
    group by 1, 2
),

observed as (
    select
        pitcher,
        stand,
        pitch_type,
        any_value(pitcher_name) as pitcher_name,
        any_value(p_throws)     as p_throws,
        any_value(pitch_group)  as pitch_group,
        count(*)                as n_pitches,

        avg(norm_x)          as centre_norm_x,
        avg(norm_z)          as centre_norm_z,
        avg(norm_break_x)    as break_norm_x,
        avg(norm_break_z)    as break_norm_z,

        -- Spread, carried so the render can say how tightly he actually
        -- commands it. A mean location on its own implies a precision
        -- that a 0.75 ft standard deviation does not support, and an
        -- arrow drawn to a single point is the most misleading thing
        -- this picture could do.
        stddev_samp(norm_x)  as spread_norm_x,
        stddev_samp(norm_z)  as spread_norm_z,

        avg(start_speed)     as velo,
        max(start_speed)     as velo_max,
        -- How fast the video's ball spins for this pitch (video.py). Its
        -- direction is not stored: the spin's visible effect IS the break
        -- above, already in the catcher's frame.
        avg(spin_rate)       as spin_rate,

        sum(case when zone_region = 'IN' then 1 else 0 end)::double
            / nullif(count(*), 0)                              as p_in_zone,
        sum(case when swung then 1 else 0 end)                 as n_swings,
        sum(case when swung and swinging_strike then 1 else 0 end)::double
            / nullif(sum(case when swung then 1 else 0 end), 0) as p_miss_given_swing
    from base
    group by 1, 2, 3
)

select
    o.pitcher,
    o.pitcher_name,
    o.p_throws,
    o.stand,
    o.pitch_type,
    o.pitch_group,

    o.n_pitches,
    o.n_swings,
    o.n_pitches::double / nullif(t.n_to_side, 0) as share_of_pitches,

    o.centre_norm_x,
    o.centre_norm_z,
    o.break_norm_x,
    o.break_norm_z,
    o.spread_norm_x,
    o.spread_norm_z,

    o.velo,
    o.velo_max,
    o.spin_rate,
    o.p_in_zone,

    -- Left null rather than shrunk when he has too few swings with this
    -- pitch to support a whiff rate. The card omits the number in that
    -- case; a shrunk value here would be indistinguishable from a
    -- measured one at a glance, and unlike the batter surface this row
    -- has no colour ramp where "average" is a safe default.
    case when o.n_swings >= {{ min_n }} then o.p_miss_given_swing end
        as p_miss_given_swing,
    l.p_miss as league_p_miss_given_swing,
    l.velo   as league_velo

from observed o
join totals t on t.pitcher = o.pitcher and t.stand = o.stand
left join league l on l.pitch_type = o.pitch_type and l.stand = o.stand
where o.n_pitches >= {{ min_n }}
