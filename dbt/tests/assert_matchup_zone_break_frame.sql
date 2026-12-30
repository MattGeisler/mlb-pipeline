{#
  THE ARROWS POINT THE RIGHT WAY.

  agg_pitcher_zone_shape flips the sign of pfx_x, because the source
  records horizontal movement in the PITCHER's reference frame while it
  records plate location in the catcher's (CLAUDE.md fact #21). This test
  is the guard on that flip, and it exists because the failure it prevents
  is invisible: un-flipped, every pitch on every card breaks the wrong
  way, the picture remains perfectly legible, and nothing anywhere
  reports an error. Someone reading pfx_x in isolation would reasonably
  conclude the flip is a bug and remove it.

  The physical claim being asserted, which is not a modelling choice but
  a fact about baseball: a pitcher's fastball runs to his ARM side. A
  right-hander's arm side is the third-base side of the plate, which is
  where a right-handed batter stands - empirically plate_x -1.92 for a
  hit-by-pitch to a right-hander, +2.01 to a left-hander. So in the
  catcher's frame this model publishes, a right-hander's fastball break
  must be NEGATIVE and a left-hander's POSITIVE.

  Fastballs only (the FB group: FF/SI/FC/FA). Breaking balls move to the
  glove side and would assert the opposite sign, and offspeed is mixed -
  testing the pitch type whose direction is least ambiguous is the point.

  A margin of 0.25 zone half-widths (~2.5 inches) rather than merely
  non-zero: measured league-wide the effect is about +-1.03 half-widths,
  so a tenfold shortfall still passes while a sign inversion or a
  collapse to noise does not.
#}

-- Both handednesses are asserted to EXIST, not merely to be correct when
-- present. Grouping the model alone would let a vanished side pass by
-- having no row to check, so the expected sides are stated here and left
-- joined to what the model actually produced.
with expected as (
    select 'R' as p_throws, -1 as expected_sign
    union all
    select 'L', 1
),

fastballs as (
    select
        p_throws,
        count(*)               as n_rows,
        sum(n_pitches)         as n_pitches,
        -- Weighted by pitches so a handful of low-sample arms cannot
        -- swing the league-wide direction this asserts.
        sum(break_norm_x * n_pitches) / nullif(sum(n_pitches), 0)
                               as mean_break_norm_x
    from {{ ref('agg_pitcher_zone_shape') }}
    where pitch_group = 'FB'
    group by 1
)

select
    e.p_throws,
    f.n_rows,
    f.n_pitches,
    f.mean_break_norm_x,
    case
        when f.p_throws is null
            then 'no FB rows at all for this handedness'
        when e.p_throws = 'R'
            then 'right-handers'' fastballs must break toward negative plate_x (the third-base side, where a RHB stands)'
        else 'left-handers'' fastballs must break toward positive plate_x (the first-base side, where a LHB stands)'
    end as failure
from expected e
left join fastballs f on f.p_throws = e.p_throws
where
    f.p_throws is null
    or f.mean_break_norm_x is null
    or f.mean_break_norm_x * e.expected_sign < 0.25
