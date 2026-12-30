{#
  Grain: one row per (batter, pitcher) pair that fct_matchup_projection
  projects - the three baselines any matchup projection has to be read
  against, from matchup-scorecard.md section 4.3.

    B0  league-average outcome rates. A floor. Beating it proves almost
        nothing.
    B1  the batter's own season rates, pitcher ignored entirely. Beating
        this proves the pitcher carries information.
    B2  a marginal blend of the batter's and the pitcher's season rates.
        THE HONEST BAR: beating it is what would prove the INTERACTION is
        real - that a swing profile meeting an arsenal tells you something
        that combining the two players' overall quality does not.

  B2 is the multiclass odds-ratio (Log5) form: for each outcome class,
  multiply the batter's rate by the pitcher's rate, divide by the league's,
  and renormalise across classes. A batter who strikes out twice as often
  as league facing a pitcher who strikes batters out twice as often as
  league lands near four times league - which is the correct behaviour for
  two independent multiplicative effects, and precisely the null hypothesis
  the component model has to beat.

  WHAT THIS IS NOT. Computing a baseline is not scoring against it. There
  is no log loss here, no reliability curve, no out-of-sample split, and
  nothing is pre-registered - all of that is phase 3, and it is the phase
  that decides whether this product is real. These columns exist so the
  site can show a projection next to the naive alternative instead of
  presenting a number with no reference, and so phase 3 has its
  comparators already defined at the right grain.

  Rates are computed over starter-faced plate appearances only, matching
  the population fct_matchup_projection covers. The residual OTHER class
  is carried through the normalisation rather than dropped, so these sum
  to one over the same seven classes the projection does.
#}

{{ config(materialized='table') }}

{% set shrink_pa = var('matchup_baseline_shrinkage_pa') %}
{% set outcomes = [
    ('strikeout', 'K'), ('walk', 'BB'), ('ground_out', 'GB'),
    ('air_out', 'AIR'), ('hit', 'HIT'), ('home_run', 'HR'),
    ('hit_by_pitch', 'HBP')
] %}

with pa as (
    select
        *,
        -- fct_plate_appearance folds hit-by-pitch into OTHER, but the model
        -- projects it as its own class, so the baselines have to as well or
        -- they are not distributions over the same outcome space. What is
        -- left in OTHER after HBP is pulled out - catcher interference, and
        -- at-bats ended by a runner being retired mid-PA - is 0.3% of plate
        -- appearances the model does not represent at all, and it is
        -- dropped rather than folded somewhere it does not belong.
        case when events = 'Hit By Pitch' then 'HBP' else outcome_class end as scored_class
    from {{ ref('fct_plate_appearance') }}
    -- Pooled over the same seasons the model trains on. A baseline given
    -- less evidence than the model is not a baseline, it is a handicap -
    -- and unlike the component models these rates are plate-appearance
    -- outcomes with no location term, so the zone change does not touch
    -- them at all.
    where game_year in ({{ var('matchup_training_seasons') | join(', ') }})
        and is_vs_starter
        -- Baselines are fitted on the training period, exactly like the
        -- components. A B1/B2 that had seen the held-out games would be
        -- comparing a model against a baseline with more information than
        -- it - the comparison would be rigged toward the baseline.
        and {{ matchup_training_filter('official_date') }}
),

scored as (
    select * from pa where scored_class != 'OTHER'
),

league as (
    select
        {% for col, cls in outcomes %}
        count(*) filter (where scored_class = '{{ cls }}')::double / count(*) as b0_{{ col }}
        {%- if not loop.last %},{% endif %}
        {% endfor %}
    from scored
),

-- Both player-level baselines are shrunk toward the league, for the
-- reason var('matchup_baseline_shrinkage_pa') documents: an unshrunk
-- season rate is mostly noise at a few hundred plate appearances, and a
-- baseline the model can beat purely by shrinking is not a baseline worth
-- beating. Shrinking against a prior that sums to one keeps these summing
-- to one by construction.
batter_rates as (
    select
        b.batter,
        b.batter_pa,
        {% for col, cls in outcomes %}
        (b.n_{{ col }} + l.b0_{{ col }} * {{ shrink_pa }})
            / (b.batter_pa + {{ shrink_pa }}) as b1_{{ col }}
        {%- if not loop.last %},{% endif %}
        {% endfor %}
    from (
        select
            batter,
            count(*) as batter_pa
            {% for col, cls in outcomes %},
            count(*) filter (where scored_class = '{{ cls }}') as n_{{ col }}
            {% endfor %}
        from scored
        group by batter
    ) b
    cross join league l
),

pitcher_rates as (
    select
        p.pitcher,
        p.pitcher_pa,
        {% for col, cls in outcomes %}
        (p.n_{{ col }} + l.b0_{{ col }} * {{ shrink_pa }})
            / (p.pitcher_pa + {{ shrink_pa }}) as pr_{{ col }}
        {%- if not loop.last %},{% endif %}
        {% endfor %}
    from (
        select
            pitcher,
            count(*) as pitcher_pa
            {% for col, cls in outcomes %},
            count(*) filter (where scored_class = '{{ cls }}') as n_{{ col }}
            {% endfor %}
        from scored
        group by pitcher
    ) p
    cross join league l
),

-- The unnormalised Log5 product per class. Renormalised in the outer
-- select, because a product of three rates is not a distribution.
blended as (
    select
        p.batter,
        p.pitcher,
        b.batter_pa,
        pr.pitcher_pa,
        {% for col, cls in outcomes %}
        b.b1_{{ col }},
        {% endfor %}
        {% for col, cls in outcomes %}
        case when l.b0_{{ col }} > 0
             then b.b1_{{ col }} * pr.pr_{{ col }} / l.b0_{{ col }}
             else 0 end as raw_{{ col }},
        {% endfor %}
        {% for col, cls in outcomes %}
        l.b0_{{ col }}
        {%- if not loop.last %},{% endif %}
        {% endfor %}
    from (select distinct batter, pitcher from {{ ref('fct_matchup_projection') }}) p
    join batter_rates b on b.batter = p.batter
    join pitcher_rates pr on pr.pitcher = p.pitcher
    cross join league l
)

select
    batter,
    pitcher,
    batter_pa,
    pitcher_pa,

    {% for col, cls in outcomes %}
    b0_{{ col }},
    {% endfor %}
    {% for col, cls in outcomes %}
    b1_{{ col }},
    {% endfor %}
    {%- set raw_columns = [] -%}
    {%- for col, cls in outcomes -%}
        {%- do raw_columns.append('raw_' ~ col) -%}
    {%- endfor -%}
    {%- set raw_total = raw_columns | join(' + ') -%}
    {% for col, cls in outcomes %}
    raw_{{ col }} / nullif({{ raw_total }}, 0) as b2_{{ col }}
    {%- if not loop.last %},{% endif %}
    {% endfor %}

from blended
