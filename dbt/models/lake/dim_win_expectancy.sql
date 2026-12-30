{#
  Grain: one row per distinct pre-pitch game state -
  (half_inning, inning_bucket, outs, base_state, score_diff, count_pre_balls,
  count_pre_strikes) - carrying the empirical probability that the batting
  team goes on to win the game from that state.

  Built from EVERY pitch in stg_pitch, not just taken ones (fct_called_
  pitch's grain). A state's win probability is a property of the game, not
  of whether the pitch entering it happened to be taken - restricting to
  taken pitches would bias the sample toward whatever situations pitchers
  throw more first-pitch strikes in.

  base_state is bases-loaded encoded as a 3-bit int: 1B*4 + 2B*2 + 3B
  (0 = empty, 7 = loaded).

  inning is capped at 9 (inning_bucket) - the "9th and later" bucket
  blends regulation innings with extra innings' placed-runner-on-2nd
  rule, which have different run-scoring dynamics. Known simplification,
  not a considered design choice - see limitation below.

  score_diff (batting minus fielding) is capped at +-5 - beyond that a
  game's outcome is close enough to settled that collapsing the tail
  loses little practical signal, and it keeps the cell count from
  exploding into a state space this table can't actually populate.

  Only Final games contribute - stg_game's home_team_won/away_team_won is
  only meaningful once a game is decided, so a state sampled from a Live
  game would corrupt the estimate with an unknown outcome. Joins stg_game
  (deduped to one row per game_pk), not the raw ods source directly - that
  source can carry more than one row per game_pk (see stg_game's header),
  and joining it directly here would silently reintroduce the exact
  fan-out bug stg_game exists to fix, just scoped to this one model.

  KNOWN LIMITATION (v1): this is a raw empirical average per cell, not a
  smoothed or regressed estimate. One season's pitches spread across
  roughly (2 half x 9 inning x 3 outs x 8 bases x 11 score-diff x 4 balls
  x 3 strikes) ~= 57k possible cells means many cells - especially
  early-inning / extreme-count combinations - will have thin samples.
  sample_size is exposed so downstream consumers can gate on it;
  assert_dim_win_expectancy_min_sample_size (warn) tracks what fraction
  of populated cells fall below a usability threshold. Fixing this
  properly means either more backfilled seasons or replacing the raw
  average with a shrinkage/logistic-regression estimate - not attempted
  here, tracked as a follow-up in CLAUDE.md.
#}

{% set score_diff_cap = var('we_score_diff_cap') %}

with observations as (
    select
        p.half_inning,
        least(p.inning, 9)                                     as inning_bucket,
        p.outs,
        (p.runner_on_1b::int * 4 + p.runner_on_2b::int * 2 + p.runner_on_3b::int) as base_state,
        greatest(least(p.pre_score_batting - p.pre_score_fielding, {{ score_diff_cap }}), -{{ score_diff_cap }}) as score_diff,
        p.count_pre_balls,
        p.count_pre_strikes,
        case
            when p.team_batting_id = sched.home_team_id then sched.home_team_won
            else sched.away_team_won
        end                                                     as batting_team_won

    from {{ ref('stg_pitch') }} p
    inner join {{ ref('stg_game') }} sched
        on sched.game_pk = p.game_pk
    where p.pre_score_batting is not null
        and sched.status = 'Final'
        -- a pitch entering a state with 3 outs is invalid by definition -
        -- the inning would already be over. Verified rare (3 of ~340k
        -- pitches league-wide 2025) upstream Savant /gf glitch, present
        -- in stg_pitch already; excluded here rather than fixed upstream
        -- since it's this table's accepted_values(outs) test that
        -- surfaced it, not a WE-specific issue.
        and p.outs in (0, 1, 2)
)

select
    half_inning,
    inning_bucket,
    outs,
    base_state,
    score_diff,
    count_pre_balls,
    count_pre_strikes,
    count(*)                                       as sample_size,
    avg(batting_team_won::int)                     as batting_team_win_probability

from observations
where batting_team_won is not null
group by 1, 2, 3, 4, 5, 6, 7
