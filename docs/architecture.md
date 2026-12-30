# Platform Architecture — Orioles Ball/Strike Pipeline

Hosting and platform design for a pitch-level MLB data pipeline and the public reporting
site it feeds.

| | |
|---|---|
| Date | 2026-09-07 |
| Host | Self-hosted (`burrow`) + Cloudflare |
| Run cost | $0 / month |

> A formatted version of this document is at [architecture.html](architecture.html).

---

## 1. Summary

Transformation runs on owned hardware; publication and serving run on a CDN. The two are
connected by a single outbound push, so the public site has no dependency on the home
network's availability and the home network exposes no inbound surface.

| | |
|---|---|
| **Decision** | A self-hosted Linux server runs ingestion, transformation and orchestration. Published artifacts are pushed to Cloudflare R2 and served by Cloudflare Pages as a static site. |
| **Rationale** | The full dataset is under 1 GB. At that scale a managed warehouse adds cost and operational surface without adding capability, while a static front end removes the need for a query backend entirely. |
| **Key property** | No inbound connection to the residential network. Availability of the public site is decoupled from availability of the server. |
| **Cost** | $0/month within Cloudflare free-tier limits; compute is existing owned hardware. |
| **Principal risk** | The server is a single point of failure for data *freshness* only, not for availability or durability. |

## 2. Requirements and constraints

| # | Requirement | Origin |
|---|---|---|
| R1 | The reporting site must be publicly reachable and remain available independently of the home network | Product |
| R2 | Transformation must be deterministic and independently verifiable | Product |
| R3 | No inbound network exposure of the residential connection | Security |
| R4 | Must not degrade the other services sharing the host | Operational |
| R5 | Recurring cost at or near zero | Budget |
| R6 | Ingestion must tolerate retroactive upstream revision of source data | Data |

R6 is a property of the source rather than a preference. Statcast reprocesses pitch
classification, exit velocity and expected-outcome fields for several days after a game, so
records regarded as final on ingest are subject to change.

R4 carries higher stakes than a typical co-tenancy constraint. The host runs
other latency-sensitive services, and starving them of CPU or memory is a visible failure.

## 3. Options considered

| Option | Assessment |
|---|---|
| **Self-host compute, CDN serving** *(selected)* | Satisfies all six requirements. Costs nothing beyond existing hardware and separates the failure domains of processing and serving. |
| Managed warehouse — Snowflake or BigQuery | Rejected on scale. At under 1 GB the warehouse contributes no capability the local engine lacks. BigQuery's free tier would be financially viable but introduces a cloud dependency for no functional gain. |
| Self-host the site behind a tunnel | Rejected on R1. Couples public availability to a residential connection; reboots, power events and ISP interruptions take the site offline. |
| Rented VPS for the full stack | Rejected on R5. Recurring cost for capacity already owned, and it discards the existing host. |
| PostgreSQL as the warehouse engine | Rejected on fit. The workload is single-writer and analytical; a columnar engine is materially faster for it and requires no server process. |
| S3 with CloudFront | Rejected on cost model. Public Parquet served by range request produces high request volume and metered egress. R2 charges no egress. |
| Agent-orchestrated pipeline | Rejected on R2. Introduces nondeterminism into the component whose entire value is verifiability. |

## 4. Architecture

```
  MLB sources                    SELF-HOSTED (burrow)              CLOUDFLARE            CLIENT
  Savant /gf  ──────────────►  ┌────────────────────────────┐    ┌───────────────┐    ┌──────────┐
  MLB StatsAPI                 │ Dagster                    │    │ R2 bucket     │    │ Static   │
                               │ warehouse.duckdb            │    │  gold/*.pq    │    │ JSON     │
                               │  ods    — bronze as tables  │    │  api/*.json   │    │          │
                               │  di     — dbt staging (WIP) │    │ Pages         │    │ DuckDB-  │
                               │  lake   — dbt marts (WIP)   │    │               │    │ WASM     │
                               │ lake/ bronze (json.gz)      │    │               │    │          │
                               │ caps: 6G / 4GB / 2t         │    │               │    │          │
                               └────────────────────────────┘    └───────────────┘    └──────────┘
                                        │      ▲                       │                    ▲
                          publish ──────┘      └───── ✗ ───────────────┘                    │
                          (on tests pass)      no inbound path                              │
                                        └───────────────────────────────────► fetch ────────┘
```

The only path crossing out of the home network originates inside it. If that path is
interrupted, the site continues to serve the last published version.

`ods` / `di` / `lake` are DuckDB schemas inside the one `warehouse.duckdb` file — the project's
naming for what this doc otherwise calls bronze/silver/gold. `ods` is live as of
2026-09-07: bronze JSON migrated into queryable tables with no transformation
(`mlb-ingest build-ods`). `di` (dbt staging: `stg_pitch`, SCD-2 dims) and `lake` (gold
marts) are phase 03, not yet built. See CLAUDE.md's Conventions section for the full
mapping and query examples.

## 5. Design decisions

### 5.1 Local engine over managed warehouse

