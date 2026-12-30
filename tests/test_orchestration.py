import time
from unittest.mock import MagicMock

from mlb_pipeline.orchestration.definitions import (
    _has_active_game_window,
    _no_conflicting_pipeline_run,
)


def _run_record(start_time):
    record = MagicMock()
    record.start_time = start_time
    return record


def _fresh_run_record():
    return _run_record(time.time())


def _stale_run_record():
    # Well past _MAX_REASONABLE_RUN_MINUTES (30) - simulates a run whose
    # process died (e.g. killed by a burrow deploy mid-execution) and was
    # never marked FAILURE, since there's no dagster.yaml run_monitoring
    # configured to catch that.
    return _run_record(time.time() - 60 * 60)


def _context_with_run_records(records):
    context = MagicMock()
    context.instance.get_run_records.return_value = records
    return context


def _context_with_per_job_records(records_by_job_name):
    context = MagicMock()

    def fake_get_run_records(filters, limit=None):
        return records_by_job_name.get(filters.job_name, [])

    context.instance.get_run_records.side_effect = fake_get_run_records
    return context


def test_skips_when_no_game_window_anywhere(monkeypatch):
    monkeypatch.setattr("mlb_pipeline.sync.should_run_in_window", lambda: False)
    context = _context_with_run_records([])

    assert _has_active_game_window(context) is False
    # No point querying run records if there's nothing to poll for.
    context.instance.get_run_records.assert_not_called()


def test_runs_when_game_window_open_and_nothing_in_progress(monkeypatch):
    monkeypatch.setattr("mlb_pipeline.sync.should_run_in_window", lambda: True)
    context = _context_with_run_records([])

    assert _has_active_game_window(context) is True


def test_skips_when_a_run_is_already_in_progress(monkeypatch):
    # The actual regression this guards against: whole-league ingestion
    # made a single tick take longer than the 5-min cron interval, so the
    # next tick must skip rather than launch a second run that collides
    # with the first on DuckDB's single-writer lock.
    monkeypatch.setattr("mlb_pipeline.sync.should_run_in_window", lambda: True)
    context = _context_with_run_records([_fresh_run_record()])

    assert _has_active_game_window(context) is False


def test_in_window_skips_when_reconciliation_is_running(monkeypatch):
    # in_window_job and reconciliation_job share one DuckDB warehouse -
    # either one running blocks the other, not just a run of the same job.
    monkeypatch.setattr("mlb_pipeline.sync.should_run_in_window", lambda: True)
    context = _context_with_per_job_records({"reconciliation_job": [_fresh_run_record()]})

    assert _has_active_game_window(context) is False


def test_reconciliation_runs_when_nothing_in_progress():
    context = _context_with_run_records([])

    assert _no_conflicting_pipeline_run(context) is True


def test_reconciliation_skips_when_in_window_job_is_running():
    context = _context_with_per_job_records({"in_window_job": [_fresh_run_record()]})

    assert _no_conflicting_pipeline_run(context) is False


def test_stale_started_run_does_not_block_forever(monkeypatch):
    # The actual incident this guards against: an orphaned STARTED run
    # (process killed by a deploy restart, never marked FAILURE - no
    # run_monitoring configured) sat forever and blocked every future
    # tick via this same check, stopping the pipeline for ~9.5 hours
    # straight until the stale run records were manually deleted. A run
    # past the reasonable-runtime cutoff must be treated as stale, not as
    # still in progress.
    monkeypatch.setattr("mlb_pipeline.sync.should_run_in_window", lambda: True)
    context = _context_with_run_records([_stale_run_record()])

    assert _has_active_game_window(context) is True


def test_stale_and_fresh_runs_mixed_still_blocks_on_the_fresh_one(monkeypatch):
    monkeypatch.setattr("mlb_pipeline.sync.should_run_in_window", lambda: True)
    context = _context_with_run_records([_stale_run_record(), _fresh_run_record()])

    assert _has_active_game_window(context) is False


def test_run_with_no_start_time_yet_counts_as_in_progress(monkeypatch):
    # QUEUED runs haven't started yet, so there's no age to judge staleness
    # by - treat them as genuinely in progress rather than guessing.
    monkeypatch.setattr("mlb_pipeline.sync.should_run_in_window", lambda: True)
    context = _context_with_run_records([_run_record(None)])

    assert _has_active_game_window(context) is False


def test_in_window_ods_op_rebuilds_only_the_landed_games(monkeypatch):
    # in_window_job's whole speedup is that it hands sync's game_pks to
    # ods.build_all instead of rebuilding the entire bronze layer.
    from dagster import build_op_context

    from mlb_pipeline import ods
    from mlb_pipeline.orchestration.definitions import build_ods_incremental_op

    calls = []
    monkeypatch.setattr(ods, "build_all", lambda game_pks=None: calls.append(game_pks) or {})

    out = build_ods_incremental_op(build_op_context(), [777655, 777645])

    assert calls == [[777655, 777645]]
    assert out == [777655, 777645]


def test_reconciliation_ods_op_rebuilds_everything(monkeypatch):
    # The nightly job is the incremental path's daily reset - it must
    # re-read all of bronze, not just the 7 days it happened to re-pull.
    from dagster import build_op_context

    from mlb_pipeline import ods
    from mlb_pipeline.orchestration.definitions import build_ods_full_op

    calls = []
    monkeypatch.setattr(ods, "build_all", lambda game_pks=None: calls.append(game_pks) or {})

    build_ods_full_op(build_op_context(), [777655])

    assert calls == [None]


def test_ods_op_skips_when_nothing_landed(monkeypatch):
    from dagster import build_op_context

    from mlb_pipeline import ods
    from mlb_pipeline.orchestration.definitions import build_ods_incremental_op

    calls = []
    monkeypatch.setattr(ods, "build_all", lambda game_pks=None: calls.append(game_pks) or {})

    assert build_ods_incremental_op(build_op_context(), []) == []
    assert calls == []
