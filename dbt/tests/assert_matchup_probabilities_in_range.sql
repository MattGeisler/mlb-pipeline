{#
  No probability anywhere in the matchup model may fall outside [0, 1].

  Not a formality: the model transfers league effects onto player rates on
  the odds scale and clamps the swing-outcome remainder at zero
  (fct_matchup_projection, step 1). Those guards exist precisely because
  independently-adjusted conditional rates can otherwise sum past one and
  produce a negative in-play probability - which would then flow through
  the count chain into a distribution that still sums to one and still
  looks publishable. This asserts the guards are actually holding.
#}

with league as (
    select 'agg_league_pitch_rates' as model_name, unnest([
        p_swing, p_called_strike_given_take, p_hit_by_pitch_given_take,
        p_miss_given_swing, p_foul_given_swing,
        p_ground_given_in_play, p_air_given_in_play,
        p_hit_given_in_play, p_home_run_given_in_play,
        p_swing_marginal, p_miss_given_swing_marginal, p_foul_given_swing_marginal,
        p_miss_given_swing_zone, p_foul_given_swing_zone
    ]) as p
    from {{ ref('agg_league_pitch_rates') }}
),

batter_swing as (
    select 'agg_batter_swing_profile', unnest([p_swing, evidence_weight])
    from {{ ref('agg_batter_swing_profile') }}
),

batter_contact as (
    select 'agg_batter_contact', unnest([
        p_miss_given_swing, p_foul_given_swing,
        p_ground_given_in_play, p_air_given_in_play,
        p_hit_given_in_play, p_home_run_given_in_play
    ])
    from {{ ref('agg_batter_contact') }}
),

pitcher_contact as (
    select 'agg_pitcher_contact', unnest([
        p_swing_against, p_miss_given_swing, p_foul_given_swing,
        p_ground_given_in_play, p_air_given_in_play,
        p_hit_given_in_play, p_home_run_given_in_play
    ])
    from {{ ref('agg_pitcher_contact') }}
),

arsenal as (
    select 'agg_pitcher_arsenal', unnest([p_mix, evidence_weight])
    from {{ ref('agg_pitcher_arsenal') }}
),

projection as (
    select 'fct_matchup_projection', unnest([
        p_strikeout, p_walk, p_ground_out, p_air_out,
        p_hit, p_home_run, p_hit_by_pitch
    ])
    from {{ ref('fct_matchup_projection') }}
),

-- The card's zone picture. xba_on_contact is a shrunk MEAN of Statcast
-- xBA rather than a probability, but it shares the unit interval and the
-- same failure mode - a null or an out-of-range value would be drawn as
-- a colour rather than raising anything.
batter_zone as (
    select 'agg_batter_zone_cell', unnest([
        share_of_pitches_seen, p_swing, p_miss_given_swing,
        p_barrel_given_swing, xba_on_contact,
        league_p_swing, league_p_miss_given_swing,
        league_p_barrel_given_swing, league_xba_on_contact
    ])
    from {{ ref('agg_batter_zone_cell') }}
),

-- p_miss_given_swing is deliberately nullable here (too few swings with
-- this pitch to support a rate), so it is excluded rather than asserted
-- not-null. The shares and zone rate are not nullable.
pitcher_zone as (
    select 'agg_pitcher_zone_shape', unnest([
        share_of_pitches, p_in_zone
    ])
    from {{ ref('agg_pitcher_zone_shape') }}
)

select * from (
    select * from league
    union all select * from batter_swing
    union all select * from batter_contact
    union all select * from pitcher_contact
    union all select * from arsenal
    union all select * from projection
    union all select * from batter_zone
    union all select * from pitcher_zone
)
where p is null or p < 0 or p > 1