Dataset size was measured rather than estimated: 682 bytes per row across 119 columns,
approximately 730,000 pitches per season league-wide.

| Scope | Rows | Parquet |
|---|---|---|
| 2026 season | 730,000 | ~60 MB |
| 2023–2026 | 2,920,000 | ~240 MB |
| 2015–2026 (full Statcast era) | 8,760,000 | ~720 MB |
| **Serving payload — called pitches, 15 columns** | **380,000 / season** | **~8 MB / season** |

Twelve seasons fit within a gigabyte and comfortably within memory. Distributed
infrastructure would add operational surface without addressing any constraint in section 2.

### 5.2 Static serving over a query tier

The serving payload is roughly 8 MB per season. A client can retrieve the Parquet directly
and evaluate queries locally, which removes the API tier, the database exposure and the
associated maintenance from the design. Aggregate views ship as pre-computed JSON;
record-level exploration is deferred to a second phase.

### 5.3 Deterministic transformation boundary

The transformation path contains no nondeterministic component. Co-resident agent tooling
operates on run metadata only and holds no path to the data.

| Surface | Agent access |
|---|---|
| dbt run artifacts, orchestrator logs | Read-only |
| Notification targets | Write |
| Lake, warehouse, object store, site | None |
| **Authority to gate a publish** | **None — the gate is the test suite** |

The boundary is enforced structurally: the agent's container receives a read-only mount of
the run-artifact directory and no mount of the data directory. An agent restricted to run
metadata cannot alter a dataset under any failure mode, so the correctness argument for the
published figures is unaffected by its presence.

### 5.4 Fail-closed publication

Publication is conditional on the test suite passing. On failure, no artifact is
transferred and the site continues to serve the last version that satisfied its tests.
Stale-but-correct is treated as strictly preferable to current-but-unverified.

### 5.5 Revision-tolerant ingestion

Because upstream data is revised after publication (R6), incremental models use a merge
strategy keyed on pitch identity with a rolling seven-day re-evaluation window rather than
append-only insertion. Raw payloads are retained per game, which makes re-acquisition of a
single game inexpensive and permits measurement of how much upstream data changes after
the fact.

### 5.6 Compressed raw retention

Raw payloads total approximately 2.5 MB per game (1.9 MB Savant, 0.6 MB StatsAPI). Against
the host's ~81 GB of free capacity:

| Scope | Uncompressed | Gzipped |
|---|---|---|
| League-wide, one season | ~6.1 GB | ~0.6 GB |
| League-wide, 2015–2026 | ~73 GB | **~7 GB** |
| Orioles games only, 2015–2026 | ~4.9 GB | ~0.5 GB |

Uncompressed league-wide retention across the full Statcast era would consume essentially
the entire disk. Raw payloads are therefore written gzipped; the query engine reads the
compressed form directly, so no downstream stage is affected.

### 5.7 Workload isolation

The host is shared with other services (R4). Isolation is applied at two levels: a
container resource limit, and an engine-level memory ceiling set beneath it. The second is
required because a container limit alone causes termination under memory pressure rather
than controlled spilling to disk.

Measured host capacity: 15 GB memory (~14 GB available), 98 GB disk (~81 GB free), Ubuntu
24.04.4 LTS. Co-resident containers consume approximately 620 MB. The allocation below
leaves roughly 9 GB and the majority of CPU to those services during a backfill.

## 6. Risks and mitigations

| Risk | Effect | Mitigation |
|---|---|---|
| Server unavailable | Site available, data stale | Failure domains separated by design |
| Residential ISP interruption or address change | None — egress only | No inbound dependency |
| Storage loss on host | Reprocessing required | Raw layer mirrored to object storage; all data re-derivable from public sources |
| Test failure | Publication halted | Last verified version remains live |
| Upstream schema change | Ingestion unaffected | Raw payload retained; parsing isolated to the staging layer |
| Resource contention with co-resident services | Bounded | Container limit plus engine memory ceiling |
| Silent truncation of source query | Incomplete data, no error raised | Per-game completeness assertion against an independent record count |

Freshness is the only property dependent on a single host. If that dependency becomes
material, the same containers can be executed on a scheduled hosted runner; the pipeline
holds no state outside the raw layer, which is already replicated.

## 7. Delivery plan

