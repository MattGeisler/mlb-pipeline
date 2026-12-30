{#
  One row per swing Savant's bat tracking measured, from the per-game
  search CSV (ods.savant_bat_pitch, every column text until here).

  Same (game_pk, at_bat_number, pitch_number) grain as stg_pitch, both
  1-indexed Savant numbering, so it joins straight on. Deliberately a
  separate model and NOT new stg_pitch columns: stg_pitch's JSON re-parse
  cost scales with its column count (CLAUDE.md, "Operating the
  pipeline"), while this reads plain text columns and costs nothing.

  Filtered to rows with bat_speed: a take has no swing, and a swing the
  system failed to track has nothing to add. Spring/exhibition excluded
  (fact #6). Units as Savant publishes them: bat_speed mph, swing_length
  ft, attack_angle / attack_direction / swing_path_tilt degrees, the
  intercept offsets inches (contact point relative to the batter).

  plate_x / plate_z are carried for convenience and follow fact #2: any
  aggregate spanning 2025 and 2026 must not mix them. The swing metrics
  themselves are bat measurements, not plate coordinates.
#}

select
    game_pk::bigint                                         as game_pk,
    at_bat_number::bigint                                   as at_bat_number,
    pitch_number::bigint                                    as pitch_number,
    game_date::date                                         as game_date,
    batter::bigint                                          as batter,
    pitcher::bigint                                         as pitcher,
    stand,
    p_throws,
    pitch_type,
    description,
    try_cast(plate_x as double)                             as plate_x,
    try_cast(plate_z as double)                             as plate_z,
    try_cast(bat_speed as double)                           as bat_speed,
    try_cast(swing_length as double)                        as swing_length,
    try_cast(attack_angle as double)                        as attack_angle,
    try_cast(attack_direction as double)                    as attack_direction,
    try_cast(swing_path_tilt as double)                     as swing_path_tilt,
    try_cast(intercept_ball_minus_batter_pos_x_inches as double) as intercept_x_in,
    try_cast(intercept_ball_minus_batter_pos_y_inches as double) as intercept_y_in

from {{ source('ods', 'savant_bat_pitch') }}
where try_cast(bat_speed as double) is not null
  and game_type not in ('S', 'E')
