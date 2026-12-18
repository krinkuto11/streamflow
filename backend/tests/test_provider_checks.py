"""Source-specific settings must not change scheduling or sibling probes."""
from copy import deepcopy
from unittest.mock import Mock

import pytest

from apps.api.schemas import _normalize_profile_payload, ValidationError
from apps.stream import provider_checks, stream_checker_service
from apps.stream.checker.bitrate import CheckerBitrateMixin
from tests.test_audio_cached_ranking import cached_channel  # noqa: F401
from tests.test_preflight_stream_reuse import evidence, measured  # noqa: F401
from tests.test_silence_policy import channel, measurement, probe  # noqa: F401


SCOPE = "a" * 64


def rules(rule, key="1"):
    return {"scope": SCOPE, "accounts": {key: rule}}


@pytest.fixture(autouse=True)
def scope(monkeypatch):
    monkeypatch.setattr(provider_checks, "dispatcharr_scope", lambda: SCOPE)


@pytest.mark.parametrize("value", [
    None, [], {"accounts": {}}, rules({}, "name"), rules({"mode": "basic"}, "01"),
    rules({"mode": "standard"}), rules({"mode": "basic", "timeout": 1}),
    rules({"mode": "custom", "blank_check_enabled": "false"}),
    rules({"mode": "custom", "require_audio_track": 1}),
    rules({"mode": "custom", "timeout": 121}), rules({"mode": "custom", "ffmpeg_duration": 4}),
    rules({"mode": "custom", "retries": True}), rules({"mode": "custom", "retries": -1}),
    rules({"mode": "custom", "hardware_acceleration": "other"}),
    rules({"mode": "custom", "remove_dead_streams": True}),
])
def test_reject_invalid_settings(value):
    with pytest.raises(ValidationError):
        _normalize_profile_payload({"stream_checking": {"provider_overrides": value}})


def plans(rule, *, recheck=True, scope=SCOPE):
    checking = dict(blank_check_enabled=True, freeze_check_enabled=True, require_audio_track=True,
                    silent_audio_check_enabled=True, provider_overrides={**rules(rule), "scope": scope})
    analysis = {"ffmpeg_duration": 30, "hardware_acceleration": {"enabled": False, "mode": "vaapi"}}
    original = deepcopy((checking, analysis))
    thresholds = {"require_audio_track": True, "treat_blank_as_dead": True, "treat_freeze_as_dead": True}
    result = provider_checks.build_plans([
        {"id": 1, "m3u_account_id": "1", "name": "renamed"},
        {"id": 2, "m3u_account": 2, "name": "renamed"},
        {"id": 3, "m3u_account": 1}, {"id": 4, "is_custom": True},
    ], checking, "tv", analysis, thresholds, recheck)
    assert original == (checking, analysis)
    return result


def test_id_mapping_default_inheritance_and_cache_invalidation():
    mixed = plans({"mode": "basic"})
    basic, default = mixed[1], mixed[2]
    assert basic is mixed[3] and default is mixed[4]
    assert basic.policy is None and default.policy
    assert not any(basic.thresholds.values()) and all(default.thresholds.values())
    assert default.matches({}) and not basic.matches({})
    stored = {"provider_check_fingerprint": basic.fingerprint}
    assert basic.matches(stored) and not default.matches(stored)
    moved = plans({"mode": "basic"}, scope="b" * 64)
    assert moved[1].report["mode"] == "standard" and not moved[1].matches(stored)
    assert not plans({"mode": "custom", "ffmpeg_duration": 15})[1].matches(stored)


def test_custom_partial_overrides_and_recheck_retain_reservation():
    custom = dict(mode="custom", ffmpeg_duration=12, timeout=9, retries=2,
                  hardware_acceleration="configured", bitrate_recheck_enabled=True)
    plan = plans(custom, recheck=False)[1]
    guard = Mock()
    analyze = Mock(side_effect=lambda **kw: {"attempts": 2, "probe_media_seconds": 12.3})
    args = dict(stream_id=1, stream_url="http://example.invalid", preempt_check=guard)
    data = plan.run(analyze, dict(args))
    sent = analyze.call_args.kwargs
    assert sent["retry_missing_bitrate"] and sent["defer_missing_bitrate_retry"]
    assert sent["hardware_acceleration"] == {"enabled": True, "mode": "vaapi"}
    assert sent["blank_check_enabled"] and sent["freeze_check_enabled"] and sent["silence_config"]
    assert sent["retries"] == 2 and data["provider_check"]["retries"] == 1
    assert data["provider_check"]["media_s"] == 12.3
    plan.run(analyze, dict(args, retries=0, blank_check_enabled=False), recheck=True)
    assert analyze.call_args.kwargs == dict(
        args, retries=0, blank_check_enabled=False, ffmpeg_duration=12, timeout=9,
        hardware_acceleration={"enabled": True, "mode": "vaapi"},
    )


