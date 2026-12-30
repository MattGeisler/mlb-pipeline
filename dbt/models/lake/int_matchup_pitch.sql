{#
  Grain: one row per pitch, classified into the matchup model's cells.
  The single shared base every component model reads, so the batter side
  and the pitcher side can never disagree about which cell a pitch fell
  in - see macros/matchup.sql for why that matters.

  SCOPE, and it is narrow on purpose:

  - var('matchup_training_seasons'). Pooled across the ABS boundary, and
    that IS an approximation rather than a clean one: CLAUDE.md fact #2
    says plate_x/plate_z and sz_top/sz_bot changed meaning in 2026, so a
    2025 zone_region covers a region about three inches taller than a 2026
    one, and the two seasons were called by a human and by ABS
    respectively. Each season's zone is used exactly as that season
    recorded it - nothing is rewritten - so what pooling assumes is that a
    batter's behaviour relative to his own era's zone carries across the
    boundary.
    That assumption is not defended here, it is TESTED: every experiment
    before this one failed for lack of evidence rather than lack of
    concepts, and pooling is the only change that doubles the evidence
    without a new ingest. fct_matchup_score scores the pooled model on
    held-out 2026 against the 2026-only model. If the era mismatch costs
    more than the extra season buys, that comparison says so.
  - game_type 'R' only. CLAUDE.md fact #6 warns that spring training rides
    along in this data; 2026 also carries 260 All-Star Game pitches
    (game_type 'A'). Neither belongs in a rate meant to describe how a
    player performs.
  - Pitches with no location or no pitch type are dropped (347 of 656,569,
    ~0.05%) - a pitch with no recorded type has no arsenal cell to belong
    to, and one with no location has no zone region. Same posture
    fct_called_pitch takes toward its tracking dropouts: a row the model
    cannot place does not belong in the model's base.
  - Counts beyond 3-2 are impossible; filtering them guards against a
    restatement producing one rather than letting it create a phantom
    count state.

  bip_class comes from fct_plate_appearance.outcome_class rather than
  being recomputed from launch_angle here. That is deliberate: the batted-
  ball component predicts the same classes the phase-3 backtest scores,
  and deriving them twice is how the two silently drift apart. The join is
  safe because a hit_into_play pitch IS the terminal pitch of its plate
  appearance, so the PA's outcome is that pitch's outcome.

  times_through_order likewise comes from fct_plate_appearance rather than
  being re-derived - measured at 4.7pp of strikeout rate across the three
  times through, it is a confound large enough to swamp the matchup signal
  itself (matchup-scorecard.md section 4.5), so it is a first-class cell
  dimension here, not a later refinement.
#}

{{ config(materialized='table') }}

with pitches as (
    select p.*
    from {{ ref('stg_pitch') }} p
    join {{ ref('stg_game') }} g on g.game_pk = p.game_pk
    where p.game_year in ({{ var('matchup_training_seasons') | join(', ') }})
        and g.game_type = 'R'
        and p.plate_x is not null
        and p.plate_z is not null
        and p.sz_top is not null
        and p.sz_bot is not null
        and p.pitch_type is not null
        and p.count_pre_balls between 0 and 3
        and p.count_pre_strikes between 0 and 2
),

pa as (
    select
        game_pk,
        at_bat_number,
        times_through_order,
        is_vs_starter,
        outcome_class
    from {{ ref('fct_plate_appearance') }}
    where game_year in ({{ var('matchup_training_seasons') | join(', ') }})
)

select
    p.game_pk,
    p.at_bat_number,
    p.pitch_number,
    p.official_date,
    p.batter,
    p.batter_name,
    p.stand,
    p.pitcher,
    p.pitcher_name,
    p.p_throws,
    p.count_pre_balls                                   as balls,
    p.count_pre_strikes                                 as strikes,
    p.game_year,
    pa.times_through_order,
    pa.is_vs_starter,

    -- Whether this pitch is inside the training period. Carried as a flag
    -- rather than applied as a filter: the component models train on the
    -- true rows, but the held-out pitches still have to exist downstream
    -- for the backtest to score them.
    {{ matchup_training_filter('p.official_date') }} as is_training,

    {{ matchup_pitch_group('p.pitch_type') }}           as pitch_group,
    {{ matchup_zone_region('p.plate_x', 'p.plate_z', 'p.sz_bot', 'p.sz_top') }} as zone_region,

    -- THE CARD'S ZONE PICTURE reads these; the projection does not touch
    -- them. Carried here rather than in a model of their own so the
    -- picture is drawn over exactly the pitches the projection was built
    -- from - same game_type filter, same location/type completeness
    -- requirement, same pitch grouping. A second base would be free to
    -- drift from this one, and a picture that disagrees with the numbers
    -- beside it is worse than no picture.
    --
    -- pitch_type UNGROUPED as well as grouped: the arrows are drawn per
    -- actual pitch type, because a sinker and a cutter are one FB cell to
    -- the model and two completely different lines to a hitter.
    --
    -- Both partitions are 2026-only downstream even though this base
    -- pools 2025+2026. A three-region split is wider than the ABS
    -- coordinate shift; a 6.6-inch display cell is not. See
    -- agg_batter_zone_cell's header.
    p.pitch_type,
    p.plate_x,
    p.plate_z,
    p.sz_bot,
    p.sz_top,
    {{ matchup_zone_grid_cell('p.plate_x', 'p.plate_z', 'p.sz_bot', 'p.sz_top') }} as zone_cell,

    -- MOVEMENT. pfx_x is in the PITCHER's reference frame while plate_x
    -- is in the catcher's - they carry opposite signs for the same
    -- direction, verified empirically and written up as CLAUDE.md fact
    -- #21. Stored raw, exactly as the source records it; the flip happens
    -- once, in agg_pitcher_zone_shape, in a column whose name states its
    -- frame - rather than being smeared across every model that reads it
    -- or, worse, left to the drawing code.
    -- break_x_inches is not carried: it is pfx_x * 12 exactly
    -- (correlation 1.000, slope 12.0 measured over 2026), so it is the
    -- same number in different units.
    p.pfx_x,
    p.pfx_z,
    p.start_speed,
    -- Carried for the card video's spinning ball only (video.py); no
    -- model component reads it.
    p.spin_rate,

    -- DAMAGE, on balls in play only. estimated_ba is Statcast's xBA for
    -- the batted ball; is_barrel is its barrel flag. Both are ~99.5%
    -- populated on hit_into_play and meaningless elsewhere, which is
    -- fact #5's conditional-null pattern rather than a defect.
    p.estimated_ba,
    p.is_barrel,

    {{ matchup_swung('p.pitch_call') }}                 as swung,
    {{ matchup_swinging_strike('p.pitch_call') }}       as swinging_strike,
    {{ matchup_fouled('p.pitch_call') }}                as fouled,
    {{ matchup_called_strike('p.pitch_call') }}         as called_strike,
    p.pitch_call = 'hit_into_play'                      as in_play,
    p.pitch_call = 'hit_by_pitch'                       as hit_by_pitch,

    -- Only populated on balls in play; null elsewhere, so the batted-ball
    -- component's denominator is balls in play and nothing else.
    case
        when p.pitch_call = 'hit_into_play'
            and pa.outcome_class in ('GB', 'AIR', 'HIT', 'HR')
        then pa.outcome_class
    end                                                 as bip_class

from pitches p
join pa on pa.game_pk = p.game_pk and pa.at_bat_number = p.at_bat_number
