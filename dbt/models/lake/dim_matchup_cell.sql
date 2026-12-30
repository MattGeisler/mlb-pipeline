{#
  The dense cell grid: every combination of pitch group, zone region,
  count and times-through-order the matchup model reasons about. 3 x 3 x
  12 x 3 = 324 rows.

  THIS MODEL EXISTS BECAUSE OF A FAILURE MODE, not for tidiness.
  matchup-scorecard.md section 5.6 records it: component tables built from
  observed rows alone produce probabilities that silently stop summing to
  one, because shrinkage of the form (n + prior*k)/(total + k) only
  normalises when every cell of a group is present. In the prototype this
  failed quietly twice - a 9.8% projected strikeout rate and then a 14.3%,
  against an actual 22.0%, with no error and no warning, as probability
  mass drained out through arsenal cells a pitcher had simply never thrown.

  So every component cross joins this grid and coalesces unobserved cells
  to their prior, rather than grouping observed rows. The count states come
  from the same macro the chain solver walks, so the grid and the solver
  cannot disagree about which states exist.
#}

{{ config(materialized='table') }}

with pitch_groups as (
    select unnest(['FB', 'BRK', 'OFF']) as pitch_group
),

zone_regions as (
    select unnest(['IN', 'SH', 'CH']) as zone_region
),

count_states as (
    {% for state in matchup_count_states() %}
    select {{ state.b }} as balls, {{ state.s }} as strikes
    {% if not loop.last %}union all{% endif %}
    {% endfor %}
),

times_through as (
    select unnest([1, 2, 3]) as times_through_order
)

select
    g.pitch_group,
    z.zone_region,
    c.balls,
    c.strikes,
    t.times_through_order
from pitch_groups g
cross join zone_regions z
cross join count_states c
cross join times_through t
