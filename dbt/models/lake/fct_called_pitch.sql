{#
  Grain: one row per taken pitch (ball / blocked_ball / called_strike) -
  the pitches where the home-plate umpire actually made a ball/strike
  judgment call. Swings, fouls, and hit-into-play are excluded because
  there's no call to grade; hit_by_pitch is excluded too since it's a
  different kind of outcome, not a ball/strike decision.

  should_be_strike uses the touching-the-zone rule (CLAUDE.md fact #3),
  not center-of-ball: a pitch is a strike if any part of the ball crosses
  the zone. The horizontal threshold (8.5" plate half-width + 1.45" ball
  radius = 0.829 ft) is the empirically-verified 50% called-strike
  crossover from data-sources.md. The same ball-radius padding is applied
  to sz_top/sz_bot on the vertical axis, since the rule is a physical
  property of the ball being a sphere, not something separately fit per
  axis - not independently verified the way the horizontal number was.

  Sanity-checked against the 4 games in di.stg_pitch: 94.0% accuracy
  (33/547 miscalled), ball_called_strike (12) vs strike_called_ball (21)
  roughly balanced - in line with data-sources.md's ~5.4% miscall rate,
  not the 25:1 asymmetry a center-of-ball rule produces.

  miscall_type values are named for what literally happened
  (ball_called_strike, strike_called_ball) rather than "stolen"/"lost" -
  self-describing without requiring the baseball-slang convention that a
  stolen strike favors the pitcher and a lost strike favors the batter.

  ABS challenge handling: Savant's is_abs_challenge flag only says a pitch
  was challenged, not the outcome, and the pitch_call/plate_x/plate_z it
  carries for a challenged pitch already reflect the POST-REVIEW corrected
  state, not what the human plate umpire actually called in real time -
  confirmed empirically (all 193 is_abs_challenge=true pitches at full
  backfill scale showed is_correct=true under the naive computation, which
  is implausible at a ~94% baseline accuracy rate). stg_review carries
  StatsAPI's reviewDetails.isOverturned per pitch, the actual outcome
  signal. Of 193 challenged pitches, 129 matched a reviewDetails record
  and 74 of those were genuinely overturned (the other 64 unmatched are a
  known, not-yet-closed gap - see CLAUDE.md).

  When a pitch was overturned, the recorded pitch_call is the CORRECTED
  call, so the original human call was the opposite of was_called_strike -
  is_correct is forced false and miscall_type is set to what the original
  human umpire actually got wrong, rather than what the naive computation
  (which only sees the corrected state) would call it.

  Win-expectancy attribution (we_impact_batting) joins dim_win_expectancy
  twice - once at the count the actual call produced, once at the count
  the correct call would have produced - holding inning/half/outs/bases/
  score fixed, since a ball/strike call by itself only ever changes the
  count. we_impact_batting is actual WE minus counterfactual WE, from the
  batting team's perspective: positive means the miscall helped the
  batting team (an undeserved ball), negative means it hurt them (an
  undeserved strike). This is independent of the ABS-overturn logic above
  and uses was_called_strike/should_be_strike as recorded (i.e. already
  corrected for an overturned pitch) - for the 74 overturned pitches this
  naturally comes out near 0, which is the right answer: the review
  already neutralized the human error's effect on the actual game. What
  is_correct/miscall_type track (the original human umpire's error) and
  what we_impact_batting tracks (the final recorded call's cost) are
  deliberately different questions.

  Scope boundary: this only covers miscalls where NEITHER the actual nor
  the correct call would have ended the plate appearance (ball four or
  strike three) - is_pa_ending_miscall flags the rest, with we_impact_
  batting left null for them. A PA-ending miscall changes the base-out
  state (a walk puts a runner on, a strikeout removes the batter), which
  this count-only WE table has no way to represent - that needs a full
  base-out state transition model, not built yet.

  MATERIALIZATION: incremental, delete+insert on game_pk, 7-day lookback -
  the same shape and the same reasoning as stg_pitch's (see its header).
  A full rebuild of this model was 283s of a 12-minute realtime tick,
  re-grading all 710k called pitches to pick up a couple of hundred new
  ones.

  Per-game replacement rather than a key-matched merge matters more here
  than it does upstream, because this model FILTERS: a pitch restated from
  called_strike to foul, or one that loses its plate_x to a tracking
  dropout, legitimately stops belonging in this table. Merging on
  (game_pk, at_bat_number, pitch_number) would never revisit that row and
  would leave it sitting here, graded, forever. Deleting the whole game
  first means the fact table always reflects exactly what the current
  staging rows say - including their absence.

  dim_win_expectancy is deliberately NOT rebuilt on a realtime tick (see
  the --exclude in orchestration/definitions.py), so an incremental run
  and the rows already in this table are both attributed against the SAME
  win-probability snapshot. Rebuilding the dim every tick while only
  re-grading the newest games would be the genuinely wrong combination:
  today's pitches would carry WE from a dim that yesterday's pitches were
  never re-scored against. The nightly reconciliation full-refreshes both
  together, which is what keeps the whole table internally consistent.
#}

{{ config(
    materialized='incremental',
    incremental_strategy='delete+insert',
    unique_key='game_pk',
    on_schema_change='sync_all_columns',
) }}

{% set half_plate_ft = 8.5 / 12 %}
{% set ball_radius_ft = 1.45 / 12 %}
{% set score_diff_cap = var('we_score_diff_cap') %}

with taken as (
    select *
    from {{ ref('stg_pitch') }}
    where pitch_call in ('ball', 'blocked_ball', 'called_strike')
        -- Genuinely missing in the source for a tiny fraction of pitches
        -- (141/~512k called pitches at full 2025+2026 backfill scale,
        -- ~0.03%) - verified against the raw JSON directly, not an
        -- extraction bug: a real Hawk-Eye tracking dropout, structural
        -- like the other genuinely-missing fields data-sources.md
        -- documents, not a defect. A pitch fct_called_pitch can't grade
        -- doesn't belong in a fact table whose whole purpose is grading -
        -- excluded here rather than carried through as null should_be_strike.
        and plate_x is not null
        and plate_z is not null

    {% if is_incremental() %}
        -- stg_pitch is a table by the time we get here, so filtering on
        -- official_date directly is cheap - no JSON to re-extract, unlike
        -- the game_pk-shaped predicate stg_pitch itself needs.
        and official_date >= (
            select max(official_date) - interval '7 days' from {{ this }}
        )
    {% endif %}
),

graded as (
    select
        game_pk,
        at_bat_number,
        pitch_number,
        game_year,
        official_date,
        game_date,
        location_basis,
        tracking_era,
        inning,
        half_inning,
        outs,
        stand,
        p_throws,
        batter,
        batter_name,
        pitcher,
        pitcher_name,
        team_batting_id,
        team_fielding_id,
        pre_score_batting,
        pre_score_fielding,
        runner_on_1b,
        runner_on_2b,
        runner_on_3b,
        count_pre_balls,
        count_pre_strikes,
        pitch_type,
        plate_x,
        plate_z,
        sz_top,
        sz_bot,
        pitch_call,
        is_abs_challenge,
        pitch_call = 'called_strike' as was_called_strike,
        (
            abs(plate_x) <= {{ half_plate_ft }} + {{ ball_radius_ft }}
            and plate_z between sz_bot - {{ ball_radius_ft }} and sz_top + {{ ball_radius_ft }}
        ) as should_be_strike
    from taken
),

with_we_state as (
    select
        g.*,
        -- actual and counterfactual next-count, holding everything else
        -- fixed - see model header. NOT sourced from stg_pitch's
        -- count_post_balls/strikes: verified those are numerically just
        -- pre_balls/pre_strikes again (a Savant /gf naming trap, not the
        -- real post-pitch count), so the real next count has to be
        -- derived from the call itself, same formula for both.
        case when was_called_strike then count_pre_balls else count_pre_balls + 1 end     as actual_balls,
        case when was_called_strike then count_pre_strikes + 1 else count_pre_strikes end as actual_strikes,
        case when should_be_strike then count_pre_balls else count_pre_balls + 1 end     as counterfactual_balls,
        case when should_be_strike then count_pre_strikes + 1 else count_pre_strikes end as counterfactual_strikes,
        least(inning, 9)                                                    as inning_bucket,
        (runner_on_1b::int * 4 + runner_on_2b::int * 2 + runner_on_3b::int) as base_state,
        greatest(least(pre_score_batting - pre_score_fielding, {{ score_diff_cap }}), -{{ score_diff_cap }}) as score_diff

    from graded g
),

with_pa_ending_flag as (
    select
        m.*,
        -- ball four or strike three, on either the actual or the correct
        -- call, ends the PA - out of scope for we_impact_batting (see
        -- model header). Uses was_called_strike/should_be_strike
        -- agreement as the correctness check here (not the ABS-aware
        -- is_correct computed below, which doesn't exist yet at this
        -- point in the pipeline) - fine, since a pitch this check calls
        -- "correct" trivially has actual_balls/strikes ==
        -- counterfactual_balls/strikes either way, so it's never
        -- actually PA-ending-relevant.
        (was_called_strike != should_be_strike)
        and (
            actual_balls = 4 or actual_strikes = 3
            or counterfactual_balls = 4 or counterfactual_strikes = 3
        )                                                              as is_pa_ending_miscall

    from with_we_state m
)

select
    f.* exclude (inning_bucket, base_state, score_diff, actual_balls, actual_strikes, counterfactual_balls, counterfactual_strikes),
    coalesce(r.is_overturned, false)            as was_overturned,
    case
        -- An overturned pitch's stored call is already the corrected one -
        -- the original human call was the opposite, so it's wrong by
        -- definition regardless of what the naive comparison below says.
        when r.is_overturned then false
        else f.was_called_strike = f.should_be_strike
    end                                          as is_correct,
    case
        when r.is_overturned and f.was_called_strike then 'strike_called_ball'
        when r.is_overturned and not f.was_called_strike then 'ball_called_strike'
        when f.was_called_strike = f.should_be_strike then 'correct'
        when f.was_called_strike and not f.should_be_strike then 'ball_called_strike'
        when not f.was_called_strike and f.should_be_strike then 'strike_called_ball'
    end                                          as miscall_type,
    o.official_id                               as home_plate_umpire_id,
    o.official_name                             as home_plate_umpire_name,
    case when not f.is_pa_ending_miscall then we_actual.batting_team_win_probability end as we_actual_batting,
    case when not f.is_pa_ending_miscall then we_counterfactual.batting_team_win_probability end as we_counterfactual_batting,
    case
        when not f.is_pa_ending_miscall
        then we_actual.batting_team_win_probability - we_counterfactual.batting_team_win_probability
    end                                          as we_impact_batting,
    -- How much evidence stood behind this pitch's two lookups. v1's
    -- dim_win_expectancy is a raw per-cell average (see its header), so a
    -- cell holding a single observation reads 0.000 or 1.000 and a pitch
    -- graded against two such cells scores a 100-point "swing" - verified
    -- at full scale: the largest single-pitch impacts in the table are all
    -- +/-100pp off cells of n=1..7, against a median non-zero impact of
    -- 2.7pp. Consumers that sum impacts must gate on this rather than
    -- trusting the tail; nothing here drops those pitches, since the
    -- impact itself is still the best estimate available for that state.
    least(we_actual.sample_size, we_counterfactual.sample_size) as we_min_sample

from with_pa_ending_flag f
left join {{ ref('stg_official') }} o
    on o.game_pk = f.game_pk
    and o.is_home_plate
left join {{ ref('stg_review') }} r
    on r.game_pk = f.game_pk
    and r.at_bat_number = f.at_bat_number
    and r.pitch_number = f.pitch_number
left join {{ ref('dim_win_expectancy') }} we_actual
    on we_actual.half_inning = f.half_inning
    and we_actual.inning_bucket = f.inning_bucket
    and we_actual.outs = f.outs
    and we_actual.base_state = f.base_state
    and we_actual.score_diff = f.score_diff
    and we_actual.count_pre_balls = f.actual_balls
    and we_actual.count_pre_strikes = f.actual_strikes
    and not f.is_pa_ending_miscall
left join {{ ref('dim_win_expectancy') }} we_counterfactual
    on we_counterfactual.half_inning = f.half_inning
    and we_counterfactual.inning_bucket = f.inning_bucket
    and we_counterfactual.outs = f.outs
    and we_counterfactual.base_state = f.base_state
    and we_counterfactual.score_diff = f.score_diff
    and we_counterfactual.count_pre_balls = f.counterfactual_balls
    and we_counterfactual.count_pre_strikes = f.counterfactual_strikes
    and not f.is_pa_ending_miscall
