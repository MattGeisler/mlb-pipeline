{#
  (game_pk, at_bat_number) is the natural key - one row per plate
  appearance. Mirrors assert_stg_pitch_unique_key.sql's pattern.
#}
select
    game_pk,
    at_bat_number,
    count(*) as n
from {{ ref('stg_play_result') }}
group by 1, 2
having count(*) > 1