| # | Phase | Contents |
|---|---|---|
| 01 | Ingestion **— done 2026-09-07** | Per-game retrieval, schedule endpoint as the control table, raw payloads landed gzipped and unmodified. Includes the truncation guard and a completeness cross-check against StatsAPI. Also includes `ods` — bronze JSON migrated into DuckDB tables (`mlb-ingest build-ods`), no transformation. |
| 02 | Validation layer | Completeness assertions ✅ done as part of ingestion. Remaining: conditional null tests, coordinate-basis guards, revision-drift measurement. |
| 03 | Modelled layers (Data Integration → Data Lake) **— partial, 2026-09-07** | Done: `stg_pitch`, `stg_official` (`di`), `fct_called_pitch`, `agg_team_correctness` (`lake`) — correctness only, win-expectancy attribution deferred pending a WE/run-expectancy source. Remaining: SCD-2 player/roster dims (needs StatsAPI `/transactions`, not yet ingested). |
| 04 | Publication and site — phase A **— site partial, 2026-09-07** | Done: static Astro site (`site/`) — league-wide team/umpire accuracy leaderboards, `mlb-ingest export-api` exports the gold aggregates to JSON. Not yet deployed: transfer to R2 and Cloudflare Pages, still blocked on Cloudflare credentials (Appendix B). Locally buildable/previewable today; the eventual production build fetches the same JSON shape, no site code changes needed once credentials exist. |
| 05 | Scheduling **— done 2026-09-07** | Dagster in Docker (Appendix A.1). `in_window_job` every 15 min (lookback 1 day, no completeness assertion — a Live game's count is naturally partial); `reconciliation_job` nightly at 09:00 UTC (lookback 7 days, strict completeness). Both skip the ODS/dbt rebuild entirely when sync lands nothing new. |
| 06 | Failure triage | Read-only agent access to run artifacts, producing plain-language failure summaries. Advisory only. |
| 07 | Record-level exploration — phase B | In-browser query engine over the published Parquet. Deferred. |

---

## Appendix A — Implementation reference

### A.1 Resource limits

```yaml
# docker-compose.yml — project: mlb (separate from the host's other services)
#
# version 2.4, not 3.x: burrow runs docker-compose v1.29.2 (no `docker
# compose` v2 plugin). The Swarm-only `deploy.resources.limits` block
# (shown in an earlier draft of this doc) is silently ignored by a plain
# `docker-compose up` outside Swarm mode — verified live 2026-09-07 via
# `docker inspect --format '{{.HostConfig.Memory}}'`, which only reported
# the real 6 GiB cap after switching to the mem_limit/cpus fields below.
version: "2.4"

x-limits: &limits
  mem_limit: 6g
  cpus: 2.0

services:
  dagster-daemon:
    <<: *limits
    volumes: ["/srv/mlb:/srv/mlb"]
  dagster-web:
    <<: *limits
    volumes: ["/srv/mlb:/srv/mlb"]
    ports: ["127.0.0.1:3000:3000"]   # loopback only
```

```sql
SET memory_limit   = '4GB';           -- beneath the container cap → spills rather than terminates
SET threads        = 2;
SET temp_directory = '/srv/mlb/tmp';
```

### A.2 Agent mount scope

```yaml
volumes:
  - /srv/mlb/dbt/target:/mnt/mlb-runs:ro      # run metadata only
  # the data directory is deliberately not mounted
```

### A.3 Storage layout

```
/srv/mlb/
  lake/
    bronze/
      savant_gf/game_pk=824807/data.json.gz        raw, immutable, compressed
      statsapi_feed/game_pk=824807/data.json.gz
      statsapi_schedule/date=2026-08-01/data.json.gz
      statsapi_transactions/date=2026-08-01/data.json.gz
      leaderboards/as_of=2026-08-01/*.parquet
      retrosheet/as_of=2025-11-27/*.parquet         annual snapshot, versioned
      chadwick/sha=<pinned>/people.parquet
    gold/
      fct_called_pitch/season=2026/part.parquet     published
      agg_team_correctness/season=2026/part.parquet
  warehouse.duckdb           schemas: ods (live) · di (planned) · lake (planned)
  tmp/
```

Partitioning the raw layer by game identifier makes single-game re-acquisition inexpensive
and avoids the row cap on the upstream bulk export endpoint. The raw layer is the only
component not re-derivable at low cost, and therefore the only one requiring replication.

`warehouse.duckdb` holds three schemas, one per layer: `ods` (bronze JSON read directly
with `read_json_auto` and materialized as tables — live), `di` (dbt staging models —
planned, phase 03), `lake` (dbt marts, the tables actually published — planned, phase 03).
Nested JSON structs from StatsAPI (`status`, `teams`, `venue`) are kept as structs in
`ods` rather than recursively flattened, since flattening `teams.home` and `teams.away`
together collides fields like `wins`/`losses` with no way to tell which side they came
from — query with dot notation instead (`teams.home.team.id`).

### A.4 Publication

```bash
rclone sync /srv/mlb/lake/gold  r2:mlb-gold/gold  --transfers 4 --checksum
rclone sync /srv/mlb/api        r2:mlb-gold/api                 --checksum
```

Checksum comparison limits transfer to changed partitions. The site retrieves published
artifacts at runtime, so data refresh and site deployment are independent release cycles.

---

## Appendix B — Open items

| Item | Blocks |
|---|---|
| Cloudflare account, bucket and API credential | Publication (phase 04) |
| Backfill depth | Gold-layer design. The 2026 season alone is internally consistent; earlier seasons require the coordinate-basis change to be represented throughout |
| Custom domain | Optional |

~~Core count (`nproc`) on host~~ — resolved 2026-09-07: measured **8 cores**. `threads = 2`
stays conservative on purpose (headroom for other services during a backfill), not a stand-in
for an unknown.
