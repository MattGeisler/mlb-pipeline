{#
  Grain: one row per (game_pk, home_plate_umpire_id) - a single umpire's
  ball/strike record for a single game. agg_umpire_correctness answers
  "how has this umpire done this season"; this answers "how did this
  umpire do in this game", which the season rollup can't - the site's
  per-game umpire cards are the consumer.

  Partitioned on location_basis, never blended - CLAUDE.md fact #2, same
  rule as every other gold model here. A single game never actually spans
  the front_plate/mid_plate boundary, so this is really just carried
  through for the site's basis filter to stay consistent with the other
  pages, not because any one row could otherwise mix systems.

  home_team_id/away_team_id come from stg_game (already deduped to one
  row per game_pk - see that model's header for why joining the raw
  schedule source directly would fan out). team_name is joined in twice
  (home and away) from stg_team since a card needs the matchup, not just
  the umpire's assigned team.

  we_impact_batting_total sums fct_called_pitch.we_impact_batting as-is
  (batting-team perspective) - same null-preservation and
  we_graded_pitches denominator rationale as agg_umpire_correctness. It
  answers "did the misses net favour hitters or pitchers", and that is ALL
  it can answer: every half-inning flips which club "batting" refers to,
  so the raw sum mixes both sides and is not attributable to a team.

  BOTH win-expectancy sums here count only pitches whose two
  dim_win_expectancy lookups each cleared var('we_min_sample_size')
  observations (fct_called_pitch.we_min_sample). v1's dim is a raw
  per-cell average, so a cell of n=1 reads 0.000 or 1.000 and a pitch
  graded against two of them scores a 100-point swing - verified at full
  scale, every largest single-pitch impact in the fact table is exactly
  +/-100pp off cells of n=1..7, against a median non-zero impact of
  2.7pp. Ungated, a single such pitch dominates a whole game's total and
  the card reports fiction. we_reliable_pitches exposes how many pitches
  survived the gate so the denominator is never hidden.

  we_impact_home_total is the same quantity re-signed onto a fixed club.
  Win expectancy is zero-sum between the two teams, and every pitch knows
  who was batting (fct_called_pitch.team_batting_id), so flipping the sign
  on the away-batting pitches collapses the whole game onto one frame:
  positive = the misses net helped the HOME team, negative = they net
  helped the AWAY team, and the away figure is just its negation. This is
  what the site's cards report, because "swung 20.4 pp toward the Cubs" is
  the question a reader actually has; the hitters/pitchers split is the
  right frame only for a season rollup, where "home team" means a
  different club every game.

  challenged_pitches/overturned_pitches: is_abs_challenge just means a
  challenge was made (CLAUDE.md fact #13); was_overturned is the actual
  outcome, already reconciled against stg_review. Both counted here so
  the per-game card can show "N challenged, M overturned" without the
  site needing to know anything about the ABS challenge mechanics itself.

  notable_misses: one struct per miscalled pitch in this umpire's game,
  for the site's strike-zone plot - not a further aggregate, a bounded
  list of pitch-level detail carried through on the aggregate row so the
  card can render without a second fetch. plate_x is left in raw feet
  (the zone's horizontal half-width is a fixed constant regardless of
  batter - see fct_called_pitch's half_plate_ft/ball_radius_ft), but
  plate_z is normalized to norm_z = (plate_z - sz_bot) / (sz_top -
  sz_bot) - 0 at the bottom of the zone, 1 at the top - because sz_top/
  sz_bot vary per batter height (CLAUDE.md fact #2), and a card mixes
  misses from every batter who came up in the game. Plotting raw plate_z
  against one fixed rectangle would misrepresent any pitch thrown to a
  batter whose zone didn't match whichever batter's zone got drawn.
  Ordered by |we_impact_batting| descending (nulls treated as 0, i.e.
  sorted last) so a card that hits the cap keeps its most consequential
  misses, not an arbitrary pitch-sequence-order subset; capped at 20 since
  a single umpire's single-game miscall count is normally single digits
  (~5.4% of ~130-160 called pitches) and this is a defensive bound, not a
  real-world limit anyone should expect to hit.
#}

select
    f.game_pk,
    g.official_date,
    f.game_year,
    f.location_basis,
    f.home_plate_umpire_id,
    f.home_plate_umpire_name,
    g.home_team_id,
    home_team.team_name                                       as home_team_name,
    g.away_team_id,
    away_team.team_name                                       as away_team_name,
    count(*)                                                  as called_pitches,
    sum(case when f.is_correct then 1 else 0 end)             as correct_calls,
    sum(case when f.miscall_type = 'ball_called_strike' then 1 else 0 end) as pitches_ball_called_strike,
    sum(case when f.miscall_type = 'strike_called_ball' then 1 else 0 end) as pitches_strike_called_ball,
    sum(case when f.is_correct then 1 else 0 end)::double / count(*) as accuracy_rate,
    sum(case when f.we_impact_batting is not null then 1 else 0 end) as we_graded_pitches,
    sum(f.we_impact_batting) filter (
        where f.we_min_sample >= {{ var('we_min_sample_size') }}
    )                                                          as we_impact_batting_total,
    sum(
        case
            when f.team_batting_id = g.home_team_id then f.we_impact_batting
            else -f.we_impact_batting
        end
    ) filter (
        where f.we_min_sample >= {{ var('we_min_sample_size') }}
    )                                                          as we_impact_home_total,
    count(*) filter (
        where f.we_min_sample >= {{ var('we_min_sample_size') }}
          and not f.is_correct
    )                                                          as we_reliable_misses,
    sum(case when f.is_abs_challenge then 1 else 0 end)       as challenged_pitches,
    sum(case when f.was_overturned then 1 else 0 end)         as overturned_pitches,
    list_slice(
        coalesce(
            array_agg(
                struct_pack(
                    plate_x := f.plate_x,
                    norm_z := case
                        when f.sz_top is not null and f.sz_bot is not null and f.sz_top != f.sz_bot
                        then (f.plate_z - f.sz_bot) / (f.sz_top - f.sz_bot)
                    end,
                    miscall_type := f.miscall_type,
                    we_impact_batting := f.we_impact_batting,
                    is_abs_challenge := f.is_abs_challenge,
                    was_overturned := f.was_overturned
                )
                order by abs(coalesce(f.we_impact_batting, 0)) desc
            ) filter (where not f.is_correct),
            []
        ),
        1, 20
    )                                                          as notable_misses

from {{ ref('fct_called_pitch') }} f
left join {{ ref('stg_game') }} g on g.game_pk = f.game_pk
left join {{ ref('stg_team') }} home_team on home_team.team_id = g.home_team_id
left join {{ ref('stg_team') }} away_team on away_team.team_id = g.away_team_id
group by 1, 2, 3, 4, 5, 6, 7, 8, 9, 10
