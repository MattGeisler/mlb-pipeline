// Shared rendering helpers for the team/umpire leaderboard pages. Both pages
// fetch a different gold table but share the same accuracy-rate and
// win-expectancy-impact presentation, so that part lives here once instead
// of being copy-pasted per page (as everything else on these pages still is
// - the fetch/sort/filter wiring stays per-page since the row shapes and
// column sets genuinely differ).

export function rateClass(rate: number): "good" | "warn" | "bad" {
  if (rate >= 0.94) return "good";
  if (rate >= 0.9) return "warn";
  return "bad";
}

export function accuracyCell(rate: number): string {
  const cls = rateClass(rate);
  const pct = Math.max(0, Math.min(100, rate * 100));
  return `
    <div class="accuracy-cell">
      <span class="accuracy-bar"><span class="bar-${cls}" style="width:${pct}%"></span></span>
      <span class="pill rate-${cls}">${(rate * 100).toFixed(1)}%</span>
    </div>`;
}

// we_impact_batting_total is a sum of per-pitch win-probability deltas
// (0-1 scale) - expressed to people as "percentage points" of win
// probability, not raw fraction, since "+0.035 pp" reads as noise and
// "+3.5 pp" reads as a number. Positive = the group's missed calls net
// favored the team at bat; negative = net favored the fielding team.
export function formatWe(value: number): string {
  const pts = value * 100;
  if (Math.abs(pts) < 0.05) return "±0.0 pp";
  const sign = pts > 0 ? "+" : "−";
  return `${sign}${Math.abs(pts).toFixed(1)} pp`;
}

// A marginal win is worth roughly 10 runs of context-neutral value in a
// typical MLB run environment - the standard sabermetric rule of thumb
// (see Tango/Lichtman/Dolphin, "The Book"), not a real runs-attribution
// model. CLAUDE.md's own base-out state transition model (the thing that
// would let we_impact_batting cover PA-ending miscalls, and would let a
// real per-play runs value be computed) isn't built yet - this constant
// is a stand-in until it is, so every runs figure it produces is an
// approximation and labeled "≈" wherever it's shown.
export const RUNS_PER_WIN = 10;

export function formatRuns(value: number): string {
  const runs = value * RUNS_PER_WIN;
  if (Math.abs(runs) < 0.05) return "≈0.0 runs";
  const sign = runs > 0 ? "+" : "−";
  return `≈${sign}${Math.abs(runs).toFixed(1)} runs`;
}

// Diverging table-cell bar: a fixed zero line with a bar growing left
// (favored fielding) or right (favored batting), scaled against maxAbs so
// the biggest swing among currently-visible rows fills the available half
// -width. Null/zero-graded rows (no we_impact_batting was ever computed
// for this group - see agg_team_correctness.we_graded_pitches) render as
// a plain dash rather than a zero-width bar, since null and "exactly no
// impact" are different claims (CLAUDE.md: never coalesce we_impact to 0).
export function weCell(value: number | null, graded: number, maxAbs: number): string {
  if (value === null || graded === 0) {
    return `<span class="we-empty" title="No win-expectancy-graded pitches in this group">—</span>`;
  }
  const isPos = value >= 0;
  const pct = maxAbs > 0 ? Math.min(Math.abs(value) / maxAbs, 1) * 100 : 0;
  const cls = isPos ? "pos" : "neg";
  const title = `${formatWe(value)} across ${graded.toLocaleString()} graded pitches`;
  return `
    <div class="we-cell" title="${title}">
      <span class="we-track">
        <span class="we-bar we-bar-${cls}" style="width:${(pct / 2).toFixed(1)}%"></span>
      </span>
      <span class="we-value we-value-${cls}">${formatWe(value)}</span>
    </div>`;
}

export type WeChartRow = { id: string | number; label: string; value: number | null; graded: number };

// Standalone diverging bar chart - the top N groups by |impact|, ranked,
// bars growing from a shared zero line. This is the one chart on either
// page that isn't a table row: it exists to answer "who moved the most
// games", which a sortable table already can (sort by WE Impact) but
// doesn't visually foreground the way a ranked chart does.
export function renderWeChart(container: HTMLElement, rows: WeChartRow[], limit = 10): void {
  const graded = rows.filter((r) => r.value !== null && r.graded > 0) as (WeChartRow & { value: number })[];
  if (graded.length === 0) {
    container.innerHTML = "";
    return;
  }
  const top = [...graded].sort((a, b) => Math.abs(b.value) - Math.abs(a.value)).slice(0, limit);
  const maxAbs = Math.max(...top.map((r) => Math.abs(r.value)), 1e-9);

  container.innerHTML = `
    <div class="we-chart-head">
      <h2>Biggest win-probability swings</h2>
      <div class="we-chart-legend">
        <span><span class="dot dot-pos"></span>favored batting team</span>
        <span><span class="dot dot-neg"></span>favored fielding team</span>
      </div>
    </div>
    <div class="we-chart-rows">
      ${top
        .map((r) => {
          const isPos = r.value >= 0;
          const pct = (Math.abs(r.value) / maxAbs) * 50;
          const barStyle = isPos ? `left:50%;width:${pct}%` : `right:50%;width:${pct}%`;
          return `
        <div class="we-chart-row" title="${r.label}: ${formatWe(r.value)} across ${r.graded.toLocaleString()} graded pitches">
          <span class="we-chart-label">${r.label}</span>
          <span class="we-chart-track">
            <span class="we-chart-zero"></span>
            <span class="we-chart-bar we-chart-bar-${isPos ? "pos" : "neg"}" style="${barStyle}"></span>
          </span>
          <span class="we-chart-value we-value-${isPos ? "pos" : "neg"}">${formatWe(r.value)}</span>
        </div>`;
        })
        .join("")}
    </div>`;
}

// Null-safe comparator for the generic sort() used by both pages: nulls
// always sort last regardless of direction (a "no data" row isn't
// meaningfully "lowest" or "highest"), everything else compares normally
// and gets flipped by dir.
export function compareNullable(av: unknown, bv: unknown, dir: number): number {
  const aNull = av === null || av === undefined;
  const bNull = bv === null || bv === undefined;
  if (aNull && bNull) return 0;
  if (aNull) return 1;
  if (bNull) return -1;
  if (av < (bv as never)) return -1 * dir;
  if (av > (bv as never)) return 1 * dir;
  return 0;
}
