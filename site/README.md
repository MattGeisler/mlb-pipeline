# Site

Static Astro site reading pre-computed JSON at runtime — per
docs/architecture.md §5.2, no query backend, no server, just static
files fetching `/data/*.json`.

Not yet deployed: Cloudflare R2/Pages publication (phase 04) is blocked
on Cloudflare credentials (docs/architecture.md Appendix B). This is
buildable and previewable locally today; the eventual production build
fetches the same JSON shape from wherever it ends up published, no site
code changes needed.

## Local preview

From the repo root, export the gold tables to this site's `public/data/`
(the dev server serves anything under `public/` at the site root):

```bash
MLB_API_ROOT=site/public/data python -m mlb_pipeline.cli export-api
```

Then, from `site/`:

```bash
npm install
npm run dev
```

The `/matchups` page reads `agg_matchup_card.json`, which the same export
step produces. It is the matchup scorecard's publication table and is
already scoped to the Orioles by the model itself — see CLAUDE.md
"Matchup scorecard". The projections on that page have not been scored
against any baseline yet, and the page says so at the top; do not remove
that notice while phase 3 is unbuilt.

`public/data/*.json` is gitignored (generated, like bronze/lake) — every
fresh checkout needs the export step above before the pages will show
data instead of "Couldn't load data".
