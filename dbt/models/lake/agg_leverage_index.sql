{#
  Grain: one row per plate-appearance STARTING state - (half_inning,
  inning_bucket, outs, base_state, score_diff), keyed and capped the way
  dim_win_expectancy keys a state - carrying that state's leverage index.

  Leverage index (Tango's definition, measured on this warehouse's games):
  how much a plate appearance starting in this state typically moves the
  batting team's win probability, relative to the average plate
  appearance. LI 1.0 is an average at-bat, 2.0 twice as much at stake. The
  live cards post only high-leverage at-bats to X (livecards.leverage;
  account owner, 2026-10-03: "post on high leverage at bats for all MLB").

  BUILT ON StatsAPI's PLAY LOG ALONE (stg_play_result), never Savant. Two
  Savant fields were found wrong as the state a plate appearance starts
  in (2026-10-03): `outs` reads 1 for a plate appearance that starts with
  none out and ends in an out (the game's leadoff hitter "starts" with one
  out in 3,413 of 4,913 Final games), and runnerOn1B..3B on a plate
  appearance's first pitch miss a runner who just reached about half the
  time (254 of 475 singles). dim_win_expectancy reads both.

  WIN PROBABILITY IS A SMOOTH MODEL, NOT A TABLE OF STATE AVERAGES. A
  state-average table carries sampling noise, and noise in either end of a
  swing inflates every swing measured through it (E|d + e| > E|d|) - most
  of all where the true change is tiny. Built that way, a five-run lead in
  the 5th read LI 0.6 and a tied, one-out, runner-on 8th 1.2 (textbook
  ~0.2 and ~2.0) at every smoothing strength tried. Instead:
    - each base-out state's run expectancy and run variance to the end of
      the half-inning, measured here (24 states, thousands of samples each);
    - the batting side's final margin as normal, with mean = lead + this
      half's expectancy from the current base-out state + the average
      half-inning's runs for each half-inning it has left - the same for
      each the other side has left, and variance summed the same way;
    - P(win) = P(margin > 0), ties counting half, via the logistic
      approximation to the normal CDF (Phi(x) ~ 1/(1+exp(-1.702x))).
  Transitions stay observed: each plate appearance's swing is |P(win) at
  the next plate appearance's start - P(win) at its own|, from the same
  side's point of view (flipped across a half-inning change, the actual
  result after a game's last plate appearance). A plate appearance whose
  successor is missing is left out rather than read as a game's end.

  A state's index is its mean swing, shrunk toward its (half, inning,
  score) parent by leverage_shrinkage_k, over the PA-weighted mean of all.

  KNOWN LIMITATIONS: the normal model ignores the home side's last licks
  and walk-off truncation (small in the states that matter), and the
  regular season's extra-inning runner on second is not represented.
  Seasons are pooled: nothing here is location-keyed, so the 2026
  coordinate change (CLAUDE.md fact #2) does not touch it.
#}

{% set cap = var('we_score_diff_cap') %}
{% set k = var('leverage_shrinkage_k', 20) %}

with plays as (
    select
        pr.game_pk,
        pr.at_bat_number,
        pr.half_inning,
        pr.inning,
        pr.pre_outs                                                            as outs,
        (pr.pre_on_1b::int * 4 + pr.pre_on_2b::int * 2 + pr.pre_on_3b::int)    as base_state,
        case when pr.half_inning = 'top' then pr.pre_away_score  else pr.pre_home_score  end as pre_bat,
        case when pr.half_inning = 'top' then pr.pre_home_score  else pr.pre_away_score  end as pre_field,
        case when pr.half_inning = 'top' then pr.post_away_score else pr.post_home_score end as post_bat,
        case when pr.half_inning = 'top' then g.away_team_won   else g.home_team_won   end as batting_team_won
    from {{ ref('stg_play_result') }} pr
    inner join {{ ref('stg_game') }} g
        on g.game_pk = pr.game_pk
    where g.status = 'Final'
        and pr.pre_outs in (0, 1, 2)
),

half_end as (
    -- Runs the batting side scored from this plate appearance's start to
    -- the end of its half-inning.
    select *,
           max(post_bat) over (partition by game_pk, inning, half_inning) - pre_bat as runs_to_end
    from plays
    where batting_team_won is not null
),

run_states as (
    select outs, base_state,
           avg(runs_to_end)      as run_mean,
           var_samp(runs_to_end) as run_var
    from half_end
    group by 1, 2
),

inning_runs as (
    -- An average whole half-inning: the bases-empty, none-out state.
    select run_mean as half_mean, run_var as half_var
    from run_states where outs = 0 and base_state = 0
),

modelled as (
    select
        h.*,
        greatest(9 - h.inning, 0)                                          as halves_bat_left,
        greatest(9 - h.inning, 0) + case when h.half_inning = 'top' then 1 else 0 end
                                                                           as halves_field_left,
        rs.run_mean, rs.run_var
    from half_end h
    inner join run_states rs
        on rs.outs = h.outs and rs.base_state = h.base_state
),

pa as (
    select
        m.*,
        1.0 / (1.0 + exp(-1.702 *
            ((m.pre_bat - m.pre_field) + m.run_mean
             + i.half_mean * (m.halves_bat_left - m.halves_field_left))
            / sqrt(m.run_var + i.half_var * (m.halves_bat_left + m.halves_field_left))
        ))                                                                 as we_start,
        greatest(least(m.pre_bat - m.pre_field, {{ cap }}), -{{ cap }})     as score_diff,
        least(m.inning, 9)                                                 as inning_bucket,
        max(m.at_bat_number) over (partition by m.game_pk)                 as last_at_bat
    from modelled m
    cross join inning_runs i
),

swings as (
    select
        *,
        abs(
            case
                when at_bat_number = last_at_bat then batting_team_won::int
                when lead(half_inning) over w = half_inning
                     and lead(inning) over w = inning then lead(we_start) over w
                else 1 - lead(we_start) over w
            end - we_start
        )                                                                  as swing,
        lead(at_bat_number) over w                                         as measured_against
    from pa
    window w as (partition by game_pk order by at_bat_number)
),

usable as (
    select * from swings
    where at_bat_number = last_at_bat or measured_against = at_bat_number + 1
),

parent as (
    select half_inning, inning_bucket, score_diff, avg(swing) as parent_swing
    from usable
    group by 1, 2, 3
),

cells as (
    select half_inning, inning_bucket, outs, base_state, score_diff,
           count(*) as sample_size, sum(swing) as total_swing
    from usable
    group by 1, 2, 3, 4, 5
),

shrunk as (
    select c.*, (c.total_swing + {{ k }} * p.parent_swing) / (c.sample_size + {{ k }}) as cell_swing
    from cells c
    inner join parent p
        on p.half_inning = c.half_inning
        and p.inning_bucket = c.inning_bucket
        and p.score_diff = c.score_diff
),

centre as (
    -- Centred on the shrunk swings themselves, so the average plate
    -- appearance is exactly 1.0 (assert_leverage_index_is_centered).
    select sum(sample_size * cell_swing) / sum(sample_size) as mean_swing from shrunk
)

select
    s.half_inning,
    s.inning_bucket,
    s.outs,
    s.base_state,
    s.score_diff,
    s.sample_size,
    s.cell_swing / c.mean_swing as leverage_index
from shrunk s
cross join centre c
