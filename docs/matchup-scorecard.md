# Matchup Scorecard — batter swing profile vs pitcher arsenal

Design for a second scorecard product: per-plate-appearance outcome projections for
Orioles batter/pitcher matchups, published before first pitch and graded afterwards.

| | |
|---|---|
| Date | 2026-09-13 |
| Scope | Baltimore Orioles (team 110), 2026 season |
| Status | **Phases 0-2 built 2026-09-13** — PA fact, component models, projection, baselines, and the site's `/matchups` page, all validated against the live 2026 warehouse. Phase 3 (the scoring loop) is NOT built, so nothing here has been scored. Section 5.3's ODS retyping was not needed and remains unbuilt: phase 0 as delivered adds no columns to `stg_pitch`. See CLAUDE.md "Matchup scorecard" for what the built version is known to get wrong. |
| Depends on | `di.stg_pitch` (live), `lake.fct_called_pitch` (live), Dagster 2-min tick (live) |

> A formatted version of this document is at [matchup-scorecard.html](matchup-scorecard.html).

---

## 1. Summary

**The question.** For a given batter facing a given pitcher: how does that batter's swing
decision profile match that pitcher's arsenal, and what does that imply for the six
outcomes that end a plate appearance — groundout, flyout, hit, home run, strikeout, walk?

**The finding that shapes everything.** You cannot answer this by looking up the matchup.
Measured against the live warehouse: across 5,595 distinct Orioles-batter/pitcher pairs in
2025+2026, the **median head-to-head sample is 2 plate appearances**, 99.6% of pairs have
fewer than 10, and the largest sample that exists anywhere in two seasons is 19. Not one
pair reaches 25. There is no head-to-head table to build.

**The approach.** Synthesise the matchup instead of retrieving it. Estimate the batter and
the pitcher separately — where sample sizes *are* adequate — then convolve the two
distributions pitch by pitch and walk the count forward as a Markov chain until the plate
appearance terminates. The interaction between a swing-decision surface and an arsenal
distribution *is* the matchup; it never needs to have been observed.

**The differentiator.** Published umpire scorecards grade the past against a mechanical
ground truth: the ball was or was not in the zone. This grades the *future* against a
probabilistic one, where a single outcome never confirms or refutes a single prediction.
That forces the interesting part of the product — the model has to keep score of itself,
publicly, with predictions locked before first pitch and scored by proper scoring rules
against explicit baselines. **The feedback loop is not an add-on. It is the story.**

| | |
|---|---|
| **Decision** | Build a component-wise generative model (arsenal x swing decision x contact quality x batted-ball outcome), composed through a count-state Markov chain into PA outcome probabilities. |
| **Rationale** | Head-to-head data does not exist at usable sample sizes; component-level data does, by two to three orders of magnitude. |
| **Key property** | Every published projection is written to an immutable log before first pitch and scored afterwards against league, batter-season, and marginal-blend baselines. |
| **Principal risk** | Single-PA outcomes are dominated by irreducible variance. The matchup signal is real but small; the project must be judged on calibration and on log-loss improvement over baseline, not on whether individual calls "look right". |

---

## 2. What the data supports

Every number below was measured against `/srv/mlb/warehouse.duckdb` on burrow on
2026-09-13, not estimated.

### 2.1 Scale available

| Grain | Rows (2025+2026) | Comment |
|---|---|---|
| Pitches (`di.stg_pitch`) | 1,378,950 | Training corpus for all league-level components |
| Plate appearances | 355,086 | Derived, does not yet exist as a model |
| Balls in play | 241,624 | 99.5% carry `launch_speed`/`launch_angle` |
| Orioles pitches, batting | 45,948 (22,298 in 2026) | 28 batters in 2026 |
| Orioles pitches, pitching | 45,526 (21,680 in 2026) | 31 pitchers in 2026 |

The model trains league-wide and is *applied* to the Orioles. Only the player-specific
effects are Orioles-scoped. This is the only way the sample sizes work.

### 2.2 Head-to-head is empty — the load-bearing finding

Orioles batters vs individual pitchers, 2025+2026, plate appearances per pair:

| Head-to-head PA | Pairs | Share |
|---|---|---|
| 1–4 | 5,203 | 93.0% |
| 5–9 | 370 | 6.6% |
| 10–24 | 22 | 0.4% |
| 25+ | 0 | 0.0% |

Median 2 PA. Mean 2.08. Maximum 19. A per-matchup empirical rate built on 2 observations
is not an estimate, and no amount of shrinkage rescues it — shrunk that hard, every
matchup collapses to the batter's own season line and the pitcher contributes nothing.
Hence the component approach in section 3.

### 2.3 Component grain has enough data

Swing rate by pitch-type group and zone region for the Orioles' most-pitched-to batter
(Pete Alonso, 2,649 pitches in 2026):

| Pitch group | Zone region | Pitches | Swing % |
|---|---|---|---|
| Fastball | In zone | 696 | 71.1 |
| Fastball | Shadow | 459 | 39.7 |
| Fastball | Chase | 287 | 8.0 |
| Breaking | In zone | 326 | 56.7 |
| Breaking | Shadow | 271 | 39.9 |
| Breaking | Chase | 319 | 20.4 |
| Offspeed | In zone | 95 | 73.7 |
| Offspeed | Shadow | 94 | 56.4 |
| Offspeed | Chase | 102 | 17.6 |

Three points matter. The cells are two orders of magnitude larger than the head-to-head
cells. The signal is real and large — this batter chases breaking balls at 2.6x his
fastball chase rate, which is exactly the kind of exploitable asymmetry the product is
about. And the thin cells (offspeed, ~95–102) are thin enough to need shrinkage, which
sets the requirement in section 3.5.

Arsenal cells on the pitcher side, for the Orioles' most-used 2026 pitcher:

| Pitcher | Pitch | vs hand | Pitches | Velo | Zone % |
|---|---|---|---|---|---|
| Shane Baz | FF | L | 710 | 95.8 | 48.0 |
| Shane Baz | KC | L | 590 | 85.2 | 44.1 |
| Shane Baz | KC | R | 311 | 85.6 | 31.5 |
| Shane Baz | FC | R | 291 | 89.5 | 51.9 |
| Shane Baz | CH | L | 247 | 87.7 | 35.6 |
| Shane Baz | FF | R | 236 | 96.1 | 40.7 |
| Shane Baz | SI | R | 226 | 95.3 | 58.0 |
| Shane Baz | FC | L | 119 | 90.0 | 53.8 |
| Shane Baz | SI | L | 19 | 95.7 | 52.6 |

