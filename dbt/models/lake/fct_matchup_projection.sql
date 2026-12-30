{#
  Grain: one row per (batter, pitcher, times_through_order) - the six
  plate-appearance outcome probabilities the product exists to publish,
  plus hit-by-pitch, which is small but modelled so the distribution sums
  to one over a population that actually exists.

  THIS IS THE MODEL THAT ANSWERS THE QUESTION. Everything upstream
  estimates one player in isolation; this is where the batter's swing
  surface meets the pitcher's arsenal. It is built in two steps.

  STEP 1 - CONVOLUTION. For each of the nine pitch-group/zone cells, take
  how often this pitcher goes there (agg_pitcher_arsenal) and what this
  batter does when he does (agg_batter_swing_profile, agg_batter_contact),
  and sum over cells. The result is a per-pitch outcome distribution for
  this specific matchup in this specific count. The interaction of the two
  surfaces IS the matchup (matchup-scorecard.md section 3.1) - which is
  what makes the product possible at all, because the head-to-head data
  needed to look it up does not exist: median 2 plate appearances per
  pair across two seasons, maximum 19, not one pair reaching 25.

  STEP 2 - THE COUNT CHAIN. Walk the count forward from 0-0 until the
  plate appearance terminates. Strikeouts and walks are not modelled here;
  they EMERGE as the two absorbing states reached by accumulating strikes
  or balls. A batter who chases breaking balls against a pitcher who
  throws a lot of them reaches two strikes more often, and his strikeout
  probability rises out of that mechanism rather than being asserted.

  The chain is a DAG, not a general Markov chain - balls and strikes only
  ever increase - so it solves in one forward pass over twelve states
  ordered by balls+strikes. No iteration, no matrix solve, no linear
  algebra library, which is what keeps this product inside the pipeline's
  standing rule that the transformation path is deterministic SQL. The
  only cycle is the two-strike foul self-loop, and it has the closed form
  1/(1 - p_foul): conditional on the plate appearance eventually leaving
  the state, the other transition probabilities are just renormalised.

  Because the reach probability of every state expands into a sum over
  paths from 0-0, and there are only 34 such paths across all twelve
  states, the whole solve is written as one flat SELECT of generated
  expressions rather than a chain of twelve CTEs.

  WHICH PAIRS GET PROJECTED. Only batter/starting-pitcher pairs that
  actually occurred, not the exhaustive cross product. That is the
  population the phase-3 backtest scores (a pregame card can only project
  the starter, and starters take 57% of plate appearances), and it is two
  orders of magnitude cheaper - matchup-scorecard.md section 4.5 measured
  the exhaustive version at 3.94 GiB, right against the container cap, for
  a workload nobody needs.

  WHAT THIS MODEL IS NOT. These projections have not been scored against
  anything. Phase 3 of the plan - the pre-registered prediction log, the
  proper scoring rules, and above all the B2 marginal-blend baseline that
  decides whether the interaction is real at all - is not built. Until it
  is, this table says what the model believes, not that the model is
  right, and anything published from it must say so.
#}

{{ config(materialized='table') }}

{% set states = matchup_count_states() %}

with arsenal as (
    select * from {{ ref('agg_pitcher_arsenal') }}
),

league as (
    select * from {{ ref('agg_league_pitch_rates') }}
),

swing as (
    select * from {{ ref('agg_batter_swing_profile') }}
),

contact as (
    select * from {{ ref('agg_batter_contact') }}
),

pitcher_contact as (
    select * from {{ ref('agg_pitcher_contact') }}
),

-- The pairs worth projecting, from two sources unioned:
--
--   1. Pairs that actually occurred against a starting pitcher. This is
--      the population the backtest scores, and it is what makes
--      fct_matchup_score possible at all.
--   2. Pairs from UPCOMING scheduled games - the full cross product of
--      both clubs' recent rosters. These have not happened yet and never
--      appear in the backtest; they exist so a pregame card can be built
--      days ahead without waiting for a lineup to post.
--
-- Unioned rather than kept in separate models because the expensive part -
-- the convolution and the count chain - is identical for both, and running
-- it twice over two tables would be the same work done twice with two
-- chances to diverge.
--
-- Both are filtered to players who cleared qualification, so an unprojectable
-- pair never reaches the chain solver.
pairs as (
    select distinct batter, pitcher from (
        select
            pa.batter,
            pa.pitcher
        from {{ ref('fct_plate_appearance') }} pa
        where pa.game_year = {{ var('matchup_season') }}
            and pa.is_vs_starter

        union all

        select
            sp.batter,
            sp.pitcher
        from {{ ref('fct_matchup_scheduled_pair') }} sp
    )
    where batter in (select batter from swing)
        and pitcher in (select pitcher from arsenal)
),

-- Batter handedness, one row per batter - looked up once rather than
-- carried through the 108-row swing surface, which would fan the
-- convolution out by a factor of 108 before the arsenal join even starts.
batters as (
    select batter, any_value(stand) as stand
    from swing
    group by batter
),

-- STEP 1a: what each of the nine cells produces in this matchup.
--
-- Both players contribute. The league supplies the base rate for this
-- cell, this count and this time through the order - the effects no
-- individual player has the sample to estimate for himself. Each player
-- supplies his own deviation from the league, as an odds ratio computed
-- upstream on his component table. Identity from the players, count and
-- fatigue effects from the league.
--
-- Kept as its own step rather than folded into the aggregation below
-- purely for legibility: the aggregation underneath is nine sums over the
-- same handful of quantities, and naming them once makes both halves
-- readable.
cell_rates as (
    select
        p.batter,
        p.pitcher,
        a.times_through_order,
        a.balls,
        a.strikes,
        a.p_mix,

        l.p_called_strike_given_take,
        l.p_hit_by_pitch_given_take,

        -- Both players' deviations from the league, multiplied onto the
        -- league's rate for this cell, count and time through the order.
        -- The odds ratios themselves were computed on the component
        -- tables; here they are just factors - see matchup_odds_ratio.
        {{ matchup_apply_odds_ratios(
            'l.p_swing', 'sw.odds_ratio_swing', 'pc.odds_ratio_swing') }} as cell_p_swing,
        {{ matchup_apply_odds_ratios(
            'l.p_miss_given_swing', 'ct.odds_ratio_miss', 'pc.odds_ratio_miss') }} as cell_p_miss,
        {{ matchup_apply_odds_ratios(
            'l.p_foul_given_swing', 'ct.odds_ratio_foul', 'pc.odds_ratio_foul') }} as cell_p_foul,

        -- Batted-ball mix is a four-way categorical, so batter and pitcher
        -- combine multiplicatively against the league and are renormalised
        -- below - the same Log5 form as agg_matchup_baseline's B2 - rather
        -- than on the odds scale, which only applies to a binary outcome.
        {% for cls in ['ground', 'air', 'hit', 'home_run'] %}
        l.p_{{ cls }}_given_in_play_zone * ct.rate_ratio_{{ cls }}
            * pc.rate_ratio_{{ cls }} as bip_{{ cls }}
        {%- if not loop.last %},{% endif %}
        {% endfor %}

    from pairs p
    join batters b on b.batter = p.batter
    -- The arsenal drives the cell enumeration: it is the side that is
    -- dense over all nine cells x twelve counts x three times through,
    -- and the batter's surface is looked up per cell against it.
    join arsenal a
        on a.pitcher = p.pitcher
        and a.stand = b.stand
    join swing sw
        on sw.batter = p.batter
        and sw.pitch_group = a.pitch_group
        and sw.zone_region = a.zone_region
        and sw.balls = a.balls
        and sw.strikes = a.strikes
    join contact ct
        on ct.batter = p.batter
        and ct.pitch_group = a.pitch_group
        and ct.zone_region = a.zone_region
    join pitcher_contact pc
        on pc.pitcher = p.pitcher
        and pc.pitch_group = a.pitch_group
        and pc.zone_region = a.zone_region
    join league l
        on l.pitch_group = a.pitch_group
        and l.zone_region = a.zone_region
        and l.balls = a.balls
        and l.strikes = a.strikes
        and l.times_through_order = a.times_through_order
),

-- STEP 1 (continued): sum the per-cell distribution over the nine cells,
-- weighted by how often the pitcher goes to each. This is the convolution.
per_pitch as (
    select
        batter,
        pitcher,
        times_through_order,
        balls,
        strikes,

        -- The three swing outcomes are estimated independently, so nothing
        -- guarantees miss + foul <= 1. Clamp the remainder at zero and
        -- renormalise the triple rather than letting a negative in-play
        -- probability propagate into the chain, where it would produce a
        -- plausible-looking distribution that still sums to one.
        {#
          cell_p_* rather than p_*, and that prefix is load-bearing.
          DuckDB resolves lateral column aliases, so an input column named
          p_foul sitting alongside an output aggregate aliased p_foul binds
          to the AGGREGATE - a self-reference that compiles cleanly and
          produces nonsense. It did: every projected probability came out
          in the thousands, positive and negative. The sum-to-one and
          range tests caught it; nothing else would have.
        #}
        {% set play = 'greatest(1 - cell_p_miss - cell_p_foul, 0)' %}
        {% set swing_total = '(cell_p_miss + cell_p_foul + ' ~ play ~ ')' %}

        -- Same treatment on the take side: called strike and hit by pitch
        -- both come from the league, and the remainder is a ball.
        {% set ball = 'greatest(1 - p_called_strike_given_take - p_hit_by_pitch_given_take, 0)' %}
        {% set take_total = '(p_called_strike_given_take + p_hit_by_pitch_given_take + ' ~ ball ~ ')' %}
        {% set bip_total = '(bip_ground + bip_air + bip_hit + bip_home_run)' %}

        sum(p_mix * (1 - cell_p_swing) * {{ ball }} / {{ take_total }})                as p_ball,
        sum(p_mix * (1 - cell_p_swing) * p_called_strike_given_take / {{ take_total }}) as p_called_strike,
        sum(p_mix * (1 - cell_p_swing) * p_hit_by_pitch_given_take / {{ take_total }})  as p_hit_by_pitch,
        sum(p_mix * cell_p_swing * cell_p_miss / {{ swing_total }})                          as p_whiff,
        sum(p_mix * cell_p_swing * cell_p_foul / {{ swing_total }})                          as p_foul,
        {% for cls in ['ground', 'air', 'hit', 'home_run'] %}
        sum(p_mix * cell_p_swing * {{ play }} / {{ swing_total }}
            * bip_{{ cls }} / {{ bip_total }})                                     as p_{{ cls }}{% if not loop.last %},{% endif %}
        {% endfor %}

    from cell_rates
    group by 1, 2, 3, 4, 5
),

-- Effective transition probabilities out of each count state.
--
-- Below two strikes a foul is simply a strike. At two strikes it is a
-- self-transition, so the plate appearance stays put until something else
-- happens: conditioning on eventually leaving the state divides every
-- other transition by (1 - p_foul), which is the closed form of the
-- self-loop and the reason no iteration is needed.
effective as (
    select
        batter,
        pitcher,
        times_through_order,
        balls,
        strikes,
        {% set denom = 'case when strikes = 2 then nullif(1 - p_foul, 0) else 1 end' %}
        p_ball / ({{ denom }})                                              as a_ball,
        (case when strikes = 2 then p_called_strike + p_whiff
              else p_called_strike + p_whiff + p_foul end)
            / ({{ denom }})                                                 as a_strike,
        p_hit_by_pitch / ({{ denom }})                                      as a_hit_by_pitch,
        p_ground / ({{ denom }})                                            as a_ground,
        p_air / ({{ denom }})                                               as a_air,
        p_hit / ({{ denom }})                                               as a_hit,
        p_home_run / ({{ denom }})                                          as a_home_run
    from per_pitch
),

-- One row per matchup, with every state's transitions as its own column,
-- so the forward pass below is a single expression rather than a join per
-- step.
wide as (
    select
        batter,
        pitcher,
        times_through_order
        {%- for st in states %}
        {%- for outcome in ['ball', 'strike', 'hit_by_pitch', 'ground', 'air', 'hit', 'home_run'] %},
        max(case when balls = {{ st.b }} and strikes = {{ st.s }}
                 then a_{{ outcome }} end) as a_{{ outcome }}_{{ st.b }}_{{ st.s }}
        {%- endfor %}
        {%- endfor %}
    from effective
    group by 1, 2, 3
)

{#
  The forward pass. reach[b][s] is the probability the plate appearance
  ever passes through count (b, s), expanded here into its sum over paths
  from 0-0 - 34 terms across all twelve states, which is why this is one
  flat expression and not twelve chained CTEs.
#}
{%- set reach = {} -%}
{%- do reach.update({'0_0': '1.0'}) -%}
{%- for st in states -%}
    {%- if not (st.b == 0 and st.s == 0) -%}
        {%- set terms = [] -%}
        {%- if st.b > 0 -%}
            {%- do terms.append('(' ~ reach[(st.b - 1)|string ~ '_' ~ st.s|string]
                                ~ ' * a_ball_' ~ (st.b - 1) ~ '_' ~ st.s ~ ')') -%}
        {%- endif -%}
        {%- if st.s > 0 -%}
            {%- do terms.append('(' ~ reach[st.b|string ~ '_' ~ (st.s - 1)|string]
                                ~ ' * a_strike_' ~ st.b ~ '_' ~ (st.s - 1) ~ ')') -%}
        {%- endif -%}
        {%- do reach.update({st.b|string ~ '_' ~ st.s|string: '(' ~ terms|join(' + ') ~ ')'}) -%}
    {%- endif -%}
{%- endfor -%}

{%- set ns = namespace(k=[], bb=[], hbp=[], gb=[], air=[], hit=[], hr=[]) -%}
{%- for st in states -%}
    {%- set r = reach[st.b|string ~ '_' ~ st.s|string] -%}
    {%- if st.s == 2 -%}
        {%- do ns.k.append(r ~ ' * a_strike_' ~ st.b ~ '_' ~ st.s) -%}
    {%- endif -%}
    {%- if st.b == 3 -%}
        {%- do ns.bb.append(r ~ ' * a_ball_' ~ st.b ~ '_' ~ st.s) -%}
    {%- endif -%}
    {%- do ns.hbp.append(r ~ ' * a_hit_by_pitch_' ~ st.b ~ '_' ~ st.s) -%}
    {%- do ns.gb.append(r ~ ' * a_ground_' ~ st.b ~ '_' ~ st.s) -%}
    {%- do ns.air.append(r ~ ' * a_air_' ~ st.b ~ '_' ~ st.s) -%}
    {%- do ns.hit.append(r ~ ' * a_hit_' ~ st.b ~ '_' ~ st.s) -%}
    {%- do ns.hr.append(r ~ ' * a_home_run_' ~ st.b ~ '_' ~ st.s) -%}
{%- endfor -%}

select
    w.batter,
    sw.batter_name,
    sw.stand,
    w.pitcher,
    ars.pitcher_name,
    ars.p_throws,
    w.times_through_order,

    {{ ns.k|join(' + ') }}    as p_strikeout,
    {{ ns.bb|join(' + ') }}   as p_walk,
    {{ ns.gb|join(' + ') }}   as p_ground_out,
    {{ ns.air|join(' + ') }}  as p_air_out,
    {{ ns.hit|join(' + ') }}  as p_hit,
    {{ ns.hr|join(' + ') }}   as p_home_run,
    {{ ns.hbp|join(' + ') }}  as p_hit_by_pitch,

    -- Evidence behind the projection, so the site can refuse to print a
    -- number that is really just the league prior. matchup-scorecard.md
    -- section 3.5: "a projection built on 19 pitches and one built on 710
    -- should not look the same on the page."
    sw.batter_pitches,
    ars.pitcher_pitches

from wide w
join (
    select batter, any_value(batter_name) as batter_name, any_value(stand) as stand,
           sum(n_pitches) as batter_pitches
    from {{ ref('agg_batter_swing_profile') }}
    group by batter
) sw on sw.batter = w.batter
join (
    select pitcher, any_value(pitcher_name) as pitcher_name, any_value(p_throws) as p_throws,
           sum(n_pitches) as pitcher_pitches
    from {{ ref('agg_pitcher_arsenal') }}
    group by pitcher
) ars on ars.pitcher = w.pitcher
