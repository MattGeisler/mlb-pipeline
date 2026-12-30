{#
  Regression test for the bug found 2026-09-07 (CLAUDE.md fact #8):
  pitch-timer-violation entries in Savant's /gf have no pitch_number and
  were briefly overcounted as real pitches, which tripped the ingestion
  completeness guard against StatsAPI. This re-asserts the same
  cross-source pitch count at the staging layer, so a regression here
  (e.g. someone loosens the WHERE clause in stg_pitch) gets caught by
  `dbt test` even if the ingestion-time guard is ever bypassed.

  WHICH STAGE THIS RUNS IN MATTERS. It reads a DI model (stg_pitch) and an
  ODS source, so it is only meaningful once BOTH have been rebuilt - that is,
  in test_di, after build_di. dbt's eager indirect selection also pulls it
  into `--select source:ods`, where stg_pitch is still one step stale, so
  orchestration/definitions.py excludes it from test_ods explicitly. Do not
  remove that exclusion: it fails there on real, correct data whenever the two
  layers fall out of lockstep (verified 2026-09-15, after a day's ingestion
  pause).

  Restricted to Final games only - found live via realtime sync the same
  day this test was written: a Live game legitimately fails this check,
  because Savant /gf and StatsAPI feed/live are fetched as two separate
  HTTP calls a moment apart, and a real pitch can land in between them.
  That's expected mid-game noise, not a bug - the ingestion-time guard
  already only asserts completeness on Final games (require_final), and
  this test needs to match that scope or it fails every single realtime
  tick during an in-progress game.
#}
with staged as (
    select game_pk, count(*) as staged_pitches
    from {{ ref('stg_pitch') }}
    group by 1
),
independent as (
    select game_pk, count(*) as feed_pitches
    from {{ source('ods', 'statsapi_feed_pitch') }}
    group by 1
),
final_games as (
    select game_pk
    from {{ ref('stg_game') }}
    where status = 'Final'
)

select
    staged.game_pk,
    staged.staged_pitches,
    independent.feed_pitches
from staged
join independent using (game_pk)
join final_games using (game_pk)
where staged.staged_pitches != independent.feed_pitches
