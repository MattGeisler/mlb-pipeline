{#
  One row per game_pk. ods.statsapi_schedule_game can carry more than one
  row for the same gamePk - verified live at full 2025+2026 backfill
  scale: game_pk 776691 (2025-08-19) appears twice, once Postponed and
  once Final, apparently StatsAPI's own representation of a same-day
  postponement-then-completion. Joining stg_pitch straight against the
  raw schedule source fanned this out into ~10,500 duplicate pitch rows
  across the affected games - not visible at the handful-of-games scale
  this pipeline was built and tested against.

  Prefers the Final row when more than one exists, since that's the
  completed, definitive record; falls back to whichever row sorts first
  otherwise (there's no meaningful tiebreaker for two non-Final rows).

  home_team_won/away_team_won: StatsAPI's own isWinner flag, not derived
  from score - only meaningful once status = 'Final' (null/false before
  then, since the game isn't decided). Win-expectancy's dim_win_expectancy
  is the consumer; it already filters to status = 'Final' before using
  these, but they're exposed as whatever the source says for any status
  rather than forced null, since that's a filtering decision that belongs
  to the consumer, not this model.
#}

select
    gamePk                      as game_pk,
    gameType                    as game_type,
    officialDate                as official_date,
    gameDate                    as game_date,
    status.detailedState        as status,
    status.abstractGameState    as abstract_game_state,
    teams.home.team.id          as home_team_id,
    teams.away.team.id          as away_team_id,
    teams.home.isWinner         as home_team_won,
    teams.away.isWinner         as away_team_won

from (
    select
        *,
        row_number() over (
            partition by gamePk
            order by (status.detailedState = 'Final') desc
        ) as rn
    from {{ source('ods', 'statsapi_schedule_game') }}
)
where rn = 1
