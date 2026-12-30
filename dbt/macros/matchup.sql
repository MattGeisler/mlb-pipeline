{#
  Shared definitions for the matchup scorecard (docs/matchup-scorecard.md).

  These live in macros rather than being repeated per model for one
  reason: the batter component, the pitcher component and the projection
  must partition pitches into EXACTLY the same cells, or the convolution
  joins a batter's behaviour in one cell against a pitcher's frequency in
  a different one and the result is quietly wrong rather than empty.
#}


{#
  Pitch-type grouping. Three groups is a deliberate floor, not a
  simplification for its own sake: it keeps the per-batter cell count at
  3 groups x 3 zone regions x 12 counts = 108, which is what makes the
  cells two orders of magnitude larger than a head-to-head sample
  (matchup-scorecard.md section 2.3). Splitting sliders from curveballs
  doubles the grid and halves every cell.

  Unknown/unclassified pitch types (347 of 656,569 pitches in 2026, ~0.05%)
  fall to null and are excluded upstream rather than being swept into OFF -
  a pitch with no recorded type has no arsenal cell to belong to.
#}
{% macro matchup_pitch_group(pitch_type_col) %}
    case
        when {{ pitch_type_col }} in ('FF', 'SI', 'FC', 'FA') then 'FB'
        when {{ pitch_type_col }} in ('SL', 'ST', 'CU', 'KC', 'SV', 'CS') then 'BRK'
        when {{ pitch_type_col }} is null then null
        else 'OFF'
    end
{% endmacro %}


{#
  Zone region. IN uses the same 0.83 ft half-width fct_called_pitch grades
  against (CLAUDE.md fact #3 - plate half-width plus ball radius, the
  empirically-fitted 50% called-strike crossover), so the two products
  draw the same strike zone. SH is the shadow band just outside it, where
  swing decisions are actually made and where umpires and ABS disagree;
  CH is everything beyond, where a swing is a chase.

  Vertical bounds are per-pitch (sz_bot/sz_top), not constants - the zone
  is batter-height-derived, and in 2026 ABS sets it at fixed fractions of
  batter height (CLAUDE.md fact #2).
#}
{% macro matchup_zone_region(plate_x_col, plate_z_col, sz_bot_col, sz_top_col) %}
    case
        when abs({{ plate_x_col }}) <= {{ var('matchup_zone_half_width_ft') }}
            and {{ plate_z_col }} between {{ sz_bot_col }} and {{ sz_top_col }}
            then 'IN'
        when abs({{ plate_x_col }}) <= {{ var('matchup_shadow_half_width_ft') }}
            and {{ plate_z_col }} between
                {{ sz_bot_col }} - {{ var('matchup_shadow_vertical_pad_ft') }}
                and {{ sz_top_col }} + {{ var('matchup_shadow_vertical_pad_ft') }}
            then 'SH'
        else 'CH'
    end
{% endmacro %}


{#
  Did the batter offer at the pitch?
#}
{% macro matchup_swung(pitch_call_col) %}
    {{ pitch_call_col }} in (
        'foul', 'hit_into_play', 'swinging_strike', 'swinging_strike_blocked',
        'foul_tip', 'foul_bunt', 'bunt_foul_tip', 'missed_bunt', 'swinging_pitchout'
    )
{% endmacro %}


{#
  A swing that produced an unconditional strike - one that ends the plate
  appearance when it comes with two strikes.

  VERIFIED EMPIRICALLY, and this corrects the prototype: on 2-strike
  counts in 2026, foul_tip ended the plate appearance 100% of the time
  (2,656 of 2,656) and always as a strikeout, and foul_bunt likewise
  (17 of 17). A foul TIP is a pitch the catcher caught - it is a swinging
  strike that happens to have grazed the bat, not a foul ball. Bunting
  foul with two strikes is a strikeout by rule. The prototype in
  scripts/prototypes/ classed both as fouls, which would give them a
  self-loop they do not have and understate strikeout rate.

  Only a plain 'foul' gets the two-strike self-loop - see
  matchup_fouled below.
#}
{% macro matchup_swinging_strike(pitch_call_col) %}
    {{ pitch_call_col }} in (
        'swinging_strike', 'swinging_strike_blocked', 'missed_bunt',
        'foul_tip', 'bunt_foul_tip', 'foul_bunt', 'swinging_pitchout'
    )
{% endmacro %}


{#
  A foul ball proper: a strike below two strikes, and a self-transition at
  two. Measured: plain 'foul' ends the PA 0.1% of the time regardless of
  count, which is the catcher-interference/injury noise floor, not a rule.
#}
{% macro matchup_fouled(pitch_call_col) %}
    {{ pitch_call_col }} = 'foul'
{% endmacro %}


{#
  Taken pitches that put the batter on base or add a strike. 'pitchout'
  and 'blocked_ball' are balls; hit_by_pitch is its own absorbing outcome
  (1.154% of plate appearances - small, but modelled rather than dropped,
  so the projection's probabilities sum to 1 over a population that
  actually exists).
#}
{% macro matchup_called_strike(pitch_call_col) %}
    {{ pitch_call_col }} = 'called_strike'
{% endmacro %}


{#
  The twelve non-absorbing count states, in topological order.

  This is the load-bearing structural fact of the whole composition
  (matchup-scorecard.md section 3.2): balls and strikes only ever
  increase, so the count graph is a DAG, not a general Markov chain. It
  orders by balls+strikes and solves in a single forward pass - no
  iteration, no matrix solve, no linear-algebra library, which is what
  keeps "the transformation path is deterministic, no LLM, no agent, no
  network calls in dbt" true for this product too.
#}
{% macro matchup_count_states() %}
    {%- set states = [] -%}
    {%- for total in range(0, 6) -%}
        {%- for b in range(0, 4) -%}
            {%- for s in range(0, 3) -%}
                {%- if b + s == total -%}
                    {%- do states.append({'b': b, 's': s}) -%}
                {%- endif -%}
            {%- endfor -%}
        {%- endfor -%}
    {%- endfor -%}
    {{ return(states) }}
{% endmacro %}


{#
  The per-cell event tallies every rate in the model is built from.
  Written once and reused at each level of the hierarchy (cell -> pitch
  type/zone -> league) so the four levels cannot drift apart in what they
  are counting.

  Counts rather than rates, because the hierarchy picks a level per
  RATIO using that ratio's own denominator - a cell can hold plenty of
  pitches and still hold almost no balls in play, and using the cell's
  swing rate alongside the league's batted-ball mix is the correct
  combination in that case.
#}
{% macro matchup_event_tallies() %}
    count(*)                                                              as n_pitches,
    sum(case when swung then 1 else 0 end)                                as n_swings,
    sum(case when not swung then 1 else 0 end)                            as n_takes,
    sum(case when not swung and called_strike then 1 else 0 end)          as n_take_called_strike,
    sum(case when not swung and hit_by_pitch then 1 else 0 end)           as n_take_hit_by_pitch,
    sum(case when swung and swinging_strike then 1 else 0 end)            as n_swing_miss,
    sum(case when swung and fouled then 1 else 0 end)                     as n_swing_foul,
    sum(case when in_play then 1 else 0 end)                              as n_in_play,
    sum(case when bip_class = 'GB' then 1 else 0 end)                     as n_bip_ground,
    sum(case when bip_class = 'AIR' then 1 else 0 end)                    as n_bip_air,
    sum(case when bip_class = 'HIT' then 1 else 0 end)                    as n_bip_hit,
    sum(case when bip_class = 'HR' then 1 else 0 end)                     as n_bip_home_run,
    -- Balls in play that actually carry one of the four modelled classes.
    -- This, not n_in_play, is the denominator the batted-ball mix divides
    -- by: a hit_into_play pitch whose plate appearance resolved to
    -- something outside the four (catcher interference, a null event)
    -- would otherwise leave the four class probabilities summing to
    -- slightly under one, which is exactly the silent normalisation bug
    -- dim_matchup_cell's header exists to prevent.
    sum(case when bip_class is not null then 1 else 0 end)                as n_bip_classified
{% endmacro %}


{#
  Take a ratio from the finest level of the hierarchy that has enough
  observations behind it, falling back level by level and finally to the
  league as a whole. l1..l4 are the level aliases the caller must provide.

  A hard threshold rather than a smooth shrinkage, and only for the LEAGUE
  priors: at league scale a cell either has thousands of observations or is
  a combination that barely occurs, so the interpolation region shrinkage
  buys is nearly empty. Player-level estimates, where the interpolation
  region is the whole point, use real empirical-Bayes shrinkage toward
  these priors instead - see agg_batter_swing_profile.
#}
{% macro matchup_hierarchical_rate(numerator, denominator, min_n, levels=['l1', 'l2', 'l3', 'l4']) %}
    case
        {%- for level in levels[:-1] %}
        when {{ level }}.{{ denominator }} >= {{ min_n }}
            then {{ level }}.{{ numerator }}::double / {{ level }}.{{ denominator }}
        {%- endfor %}
        else {{ levels[-1] }}.{{ numerator }}::double / nullif({{ levels[-1] }}.{{ denominator }}, 0)
    end
{% endmacro %}


{#
  Transfer a league-level effect onto a player's own rate, on the odds
  scale.

  The problem this solves: times-through-order moves whiff rate by a
  measurable amount league-wide (23.6% -> 21.0% per swing), but no
  individual batter has enough pitches to estimate their OWN third-time-
  through whiff rate - roughly 8 observations per (batter, cell, time
  through) against a shrinkage strength of 150, so a per-batter estimate
  would be the prior wearing the batter's name and the effect would vanish
  entirely.

  So the effect comes from the league and the identity comes from the
  player: take the league's rate for this cell at this time through the
  order, and apply the player's own log-odds deviation from the league's
  time-marginal rate for the same cell. Multiplicative on the probability
  scale would be unbounded and can exceed 1; on the odds scale it cannot,
  which is the same reason Log5 works this way.

      odds_out = odds(league at this TTO) * odds(player) / odds(league marginal)

  When the player sits exactly at the league marginal this returns the
  league's TTO-specific rate unchanged, and when TTO carries no effect it
  returns the player's own rate unchanged. Both degenerate cases are the
  right answer.
#}
{#
  Combine a batter's and a pitcher's deviations from the same league rate,
  on the odds scale - the multiclass Log5 form:

      odds_out = odds(league at this cell/count/TTO)
                 * odds(batter) / odds(league marginal)
                 * odds(pitcher) / odds(league marginal)

  WHY THIS EXISTS. Without it the pitcher influences the matchup only
  through WHICH cell he throws to, never through what happens when he
  throws there - so two pitchers with the same pitch-group and zone mix
  are indistinguishable to the model no matter how different their stuff
  is. Measured on the first build, exactly that: correlation between a
  pitcher's projected strikeout rate and his actual one was 0.09, with a
  projected spread of 0.52pp against an actual 4.88pp. The batter side
  worked (r = 0.86); the pitcher side was inert.

  A 3x3 pitch-group-by-zone grid cannot represent stuff. Two pitchers both
  throwing 55% fastballs in the zone occupy identical cells whether they
  throw 99 or 89. Giving the pitcher his own miss/foul/contact rates per
  cell, and combining both players' deviations here, is what lets velocity
  and deception reach the projection at all - indirectly, through their
  observed effect, rather than by modelling stuff explicitly.

  Each deviation divides by the league marginal AT THE GRAIN THAT
  deviation was estimated at - the batter's swing rate is estimated per
  count, the pitcher's per zone - which is what keeps this a proper
  odds-ratio combination rather than a double count of the league rate.
#}
{% macro matchup_odds_ratio_combine(p_base, p_batter, p_pitcher,
                                    p_marginal_batter, p_marginal_pitcher) %}
    {%- set odds_base = '((' ~ p_base ~ ') / nullif(1 - (' ~ p_base ~ '), 0))' -%}
    {%- set odds_batter = '((' ~ p_batter ~ ') / nullif(1 - (' ~ p_batter ~ '), 0))' -%}
    {%- set odds_pitcher = '((' ~ p_pitcher ~ ') / nullif(1 - (' ~ p_pitcher ~ '), 0))' -%}
    {%- set odds_marg_b = '((' ~ p_marginal_batter ~ ') / nullif(1 - (' ~ p_marginal_batter ~ '), 0))' -%}
    {%- set odds_marg_p = '((' ~ p_marginal_pitcher ~ ') / nullif(1 - (' ~ p_marginal_pitcher ~ '), 0))' -%}
    {%- set combined = odds_base ~ ' * ' ~ odds_batter ~ ' * ' ~ odds_pitcher
                       ~ ' / nullif(' ~ odds_marg_b ~ ' * ' ~ odds_marg_p ~ ', 0)' -%}
    coalesce(
        ({{ combined }}) / (1 + ({{ combined }})),
        {{ p_batter }}
    )
{% endmacro %}


{% macro matchup_odds_ratio_adjust(p_base, p_player, p_marginal) %}
    {%- set odds_base = '((' ~ p_base ~ ') / nullif(1 - (' ~ p_base ~ '), 0))' -%}
    {%- set odds_player = '((' ~ p_player ~ ') / nullif(1 - (' ~ p_player ~ '), 0))' -%}
    {%- set odds_marginal = '((' ~ p_marginal ~ ') / nullif(1 - (' ~ p_marginal ~ '), 0))' -%}
    coalesce(
        ({{ odds_base }} * {{ odds_player }} / nullif({{ odds_marginal }}, 0))
        / (1 + {{ odds_base }} * {{ odds_player }} / nullif({{ odds_marginal }}, 0)),
        {{ p_player }}
    )
{% endmacro %}


{#
  Empirical-Bayes posterior: a player's own observed rate pulled toward a
  prior, weighted by how much evidence the player actually has.
  (k + prior*strength) / (n + strength) - at n = strength the two carry
  equal weight.

  matchup-scorecard.md section 3.5 is blunt about why this is mandatory:
  dim_win_expectancy already demonstrated what raw per-cell averages do to
  this data, and the matchup grid is sparser still.
#}
{% macro matchup_shrink(observed_count, observed_total, prior_rate, strength) %}
    (coalesce({{ observed_count }}, 0) + ({{ prior_rate }}) * {{ strength }})
    / (coalesce({{ observed_total }}, 0) + {{ strength }})
{% endmacro %}


{#
  Odds of a probability, and the odds RATIO of a player's rate against the
  league rate they were estimated relative to.

  These exist so the Log5 combination can be factored. The combination

      odds_out = odds(league at cell/count/TTO)
                 * odds(batter)/odds(league marginal)
                 * odds(pitcher)/odds(league marginal)

  has two bracketed terms that depend only on (player, cell) - not on the
  count or the time through the order. Computing them on the component
  tables (a few thousand rows) instead of inside the projection join
  (10.3 million) turns the expensive part into a multiplication.

  It is the same expression, regrouped - the factorisation is exact, not an
  approximation. Computing each player's term on its component table also
  keeps the projection's own SELECT readable, which matters more here than
  the arithmetic saving: the projection builds in about 7s either way.
#}
{% macro matchup_odds(p) %}
    (({{ p }}) / nullif(1 - ({{ p }}), 0))
{% endmacro %}


{% macro matchup_odds_ratio(p_player, p_league) %}
    coalesce(
        {{ matchup_odds(p_player) }} / nullif({{ matchup_odds(p_league) }}, 0),
        1.0
    )
{% endmacro %}


{#
  Rebuild a probability from a league base rate and the precomputed odds
  ratios of the two players. The factored form of
  matchup_odds_ratio_combine.
#}
{% macro matchup_apply_odds_ratios(p_base, or_batter, or_pitcher) %}
    {%- set combined = matchup_odds(p_base) ~ ' * ' ~ or_batter ~ ' * ' ~ or_pitcher -%}
    coalesce(({{ combined }}) / (1 + ({{ combined }})), {{ p_base }})
{% endmacro %}


{#
  The train/test predicate. Expands to `true` when no cutoff is configured,
  so the default build trains on everything and holds nothing out.

  Every component and every baseline must apply this to the SAME column, or
  the split leaks: a baseline fitted on the full season and compared against
  a model fitted on the training period would flatter the baseline, and a
  model fitted on the full season scored against its own training data
  would flatter the model.
#}
{% macro matchup_training_filter(date_col) %}
    {%- if var('matchup_train_through_date') -%}
    {{ date_col }} <= date '{{ var("matchup_train_through_date") }}'
    {%- else -%}
    true
    {%- endif -%}
{% endmacro %}


{#
  ---------------------------------------------------------------------
  THE ZONE GRID. Used only by the card's zone picture
  (agg_batter_zone_cell, agg_pitcher_zone_shape) - NOT by the projection,
  which keeps its own coarser three-region partition.

  Why a second, finer partition exists at all: IN/SH/CH is the right grain
  for a convolution that has to survive per-count and per-times-through
  splitting, and it is far too coarse to draw. "He covers the top of the
  zone and chases down and away" is invisible at three regions.

  NORMALISED, not absolute. Horizontal is in zone half-widths
  (plate_x / 0.83, so +-1 is the called-strike edge from CLAUDE.md fact
  #3) and vertical is a fraction of THIS batter's own zone height
  (0 = sz_bot, 1 = sz_top). The vertical normalisation is what makes a
  cell mean the same thing for a 5'6" hitter and a 6'7" one; in 2026 the
  zone is set at fixed fractions of batter height (fact #2), so an
  absolute grid in feet would put two different hitters' knees in
  different rows.

  THIRTEEN CELLS: the 3x3 in-zone grid plus a four-band ring around it.
  The CASE order below is load-bearing and gives the ring a drawable
  geometry - UP and DN are full-width bands above and below, so XL and XR
  only ever span the zone's own vertical extent. That is a proper picture
  frame rather than four overlapping rectangles, which is what lets the
  render draw the same partition these numbers are computed on.

  Measured league-wide over 2026: DN 24.9% of all pitches, UP 15.7%,
  XL 8.3%, XR 8.2%, and each of the nine in-zone cells 3.6-6.3%. The ring
  holding 57% is not a flaw - most pitches genuinely miss the zone - but
  it does mean the nine in-zone cells are the thin ones, which is why
  agg_batter_zone_cell shrinks hard and refuses to shade below a floor.
#}
{% macro matchup_zone_norm_x(plate_x_col) %}
    ({{ plate_x_col }} / {{ var('matchup_zone_half_width_ft') }})
{% endmacro %}


{% macro matchup_zone_norm_z(plate_z_col, sz_bot_col, sz_top_col) %}
    (({{ plate_z_col }} - {{ sz_bot_col }})
        / nullif({{ sz_top_col }} - {{ sz_bot_col }}, 0))
{% endmacro %}


{#
  Column and row indices inside the 3x3. Column 0 is the most negative
  plate_x, which is the THIRD-BASE side - verified empirically, not
  assumed: a hit-by-pitch sits at plate_x -1.92 for a right-handed batter
  and +2.01 for a left-handed one, so negative x is the right-handed
  batter's body side (CLAUDE.md fact #21). Row 0 is the BOTTOM of the
  zone. Neither index means "inside" or "high" on its own - inside
  depends on who is batting, and the render translates using stand.
#}
{% macro matchup_zone_grid_cell(plate_x_col, plate_z_col, sz_bot_col, sz_top_col) %}
    {%- set nx = matchup_zone_norm_x(plate_x_col) -%}
    {%- set nz = matchup_zone_norm_z(plate_z_col, sz_bot_col, sz_top_col) -%}
    case
        when {{ nz }} > 1 then 'UP'
        when {{ nz }} < 0 then 'DN'
        when {{ nx }} < -1 then 'XL'
        when {{ nx }} > 1 then 'XR'
        else 'Z'
            || least(2, greatest(0, floor(({{ nx }} + 1) * 1.5)))::int::varchar
            || least(2, greatest(0, floor({{ nz }} * 3)))::int::varchar
    end
{% endmacro %}


{#
  The thirteen labels, for the dense cross join. Listed rather than
  derived from the data for the same reason dim_matchup_cell is:
  CLAUDE.md fact #18 - a cell that happens to have no observations must
  still exist as a row, or an inner join silently drops it and the
  renormalisation downstream hides the hole.
#}
{% macro matchup_zone_grid_cells() %}
    {%- set cells = ['UP', 'DN', 'XL', 'XR'] -%}
    {%- for col in range(0, 3) -%}
        {%- for row in range(0, 3) -%}
            {%- do cells.append('Z' ~ col ~ row) -%}
        {%- endfor -%}
    {%- endfor -%}
    {{ return(cells) }}
{% endmacro %}