Usable, with the same caveat: the tail cell (SI vs L, 19 pitches) must shrink toward the
pitcher's overall sinker location and the league sinker prior, not stand on its own.

Platoon sample sizes for regulars run 195–881 PA per side, which supports a platoon split
as a first-class model dimension rather than an afterthought.

### 2.4 Batted-ball outcomes are cleanly separable

League 2026, balls in play by launch angle:

| Launch angle | BIP | GB out % | Air out % | Hit % | HR % | Avg EV |
|---|---|---|---|---|---|---|
| < 10° | 48,192 | 67.3 | 2.3 | 26.3 | 0.0 | 85.9 |
| 10–25° | 24,953 | 3.6 | 31.9 | 60.1 | 4.0 | 93.1 |
| 25–50° | 27,281 | 0.7 | 72.9 | 11.0 | 15.0 | 89.7 |
| 50°+ | 12,136 | 0.4 | 96.9 | 1.7 | 0.0 | 81.8 |

The user-requested outcome classes fall straight out of the (exit velocity, launch angle)
pair, which the source supplies on 99.5% of balls in play. This component is the least
risky part of the build.

### 2.5 What the source API actually carries

`https://baseballsavant.mlb.com/gf?game_pk=` returns 98 fields on a given pitch (117
distinct keys exist across the corpus — see §5.3, and pin schemas accordingly).
`stg_pitch` extracts about 60. The unextracted remainder includes several fields this product wants:

| Field(s) | What it gives | Priority |
|---|---|---|
| `x0,y0,z0,vx0,vy0,vz0,ax,ay,az` | Full release point and trajectory — pitch-shape similarity, release consistency, tunnelling | Phase 5 |
| `plateTime`, `plateTimeSZDepth` | Time the batter has to decide. A direct swing-decision covariate, not a proxy | Phase 1 |
| `pitcher_time_thru_order`, `pitcher_pa_number` | Times-through-order penalty. **A confound, not a refinement** — worth 4.7pp of strikeout rate (§4.5) | Phase 1 |
| `contextMetrics.homeRunBallparks` | On a batted ball, how many of the 30 parks it would leave (0–30). A park-neutral HR signal handed over directly | Phase 1 |
| `is_bip_out` | Source's own BIP out flag — cheap cross-check on the derived classifier | Phase 0 |
| `venue_id` (top level, not pitch level) | Park identity, for park factors | Phase 0 |

Notably **absent** from the source, and therefore things we must derive or do without:

- **No xwOBA.** `contextMetrics` is empty on every pitch except batted balls, where it
  carries only `homeRunBallparks`. `xba` is present on balls in play; expected wOBA is not.
  We compute our own expected-outcome surface from (EV, LA) — section 3.4.
- **No sprint speed**, so the infield-hit portion of the groundout/hit split starts as a
  league constant. A separate Savant leaderboard endpoint would fix this (phase 5).
- **No defensive positioning or catcher framing.**

On the StatsAPI side, the realtime spine is confirmed working. The schedule endpoint with
`hydrate=probablePitcher,lineups` returns named probable starters up to roughly three days
out and the confirmed batting order once a game enters `Pre-Game`. Verified live for
2026-09-13: Trevor Rogers vs Dylan Cease, both lineups posted. This is what makes a
*pregame* scorecard possible at all, and it is not currently ingested.

---

## 3. Model design

Six absorbing outcomes, as requested: **groundout, flyout, hit, home run, strikeout,
walk** (plus a residual for hit-by-pitch and the rare oddities, which must be carried so
the probabilities sum to one rather than silently rescaled).

### 3.1 Shape

Four component models feed a count-state Markov chain:

```
  (1) ARSENAL          P(pitch_type, location | pitcher, count, batter_hand, TTO)
  (2) SWING DECISION   P(swing | batter, pitch_type, location, count, plateTime)
  (3) CONTACT          P(contact | swing, ...) then P(EV, LA | contact, ...)
  (4) BIP OUTCOME      P(GB/air out, hit, HR | EV, LA, spray, park)
                              |
                              v
  (5) COUNT MARKOV CHAIN  0-0 -> ... -> {K, BB, GB, FB, HIT, HR}
```

Convolving (1) against (2) is the literal answer to the question posed. For each cell of
the pitcher's arsenal distribution, look up how this batter behaves against that pitch in
that location, and weight by how often the pitcher goes there. The matchup is the integral
of the two surfaces over pitch type and location. No head-to-head observation required.

### 3.2 Why the Markov chain is the right composition

The alternative — predicting PA outcomes directly from batter and pitcher season rates —
cannot represent the mechanism the product claims to explain. Walking the count forward
gets three things for free:

1. **Strikeout and walk rates emerge rather than being modelled.** They are the two
   absorbing states reached by accumulating strikes or balls. A batter who chases
   breaking balls at 20.4% against a pitcher who throws 44% breaking balls reaches two
   strikes more often, and the K probability rises out of that mechanism rather than
   being asserted.
2. **Count leverage comes along automatically.** Swing decision is strongly count-
   dependent, and the chain conditions on count at every step.
3. **It composes with work already in the warehouse.** `lake.dim_win_expectancy` is
   already keyed on `(half_inning, inning, outs, base_state, score_diff, balls, strikes)`.
   The count-state machinery, its edge cases, and its sample-size problems are known
   shapes in this codebase rather than new ones.

Each PA is then a finite absorbing chain — and **it is a DAG, not a general Markov chain**,
because balls and strikes only ever increase. The twelve non-absorbing states topologically
order by `balls + strikes` and solve in a single forward pass; the sole cycle is the
two-strike foul self-loop, which has the closed form `1/(1 - p_foul)`. No iteration, no
matrix solve, no numeric library. This is settled rather than proposed — see §5.6, where it
is prototyped end to end at 2.1s for 293,181 matchups.

### 3.3 Swing decision surface (the batter half)

Grain: `batter x pitch_type_group x location_cell x count_state`. Location cell must be a
zone/shadow/chase partition rather than raw coordinates, both to control cell count and
because of the coordinate problem in section 5.1. Outputs three linked probabilities:
swing, and conditional on swing, contact; conditional on contact, quality.

The 0.83 ft half-width already established in this project (CLAUDE.md fact #3 — plate
half-width plus ball radius) is the correct zone boundary here too, and reusing it keeps
the two scorecards geometrically consistent.

### 3.4 Contact quality and batted-ball outcome

