"""Only a fresh primary probe supplies the individual stream's UTC time."""
from datetime import datetime, timezone
import json
from types import SimpleNamespace
from unittest.mock import Mock

from apps.automation.full_check import project
from apps.stream.checker.stream_reports import checked_stream_row, probe_fields, single_stream_row
from apps.stream.provider_checks import ProbePlan
from apps.telemetry.run_comparison import measured_assignments


def _probe(**sample):
    plan = ProbePlan({}, {"retry_missing_bitrate": False}, None, {}, "example")
    return plan.run(lambda **kwargs: sample, {})


def test_primary_probe_time_survives_batch_single_and_resumed_full_check():
    start = datetime.now(timezone.utc).replace(microsecond=0)
    result = _probe(stream_id=7, status="ok", score=1)
    service = Mock()
    service._get_m3u_account_name.return_value = "Account"
    service._has_incomplete_bitrate_measurement.return_value = False
    service._load_stream_stats_blob.return_value = {}
    service._current_probe_stats_source.return_value = result
    batch = checked_stream_row(service, result, dead_ids=set(), revived_ids=set(), udi=None)
    single = single_stream_row(service, {"id": 7}, result, {}, profile={}, udi=None)
    assert start <= datetime.fromisoformat(batch["checked_at"]) <= datetime.now(timezone.utc)
    assert batch["checked_at"] == single["checked_at"]
    saved = project({"checked_streams": [batch]})
    channel = {"channel_id": 1, "steps": [{"step": "Quality Check", "details": saved}]}
    run = SimpleNamespace(id=1, run_type="automation_run", timestamp=datetime(2020, 1, 1),
                          raw_details=json.dumps({"periods": [{"channels": [channel]}]}))
    assert next(measured_assignments(run))["timestamp"] == batch["checked_at"]


def test_cache_skips_and_invalid_input_cannot_fabricate_probe_times():
    for result in [None, _probe(cached=True), _probe(status="cached"), _probe(provider_limit_skipped=True)]:
        assert "checked_at" not in probe_fields(result, {"checked_at": "old"})
    for value in ["2026-02-31T12:34:56+00:00", "2026-02-01T12:34:56+00:00 extra", True]:
        assert "checked_at" not in project({"checked_at": value})
