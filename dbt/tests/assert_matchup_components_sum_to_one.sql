{#
  Every distribution in the matchup model must sum to one over its group.
  matchup-scorecard.md section 5.6 makes this a first-class test on every
  component rather than a debugging step, and it is the same fail-closed
  posture the publication path already takes - applied to the one failure
  mode that produces publishable-looking nonsense instead of an error.

  Tolerance is 1e-9, i.e. floating point only. This is not a "close
  enough" check: these sums are normalised explicitly, so anything beyond
  rounding means a prior or a join is wrong, not imprecise.

  Read alongside assert_matchup_components_are_dense - sum-to-one alone
  cannot see a missing cell whose mass was renormalised away.
#}

{% set tolerance = 0.000000001 %}

with arsenal as (
    select
        'agg_pitcher_arsenal' as model_name,
        sum(p_mix)            as total
    from {{ ref('agg_pitcher_arsenal') }}
    group by pitcher, stand, balls, strikes, times_through_order
),

batter_batted_ball as (
    select
        'agg_batter_contact',
        p_ground_given_in_play + p_air_given_in_play
            + p_hit_given_in_play + p_home_run_given_in_play
    from {{ ref('agg_batter_contact') }}
),

league_batted_ball as (
    select
        'agg_league_pitch_rates',
        p_ground_given_in_play + p_air_given_in_play
            + p_hit_given_in_play + p_home_run_given_in_play
    from {{ ref('agg_league_pitch_rates') }}
),

pitcher_batted_ball as (
    select
        'agg_pitcher_contact',
        p_ground_given_in_play + p_air_given_in_play
            + p_hit_given_in_play + p_home_run_given_in_play
    from {{ ref('agg_pitcher_contact') }}
),

game_card as (
    select
        'agg_matchup_game_card',
        p_strikeout + p_walk + p_ground_out + p_air_out
            + p_hit + p_home_run + p_hit_by_pitch
    from {{ ref('agg_matchup_game_card') }}
),

card as (
    select
        'agg_matchup_card',
        p_strikeout + p_walk + p_ground_out + p_air_out
            + p_hit + p_home_run + p_hit_by_pitch
    from {{ ref('agg_matchup_card') }}
),

baseline_b2 as (
    select
        'agg_matchup_baseline (B2)',
        b2_strikeout + b2_walk + b2_ground_out + b2_air_out
            + b2_hit + b2_home_run + b2_hit_by_pitch
    from {{ ref('agg_matchup_baseline') }}
),

projection as (
    select
        'fct_matchup_projection',
        p_strikeout + p_walk + p_ground_out + p_air_out
            + p_hit + p_home_run + p_hit_by_pitch
    from {{ ref('fct_matchup_projection') }}
)

select * from (
    select * from arsenal
    union all select * from batter_batted_ball
    union all select * from league_batted_ball
    union all select * from pitcher_batted_ball
    union all select * from projection
    union all select * from card
    union all select * from game_card
    union all select * from baseline_b2
)
where total is null or abs(total - 1) > {{ tolerance }}
