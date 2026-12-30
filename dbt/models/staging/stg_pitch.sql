{#
  Typed, deduped, conformed pitch grain. One row per physical pitch.

  Excludes pitch-timer-violation pseudo-pitches (pitch_number IS NULL) —
  CLAUDE.md fact #8: an automatic ball/strike from a clock violation lands
  as an entry in ods.savant_gf_pitch with no pitch_number and no location
  data, because no ball was thrown.

  location_basis and tracking_era are attached here, not left for gold, so
  no downstream aggregate can forget them — CLAUDE.md fact #2: plate_x/
  plate_z moved from front-of-plate (<=2025) to middle-of-plate (2026+)
  when ABS went league-wide, and sz_top/sz_bot went from stringer-set to
  ABS-derived. Any zone metric spanning the boundary compares two
  different coordinate systems unless partitioned on this column.

  ods.savant_gf_pitch carries a raw JSON blob per pitch, not a flattened
  struct (see that model's own build note) — every field here is pulled
  out with ->> (json_extract_string) or ::TYPE casts instead of native
  dot-access. Several fields are VARCHAR in the source JSON despite being
  numeric (launch_speed, hit_distance, xba, ...) — try_cast defensively
  since this is an undocumented endpoint and schema drift is expected.

  official_date/game_date come from a join to stg_game, not from
  savant_gf_pitch itself - that source carries only a season `year`
  (e.g. 2025), no calendar date at all. Without this join there's no way
  to say which day a pitch was thrown, let alone trend anything by date.
  Joining stg_game (deduped to one row per game_pk) rather than the raw
  schedule source directly - see that model's header for why: the raw
  source can carry more than one row per game_pk, which fanned out into
  ~10,500 duplicate pitch rows at full backfill scale. The same dedup
  matters here for win expectancy too, not just for date - a duplicated
  schedule row would double-count pre_score_batting/pre_score_fielding
  the same way it doubled pitches.

  pre_score_batting/pre_score_fielding: the score a pitch is thrown into,
  reoriented from home/away (stg_play_result) to batting/fielding by
  comparing team_batting_id against stg_game's home_team_id. Left join,
  not inner - stg_play_result depends on StatsAPI /feed/live landing for
  the game, a separate ingest path from Savant /gf, so a pitch can exist
  here before its score does. Win-expectancy models downstream must treat
  a null pre_score as "not yet available", never coalesce it to 0-0 -
  that would silently misrepresent a real score gap as a tied game.

  count entering the pitch. Savant's own `balls`/`strikes` fields are NOT
  the count after this pitch resolves despite the naming - verified
  empirically they're numerically identical to pre_balls/pre_strikes on
  every pitch. The actual post-pitch count has to be derived from the
  call itself (was_called_strike ? pre_strikes+1 : pre_balls+1) -
  fct_called_pitch does this rather than trusting a source field that
  looks like it means something it doesn't.

  MATERIALIZATION: an incremental TABLE, not a view like the rest of
  staging. Every column above is a json_extract over ods.savant_gf_pitch's
  opaque `pitch` blob - ~60 of them, across 1.37M rows - and as a view
  that whole cost was paid again by every single consumer. Measured on
  burrow 2026-09-12: fct_called_pitch 283s and dim_win_expectancy 35s were
  mostly this, and test_di's 84s was ~15 stg_pitch tests each re-doing it
  from scratch (assert_stg_pitch_unique_key alone took 21s). Roughly
  eighteen full JSON passes per run, for a table whose contents change by
  ~0.3% a day.

  delete+insert on `game_pk`, not merge on (game_pk, at_bat_number,
  pitch_number) as CLAUDE.md fact #4 describes: a game is the atomic unit
  of restatement here, and replacing it wholesale also handles a pitch
  DISAPPEARING from a restated game (reclassified as a pitch-timer
  violation, say), which a key-matched merge would silently leave behind
  as an orphan. Per-game replacement is a superset of merge's semantics,
  and it's the same shape as the ODS layer's own incremental splice.

  The 7-day lookback window is fact #4's, and it's measured from the data
  (max(official_date) in this table) rather than from wall-clock today -
  so a pipeline that's been down for a fortnight still catches up on
  everything it missed instead of skipping straight past it.
#}

{{ config(
    materialized='incremental',
    incremental_strategy='delete+insert',
    unique_key='game_pk',
) }}

select
    p.game_pk,
    (p.pitch ->> '$.ab_number')::bigint         as at_bat_number,
    (p.pitch ->> '$.pitch_number')::bigint      as pitch_number,
    (p.pitch ->> '$.play_id')::uuid             as play_id,
    (p.pitch ->> '$.year')::bigint              as game_year,
    sched.official_date,
    sched.game_date,
    case when (p.pitch ->> '$.year')::bigint >= 2026 then 'mid_plate' else 'front_plate' end
                                                  as location_basis,
    case
        when (p.pitch ->> '$.year')::bigint >= 2023 then 'bat_tracking'
        when (p.pitch ->> '$.year')::bigint >= 2017 then 'statcast'
        else 'pitchfx'
    end                                           as tracking_era,

    -- game state
    (p.pitch ->> '$.inning')::bigint             as inning,
    p.pitch ->> '$.half_inning'                  as half_inning,
    (p.pitch ->> '$.outs')::bigint               as outs,
    p.pitch ->> '$.stand'                        as stand,
    p.pitch ->> '$.p_throws'                     as p_throws,
    (p.pitch ->> '$.batter')::bigint             as batter,
    p.pitch ->> '$.batter_name'                  as batter_name,
    (p.pitch ->> '$.pitcher')::bigint            as pitcher,
    p.pitch ->> '$.pitcher_name'                 as pitcher_name,
    (p.pitch ->> '$.catcher')::bigint            as catcher,
    p.pitch ->> '$.catcher_name'                 as catcher_name,
    (p.pitch ->> '$.team_batting_id')::bigint    as team_batting_id,
    (p.pitch ->> '$.team_fielding_id')::bigint   as team_fielding_id,

    -- score entering the pitch, batting/fielding frame - see header
    case
        when (p.pitch ->> '$.team_batting_id')::bigint = sched.home_team_id then pr.pre_home_score
        else pr.pre_away_score
    end                                           as pre_score_batting,
    case
        when (p.pitch ->> '$.team_batting_id')::bigint = sched.home_team_id then pr.pre_away_score
        else pr.pre_home_score
    end                                           as pre_score_fielding,

    -- count: pre_* is entering the pitch - see header for why there's no
    -- count_post_balls/count_post_strikes here
    (p.pitch ->> '$.pre_balls')::bigint          as count_pre_balls,
    (p.pitch ->> '$.pre_strikes')::bigint        as count_pre_strikes,

    -- call / result
    p.pitch ->> '$.call'                         as call,
    p.pitch ->> '$.call_name'                    as call_name,
    p.pitch ->> '$.description'                  as description,
    p.pitch ->> '$.result_code'                  as result_code,
    p.pitch ->> '$.pitch_call'                   as pitch_call,
    p.pitch ->> '$.result'                       as result,
    p.pitch ->> '$.events'                       as events,
    (p.pitch ->> '$.is_strike_swinging')::boolean as is_strike_swinging,

    -- pitch classification
    p.pitch ->> '$.pitch_type'                   as pitch_type,
    p.pitch ->> '$.pitch_name'                   as pitch_name,

    -- zone and location (see location_basis above)
    (p.pitch ->> '$.zone')::bigint               as zone,
    (p.pitch ->> '$.isInZone')::boolean          as is_in_zone,
    (p.pitch ->> '$.savantIsInZone')::boolean    as savant_is_in_zone,
    (p.pitch ->> '$.plate_x')::double            as plate_x,
    (p.pitch ->> '$.plate_z')::double            as plate_z,
    (p.pitch ->> '$.sz_top')::double             as sz_top,
    (p.pitch ->> '$.sz_bot')::double             as sz_bot,
    (p.pitch ->> '$.sz_depth')::bigint           as sz_depth,
    (p.pitch ->> '$.sz_width')::bigint           as sz_width,

    -- velocity / movement, standard units (mph, inches)
    (p.pitch ->> '$.start_speed')::double        as start_speed,
    (p.pitch ->> '$.end_speed')::double          as end_speed,
    (p.pitch ->> '$.extension')::double          as extension,
    (p.pitch ->> '$.spin_rate')::bigint          as spin_rate,
    (p.pitch ->> '$.breakXInches')::double       as break_x_inches,
    (p.pitch ->> '$.breakZInducedInches')::double as break_z_induced_inches,
    (p.pitch ->> '$.breakZWithGravityInches')::double as break_z_with_gravity_inches,
    (p.pitch ->> '$.pfxX')::double                as pfx_x,
    (p.pitch ->> '$.pfxZ')::double                as pfx_z,

    -- batted ball — null unless the ball was put in play (structural, not a defect)
    try_cast(p.pitch ->> '$.launch_speed' as double)  as launch_speed,
    try_cast(p.pitch ->> '$.launch_angle' as double)  as launch_angle,
    try_cast(p.pitch ->> '$.hit_distance' as double)  as hit_distance,
    try_cast(p.pitch ->> '$.xba' as double)           as estimated_ba,
    (p.pitch ->> '$.hc_x')::double                 as hc_x,
    (p.pitch ->> '$.hc_x_ft')::double              as hc_x_ft,
    (p.pitch ->> '$.hc_y')::double                 as hc_y,
    (p.pitch ->> '$.hc_y_ft')::double              as hc_y_ft,
    (p.pitch ->> '$.is_barrel')::boolean            as is_barrel,

    -- bat tracking — null before 2023 or on a take (structural, not a defect)
    (p.pitch ->> '$.batSpeed')::double            as bat_speed,

    -- context
    (p.pitch ->> '$.is_abs_challenge')::boolean   as is_abs_challenge,
    (p.pitch ->> '$.isSword')::boolean            as is_sword,
    -- absent in the source JSON when there's no runner, never observed as
    -- an explicit false — coalescing is an inference, not a documented fact
    coalesce((p.pitch ->> '$.runnerOn1B')::boolean, false) as runner_on_1b,
    coalesce((p.pitch ->> '$.runnerOn2B')::boolean, false) as runner_on_2b,
    coalesce((p.pitch ->> '$.runnerOn3B')::boolean, false) as runner_on_3b

from {{ source('ods', 'savant_gf_pitch') }} as p
left join {{ ref('stg_game') }} as sched
    on sched.game_pk = p.game_pk
left join {{ ref('stg_play_result') }} as pr
    on pr.game_pk = p.game_pk
    and pr.at_bat_number = (p.pitch ->> '$.ab_number')::bigint
where (p.pitch ->> '$.pitch_number') is not null

{% if is_incremental() %}
    -- Restrict by game_pk, not by a predicate on an extracted column: the
    -- point is to never evaluate the ~60 json_extracts on the other 4,600+
    -- games at all, and game_pk is the one column that comes from the hive
    -- partition path rather than out of the JSON blob.
    and p.game_pk in (
        select game_pk
        from {{ ref('stg_game') }}
        where official_date >= (
            select max(official_date) - interval '7 days' from {{ this }}
        )
    )
{% endif %}