Given contact, predict the (EV, LA) joint distribution, conditioned on batter, pitch type,
and location — batters hit fastballs in the zone harder and at different angles than
breaking balls off the plate, and that is a large part of what "matchup" means.

Map (EV, LA, spray, park) to the outcome classes. Two implementation notes: the league
table in section 2.4 is the empirical target, and `homeRunBallparks` gives a park-neutral
home run probability directly, which is a better HR signal than fitting park effects from
scratch on a single season's data.

### 3.5 Shrinkage is mandatory, not optional

This project has already been burned by raw per-cell averages once. `dim_win_expectancy`
has 34,338 populated cells of which **29,752 sit below the 30-sample usability threshold**,
and its own warn-level test fires routinely by design. The matchup model has strictly
worse sparsity and must not repeat it.

Every component estimate is an empirical-Bayes posterior with an explicit hierarchy:

```
  cell  ->  player overall  ->  player-type / role group  ->  league
```

So Shane Baz's 19 sinkers to left-handed batters shrink toward his overall sinker
location, then toward the league right-handed-starter sinker prior. Each published cell
carries its effective sample size and the shrinkage weight applied, and the site must
show them. A projection built on 19 pitches and one built on 710 should not look the same
on the page.

### 3.6 Explicitly out of scope for v1

Pitch sequencing and tunnelling (the arsenal model is a marginal distribution, not a
sequence model), defensive alignment, weather, baserunner-dependent BIP outcomes beyond
the GB/air split, catcher framing, and batter platoon *plus* handedness-of-release
interactions beyond simple L/R. Each is a phase-5 candidate.

---

## 4. The feedback loop

**Yes, it is required, and it is the most important part of the design.**

The umpire scorecard is verifiable by construction: the pitch was in the zone or it was
not, and one pitch settles it. A matchup projection is never settled by one plate
appearance. A 62% groundout projection followed by a home run is not a wrong prediction.
Without a scoring apparatus, the product is unfalsifiable — which is the exact failure
mode of most public projection content, and the thing worth doing differently here.

### 4.1 Pre-registration

A projection is written to an append-only log, with a model version hash and a timestamp,
**before first pitch**, and never updated in place. In-game projections are logged as
separate rows with their own state key, not as revisions. Without this the whole loop is
retrodiction and worthless. This is the single property most worth being strict about.

`fct_matchup_prediction` is append-only and immutable — the one table in this warehouse
that is neither `delete+insert` nor `CREATE OR REPLACE`. It is also, consequently, the one
table that cannot be re-derived from bronze, and so it joins bronze as a thing that must
actually be backed up.

### 4.2 Scoring rules

Accuracy is the wrong metric — always predicting "groundout" scores well and says nothing.
Use proper scoring rules over the full six-class distribution:

| Metric | Purpose |
|---|---|
| Multiclass log loss | Primary. Punishes confident wrongness, which is the failure mode that matters |
| Brier score (multiclass) | Secondary, bounded, less sensitive to single near-zero predictions |
| Reliability curves | Per outcome class, decile-binned predicted vs observed. The calibration story the site should actually show |
| Expected vs actual counts | Per batter, per pitcher, per pitch type — where the model is biased, not just how much |

### 4.3 Baselines — the part that decides whether this is real

A score in isolation means nothing. Every projection is scored alongside three baselines
computed over the same PAs:

| # | Baseline | What beating it proves |
|---|---|---|
| B0 | League-average outcome rates | Almost nothing. A floor. |
| B1 | Batter's season rates, pitcher ignored | That the pitcher carries information |
| B2 | Marginal blend of batter and pitcher season rates (odds-ratio / Log5-style) | **That the interaction is real** — that swing profile against arsenal beats simply combining the two players' overall quality |

**B2 is the honest bar.** If the model cannot beat B2, the premise of the product is not
supported, and the right response is to say so on the site rather than ship it anyway. The
plan should treat that outcome as a legitimate result, not a failure — a documented
negative finding is a better portfolio artifact than an unvalidated projection.

### 4.4 Expected effect size — setting the bar honestly

Single-PA outcomes are dominated by irreducible variance. Home runs happen in roughly 3%
of plate appearances and are close to unpredictable at the individual-PA level. Realistic
expectation is a **low single-digit percentage improvement in log loss over B2**,
concentrated in the strikeout/walk and groundout/flyout splits, where batter and pitcher
tendencies are genuinely stable, and close to zero on home runs.

Stating this up front matters, because the natural way to look at a matchup scorecard is
to check whether it "called" individual plate appearances, and by that standard a correct
model looks broken. The site copy must lead with calibration, not with individual calls.

### 4.5 Proof-of-concept scope: what is predicted, and when

The PoC is **each game's posted lineup against the opposing probable starter**, projected
once and locked before first pitch. Measured on 2026:

| | League | Orioles |
|---|---|---|
| PAs faced by the starter | 96,401 of 168,902 (**57.1%**) | 3,150 of 5,612 (56.1%) |
| PAs per start | 21.6 average, 23 median | — |
| Games | 4,472 starts | 149 |

**Intra-game re-projection is deliberately out of scope, and including it would invalidate
the test.** Three reasons, in order of importance:

1. **It would contaminate the baseline comparison.** B1 and B2 (§4.3) are season-rate
   baselines with no count state. A projection updated to a 1-2 count would beat them
   comfortably — for reasons that have nothing to do with whether swing profile against
   arsenal carries information. The model would "win" and the PoC would have proved
   nothing.
2. **Repeated predictions within a PA are not independent observations.** Logging at 0-0,
   1-0, 1-1, 2-1 multiplies rows without multiplying information; confidence intervals
   computed on that row count are too narrow, and the significance of any improvement over
   B2 would be overstated.
3. **The question does not require it.** "Does this batter's swing profile against this
   pitcher's arsenal beat combining their season lines?" is answered entirely by the
   locked pre-game projection.

**But one thing that looks like intra-game updating is mandatory, and it is not optional:
times through the order.** Measured on 2026 starter-faced PAs:

| Times through | PAs | K% | Hit% | HR% |
|---|---|---|---|---|
| 1st | 39,669 | 24.1 | 21.1 | 3.2 |
| 2nd | 36,866 | 20.6 | 22.6 | 3.2 |
| 3rd | 19,385 | 19.4 | 22.8 | 3.3 |

**Strikeout rate falls 4.7 points from the first time through to the third — an effect
larger than the entire matchup signal the model is trying to detect** (§4.4 puts that at
low single-digit percent in log loss). A card that projects all of a batter's plate
appearances identically is wrong in a known, systematic, measurable direction, and that
error would swamp what the PoC is trying to measure.

