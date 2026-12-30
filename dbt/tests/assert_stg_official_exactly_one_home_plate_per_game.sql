{#
  Every game needs exactly one home-plate umpire - that's the one whose
  identity actually matters for ball/strike accuracy. Catches a missing
  assignment (bad join downstream) or a duplicate (bad source data) before
  either silently corrupts a per-umpire aggregate.
#}
select
    game_pk,
    count(*) as home_plate_count
from {{ ref('stg_official') }}
where is_home_plate
group by 1
having count(*) != 1
