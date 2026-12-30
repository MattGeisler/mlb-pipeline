"""Fail the runs a container restart orphaned.

The deploy stops and restarts the Dagster containers (`docker-compose down`
then `up -d`). A run in flight at that moment dies with its container, but
Dagster's run storage still says STARTED - and the queued run coordinator
counts STARTED runs against its concurrency limit. Ten of them, from the
2026-10-01 network outage and the restarts after it, held the queue for
about 41 hours on 2026-10-02/03: no in-window ticks, no nightly
reconciliation, and no cards for the first Division Series game until they
were cleared by hand. Every successful deploy made a new one.

Run inside the daemon container right after `up -d`, given the moment just
before `down`. Any run STARTED or STARTING that began before that moment
cannot still be alive - its process went with the old container - so it is
marked failed. A run that started after the restart is left alone.

    python -m mlb_pipeline.orchestration.orphans --before <epoch seconds>
"""
from __future__ import annotations

import argparse


def fail_orphans(instance, before: float, log=print) -> int:
    from dagster import DagsterRunStatus, RunsFilter
    failed = 0
    for run in instance.get_runs(filters=RunsFilter(
            statuses=[DagsterRunStatus.STARTED, DagsterRunStatus.STARTING])):
        stats = instance.get_run_stats(run.run_id)
        began = stats.start_time or stats.launch_time
        if began is not None and began >= before:
            continue
        instance.report_run_failed(
            run, message="Orphaned by the deploy's container restart; its process is gone.")
        log("failed orphaned run %s %s" % (run.job_name, run.run_id[:8]))
        failed += 1
    return failed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--before", type=float, required=True,
                        help="epoch seconds, taken just before docker-compose down")
    args = parser.parse_args()
    from dagster import DagsterInstance
    n = fail_orphans(DagsterInstance.get(), args.before)
    print("orphaned runs failed: %d" % n)


if __name__ == "__main__":
    main()
