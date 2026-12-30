# Orioles Ball/Strike Pipeline

A pitch-level MLB data pipeline and public reporting site, built to analyse called
ball/strike accuracy and its effect on win expectancy.

Raw Statcast and MLB StatsAPI data is ingested per game, transformed through a
silver/gold layer with dbt, and published as static artifacts to a CDN. Transformation
runs on owned hardware; serving runs on Cloudflare. Nothing accepts inbound connections.

## Docs

| Document | Contents |
|---|---|
| [docs/index.html](docs/index.html) | Project overview for GitHub Pages: the story, how the pipeline runs, live performance metrics |
| [docs/architecture.md](docs/architecture.md) | Platform architecture, options considered, risks, delivery plan |
| [docs/architecture.html](docs/architecture.html) | The same document, formatted for reading |
| [docs/data-sources.md](docs/data-sources.md) | Source catalog, measured volumes, data quality analysis |
| [site/README.md](site/README.md) | The static site — local preview instructions |

## Status

Ingestion, ODS, Data Integration, and a first Data Lake cut (`fct_called_pitch`,
`agg_team_correctness`, `agg_umpire_correctness` — correctness-only) are live on
`burrow`, scheduled via Dagster in Docker (phase 05). A static site (league-wide team/
umpire leaderboards) is built and locally previewable; not yet deployed — publication
(phase 04) is blocked on Cloudflare credentials. Next: SCD-2 dims, win-expectancy
attribution.

See `CLAUDE.md` for the engineering notes: what the data really does, and the traps found
building this.

## Data

Data comes from MLB StatsAPI and Baseball Savant, whose terms allow individual,
non-commercial, non-bulk use. No datasets are included here. Not affiliated with or endorsed
by MLB.
