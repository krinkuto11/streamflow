"""Verify the service contract across discovery, probe ownership and recovery."""

from types import SimpleNamespace

from apps.stream import shadow_blank_monitor_service as monitor
from tests.test_shadow_blank_monitor_service import FakeUdi, active_status, make_service


def test_audio_recovery_resets_confirmation_across_scans(tmp_path):
    silent = iter([True, False, True, True])
    switches = []
    probes = []

    def check(url, config):
        probes.append(url)
        return {"audio_stream_present": True, "silent_audio_detected": next(silent)}

    service = make_service(
        tmp_path,
        udi=FakeUdi(
            statuses=[{"uuid-1": active_status()}],
            channels=[{"id": 1, "uuid": "uuid-1", "streams": [10, 11]}],
        ),
        blank_probe=check,
        switch_calls=switches,
    )
    service.update_config({
        "enabled": False, "dry_run": False, "confirmation_count": 2,
        "silent_audio_detection_enabled": True,
    })

    for expected in ("silent_audio_pending", "probe_ok", "silent_audio_pending", "switch_success"):
        assert not switches
        status = service.run_once(force=True)
        assert status["recent_events"][0]["type"] == expected
        assert not service._active_probes
        assert not service._probe_cancel_events
    assert probes == ["http://dispatcharr.local/proxy/ts/stream/uuid-1?output_format=mpegts"] * 4
    assert switches == [("uuid-1", 11, None)]
    assert status["switch_summary"]["successful_switches"] == 1


def test_monitor_uses_current_facade_bindings(tmp_path, monkeypatch):
    service = make_service(tmp_path, udi=FakeUdi(statuses=[{}], channels=[]))
    monkeypatch.setattr(monitor, "gate", SimpleNamespace(generation=37))
    monkeypatch.setattr(monitor, "ProxyProbeSession", lambda url, config: (url, config))
    monkeypatch.setattr(monitor, "_parse_ffmpeg_progress_time", lambda line: 42)
    monkeypatch.setattr(monitor, "_parse_freeze_detection", lambda output: "freeze")
    monkeypatch.setattr(monitor, "_parse_blank_detection", lambda output: "blank")
    assert service._shadow_switch_generation == 37
    assert service._shadow_proxy_session("example", {}) == ("example", {})
    assert service._shadow_parse_ffmpeg_progress_time("") == 42
    assert service._shadow_parse_freeze_detection("") == "freeze"
    assert service._shadow_parse_blank_detection("") == "blank"
