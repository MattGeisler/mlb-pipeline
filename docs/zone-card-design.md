# The Zone card — design specification

The 16:9 matchup card, for posting. Implemented in
`src/mlb_pipeline/livecards/widecard.py` with the zone drawing in
`zoneplot.py`; this document is the design it implements and the reasoning
behind the parts that look arbitrary. Approved 2026-09-20 from a review of three
directions (the other two are recorded in §9).

---

## 1. What it is for, and what it is not

**For:** one image that lands a matchup on a reader who is scrolling and will not
stop. Posted to Twitter, where a single image is cropped to 16:9 in the timeline.

**Not for:** the ntfy push. That keeps the tall five-section card
(`render.build_html`), because a reader who has already opened a notification
*will* scroll, and the detail rewards them. The two formats coexist deliberately;
neither replaces the other.

The constraint that produced this design: the tall card renders 928×2576, roughly
1:2.8. Cropped to 16:9 a scrolling reader sees the status bar and the two names,
and everything that took the work sits below the fold behind a tap. Authoring at
16:9 crops to nothing — and costs about **a fifth** of the vertical space the tall
layout spends. Every decision below is that subtraction.

---

## 2. Canvas

| | |
|---|---|
| Authored size | **1600 × 900** CSS px (16:9) |
| Rendered | 2400 × 1350 px, scale factor 1.50 |
| Bitmap | 13.0 MB — inside the measured ~14 MB screenshot cliff |
| Trim | **Never.** `to_png(..., trim=False)` |

The scale factor is *derived*, not pinned: `render.screenshot_scale()` solves for
the sharpest factor that stays under `MAX_SCREENSHOT_BYTES`. Pinning 2 is what
broke the five-section card — at 15.0 MB Chromium's compositor rejects the frame,
the GPU process dies with `exit_code=9`, and Chromium **exits 0 having written no
file**. Do not pin it.

`trim=False` matters as much. `to_png` crops dead space off the bottom, which is
correct when a card's height is whatever its content came to and wrong here:
trimming a 16:9 card is how it gets cropped *again* by the timeline whose shape it
exists to satisfy.

---

## 3. Layout

```
┌──────────────────────────────────────────────────────────────┐
│ status bar — state left, "Matchup Scorecard" right    (55px) │
├───────────────────────┬──────────────────────────────────────┤
│                       │  At the plate                        │
│                       │  NAME             season · tonight   │
│   zone picture        │  On the mound                        │
│   580 × 662           │  NAME             season · tonight   │
│                       │  ───────────────────────────────     │
│                       │  HR / K / reaches base  (vs his own) │
│                       │  one sentence of read                │
│   ramp legend         │  three pitches                       │
│                       │  outcome strip + legend              │
└───────────────────────┴──────────────────────────────────────┘
```

- Grid `584px | 40px gap | 1fr`, page padding 48px. Right column = **880px**.
- Left column is `flex`-filled by the zone; right column is
  `justify-content: space-between`.

**Sizes in the right column are measured against the longest realistic name, not
chosen.** "Shane Drohan" at 52px is ~345px and the season line at 19px mono is
~500px, which fits 880px with 35px to spare. Three layout failures came from
guessing here instead:

1. the SVG drew at its native 290×331 and sat like a stamp in the corner of the
   column — the `viewBox` scales, so it needs an explicit width;
2. `space-between` across four blocks and 900px of slack left the read floating in
   dead centre;
3. widening the zone column to 644px starved the right one, wrapped **both** names
   onto two lines and pushed the outcome strip clean out of the frame.

A scaled HTML mock hid all three. Anything reviewed at 35% will hide them again —
check a full-size render.

---

## 4. Palette

Inherited from the tall card so one class means one colour across both formats.

**Ground and ink**

| Token | Hex |
|---|---|
| card | `#fffffe` |
| ink | `#16212b` |
| ink-2 | `#3d4d5c` |
| muted | `#77868f` |
| rule | `#cfd9df` |
| rule-soft | `#e4eaee` |
| graph-paper grid | `#dde5ea` at 62px |

**Outcome classes** — categorical, fixed order, never cycled:

`K #c0442a` · `GB #00918a` · `AIR #c2891a` · `BB #3d6db8` · `HIT #4f9a3c` ·
`HR #b23a7a`

