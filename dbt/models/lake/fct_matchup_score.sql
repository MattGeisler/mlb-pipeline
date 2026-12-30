{#
  Grain: one row per HELD-OUT plate appearance that the model was able to
  project - (game_pk, at_bat_number).

  This is the model's report card, and the reason phase 3 exists. Every
  row carries what the model said would happen, what the three baselines
  said, and what actually happened, so agg_matchup_calibration can turn
  them into scores.

  EMPTY BY DEFAULT, and that is correct. With no var('matchup_train_
  through_date') configured, every game is training and there is no
  holdout, so this model returns zero rows. A backtest is something you
  run deliberately, against a copy of the warehouse, by setting that var -
  it is not something the nightly job should be doing to the serving
  tables. Zero rows here means "no backtest configured", never "the model
  scored nothing".

  WHAT IS SCORED. Only plate appearances after the cutoff, only against
  the starting pitcher (the population a pregame card could ever project -
  57% of all PAs), and only where both players cleared qualification so a
  projection exists. Coverage is reported rather than assumed: an
  evaluation that quietly drops the matchups the model found hardest would
  flatter it.

  THE PROBABILITY OF WHAT ACTUALLY HAPPENED is the only quantity that
  matters here. For a plate appearance that ended in a strikeout, that is
  p_strikeout; the other six probabilities are irrelevant to that row's
  score. Accuracy - did the most likely class happen - is deliberately not
  computed anywhere: always predicting the modal outcome scores well on it
  and says nothing, which is the failure mode matchup-scorecard.md section
  4.2 warns about.

  Log loss is -ln(p). It is the primary metric because it punishes
  confident wrongness, which is the error that matters for a projection
  people might act on. Brier is the squared error across the whole
  distribution - bounded, less brutal about a single near-zero, and
  carried as a second opinion. p is floored at a small epsilon so a single
  zero-probability outcome cannot send the whole aggregate to infinity;
  the floor is reported so its effect can be checked.

  THREE BASELINES, from matchup-scorecard.md section 4.3:
    B0  league rates. A floor.
    B1  the batter's own season rates, pitcher ignored.
    B2  Log5 blend of both players' season rates, no interaction.
  B2 is the bar that decides whether this product is real. All three are
  fitted on the training period, same as the model - see
  agg_matchup_baseline.
#}

{{ config(materialized='table') }}

{% set outcomes = [
    ('strikeout', 'K'), ('walk', 'BB'), ('ground_out', 'GB'),
    ('air_out', 'AIR'), ('hit', 'HIT'), ('home_run', 'HR'),
    ('hit_by_pitch', 'HBP')
] %}

{# Floor on any probability entering a logarithm. 1e-6 is far below any
   value the model actually produces (the smallest observed class
   probability is ~0.005), so it never binds in practice - it exists so a
   future component that can emit a hard zero cannot make the aggregate
   infinite and unreadable. #}
{% set epsilon = 0.000001 %}

with held_out as (
    select
        pa.game_pk,
        pa.at_bat_number,
        pa.official_date,
        pa.batter,
        pa.batter_name,
        pa.pitcher,
        pa.pitcher_name,
        pa.times_through_order,
        case when pa.events = 'Hit By Pitch' then 'HBP' else pa.outcome_class end as scored_class
    from {{ ref('fct_plate_appearance') }} pa
    where pa.game_year = {{ var('matchup_season') }}
        and pa.is_vs_starter
        and not ({{ matchup_training_filter('pa.official_date') }})
),

scorable as (
    -- The 0.3% residual the model does not represent (catcher
    -- interference, at-bats ended by a runner being retired mid-PA) has no
    -- probability to score against and is dropped here rather than being
    -- assigned one.
    select * from held_out where scored_class != 'OTHER'
),

joined as (
    select
        s.*,
        {% for col, cls in outcomes %}
        p.p_{{ col }},
        b.b0_{{ col }},
        b.b1_{{ col }},
        b.b2_{{ col }},
        {% endfor %}
        p.batter_pitches,
        p.pitcher_pitches
    from scorable s
    join {{ ref('fct_matchup_projection') }} p
        on p.batter = s.batter
        and p.pitcher = s.pitcher
        and p.times_through_order = s.times_through_order
    join {{ ref('agg_matchup_baseline') }} b
        on b.batter = s.batter
        and b.pitcher = s.pitcher
)

select
    game_pk,
    at_bat_number,
    official_date,
    batter,
    batter_name,
    pitcher,
    pitcher_name,
    times_through_order,
    scored_class,
    batter_pitches,
    pitcher_pitches,

    {% for source in ['p', 'b0', 'b1', 'b2'] %}
    {% set prefix = 'p_' if source == 'p' else source ~ '_' %}
    -- Probability {{ 'the model' if source == 'p' else source|upper }} put on the outcome that actually happened.
    greatest(case scored_class
        {% for col, cls in outcomes %}
        when '{{ cls }}' then {{ prefix }}{{ col }}
        {% endfor %}
    end, {{ epsilon }}) as p_actual_{{ source }},
    {% endfor %}

    {% for source in ['p', 'b0', 'b1', 'b2'] %}
    {% set prefix = 'p_' if source == 'p' else source ~ '_' %}
    -- Multiclass Brier: squared error summed over all seven classes, not
    -- just the one that happened.
    {% for col, cls in outcomes %}
    pow({{ prefix }}{{ col }} - case when scored_class = '{{ cls }}' then 1 else 0 end, 2){{ ' +' if not loop.last }}
    {% endfor %}
    as brier_{{ source }}{{ ',' if not loop.last }}
    {% endfor %}

from joined