The fix is not intra-game updating. It is a **richer pre-game projection**: project each
lineup slot's 1st, 2nd and 3rd plate appearance separately, with times-through-order as a
model dimension. TTO is knowable in advance from the batting order — it needs no in-game
information, so the projection stays fully pre-registered. **This moves
`pitcher_time_thru_order` out of phase 2 and into phase 1: it is a confound, not a
refinement.**

Two more pre-specified rules, both settled before any scoring runs:

- **When the starter leaves, score only the plate appearances actually faced against him.**
  At 57.1% of PAs league-wide this retains a clear majority, and the rule is mechanical
  rather than a judgement call made after seeing results.
- **Validate league-wide; publish Orioles-only.** The Orioles-only validation sample is
  **3,150 PAs**, very likely underpowered for a low-single-digit log-loss effect. The model
  already trains league-wide, so validating against all 96,401 starter-faced PAs is a ~30x
  larger test — and, measured, at essentially no cost. Orioles-first (§6.2) is a
  *publication* scope and a hand-inspection convenience; it must not become the *evaluation*
  scope. Phase 3 should also compute the paired per-PA log-loss standard deviation
  empirically and report a confidence interval, not a point estimate.

**The league-wide validation workload is much smaller than the cross-product**, because only
pairs that actually happened need projecting. Measured 2026:

| | Cells | Convolution | Chain solve | Peak RSS |
|---|---|---|---|---|
| Exhaustive cross-product (§5.6 stress test) | 293,181 | 16.3s | 2.1s | 3.94 GiB |
| **League-wide validation (pairs that occurred)** | **33,193** | **2.2s** | **0.33s** | **0.58 GiB** |
| Orioles slice of the same | 1,115 | — | — | — |

96,466 starter-faced PAs resolve to only 33,193 distinct batter/starter pairs, or 81,226
once split by times-through-order. That is **15% of the memory budget** and a few seconds —
so scoping to the Orioles would have saved nothing measurable while costing a 30x reduction
in statistical power. Serving is smaller still: **17.7 distinct pairs per game on average,
21 at most.**

Intra-game projection remains a legitimate phase-5 *product* feature — a live view of what
the count is doing to a plate appearance. If built, it is logged as a separate population
with its own count-aware baseline, and never pooled into the phase-3 scoring.

### 4.6 Drift

Players change within a season. Track rolling calibration by month and alert when it
degrades — this reuses the existing ntfy.sh alerting path. Component estimates should be
recency-weighted, and the weighting half-life is itself a parameter to be validated by the
scoring loop rather than assumed.

---

## 5. Constraints inherited from this pipeline

### 5.1 The coordinate change is a direct, material problem

CLAUDE.md fact #2: `plate_x`/`plate_z` moved from front-of-plate to middle-of-plate in
2026, and `sz_top`/`sz_bot` moved from stringer-set to ABS-derived. Every prior aggregate
in this project could dodge this by partitioning on `location_basis`.

**This model cannot dodge it**, because its central object is a location-keyed swing
surface. The consequence is concrete: location-conditioned components (swing decision,
arsenal location, contact quality by location) can only pool seasons after a coordinate
transform, and until that transform is built and validated they are **2026-only** —
655,675 league pitches and 22,298 Orioles batting pitches, roughly half the corpus.
Pitch-type-conditioned components without a location term can pool both seasons safely.

Two options: build and validate the transform, or accept single-season training for v1 and
widen the shrinkage priors accordingly. **Recommendation: accept 2026-only for v1.** The
transform is a research task with its own error bars, and contaminating the model's central
surface with an unvalidated coordinate mapping is worse than having half the data.

### 5.2 `events` is denormalised across the plate appearance

`stg_pitch.events` carries the PA outcome on *every* pitch of the PA, not just the last —
the 2026 season shows 180,332 rows labelled `Strikeout` across 2,229 games, which is about
five times more strikeouts than were actually thrown. Taking the last pitch per
`(game_pk, at_bat_number)` gives the true 168,771 PAs and 37,174 strikeouts (22.0%, which
matches reality).

There is no PA-grain model in the warehouse today. `fct_plate_appearance` is a phase-0
prerequisite, and it needs a `unique` test on `(game_pk, at_bat_number)` for the same
reason `stg_game` needed one.

### 5.3 `stg_pitch` cannot simply absorb more columns — measured, and solved

CLAUDE.md is explicit: `stg_pitch`'s independent `json_extract` calls make peak memory
scale with *extracts x threads*, and "if anyone ever adds columns to `stg_pitch`, this
gets worse, not better." It is actually 62 distinct JSON paths across 69 call sites today,
and this plan wants ~98 columns — so this is the single largest delivery risk in phase 0.

The options were benchmarked on burrow 2026-09-13 against a faithful copy of the real
source (1,380,938 pitch rows read from bronze, at the production 4 GB memory limit), each
variant in a fresh process, peak RSS from `VmHWM`:

| | Approach | 62 cols, 2 thr | 98 cols, 4 thr | Peak RSS @98 |
|---|---|---|---|---|
| **A** | Current — N independent `->>` extracts | **OOM at 0.9s** | **OOM at 1.4s** | — |
| **B** | List-form `json_extract(pitch, ['$.a',…])` | 19.2s | 18.7s | 3.33 GiB |
| **C** | `from_json(pitch, '<declared schema>')` | 11.3s | 12.7s | 3.17 GiB |
| **D** | Type once in ODS; `stg_pitch` is a pure projection | 1.4s | **1.6s** | **1.87 GiB** |

All three alternatives were verified byte-identical to the current approach — 81,515 rows
x 62 columns, two-way `EXCEPT ALL` in both directions, zero difference. That is the same
equivalence method already used to validate the ODS incremental splice.

**Option A reproduces the documented failure exactly**: OOM at 4 GB on *two* threads, in
under a second, which is why the DI ops are pinned to `MLB_DUCKDB_THREADS=1` today. It
does not survive contact with this plan's column count.

**Recommendation: option D.** Parse the pitch object once, in ODS, into typed columns;
`stg_pitch` then does no JSON work at all and becomes a cheap rename/cast projection.

- **It is ~8x faster than the next best option and ~165x faster than today's measured
  1-thread full refresh** (1.6s against the documented 264s).
