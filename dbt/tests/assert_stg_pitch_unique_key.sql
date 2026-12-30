{#
  (game_pk, at_bat_number, pitch_number) is the natural key per
  data-sources.md — verified unique on the sample pulls there. A dbt test
  fails on any row this query returns, so we return the offending groups.
#}
select
    game_pk,
    at_bat_number,
    pitch_number,
    count(*) as n
from {{ ref('stg_pitch') }}
group by 1, 2, 3
having count(*) > 1
