#!/bin/bash
# Full league-wide backfill for 2025 + 2026. Meant to run detached on
# burrow (it takes hours - ~2500 games x 2 calls each at the 1 req/sec
# politeness throttle in http.py):
#
#   scp scripts/backfill_2025_2026.sh burrow:/srv/mlb/
#   ssh burrow "chmod +x /srv/mlb/backfill_2025_2026.sh"
#   ssh burrow "nohup /srv/mlb/backfill_2025_2026.sh < /dev/null > /srv/mlb/backfill_2025_2026.log 2>&1 &"
#
# Regular season + postseason only (spring training/exhibition skipped at
# the per-game level; the schedule control table itself still lands every
# game_type unmodified). Resumable via --skip-existing (the backfill
# command's default) if interrupted - re-running this script is safe.
set -uo pipefail

cd /srv/mlb/repo
export MLB_LAKE_ROOT=/srv/mlb/lake
export MLB_WAREHOUSE_PATH=/srv/mlb/warehouse.duckdb
BIN=./.venv/bin/python

echo "=== backfill started at $(date -u) ==="

echo "--- 2025 season ---"
$BIN -m mlb_pipeline.cli backfill --start 2025-01-01 --end 2025-12-31 --all-teams
echo "2025 exit code: $?"

echo "--- 2026 season to date ---"
$BIN -m mlb_pipeline.cli backfill --start 2026-01-01 --end 2026-09-08 --all-teams
echo "2026 exit code: $?"

echo "--- rebuilding ODS ---"
$BIN -m mlb_pipeline.cli build-ods
echo "build-ods exit code: $?"

echo "--- rebuilding dbt (di + lake) ---"
cd /srv/mlb/repo/dbt
/srv/mlb/repo/.venv/bin/dbt build --profiles-dir .
echo "dbt build exit code: $?"

echo "=== backfill finished at $(date -u) ==="