- **It removes the `MLB_DUCKDB_THREADS=1` special-casing** in both DI build ops, and with
  it the deploy-time failure loop CLAUDE.md describes (a view-to-table transition forcing a
  full rebuild that then OOMs, leaving the view in place so the next tick repeats it).
- **It fixes the cost for every consumer, not just `stg_pitch`.** The parse happens once
  per ODS build rather than once per model that reads the blob.
- **Adding columns becomes nearly free** — which is the actual question this plan needs
  answered. Under A, cost scales with *columns x threads* and falls off a cliff. Under D,
  `stg_pitch` grows linearly from a 1.6s base.

Note that the ~3.2 GiB that B and C still consume is mostly *output materialisation*, not
parsing: D produces the identical 98-column output in 1.87 GiB. So B and C carry roughly
1.3 GiB of parse working set on every single rebuild. D pays it once, in ODS, at 23.7s and
2.32 GiB peak for all 98 columns.

**Build it as a real table with no JSON blob retained.** Verified end to end, reading the
4,709 bronze partitions and writing typed columns in a single pass, at the production 4 GB
limit on 4 threads:

| | Measured |
|---|---|
| Columns | 108 typed (the 62 in use today, plus every field this plan needs) |
| Rows | 1,379,137 |
| Build time | **106.6s** — *less* than the 117s the current blob-only ODS build takes |
| Peak RSS | **1.28 GiB** (against a 4 GB limit; the current design OOMs here) |
| On disk | **0.39 GB**, against 1.57 GB for the JSON-blob table it replaces |

So the warehouse gets roughly **1.2 GB smaller** while gaining 46 columns. End to end:
today's ODS 117s + `stg_pitch` 264s ≈ 381s becomes 106.6s + ~1.6s ≈ 108s — **~3.5x faster,
at a quarter of the storage, with no JSON left anywhere downstream.**

**The real risk in D is schema drift.** A declared schema silently drops keys it does not
name, where today's opaque blob preserves everything and lets `stg_pitch` choose later.
Measured across the full corpus: **117 distinct keys have been seen, but only 98 appear in
any single game, and only 25 appear on every pitch.** A schema pinned from one game's
sample — exactly how it would naturally be written — would silently lose 19 keys, including
`is_last_pitch` and an `abs_challenge` distinct from `is_abs_challenge`. Two mitigations,
both cheap and both required:

1. **Pin the schema from a corpus-wide `json_keys` census, never from a sample**, and
   re-run that census as a test so a new key fails the build loudly. It runs in seconds
   over 1.38M rows, and turns silent drift on an undocumented endpoint into the same
   fail-closed posture the publication path already uses.
2. **Recover missed fields from bronze, not from a retained blob column.** An earlier
   draft of this plan proposed keeping the raw `pitch` blob alongside the typed columns as
   a safety net. That is the wrong trade: it re-introduces the 1.57 GB this change exists
   to remove, to duplicate something bronze already holds durably. Bronze is the raw copy
   by design — see §5.5 — and re-parsing it costs ~107s, not an API re-pull.

D does not reintroduce the bug that made the blob opaque in the first place. That bug was
`boxscore.teams.{home,away}.players` — a map keyed by dynamic per-game player IDs. The
pitch objects themselves have a fixed key set, so declaring their schema is *pinning*, not
inferring, and it strengthens rather than weakens the invariant the ODS incremental path
depends on (nothing inferred from the files, so a 15-partition read cannot produce a
different shape than a 4,668-partition one).

### 5.4 Hardware is not the constraint — measured

The obvious reading of §5.3 is that burrow needs more machine. It does not, and the
upgrade most people would reach for first is measurably useless here. Measured 2026-09-13:

| Resource | Actual | Does buying more help? |
|---|---|---|
| Disk | Hitachi HDS72101 — a **7200rpm spinning disk**, ~2010 vintage, 194 MB/s sequential | **No.** Bronze is 1.9 GB against 15.9 GB of RAM, so it lives in page cache. A raw read of all 4,709 bronze files, warm, is **0.55s**. An SSD buys back essentially nothing on a warm cache |
| RAM | 15.9 GB total, **14 GB available**, 1.8 GB in use | **No.** The OOM was never physical exhaustion — it is a self-imposed 4 GB DuckDB limit that exists to protect the other services and stay under the container cap. After §5.3 option D, peak is 1.28 GiB |
| CPU | Intel i7-2600K, **launched Q1 2011**, 4c/8t, no AVX2 | **This is the real ceiling** — gzip decompression of the corpus alone is 54.5s of single-threaded user CPU, and DuckDB's vectorised execution wants AVX2 that Sandy Bridge does not have. But that is a new machine, not an upgrade, and after option D the heaviest transform is 1.6s |

**Verdict: hardware would have papered over a design that decompressed and re-parsed the
same document 62 times.** The fix is free, in software, and leaves the box with headroom.

The one change that *would* help, and it is also software: **bronze is gzipped, and zstd is
strictly better for this data.** Measured on 200 real bronze files — and the bronze gzip is
already at level 9, so this is not a level-mismatch artifact:

| Encoding | Size | vs gzip | Decompress |
|---|---|---|---|
| Raw JSON | 569.8 MB | — | — |
| gzip -9 (as ingested) | 82.8 MB | — | 4.77s |
| **zstd -3** | **34.8 MB** | **2.4x smaller** | **0.77s — 6.2x faster** |
| zstd -10 | 26.9 MB | 3.1x smaller | — |

These documents are pathologically repetitive (the same ~108 keys, ~300 times per file),
and DEFLATE's 32 KB window cannot exploit redundancy at that range while zstd's can.
DuckDB reads `.zst` natively, so this is a re-compression migration and a one-word change
in the bronze writer, nothing more. It takes bronze from 1.9 GB to ~0.8 GB — which matters
mostly for the deeper backfill §5.1 wants, where CLAUDE.md's ~7 GB gzipped estimate for
league-wide 2015–2026 becomes ~2.9 GB.

### 5.5 Bronze stays — the redundant copy is the JSON blob, not bronze

The natural instinct on seeing 4,709 bronze files plus an ODS table is that the same data
is stored twice and one copy should go. That is correct, and **the copy to drop is the ODS
JSON blob, which is exactly what option D does** — 1.57 GB of JSON text inside the
warehouse, duplicating bronze, replaced by a 0.39 GB typed table.

Deleting *bronze* after load is the version of that instinct to resist:

- **It is the only non-re-derivable artifact in the system.** CLAUDE.md states the
  invariant directly: "bronze is the only thing worth backing up; everything else is
  re-derivable." Reverse that and the ODS table becomes the sole copy.
