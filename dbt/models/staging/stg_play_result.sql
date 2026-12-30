{#
  Grain: one row per plate appearance (game_pk, at_bat_number).

  Source (`result.homeScore`/`awayScore`) is the score AFTER the play
  resolves. Every pitch within a plate appearance is thrown into the score
  as of the START of that plate appearance, so this model lags the score
  back by one PA - `pre_home_score`/`pre_away_score` is what a batter faces
  walking in, not what they leave with. The first PA of a game has no prior
  row to lag from, so it defaults to 0-0 via coalesce.

  Known gap, not fixed here: a run can score mid-plate-appearance without
  ending it (passed ball, wild pitch, stolen base with a run) - a pitch
  late in such a PA is thrown into a score this model doesn't capture,
  since the state only updates at PA boundaries. Rare; not scoped for v1
  of win-expectancy attribution.

  Filtered to is_complete - StatsAPI can carry an in-progress placeholder
  play for a live game's current at-bat with no result yet.

  OUTS: post_outs is StatsAPI's count after the play; pre_outs, the outs
  the batter walked up with, lags it within the half-inning (0 for the
  first plate appearance of a half). Use this, not stg_pitch.outs: Savant
  reports 1 for a plate appearance that starts with none out and ends in
  an out (verified 2026-10-03 - the game's leadoff hitter "starts" with
  one out in 3,413 of 4,913 Final games).

  RUNNERS likewise: pre_on_1b..3b lag StatsAPI's runners-after-the-play
  within the half (bases empty for its first plate appearance; the
  regular season's extra-inning runner on second is not represented).
  Savant's runnerOn* on a plate appearance's first pitch miss a runner who
  just reached about half the time.
#}

select
    game_pk,
    at_bat_number,
    half_inning,
    inning,
    event,
    away_score                                              as post_away_score,
    home_score                                               as post_home_score,
    coalesce(lag(away_score) over (partition by game_pk order by at_bat_number), 0) as pre_away_score,
    coalesce(lag(home_score) over (partition by game_pk order by at_bat_number), 0) as pre_home_score,
    outs                                                     as post_outs,
    coalesce(lag(outs) over half_w, 0)                       as pre_outs,
    coalesce(lag(post_on_1b) over half_w, false)             as pre_on_1b,
    coalesce(lag(post_on_2b) over half_w, false)             as pre_on_2b,
    coalesce(lag(post_on_3b) over half_w, false)             as pre_on_3b

from {{ source('ods', 'statsapi_feed_play_result') }}
where is_complete
window half_w as (partition by game_pk, inning, half_inning order by at_bat_number)
