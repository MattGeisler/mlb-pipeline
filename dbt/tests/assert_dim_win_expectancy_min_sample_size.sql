{#
  Sparsity guard, not a correctness check. v1's dim_win_expectancy is a
  raw empirical average per cell (see model header) - flags any cell
  under 30 observations so a thin, noisy win-probability estimate is
  visible rather than silently trusted. Warn-level: expected to fire
  routinely until more seasons are backfilled, not a build blocker.
#}
{{ config(severity='warn') }}

select *
from {{ ref('dim_win_expectancy') }}
where sample_size < {{ var('we_min_sample_size') }}