- **Re-pulling costs ~78 minutes minimum** — 4,709 games at the 1 req/sec politeness
  interval in `config.py` — and only if `/gf` still serves those games. It is an
  undocumented internal endpoint with no stability guarantee.
- **The declared-schema risk in §5.3 makes bronze load-bearing.** 117 distinct keys exist
  corpus-wide and only 98 appear in any one game. When a field turns out to be needed that
  the schema did not declare, bronze is what makes that a re-parse instead of a re-download.
- **Statcast restates "final" data for days** (CLAUDE.md fact #4). Bronze is what lets a
  restatement be diffed rather than merely overwritten.
- **The space argument does not hold.** Bronze is 1.9 GB against 51 GB free — 3.7% of free
  space. Under zstd it is ~0.8 GB. There is nothing to reclaim.

On the file count specifically: one file per `game_pk` is deliberate, and the 0.55s warm
read shows it costs nothing. It would matter on a cold cache, where 4,709 seeks on a
spinning disk are not free — but bronze fits in page cache and stays there. Consolidating
into larger files would trade that non-problem for a real one: fact #4's 7-day restatement
window rewrites individual games, so per-game files rewrite ~400 KB while per-month files
would rewrite ~100 MB for the same correction.

### 5.6 Compute architecture — prototyped, and it fits

The matchup workload is a different *shape* of computation from anything this pipeline does
today: not a big scan feeding an aggregate, but a convolution of two distributions followed
by a per-matchup state-machine solve. The obvious worry is that it drags in a Python
modelling runtime — and there is none to drag in. Verified 2026-09-13: **numpy, scipy,
pandas, sklearn and statsmodels are absent from both the bare-host `.venv` and the Dagster
container.** The pipeline is pure SQL, and the stated property "the transformation path is
deterministic" depends on it staying that way.

**It can stay that way.** The key structural fact is that the count graph is a *DAG*, not a
general Markov chain: balls and strikes only ever increase, so the twelve non-absorbing
states topologically order by `balls + strikes` and solve in a single twelve-step forward
pass. The only cycle is the two-strike foul self-loop, and that has a closed form —
renormalise the other transitions by `1/(1 - p_foul)` at `strikes = 2`. **No iteration, no
matrix solve, no linear-algebra library.** In dbt this is a Jinja loop over twelve states.

A full prototype was built and run against the live warehouse — component models with
empirical-Bayes shrinkage, the arsenal-by-swing-profile convolution, and the chain solve,
all in SQL:

| Stage | Time | Scale |
|---|---|---|
| Component models (swing profile, arsenal, contact, BIP outcome) | 0.5s | 655,675 pitches |
| Convolution → per-pitch outcome distribution per (batter, pitcher, count) | 16.3s | 3,518,172 rows |
| Count-chain solve → six PA outcome probabilities | **2.1s** | 293,181 matchups |
| **Total** | **~19s** | 483 qualified batters × 607 qualified pitchers |

Peak RSS 3.94 GiB. Probabilities sum to exactly 1.0 across all 293,181 matchups, and the
projected league-average outcome mix reproduces the observed 2026 season:

| | K | BB | GB | AIR | HIT | HR |
|---|---|---|---|---|---|---|
| Projected | 23.8 | 9.0 | 21.2 | 24.5 | 18.4 | 3.0 |
| Actual 2026 | 22.0 | 8.7 | 20.6 | 24.2 | 18.6 | 3.0 |

That is the phase-2 gate, met by a prototype. K runs ~1.8pp high, most likely the
unmodelled hit-by-pitch/other residual plus the foul self-loop approximation — a real
calibration item for phase 1, not a structural problem.

**The one structural rule this surfaced, and it is the important finding.** Component
tables must be materialised **dense over their full cell grid**, with unobserved cells
carrying the prior — never built from observed rows alone. Shrinkage of the form
`(n + prior*k)/(total + k)` only normalises when every cell of the group is present; build
it from observed rows and the probabilities silently stop summing to one.

This failed *quietly* in the prototype, twice. The first run produced a 9.8% strikeout rate
and the second 14.3%, against an actual 22.0% — plausible-looking numbers, no error, no
warning, mass draining out through arsenal cells a pitcher had simply never thrown. Only an
explicit sum-to-one assertion caught it, and the diagnostic showed arsenal mixes ranging
from 0.0096 to 1.0. So:

- Every component model cross-joins its full grid and coalesces to the prior.
- `sum(p) = 1` per group is a **first-class dbt test on every component**, not a debugging
  step. This is the same fail-closed posture the rest of the pipeline already takes, applied
  to the one failure mode that produces publishable-looking nonsense.

**Performance implications, honestly split:**

- **Serving is a non-issue.** A pregame card is 9 batters against one probable starter —
  milliseconds off tables that are already built. The existing 2-minute Dagster tick is
  ample, and no new infrastructure is needed.
- **Backtesting does not stress the box either, once scoped correctly.** The 3.94 GiB
  figure above is the *exhaustive* cross-product — every qualified batter against every
  qualified pitcher — which is a stress test, not a workload anyone needs. The actual
  phase-3 backtest only projects pairs that really occurred: 33,193 of them, measured at
  2.2s and **0.58 GiB** (§4.5). An earlier draft of this plan recommended chunking the
  backtest by batter cohort on the strength of the 3.94 GiB number; that is unnecessary.
  What remains true: if anyone ever does want the exhaustive cross-product, it sits right
  against the 4 GB cap, and the answer then is to chunk it — never to raise the memory
  limit, which is what pushes DuckDB past the container cap into kernel OOM territory.

The convolution is the expensive step and scales as *batters × pitchers × cells × counts*.
Orioles-scoped it is ~28 batters rather than 483 — roughly a seventeenth of the work above.

### 5.7 Other inherited traps

Doubleheaders share a date with distinct `game_pk`; spring training must be filtered by
`game_type`; Savant's CSV search truncates at 25,000 rows and is not to be used;
pitch-timer pseudo-pitches carry a null `pitch_number` and are already excluded upstream;
`dim_win_expectancy` is a full rebuild and is excluded from the in-window tick, and any
new full-aggregate model in this design must follow the same pattern.

---

## 6. Delivery plan

| Phase | Deliverable | Gate |
|---|---|---|
| **0. Foundation** ⚠️ partial | Type the pitch object once in ODS (§5.3 option D), keeping the raw blob + a key-census drift test; `stg_pitch` becomes a pure projection; new fields (`plateTime`, TTO, `homeRunBallparks`, `is_bip_out`, release/trajectory, `venue_id`); `fct_plate_appearance` at PA grain; `dim_park`; StatsAPI probables+lineups ingest | `stg_pitch` output byte-identical to today via two-way `EXCEPT ALL`; full refresh runs on 4 threads inside 4 GB; `MLB_DUCKDB_THREADS=1` special-casing removed; PA counts reconcile to StatsAPI |
| **1. Components** ✅ | `agg_batter_swing_profile`, `agg_pitcher_arsenal`, `agg_contact_quality`, `dim_bip_outcome` — all empirical-Bayes shrunk, all carrying effective sample size, all **dense over their full cell grid** (§5.6), arsenal carrying **times-through-order** (§4.5) | `sum(p)=1` per group passes on every component; each beats its own league prior out-of-sample |
| **2. Composition** ✅ | Count-state chain as a 12-step DAG forward pass in SQL (§5.6, prototyped); `fct_matchup_projection` — six outcome probabilities per (batter, pitcher, state) | Probabilities sum to 1; projected league-wide PA outcome mix reproduces observed mix within tolerance — **both met by the §5.6 prototype** |
| **3. Feedback loop** | `fct_matchup_prediction` (append-only, pre-registered), `agg_model_calibration`, B0/B1/B2 baselines, reliability curves. **Validated league-wide (96,401 starter-faced PAs), not Orioles-only (3,150)** — §4.5 | **Beats B2 on log loss out-of-sample with a reported confidence interval, or the finding is published as a negative result** |
| **4. Serving** | Pregame card generation off probables+lineups on the existing 2-min tick, one projection per lineup slot per time-through-order; Astro pages. **No intra-game re-projection** (§4.5) | Fail-closed on thin evidence — show "insufficient sample", never a fabricated number |
| **5. Enhancements** | Tunnelling and release similarity from trajectory fields; sequencing; sprint speed for the infield-hit split; 2025 coordinate transform; live intra-game projection **scored as a separate population** (§4.5) | Each validated through the phase-3 loop before shipping |

Phase 3 is the gate for the whole product, not a later refinement. Build it before phase 4,
and do not publish projections that have not been scored.

### What was actually built, 2026-09-13

Phases 1 and 2 landed as specified. Phase 0 landed **partially, and deliberately so**:

- **Built:** `fct_plate_appearance` at PA grain, with `times_through_order` and
  `is_vs_starter`, reconciling to 168,992 regular-season plate appearances and 22.07%
  strikeouts for 2026.
- **Not built, and not needed for this:** the §5.3 ODS retyping. That work exists to let
  `stg_pitch` absorb more columns, and nothing delivered here adds any —
  times-through-order is derived from the plate-appearance sequence rather than read from
  Savant's `pitcher_time_thru_order`. It remains worth doing on its own merits (264s → ~2s
  on the DI full refresh, and it removes the `MLB_DUCKDB_THREADS=1` special-casing), just
  not as a prerequisite.
