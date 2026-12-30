{#
  The PA grain itself. (game_pk, at_bat_number) must identify exactly one
  plate appearance - the same guard, for the same reason, that stg_game
  needed once a schedule source turned out to carry two rows for one
  game_pk and fanned ~10,500 duplicate pitches downstream.

  Here the risk is the terminal-pitch pick: if two pitches in an at-bat
  ever tie on pitch_number, row_number() would keep both and every rate
  built on this table would be computed against an inflated denominator.
#}

select
    game_pk,
    at_bat_number,
    count(*) as n
from {{ ref('fct_plate_appearance') }}
group by 1, 2
having count(*) > 1
