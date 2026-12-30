select
    game_pk,
    at_bat_number,
    pitch_number,
    count(*) as n
from {{ ref('fct_called_pitch') }}
group by 1, 2, 3
having count(*) > 1