- **Not built:** `dim_park`, the new source fields, and the StatsAPI probables/lineups
  ingest. Without probables there is no pregame card, so the projection covers
  batter/starter pairs that actually occurred — which is the phase-3 backtest population
  anyway. Adding probables is what turns this from a retrospective explorer into the
  pregame product §4.5 describes.

Two component models are named differently from this table: the contact side split into
`agg_batter_contact` and `agg_pitcher_contact` rather than a single `agg_contact_quality`,
and the batted-ball surface lives inside those two rather than in a standalone
`dim_bip_outcome`. The pitcher half was not in the original design at all and turned out to
be necessary — without it a pitcher influenced the matchup only through which cell he threw
to, and pitcher-level projected-vs-actual strikeout correlation was 0.09.

Phase 2's gate is met, PA-weighted against the plate appearances that actually occurred
(93,256 of 96,537 starter-faced PAs covered):

| | K | BB | GB | AIR | HIT | HR |
|---|---|---|---|---|---|---|
| Projected | 21.24 | 8.36 | 22.30 | 24.82 | 19.03 | 3.16 |
| Actual 2026 | 21.71 | 8.29 | 21.92 | 24.62 | 18.88 | 3.24 |

The times-through-order decline is reproduced too (23.2 / 20.2 / 19.2 projected against
24.0 / 20.5 / 19.5 actual). Note this is PA-weighted; §5.6's prototype figure of a 1.8pp
strikeout overshoot was an unweighted mean over matchup rows, which overweights thin,
heavily-shrunk pairs.

**The headline limitation is dispersion, not calibration.** The model ranks players well
(projected vs actual strikeout rate correlates 0.86 across batters, 0.88 across pitchers)
but its spread is roughly 2.3x too narrow — the slope of actual on projected is 2.37 and
2.28. That is the unfitted shrinkage constants of open question 3, and fixing it is phase-3
work because it has to be done out-of-sample.

### 6.1 What gets materialised, and where it runs

**Nothing here moves away from DuckDB tables, dbt, or Dagster.** The count-state DAG is the
internal structure of one model's SQL — a Jinja loop over twelve states inside a single dbt
model — not a new execution engine and not a replacement for dbt's model DAG. Every object
below is an ordinary DuckDB table in the `lake` schema, built by dbt, scheduled by Dagster,
exactly like `fct_called_pitch` and `dim_win_expectancy` are today.

| Object | Materialisation | Rebuilt |
|---|---|---|
| `agg_batter_swing_profile`, `agg_pitcher_arsenal`, `agg_contact_quality`, `dim_bip_outcome` | table, **dense over the full cell grid** (§5.6) | nightly, full refresh |
| `fct_matchup_projection` | table, scoped to scheduled matchups | in-window tick |
| `fct_matchup_prediction` | table, **append-only, never rewritten** | in-window tick |
| `agg_model_calibration` | table | nightly |

Three consequences worth being explicit about:

- **Components follow `dim_win_expectancy`'s existing pattern**: they are full-aggregate
  models that cannot go incremental without a rewrite, so they are excluded from the
  in-window tick and refreshed nightly. Rebuilding a component mid-game while grading that
  game's plate appearances against it is the same genuinely-wrong combination CLAUDE.md
  already documents for win expectancy.
- **Projections are scoped by the schedule, not computed exhaustively.** The full league
  cross-product is affordable to materialise (293,181 matchups in ~19s, §5.6), but serving
  needs only what is actually being played — 9 batters against a probable starter per game.
  The full cross-product stays a phase-3 backtest artifact, chunked by batter cohort.
