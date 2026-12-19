"""Profile validation, Dispatcharr updates and single-channel silence reports."""
from unittest.mock import patch

import pytest

from apps.api.schemas import AutomationProfileCreateSchema, AutomationProfileUpdateSchema
from apps.core.api_utils import _merge_stream_stats_update
from apps.core.exceptions import ValidationError
from apps.stream.checker.single_channel import _include_removed_silent_streams
from apps.stream.silence_policy import SILENT_AUDIO_STATS_FIELDS
from apps.stream.silence_settings import SILENCE_DEFAULTS, normalize_silence_settings
from apps.stream import stream_stats_writer
from apps.stream.stream_checker_service import StreamCheckerService


@pytest.mark.parametrize("schema", [AutomationProfileCreateSchema, AutomationProfileUpdateSchema])
def test_legacy_defaults_and_profile_round_trip(schema):
    payload = {"name": "Full", "stream_checking": {"enabled": True}}
    assert schema.from_payload(payload).profile_data == payload
    defaults = normalize_silence_settings(payload["stream_checking"])
    assert not defaults["silent_audio_check_enabled"]
    assert defaults["silent_audio_action"] == "report_only"
    assert defaults["silent_audio_confirmations"] == 2
    settings = dict(defaults, silent_audio_check_enabled="true", silent_audio_action="demote",
                    silent_audio_ratio_threshold=0.955)
    validated = schema.from_payload({**payload, "stream_checking": settings}).profile_data
    assert validated["stream_checking"] == {**settings, "silent_audio_check_enabled": True}
    assert settings["silent_audio_check_enabled"] == "true"


@pytest.mark.parametrize("key, value", [
    ("check_enabled", None), ("check_enabled", 1), ("check_enabled", "test"),
    ("action", "delete"), ("action", []), ("action", None),
    ("noise_db", -91), ("noise_db", -19), ("noise_db", -32.5), ("noise_db", "-50"),
    ("min_duration_seconds", 121), ("min_duration_seconds", 0), ("min_duration_seconds", False),
    ("ratio_threshold", 0), ("ratio_threshold", 90), ("ratio_threshold", True),
    ("ratio_threshold", float("nan")), ("ratio_threshold", float("inf")),
    ("confirmations", 0), ("confirmations", 11), ("confirmations", 1.1),
])
def test_invalid_policy_is_rejected_by_api_and_cannot_remove_at_runtime(key, value):
    settings = dict(silent_audio_check_enabled=True, silent_audio_action="remove")
    settings[f"silent_audio_{key}"] = value
    with pytest.raises(ValidationError, match=f"silent_audio_{key}"):
        AutomationProfileUpdateSchema.from_payload({"stream_checking": settings})
    assert normalize_silence_settings(settings) == SILENCE_DEFAULTS


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("mode", ["silent", "cached", "disabled", "unknown", "audible"])
def test_stats_patch_cannot_replay_or_retain_old_silence_evidence(batch, mode):
    writer = object.__new__(StreamCheckerService)
    old = dict(silent_audio_confirmation_count=1, silent_audio_confirmation_fingerprint="prior",
               silent_audio_probe_ran=True, silent_audio_detected=True)
    row = dict(stream_id=42, audio_stream_present=True, score=17)
    if mode != "disabled":
        row.update(silent_audio_probe_ran=True, silent_audio_detected=None if mode == "unknown" else mode == "silent",
                   silent_audio_confirmation_count=2 if mode == "silent" else 0,
                   silent_audio_confirmation_fingerprint="current")
    if mode == "cached":
        row["status"] = "cached"
    if batch:
        payload = writer._prepare_stream_stats_for_batch(row)
    else:
        with patch.object(stream_stats_writer, "batch_update_stream_stats", return_value=(1, 0)) as write:
            assert writer._update_stream_stats(row)
        payload = write.call_args.args[0][0]
    stats = _merge_stream_stats_update(old, payload["stream_stats"])
    if mode == "cached":
        assert not set(SILENT_AUDIO_STATS_FIELDS).intersection(payload["stream_stats"])
        assert old.items() <= stats.items()
    else:
        assert stats["silent_audio_confirmation_count"] == (2 if mode == "silent" else 0)
        assert stats.get("silent_audio_detected") is row.get("silent_audio_detected")
        assert stats.get("silent_audio_confirmation_fingerprint") == row.get("silent_audio_confirmation_fingerprint")


@pytest.mark.parametrize("in_cache", [False, True])
@pytest.mark.parametrize("action", ["demote", "remove"])
def test_removed_stream_is_shown_once_in_single_channel_report(in_cache, action):
    details = [{"stream_id": 1}]
    if in_cache:
        details.append({"stream_id": 2, "status": "completed"})
    removed = dict(stream_id=2, silent_audio_confirmed=True, silent_audio_action=action,
                   quality_reason_detail="silent_audio", status="low_quality")
    _include_removed_silent_streams(details, [removed, {"stream_id": 3}])
    assert details == [{"stream_id": 1}, removed]
