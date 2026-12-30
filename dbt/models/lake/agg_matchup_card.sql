{#
  Grain: one row per (batter, pitcher) matchup involving the published
  club - the shape the site reads. Everything upstream is league-wide;
  this is the only model that narrows to one team, and it narrows for
  PUBLICATION only.

  That distinction is load-bearing. matchup-scorecard.md section 4.5 is
  explicit that the model trains league-wide and must be VALIDATED
  league-wide: the Orioles-only sample is 3,150 plate appearances against
  96,401, very likely underpowered for the low-single-digit effect this is
  looking for, and scoping evaluation to one club would cost a 30x
  reduction in statistical power for no measurable saving. Orioles-first is
  a publication scope and a hand-inspection convenience - roughly nine
  cards a day, which is a quantity a person can actually review - and
  nothing downstream of here feeds a scoring loop.

  Both sides of the club are carried: Orioles batters against the starters
  they faced (side = 'batting') and Orioles pitchers against the batters
  they faced (side = 'pitching').

  THE OVERALL NUMBERS ARE WEIGHTED, NOT AVERAGED. A plate appearance is
  far more likely to be a batter's first look at the starter than his
  third - measured on 2026, starter-faced PAs split roughly 41/38/21
  across the three times through - so a flat mean over the three
  projections would overstate the third time through by nearly double and
  understate the first. The weights are computed from the data rather than
  written down, so they track the season rather than a remembered figure.

  by_times_through keeps the per-time-through detail as a list of structs,
  the same shape agg_umpire_game_correctness uses for notable_misses, so
  the site can show the progression without a second request.

  EVIDENCE IS PUBLISHED ALONGSIDE EVERY NUMBER, and the site is required
  to use it. matchup-scorecard.md section 3.5: "a projection built on 19
  pitches and one built on 710 should not look the same on the page." A
  card below the evidence floor must read "insufficient sample" rather than
  printing a number that is really just the league prior.

  These projections have not been scored against the baselines sitting
  next to them. b1_/b2_ are shown so a reader can see what the model
  claims to add over ignoring the pitcher (B1) and over naively blending
  the two players' season lines (B2) - not as evidence that it does add it.
  That is phase 3, and it is not built.
#}

{{ config(materialized='table') }}

{% set outcomes = ['strikeout', 'walk', 'ground_out', 'air_out', 'hit', 'home_run', 'hit_by_pitch'] %}
{% set team_id = var('matchup_publish_team_id') %}

with pa as (
    select *
    from {{ ref('fct_plate_appearance') }}
    where game_year = {{ var('matchup_season') }}
        and is_vs_starter
),

-- How starter-faced plate appearances actually distribute across the
-- three times through the order. The weights behind the overall numbers.
tto_weights as (
    select
        times_through_order,
        count(*)::double / sum(count(*)) over () as weight
    from pa
    group by times_through_order
),

-- Which side of this matchup the published club is on, and how often the
-- pair has actually met. A pair that has met twice is still projected -
-- that is the whole point - but the site shows the count so the reader
-- knows the projection is not a head-to-head record.
pair_context as (
    select
        batter,
        pitcher,
        any_value(team_batting_id)  as batter_team_id,
        any_value(team_fielding_id) as pitcher_team_id,
        count(*)                    as head_to_head_pa,
        max(official_date)          as last_faced_date
    from pa
    group by batter, pitcher
),

projected as (
    select
        p.*,
        w.weight
    from {{ ref('fct_matchup_projection') }} p
    join tto_weights w on w.times_through_order = p.times_through_order
),

aggregated as (
    select
        batter,
        any_value(batter_name)  as batter_name,
        any_value(stand)        as stand,
        pitcher,
        any_value(pitcher_name) as pitcher_name,
        any_value(p_throws)     as p_throws,
        any_value(batter_pitches)  as batter_pitches,
        any_value(pitcher_pitches) as pitcher_pitches,

        {% for outcome in outcomes %}
        sum(p_{{ outcome }} * weight) / sum(weight) as p_{{ outcome }},
        {% endfor %}

        list(
            {
                'times_through_order': times_through_order
                {%- for outcome in outcomes -%}
                , 'p_{{ outcome }}': p_{{ outcome }}
                {%- endfor %}
            }
            order by times_through_order
        ) as by_times_through

    from projected
    group by batter, pitcher
)

select
    case
        when c.batter_team_id = {{ team_id }} then 'batting'
        else 'pitching'
    end                         as side,

    a.batter,
    a.batter_name,
    a.stand,
    c.batter_team_id,
    bt.team_name                as batter_team_name,

    a.pitcher,
    a.pitcher_name,
    a.p_throws,
    c.pitcher_team_id,
    pt.team_name                as pitcher_team_name,

    c.head_to_head_pa,
    c.last_faced_date,

    a.batter_pitches,
    a.pitcher_pitches,

    {% for outcome in outcomes %}
    a.p_{{ outcome }},
    {% endfor %}

    a.by_times_through,

    {% for outcome in outcomes %}
    b.b1_{{ outcome }},
    b.b2_{{ outcome }},
    {% endfor %}

    -- The site gates presentation on this rather than re-deriving a rule
    -- of its own, so "what counts as enough evidence" is answered once,
    -- here, in the same place the thresholds are configured.
    a.batter_pitches >= {{ var('matchup_min_batter_pitches') }}
        and a.pitcher_pitches >= {{ var('matchup_min_pitcher_pitches') }} as has_sufficient_evidence

from aggregated a
join pair_context c on c.batter = a.batter and c.pitcher = a.pitcher
left join {{ ref('agg_matchup_baseline') }} b
    on b.batter = a.batter and b.pitcher = a.pitcher
left join {{ ref('stg_team') }} bt on bt.team_id = c.batter_team_id
left join {{ ref('stg_team') }} pt on pt.team_id = c.pitcher_team_id

where c.batter_team_id = {{ team_id }}
   or c.pitcher_team_id = {{ team_id }}
