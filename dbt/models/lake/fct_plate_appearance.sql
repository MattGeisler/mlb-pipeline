{#
  Grain: one row per plate appearance - (game_pk, at_bat_number).

  WHY THIS EXISTS AT ALL: there was no PA-grain model in this warehouse
  before, and the matchup scorecard (docs/matchup-scorecard.md) needs one
  as its ground truth. CLAUDE.md fact #14 is the trap this model closes:
  stg_pitch.events carries the PA's outcome stamped on EVERY pitch of that
  PA, not just the terminal one, so a naive count of events='Strikeout'
  over stg_pitch returns roughly five times the real number. Taking the
  last pitch per (game_pk, at_bat_number) is what makes the count true -
  verified here at 168,992 regular-season PAs and 22.0% strikeouts for
  2026, which matches reality.

  outcome_class is the six-way target the matchup model projects, plus a
  mandatory residual:

    K    strikeout (including strikeout-double-play)
    BB   walk, intentional walk
    HIT  single, double, triple
    HR   home run
    GB   ball in play, on the ground, not a hit
    AIR  ball in play, in the air, not a hit
    OTHER  everything else

  OTHER is not a dumping ground to be ignored - it is load-bearing. It
  carries hit-by-pitch, catcher interference, reached-on-error, and the
  at-bats that ended because a runner was retired mid-PA (caught stealing,
  pickoff) rather than because the plate appearance resolved. Any consumer
  computing outcome shares must keep it, or the six modelled classes will
  silently be renormalised against a denominator that isn't 1.

  GB/AIR split uses launch_angle (<10 degrees is a grounder), NOT the
  event name, because that is the same definition the model's own batted-
  ball component uses - keeping ground truth and prediction on one
  definition is what makes the phase-3 calibration comparison meaningful.
  The event name is only a fallback for the ~0.5% of balls in play with no
  launch_angle (data-sources.md: the tracking fields are structurally
  null on a small minority, not defective). Hits and home runs are taken
  from the event name and never from geometry - a 5-degree line-drive
  single is a HIT, not a GB.

  times_through_order counts this batter's appearances against this
  pitcher within this game, capped at 3. It is derived purely from the
  sequence of plate appearances, NOT from Savant's unextracted
  pitcher_time_thru_order field - so it needs no new ingest, and it stays
  computable from what is already in the warehouse. Measured on 2026
  starter-faced PAs, strikeout rate falls 24.2% -> 20.6% -> 19.5% across
  the three times through, which reproduces the published effect and is
  larger than the entire matchup signal the model is trying to detect
  (docs/matchup-scorecard.md section 4.5). Capped at 3 because the 4th
  time through is 500 PAs league-wide - too thin to estimate separately,
  and folding it into the 3rd is the conservative direction.

  is_vs_starter marks the plate appearances faced against the pitcher who
  opened for that fielding team, which is the population the phase-3
  backtest scores (57% of all PAs - a pregame card can only project the
  starter). The starter is the pitcher of that team's lowest at_bat_number
  in the game rather than anything in the schedule feed, so it needs no
  probables ingest and it is right even when the announced starter was
  scratched.

  MATERIALIZATION: incremental, delete+insert on game_pk with a 7-day
  lookback measured from max(official_date) in the target - the same shape
  and the same reasoning as fct_called_pitch and stg_pitch (see their
  headers). Per-game replacement is required, not merely convenient: every
  window function here (terminal-pitch pick, times-through-order, starter
  identification) is partitioned within a game, so a game must be rebuilt
  whole or not at all. A key-matched merge on (game_pk, at_bat_number)
  would leave a stale PA behind when Statcast restates a game into fewer
  at-bats.
#}

{{ config(
    materialized='incremental',
    incremental_strategy='delete+insert',
    unique_key='game_pk',
    on_schema_change='sync_all_columns',
) }}

with pitches as (
    select *
    from {{ ref('stg_pitch') }}

    {% if is_incremental() %}
        where official_date >= (
            select max(official_date) - interval '7 days' from {{ this }}
        )
    {% endif %}
),

-- One row per PA: the terminal pitch carries the outcome, and everything
-- else about the PA is constant across its pitches.
terminal as (
    select
        *,
        row_number() over (
            partition by game_pk, at_bat_number
            order by pitch_number desc
        ) as rn,
        count(*) over (partition by game_pk, at_bat_number) as pitches_in_pa
    from pitches
),

pa as (
    select
        game_pk,
        at_bat_number,
        official_date,
        game_date,
        game_year,
        location_basis,
        tracking_era,
        inning,
        half_inning,
        outs,
        batter,
        batter_name,
        stand,
        pitcher,
        pitcher_name,
        p_throws,
        team_batting_id,
        team_fielding_id,
        pitches_in_pa,
        events,
        launch_speed,
        launch_angle
    from terminal
    where rn = 1
),

sequenced as (
    select
        pa.*,
        -- Capped at 3: the 4th time through is ~500 PAs league-wide in
        -- 2026, too thin to estimate on its own.
        least(
            row_number() over (
                partition by game_pk, pitcher, batter
                order by at_bat_number
            ),
            3
        ) as times_through_order,
        -- The pitcher who opened for this fielding team in this game.
        first_value(pitcher) over (
            partition by game_pk, team_fielding_id
            order by at_bat_number
            rows between unbounded preceding and unbounded following
        ) as starting_pitcher
    from pa
)

select
    s.* exclude (starting_pitcher),
    s.pitcher = s.starting_pitcher as is_vs_starter,
    case
        when s.events in ('Strikeout', 'Strikeout Double Play') then 'K'
        when s.events in ('Walk', 'Intent Walk')                then 'BB'
        when s.events = 'Home Run'                              then 'HR'
        when s.events in ('Single', 'Double', 'Triple')         then 'HIT'
        -- Balls in play that did not go for a hit. Split by launch_angle
        -- first (the model's own definition), event name only as fallback
        -- when the tracking fields are null.
        when s.events in (
            'Groundout', 'GIDP', 'Forceout', 'Double Play', 'Bunt Groundout',
            'Fielders Choice', 'Fielders Choice Out', 'Sac Bunt', 'Triple Play',
            'Flyout', 'Pop Out', 'Lineout', 'Sac Fly', 'Bunt Pop Out',
            'Bunt Lineout', 'Sac Fly Double Play', 'Field Error'
        ) then
            case
                when s.launch_angle is not null then
                    case when s.launch_angle < {{ var('matchup_ground_ball_angle') }}
                         then 'GB' else 'AIR' end
                when s.events in (
                    'Flyout', 'Pop Out', 'Lineout', 'Sac Fly', 'Bunt Pop Out',
                    'Bunt Lineout', 'Sac Fly Double Play'
                ) then 'AIR'
                else 'GB'
            end
        else 'OTHER'
    end as outcome_class

from sequenced s
