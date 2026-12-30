"""The deploy's orphaned-run cleanup, against a fake Dagster instance."""
from types import SimpleNamespace

import pytest

pytest.importorskip("dagster")

from mlb_pipeline.orchestration.orphans import fail_orphans  # noqa: E402


class _Instance:
    def __init__(self, runs):
        self.runs, self.failed = runs, []

    def get_runs(self, filters=None):
        return [r for r, _ in self.runs]

    def get_run_stats(self, run_id):
        return next(s for r, s in self.runs if r.run_id == run_id)

    def report_run_failed(self, run, message=None):
        self.failed.append(run.run_id)


def _run(rid, start):
    return (SimpleNamespace(run_id=rid, job_name="in_window_job"),
            SimpleNamespace(start_time=start, launch_time=start))


def test_runs_from_before_the_restart_are_failed_and_newer_ones_kept():
    inst = _Instance([_run("old-run-1", 1000.0), _run("new-run-2", 2000.0)])
    assert fail_orphans(inst, before=1500.0, log=lambda m: None) == 1
    assert inst.failed == ["old-run-1"]
