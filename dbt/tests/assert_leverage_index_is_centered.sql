{#
  By construction the average plate appearance has a leverage index of
  1.0: weighted by how often each state occurs, the index must average to
  ~1. Shrinkage moves it slightly, so the band is 0.9-1.1. Outside that,
  the swing or the join behind it is wrong (a fan-out would inflate the
  sample sizes; a missing flip at a half-inning change would inflate every
  third-out swing). Also fails on any index that is negative or absurd.
#}

with weighted as (
    select sum(sample_size * leverage_index) / sum(sample_size) as mean_li,
           min(leverage_index) as min_li,
           max(leverage_index) as max_li
    from {{ ref('agg_leverage_index') }}
)

select *
from weighted
where mean_li not between 0.9 and 1.1
   or min_li < 0
   or max_li > 15
