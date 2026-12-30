{#
  Distinct (team_id, team_name) pairs, derived from the schedule's
  home/away sides - there's no dedicated team-roster source ingested yet,
  but every team that's ever played a landed game shows up here on both
  sides of the matchup.
#}

with sides as (
    select teams.home.team.id as team_id, teams.home.team.name as team_name
    from {{ source('ods', 'statsapi_schedule_game') }}

    union

    select teams.away.team.id as team_id, teams.away.team.name as team_name
    from {{ source('ods', 'statsapi_schedule_game') }}
)

select distinct team_id, team_name
from sides
