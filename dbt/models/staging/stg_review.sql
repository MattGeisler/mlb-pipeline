{#
  One row per pitch that had an instant-replay review attached, from
  StatsAPI feed/live's per-playEvent reviewDetails - richer than Savant
  /gf's is_abs_challenge flag, which only says a review happened, not the
  outcome. Not exclusively ABS ball/strike challenges - reviewType 'MJ'
  shows up on checked-swing appeals too (verified: three real examples
  where the final result was 'Foul', not a ball/strike take). That's
  fine here since fct_called_pitch only joins pitches already restricted
  to taken calls (ball/blocked_ball/called_strike) - a swing-appeal
  review naturally never matches that grain.

  Join key mapping verified empirically against a real challenged pitch
  (game_pk 823079): StatsAPI's atBatIndex is 0-indexed, Savant's
  at_bat_number is 1-indexed for the same at-bat (atBatIndex 29 ==
  at_bat_number 30, pitchNumber matches directly).

  Verified against real overturned examples (game_pk 778566 ab 34 pitch
  2, among 74 found at full backfill scale): of 193 pitches Savant flags
  is_abs_challenge, 129 matched a reviewDetails record here, and 74 of
  those were actually overturned - i.e. the pitch_call fct_called_pitch
  otherwise treats as correct (CLAUDE.md: Savant records the
  post-correction state, not the original human call) was, for those 74,
  a genuine miscall by the original human umpire.
#}

select
    game_pk,
    (play_about ->> '$.atBatIndex')::bigint + 1           as at_bat_number,
    (event ->> '$.pitchNumber')::bigint                    as pitch_number,
    (event ->> '$.reviewDetails.isOverturned')::boolean    as is_overturned,
    event ->> '$.reviewDetails.reviewType'                 as review_type,
    (event ->> '$.reviewDetails.challengeTeamId')::bigint  as challenge_team_id,
    (event ->> '$.reviewDetails.player.id')::bigint        as challenger_id,
    event ->> '$.reviewDetails.player.fullName'            as challenger_name

from {{ source('ods', 'statsapi_feed_pitch') }}
where (event ->> '$.details.hasReview')::boolean
