{#
  Grain: one row per (game_pk, batter, pitcher) - the pregame scorecard,
  precomputed for every upcoming game before anyone asks for it.

  This is the serving table. agg_matchup_card is the season-level view of
  who faced whom; this is "what happens tonight", built from the schedule
  and both clubs' recent rosters rather than from a posted lineup.

  WHY THERE IS NO LINEUP DEPENDENCY. A lineup posts when a game reaches
  Pre-Game, an hour or two before first pitch. Building the card at that
  moment would make the whole pipeline hostage to a late, unreliable
  signal. Projecting every plausible pair instead means the card exists as
  soon as the schedule does, and the lineup becomes a filter applied to
  finished work - useful when it arrives, not required. The same is true of
  the probable starter: every rostered pitcher is already projected, so
  naming the starter just selects rows.

  Consequence for the reader: a game card holds roughly 495 rows rather
  than the 9 a posted lineup would give. The site is expected to narrow
  that - by pitcher, by club, by lineup once known. Ordering by the
  batter's expected damage puts the interesting rows first in the meantime.

  Probabilities are weighted across times-through-order by how
  starter-faced plate appearances actually distribute, exactly as
  agg_matchup_card does - see its header for why a flat mean is wrong.

  Cards are emitted for BOTH clubs in every scheduled game, not only the
  published club. The volume is trivial and it means the table can serve a
  league-wide view later without a rebuild.
#}

{{ config(materialized='table') }}

{% set outcomes = ['strikeout', 'walk', 'ground_out', 'air_out', 'hit', 'home_run', 'hit_by_pitch'] %}

with tto_weights as (
    select
        times_through_order,
        count(*)::double / sum(count(*)) over () as weight
    from {{ ref('fct_plate_appearance') }}
    where game_year = {{ var('matchup_season') }}
        and is_vs_starter
    group by times_through_order
),

projected as (
    select
        sp.game_pk,
        sp.official_date,
        sp.game_date,
        sp.status,
        sp.home_team_id,
        sp.away_team_id,
        sp.batting_team_id,
        sp.fielding_team_id,
        p.*,
        w.weight
    from {{ ref('fct_matchup_scheduled_pair') }} sp
    join {{ ref('fct_matchup_projection') }} p
        on p.batter = sp.batter and p.pitcher = sp.pitcher
    join tto_weights w on w.times_through_order = p.times_through_order
),

aggregated as (
    select
        game_pk,
        any_value(official_date)   as official_date,
        any_value(game_date)       as game_date,
        any_value(status)          as status,
        any_value(home_team_id)    as home_team_id,
        any_value(away_team_id)    as away_team_id,
        batter,
        any_value(batter_name)     as batter_name,
        any_value(stand)           as stand,
        any_value(batting_team_id) as batting_team_id,
        pitcher,
        any_value(pitcher_name)    as pitcher_name,
        any_value(p_throws)        as p_throws,
        any_value(fielding_team_id) as fielding_team_id,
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
    group by game_pk, batter, pitcher
)

select
    a.*,
    bt.team_name as batting_team_name,
    ft.team_name as fielding_team_name,

    -- How often this pair has already met this season. Shown for the same
    -- reason agg_matchup_card shows it: so a reader cannot mistake a
    -- projection for a head-to-head record. Usually zero or low.
    coalesce(h.head_to_head_pa, 0) as head_to_head_pa,

    a.batter_pitches >= {{ var('matchup_min_batter_pitches') }}
        and a.pitcher_pitches >= {{ var('matchup_min_pitcher_pitches') }} as has_sufficient_evidence

from aggregated a
left join {{ ref('stg_team') }} bt on bt.team_id = a.batting_team_id
left join {{ ref('stg_team') }} ft on ft.team_id = a.fielding_team_id
left join (
    select batter, pitcher, count(*) as head_to_head_pa
    from {{ ref('fct_plate_appearance') }}
    where game_year = {{ var('matchup_season') }}
    group by 1, 2
) h on h.batter = a.batter and h.pitcher = a.pitcher