- **`fct_matchup_prediction` is the one table that breaks the pipeline's usual rules**, and
  deliberately so: not `delete+insert`, not `CREATE OR REPLACE`, and not re-derivable from
  bronze (§4.1). It is the only object in this design that joins bronze as something that
  must actually be backed up.

### 6.2 Orioles-first scoping

Train league-wide, publish Orioles-only. The 2026 Orioles are 28 batters and 31 pitchers;
a full game card is 9 batters against one probable starter plus likely relievers, which is
a small enough surface to inspect by hand every day during validation. That manual
inspection is worth doing — the component models will have obvious failure modes early,
and 9 cards a day is a reviewable quantity.

---

## 7. Open questions

**Settled since the first draft** — kept here because the reasoning matters, not because
the questions are live:

- ~~*Analytic solve or Monte Carlo?*~~ **Neither is needed.** The count graph is a DAG, so
  it solves in a twelve-step forward pass with no iteration and no solver (§3.2, §5.6).
- ~~*Is a foul ball a self-transition or a modelled state?*~~ **Self-transition, handled
  analytically** — renormalise the other transitions by `1/(1 - p_foul)` at two strikes.
  The prototype does this and reproduces the league outcome mix, though its strikeout rate
  runs ~1.8pp high, so the approximation still needs a calibration check in phase 1 rather
  than being assumed correct.

**Still open:**

1. **Relievers.** A pregame card can only project the starter. Does the product project
   likely relievers by leverage and recent usage, or stop at the starter? Recommendation:
   starter only for v1, since bullpen-usage modelling is a separate project.
2. **Recency half-life** for component estimates — a parameter to be fit through the
   phase-3 loop, not assumed.
3. **Shrinkage strengths.** The prototype used fixed constants (k=150 batter, k=200
   pitcher) chosen to make it run, not to be right. These are phase-1 parameters and must
   be fit through the phase-3 loop like the half-life.
4. **Publication.** Phase 4 of the main build (R2/Pages) is still blocked on Cloudflare
   credentials, so this ships locally until that clears. No new blocker, but the same one.


---

## 7. The card's zone picture and written read (2026-09-18)

Phases 0-3 built a projection. This phase built a way to LOOK at a matchup, which turned
out to need data the projection deliberately throws away.

### 7.1 Why the projection's cells cannot draw

The convolution partitions the plate into three zone regions (IN / SH / CH) crossed with
three pitch groups. That grain is right for its job - section 2.3 argues it, and it is what
keeps a cell two orders of magnitude larger than a head-to-head sample. It is also
undrawable. "He covers the top of the zone and chases down and away" is invisible at three
regions, and a sinker and a cutter are one FB cell to the model and two different problems
to a hitter.

So the picture gets its own pair of models on its own grid, and the hard rule is that the
two grains never meet: `agg_batter_zone_cell` and `agg_pitcher_zone_shape` are read only by
`livecards/`, never by `fct_matchup_projection`. Joining a 13-cell surface to a 3-cell
component is precisely the silent mismatch `macros/matchup.sql` was written to prevent.

### 7.2 Single-season, and why this one differs from section 5.1

The components pool 2025+2026 (section 5.1's bet: double the evidence, tested rather than
asserted). The picture does not, and the reasoning inverts cleanly. Pooling is tolerable
for a three-region partition because the ABS coordinate shift is a few inches against
regions nearly three feet wide. A display cell is 6.6 inches across, so the same shift is
a whole cell of error. Vertical normalisation against each batter's own `sz_bot`/`sz_top`
absorbs the zone-height change; nothing absorbs the horizontal one.

### 7.3 Thin cells, and refusing to draw

| | |
|---|---|
| Median 2026 batter | 847 tracked pitches |
| Median per cell | ~91 pitches, ~53 swings |
| Ring share of all pitches | 57% (DN 24.9%, UP 15.7%, XL 8.3%, XR 8.2%) |
| In-zone cells | 3.6-6.3% of pitches each - the thin ones |

A raw whiff rate on 53 swings carries roughly +-6pp of noise, which on a colour ramp is the
difference between "cannot touch this" and "average". Two defences, both needed:
shrinkage toward the league rate for the same cell, and a hard floor
(`matchup_zone_min_cell_swings` = 20) below which the cell is drawn hatched rather than
shaded. Shrinkage alone returns a number that looks like a measurement however thin the
evidence; the floor is what stops a 12-swing cell being painted at all.

`matchup_zone_display_shrinkage_k` is 40 and is **not fitted**. The projection's k was
fitted against held-out log loss; this surface is never scored against anything, so there
is no loss to minimise and calling the number fitted would be a lie. It is a drawing
parameter chosen so a median cell carries a little over half weight against the league.

### 7.4 The measurement that nearly went out backwards

`plate_x` is recorded in the catcher's frame and `pfx_x` in the pitcher's. They carry
opposite signs for the same physical direction and nothing in the payload says so. Drawn
un-flipped, every pitch on every card breaks the wrong way and the picture stays entirely
plausible - a sinker's run and a slider's sweep simply trade places, with no error, no
null, and nothing a range test would catch.

Established empirically: a hit-by-pitch sits at `plate_x` -1.92 for a RHB and +2.01 for a
LHB, so negative x is the third-base side; a RHP's fastball reads `pfx_x` +0.855 while his
arm side IS that third-base side. Cross-checked on a RHP's sweeper (-1.126, glove side) and
changeup (-1.323, hardest arm-side run). Written up as CLAUDE.md fact #21, flipped once in
`agg_pitcher_zone_shape.break_norm_x` whose name states its frame, and guarded by
`assert_matchup_zone_break_frame` so that "correcting" the flip fails loudly.

### 7.5 The written read, and its numeric guard

Two short paragraphs - what to watch from the hitter, what to watch from the arm - written
by a language model from the card's own numbers, with derived prose generated first and
used whenever the model's output is absent, slow, wrongly shaped, or cites a number it was
not given. The commentary can never block a card.

The guard matters more than the generation. On a card made entirely of measured quantities,
a fluent sentence containing a statistic nobody measured is indistinguishable to the reader
from the numbers beside it, and a small open-weight model will occasionally produce one. So
every standalone number is checked against the payload with a relative tolerance, and text
carrying an unrecognised one is discarded wholesale rather than patched.

This keeps "the transformation path is deterministic - no LLM, no agent, no network calls in
dbt" intact and true. The model touches prose only, downstream of every number, in a process
that already holds no warehouse connection. Nothing it writes can reach a table.