def test_different_sampling_does_not_inherit_silence_confirmation():
    old, new = (plans({"mode": "custom", "ffmpeg_duration": seconds})[1] for seconds in (30, 15))
    first, next_sample = measurement(), measurement()
    old.policy.evaluate(first, {"id": 1}, {})
    new.policy.evaluate(next_sample, {"id": 1}, first)
    assert next_sample["silent_audio_confirmation_count"] == 1


@pytest.mark.parametrize("enabled", [False, True])
def test_override_bitrate_retry_in_both_directions(enabled):
    checker = CheckerBitrateMixin()
    checker._is_bitrate_recheck_enabled = lambda: not enabled
    check = Mock(return_value={"status": "OK", "bitrate_kbps": 800})
    result = dict(status="OK", stream_id=1, bitrate_recheck_required=True,
                  measurement_incomplete=True, measurement_incomplete_reason="bitrate_unavailable",
                  _allow_bitrate_recheck=enabled)
    checker._run_deferred_bitrate_rechecks([result], {1: {"id": 1}}, check)
    assert check.called is enabled


@pytest.mark.integration
@pytest.mark.parametrize("sequential", [False, True])
def test_mixed_channel_uses_one_scheduler_and_independent_classification(channel, sequential, monkeypatch):
    channel.settings.update(provider_overrides=rules({"mode": "basic"}), blank_check_enabled=True,
                            freeze_check_enabled=True, require_audio_track=True)
    channel.streams[1]["m3u_account_id"] = 2
    calls = {}

    def analyze(**kwargs):
        sid = kwargs["stream_id"]
        calls[sid] = kwargs
        row = probe(channel.streams[sid - 1], False, audio_stream_present=False, audio_codec="N/A")
        return row

    def schedule(streams, check_function, **kwargs):
        return [check_function(stream_id=s["id"], stream_url=s["url"],
                               ffmpeg_duration=kwargs["ffmpeg_duration"]) for s in streams]

    monkeypatch.setattr(stream_checker_service, "analyze_stream", analyze)
    result = channel.run(sequential=sequential, scheduler_callback=schedule)
    assert channel.scheduler.check_streams_with_limits.call_count == 1
    assert calls[1]["ffmpeg_duration"] == 15 and not calls[1]["blank_check_enabled"]
    assert "silence_config" not in calls[1] and "silence_config" in calls[2]
    assert calls[2]["blank_check_enabled"] and calls[2]["freeze_check_enabled"]
    assert result.rows[1]["provider_check"]["mode"] == "basic"
    assert result.rows[1]["status"] == "completed"
    assert result.rows[2]["quality_reason_detail"] == "no_audio_track"
    assert result.sent[1]["provider_check_fingerprint"] != result.sent[2]["provider_check_fingerprint"]


def test_live_choices_must_match_endpoint_before_and_after_fetch(monkeypatch):
    address = "https://example.invalid"
    current = provider_checks._scope(address)
    fetcher = Mock(base_url=address + "/")
    fetcher.fetch_m3u_accounts.return_value = [
        {"id": 1, "name": "First", "is_active": True, "password": "omitted"},
        {"id": 2, "name": "Second", "is_active": False},
    ]
    factory = Mock(return_value=fetcher)
    monkeypatch.setattr(provider_checks, "dispatcharr_scope", Mock(side_effect=[current, current, current, SCOPE]))
    assert provider_checks.current_provider_choices(factory) == ([{"id": 1, "name": "First"}], current)
    assert provider_checks.current_provider_choices(factory) == ([], "")
    assert fetcher.fetch_m3u_accounts.call_count == 2


def test_basic_preflight_can_reuse_without_parent_detectors(evidence):
    config = evidence["profile"]["stream_checking"]
    config.update(silent_audio_check_enabled=True, require_audio_track=True, blank_check_enabled=True,
                  freeze_check_enabled=True, provider_overrides=rules({"mode": "basic"}, "2"))
    sources = evidence["streams"]
    resolved = provider_checks.build_plans(sources, config, "tv", {}, {}, True)
    signature = resolved[1].fingerprint
    sources[0]["stream_stats"]["provider_check_fingerprint"] = signature
    prepare = evidence["prepare"]
    run = prepare(plans=resolved)
    assert run.target_ids == [1]
    run.finish([measured(provider_check_fingerprint=signature)], {1}, set())
    assert prepare(plans=resolved).target_ids == []
    sources[0]["stream_stats"]["provider_check_fingerprint"] = "stale"
    assert prepare(plans=resolved).target_ids == [1]


@pytest.mark.parametrize("enabled", [False, True])
def test_audio_diagnostics_can_run_independently_of_silence(enabled):
    custom = {"mode": "custom", "silent_audio_check_enabled": False, "audio_health_enabled": enabled}
    plan = plans(custom)[1]
    assert plan.policy is None
    probe_call = Mock(return_value={})
    plan.run(probe_call, {"silence_config": {"silent_audio_check_enabled": True}})
    settings = probe_call.call_args.kwargs.get("silence_config", {})
    assert not settings.get("silent_audio_check_enabled")
    assert bool(settings.get("audio_health_enabled")) is enabled
