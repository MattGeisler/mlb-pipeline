{#
  One row per umpire assignment per game. Source (StatsAPI /feed/live
  boxscore.officials) gives only identity + position - verified consistent
  across all landed games, no crew-chief flag or tenure/experience data.
  Anything about umpire experience has to be derived from our own
  accumulated game history, not sourced here.
#}

select
    game_pk,
    official_id,
    official_name,
    official_type as official_position,
    official_type = 'Home Plate' as is_home_plate

from {{ source('ods', 'statsapi_feed_official') }}