Validated: all six pass the lightness band, chroma floor, CVD separation (worst
adjacent pair ΔE 12.5 deutan) and normal-vision floor. **One actionable warning:**
`AIR #c2891a` sits at 2.97:1 against this ground, below the 3:1 floor — so the
strip carries **direct labels and a full legend**. Identity is never colour alone
here, and that is not a style choice.

**Pitch groups**

`FB #3b5bbf` · `BRK #a3237e` · `OFF #b8690f`

Re-stepped this pass. The fastball was near-ink `#1a2733`, which fails two checks:
chroma 0.029 (reads as grey, not a hue) and lightness 0.267, outside the 0.43–0.77
categorical band. Near-ink had been chosen so the line survived a blue cell — but
the white casing under every trail already does that, so the compromise bought
nothing. Indigo passes clean with the widest CVD margin of the blues tried
(11.9 protan, against `#2f6fb3`'s 9.0).

**Diverging surface** — `#2f6fb3` (cool) → card paper → `#c0442a` (warm), with a
true neutral midpoint. Never a rainbow, never a hue at the midpoint.

---

## 5. Typography

Two faces, both already the product's voice:

- **Archivo** — 800 for names and figures, 600/400 for prose. Names 52px,
  read 24px.
- **IBM Plex Mono** — every number, label and legend. 600/700. Season line 19px,
  tonight 17px, figures 46px, labels 16–17px with `.10–.15em` tracking, uppercase.

`font-variant-numeric: tabular-nums` everywhere digits align. Fonts are **embedded
as base64 woff2** in `$MLB_CARDS_ROOT/fonts.css` — the renderer runs with
`--network none`, so a `<link>` to Google Fonts would silently fall back to a
system face at exactly the moment nobody is watching.

---

## 6. The zone picture

The distinctive asset, and the reason this direction was chosen: it is the only
thing on the card nobody else on baseball Twitter is posting.

**Coordinates.** Normalised, and the two axes are in *different* units: x in zone
half-widths (0.83 ft each — CLAUDE.md fact #3's plate half-width plus ball radius)
and z as a fraction of the batter's own zone height (1.5923 ft, measured over all
674,633 tracked 2026 pitches, sd 0.052). Drawn at **83.2 px per foot on both
axes** after converting out of each unit, so a foot of horizontal break is the same
length as a foot of vertical break. One pixels-per-unit scale for both would squash
the vertical by 1.92 and render every trajectory at the wrong angle.

Box 290.2 × 331.2 in those units, displayed at 580 × 662. View spans x ∈ [−2.1,
2.1], z ∈ [−0.75, 1.75].

**The surface.** Thirteen cells: the 3×3 in-zone grid plus a four-band ring (UP and
DN full-width, XL and XR spanning only the zone's vertical extent — a drawable
frame rather than four overlapping rectangles).

- shaded by **deviation from the league's rate in that same cell**, not absolute
  rate. Absolute rate paints nearly the same picture for every hitter alive, so it
  says nothing about the man at the plate.
- ramp caps at **±10pp**; opacity reaches 0.80 warm / 0.70 cool. **No opacity
  floor** — a cell on the league rate is the card's own paper, not a deliberate
  pale tint.
- **no per-cell border.** A 2px gap does the separating, corners `rx 2.5`.
- in-zone cells print the hitter's own whiff rate; cells under 20 swings are drawn
  hatched as "no read" rather than shaded with noise.
- a green dot marks a cell where his contact is worth ≥ .030 more xBA than league.
  **In-zone only** — on a full-width band the dot lands in a far corner, detached
  from anything it describes.

**Why it is not blurred.** It was, briefly. Reviewed as "very sterile", the cause
was the hairline rule around every cell, not the crispness — and blurring the field
destroyed the thing it was meant to present. The cells *are* the data, and on a
hitter with two extreme bands the bleed washed the cool middle out entirely.

**Home plate**, in perspective, point away, front edge nearest, drawn in the band
below the zone where low pitches land. The one unmistakably baseball element the
picture lacked, and it orients the reader instantly as standing behind the hitter.

**The pitch trails.** Five drawn, three named. Each is a quadratic Bézier, which is
the physics rather than a curve chosen by eye: deflection from the no-spin line
grows as the **square** of flight time, and `pfx_x`/`pfx_z` are exactly that
deflection at the plate.

Foreshortened along the approach axis only — split the break into the component
along the flight and the component across it, compress the approach, keep the
perpendicular. Two earlier attempts are worth knowing about:

- drawing the **true** catcher's-view parabola is correct and useless: release sits
  ~3.5 normalised units out against a break of about 1, so five pitches render as
  five long steep near-parallel lines. A real pitch does look almost straight from
  behind the plate; the curve everyone pictures is a centre-field camera's.
- compressing the run-up to the break's own length made the hook obvious and
  introduced a lie — the squared term overtakes a short approach whenever the break
  opposes it, so the path reversed into a fish-hook, every time, on riding
  fastballs.

The bend is then **exaggerated ×2.6, capped**, because the sag of this curve from
its own chord is a *quarter* of the deflection: drawn true, the median pitch bows
about 8px and reads as a straight line. The perpendicular part of the break splits
sharply by pitch type — a sweeper's can be the whole break (up to 1.80 units) while
a four-seamer's is a hundredth of it, its ride fighting the descent rather than
turning the path. So a four-seamer still draws nearly straight, correctly.

Each trail has a **white casing** beneath it (a line must read over both ends of
the ramp), fades in from the tail via a per-arc gradient, and ends in a **ball**
sized by usage carrying the pitch's index. Balls are **spread** when two pitches
arrive at the same spot — without it the lower one vanishes, which is how Drohan's
curveball disappeared under his slider. The trail still ends at the true location;
only the label moves.

**Release** is approximated per handedness — RHP `x0 −1.707 ft, z0 5.619`;
LHP `+1.879, 5.651` (measured league-wide, 2026). Per-pitcher release is in the
payload but is not extracted, because adding `stg_pitch` columns worsens its
documented JSON-reparse memory problem. Note `x0` is in **`plate_x`'s frame**,
unlike `pfx_x` — see CLAUDE.md fact #21.

---

## 7. The right column

**Both stat lines sit beside each name**, which was an explicit requirement:

- season rates with the denominator behind them — `bats right · 24.4% K · 10.9% BB
  · 5.7% HR · 668 PA`
- tonight's line beneath it in the same column, labelled `TONIGHT`, so the settled
  figure and the live one can never be confused.

The hand rides in the season line rather than the role label above the name: as
"At the plate · bats right" it wrapped and shoved the rest of the column out of the
frame.

**Three figures**, each against the hitter's own season rate, because a projection
with nothing to compare against is a number without a claim: home run (in the HR
colour, since it is usually the card's most extreme figure), strikeout, reaches
base.

**One sentence of read**, at most one comma, derived in Python and rewritten by a
local model. A card whose read came from the derived path is tagged `derived`.

**The outcome strip** — the whole projected distribution, labelled on the three
widest segments plus a full legend.

---

## 8. What it drops, and why that is the design

| Dropped | Because |
|---|---|
| Per-outcome deviation rows | six rows of ±figures is a table, and a table is not a post |
| Provenance tiles | pitches tracked and head-to-head count belong to a reader who has stopped |
| The pitcher's written read | one sentence, not two; the batter's is the one with a subject |
| Two of the five pitches | five arcs are drawn, three are named — the picture carries the rest |
| Tonight's full box line | condensed to one line per player |

---

## 9. The two directions not taken

- **A — The Call.** One enormous number: the most unusual outcome, sized to read at
  thumbnail scale, with the strip beneath it. Travels furthest, and says something
  any account could say.
- **C — The Duel.** Batter left, pitcher right, split by a rule, with the zone
  reduced to a nine-cell glyph. Symmetry cost it the picture.

Both are preserved in the review artifact alongside the approved direction.

---

## 10. Rendering it

```bash
mlb-ingest cards post <game_pk> --batter <id> --pitcher <id> --tto 1
```

On demand, not once per plate appearance: a night has seventy-odd at-bats and
nobody posts seventy-odd images. `--send` pushes it over ntfy; `--bat-today` and
`--pit-today` override the live lines.

Renders inside a throwaway `zenika/alpine-chrome` container, because burrow is
headless and has no Chromium system libraries. The commentary endpoint is
`MLB_CARDS_COMMENT_URL`; unset it and every card carries derived prose, which is a
complete card.
