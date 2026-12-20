"""Verify scheduled validation, discovery and quality checks at the Dispatcharr PATCH boundary."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest

from apps.automation import automated_stream_manager as automation
from apps.automation import automation_config_manager as configuration
from apps.core import api_utils
from apps.stream import concurrent_stream_limiter, stream_checker_service, stream_session_manager
from apps import udi as udi_module
from backend.tests.test_concurrent_limiter_integration import (
    _configure_bitrate_runtime_service,
    _make_bitrate_runtime_udi,
)


pytestmark = pytest.mark.integration
GROUP_A = (1, 2, 3, 4, 5)
GROUP_B = (6,)


@dataclass
class PeriodRun:
    config: configuration.AutomationConfigManager
    manager: automation.AutomatedStreamManager
    channels: dict
    writes: list
    checker: stream_checker_service.StreamCheckerService
    probed: list

    def add_profile(self, name, limit, *, grace=False, matching=True, checking=True, check_all=True):
        return self.config.create_profile({
            "name": name,
            "stream_matching": {"enabled": matching, "validate_existing_streams": True},
            "stream_checking": {
                "enabled": checking, "check_all_streams": check_all, "stream_limit": limit,
                "m3u_priority_mode": "quality", "grace_period": grace,
            },
            "m3u_update": {"enabled": False},
        })

    def add_period(self, name, channel_ids, *, limit, due, priority=1, **profile_options):
        profile_id = self.add_profile(name, limit, **profile_options)
        period_id = self.config.create_period({
            "name": name, "enabled": True, "profile_id": profile_id, "priority": priority,
            "catch_up_missed_runs": due, "schedule": {"type": "interval", "value": 60},
        })
        assert self.config.assign_period_to_channels(period_id, list(channel_ids), profile_id)
        return period_id

    def run(self, *, manual=False, selected_period=None):
        self.manager.run_automation_cycle(forced=manual, forced_period_id=selected_period)
        assert self.manager.get_run_status()["state"] == "completed"
        return self.manager.changelog.add_automation_run_entry.call_args.args[0]


@pytest.fixture
def period_run(monkeypatch, tmp_path):
    channels = {}
    streams = {}
    for channel_id in (*GROUP_A, *GROUP_B):
        # Ten assigned matches, two new matches and one assigned nonmatch per channel.
        first = 100 * channel_id
        channels[channel_id] = {
            "id": channel_id, "name": f"Channel {channel_id}",
            "streams": [*range(first + 1, first + 11), first + 99],
        }
        for suffix in (*range(1, 13), 99):
            stream_id = first + suffix
            streams[stream_id] = {
                "id": stream_id, "url": f"http://provider.invalid/{stream_id}",
                "name": f"Channel {channel_id} feed {suffix}" if suffix != 99 else "Old name",
                "m3u_account": 1,
                "stream_stats": {"resolution": "1920x1080", "source_fps": 50,
                                 "ffmpeg_output_bitrate": 5000, "video_codec": "h264", "audio_codec": "aac"},
            }

    udi = _make_bitrate_runtime_udi(1, list(streams.values()))
    udi.get_channels.side_effect = lambda: list(channels.values())
    udi.get_channel_by_id.side_effect = channels.get
    udi.get_channel_streams.side_effect = lambda cid: [streams[s] for s in channels[cid]["streams"]]
    udi.is_network_ready.return_value = False
    for module in (automation, api_utils, stream_checker_service, udi_module):
        monkeypatch.setattr(module, "get_udi_manager", lambda: udi)
    for module in (automation, api_utils):
        monkeypatch.setattr(module, "get_streams", lambda **kwargs: list(streams.values()))
    monkeypatch.setattr(automation, "get_channels", udi.get_channels)
    monkeypatch.setattr(automation, "get_m3u_accounts", udi.get_m3u_accounts)
    monkeypatch.setattr(api_utils, "get_valid_stream_ids", lambda: set(streams))
    for module in (api_utils, stream_checker_service):
        monkeypatch.setattr(module, "_get_base_url", lambda: "http://dispatcharr.invalid")

    def read_channel(url):
        channel = channels[int(url.rstrip("/").rsplit("/", 1)[1])]
        return {**channel, "streams": list(channel["streams"])}

    writes = []

    def patch_channel(url, payload):
        channel_id = int(url.rstrip("/").rsplit("/", 1)[1])
        channels[channel_id]["streams"] = list(payload["streams"])
        writes.append((channel_id, list(payload["streams"])))
        return Mock(status_code=200)

    monkeypatch.setattr(api_utils, "fetch_data_from_url", read_channel)
    monkeypatch.setattr(api_utils, "patch_request", patch_channel)
    monkeypatch.setattr(stream_checker_service, "fetch_channel_streams", udi.get_channel_streams)
    monkeypatch.setattr(stream_checker_service, "batch_update_stream_stats", Mock(return_value=(12, 0)))

    sessions = Mock()
    sessions.get_channels_in_active_sessions.return_value = []
    sessions.get_active_sessions.return_value = []
    sessions.is_channel_in_active_session.return_value = False
    for module in (stream_checker_service, stream_session_manager):
        monkeypatch.setattr(module, "get_session_manager", lambda: sessions)
    config = configuration.AutomationConfigManager()
    config.update_global_settings(settings={"regular_automation_enabled": True, "run_all_due_periods": True})
    for module in (automation, configuration, stream_checker_service):
        monkeypatch.setattr(module, "get_automation_config_manager", lambda: config)

    checker = stream_checker_service.StreamCheckerService()
    _configure_bitrate_runtime_service(checker, {"channels": {}})
    checker._require_quality_check_connectivity = Mock(return_value=None)
    checker._get_active_viewer_protected_stream_ids = Mock(return_value=set())
    checker._check_channel_limits = Mock(return_value=None)
    checker._run_deferred_bitrate_rechecks = Mock()
    for module in (automation, stream_checker_service):
        monkeypatch.setattr(module, "get_stream_checker_service", lambda: checker)

    probed = []

    def measure(streams, **kwargs):
        probed.extend(stream["id"] for stream in streams)
        return [
            {"stream_id": stream["id"], "stream_name": stream["name"], "stream_url": stream["url"],
             "resolution": "1920x1080", "video_codec": "h264", "audio_codec": "aac",
             "fps": 50, "bitrate_kbps": 5000}
            for stream in streams
        ]

    scheduler = Mock()
    scheduler.check_streams_with_limits.side_effect = measure
    monkeypatch.setattr(concurrent_stream_limiter, "get_smart_scheduler", lambda **kwargs: scheduler)
    # Construct with isolated state files, then use the production SQL-backed scheduling path.
    monkeypatch.setattr(automation, "CONFIG_DIR", tmp_path)
    manager = automation.AutomatedStreamManager()
    for channel in channels.values():
        name = channel["name"]
        manager.regex_matcher.add_channel_pattern(str(channel["id"]), name, [f"^{name} feed "], enabled=True)
    manager._save_state = Mock()
    manager.changelog = Mock()
    manager.config["enabled_features"]["changelog_tracking"] = True
    monkeypatch.setattr(automation, "CONFIG_DIR", Path("/app/data"))
    return PeriodRun(config, manager, channels, writes, checker, probed)


@pytest.mark.parametrize("manual", [False, True], ids=["scheduled", "manual-selected-period"])
def test_period_writes_only_to_its_own_channels(period_run, manual):
    period_run.add_period("Five channels", GROUP_A, limit=10, due=False)
    period_b = period_run.add_period("One channel", GROUP_B, limit=10, due=not manual)
    before_a = {cid: list(period_run.channels[cid]["streams"]) for cid in GROUP_A}

    report = period_run.run(manual=manual, selected_period=period_b if manual else None)

    assert [period["period_id"] for period in report["periods"]] == [period_b]
    assert {cid for cid, _ in period_run.writes} == set(GROUP_B)
    assert {cid: period_run.channels[cid]["streams"] for cid in GROUP_A} == before_a
    writes_b = [ids for _, ids in period_run.writes]
    assert any(699 not in ids and 611 in ids and 612 in ids for ids in writes_b)
    assert len(writes_b[-1]) == 10
    assert 699 not in writes_b[-1]


def test_not_due_higher_priority_profile_cannot_raise_due_limit(period_run):
    overnight = period_run.add_period("Overnight ten", GROUP_A, limit=10, due=True)
    period_run.add_period("Daytime twelve", GROUP_A, limit=12, due=False, priority=5)

    report = period_run.run()

    assert [period["period_id"] for period in report["periods"]] == [overnight]
    assert [len(period_run.channels[cid]["streams"]) for cid in GROUP_A] == [10] * 5
    assert {cid for cid, _ in period_run.writes} == set(GROUP_A)


@pytest.mark.parametrize("manual", [False, True], ids=["scheduled", "manual-all-periods"])
def test_two_active_periods_keep_their_own_limits(period_run, manual):
    period_a = period_run.add_period("Five channels", GROUP_A, limit=10, due=not manual)
    period_b = period_run.add_period("One channel", GROUP_B, limit=4, due=not manual)

    report = period_run.run(manual=manual)

    assert {p["period_id"] for p in report["periods"]} == {period_a, period_b}
    assert {cid for cid, _ in period_run.writes} == {*GROUP_A, *GROUP_B}
    assert [len(period_run.channels[cid]["streams"]) for cid in GROUP_A] == [10] * 5
    assert len(period_run.channels[6]["streams"]) == 4


def test_channels_in_one_period_keep_their_assigned_profile(period_run):
    period = period_run.add_period("All six", (*GROUP_A, *GROUP_B), limit=10, due=True)
    four = period_run.add_profile("Four streams", 4)
    assert period_run.config.assign_period_to_channels(period, list(GROUP_B), four)

    report = period_run.run()

    assert [p["period_id"] for p in report["periods"]] == [period]
    names = {c["channel_id"]: c["profile_name"] for c in report["periods"][0]["channels"]}
    assert names == {**dict.fromkeys(GROUP_A, "All six"), 6: "Four streams"}
    assert [len(period_run.channels[cid]["streams"]) for cid in GROUP_A] == [10] * 5
    assert len(period_run.channels[6]["streams"]) == 4


def test_overlapping_due_periods_report_each_phase_once(period_run):
    matching = period_run.add_period("Match and check", GROUP_B, limit=10, due=True)
    quality = period_run.add_period("Check only", GROUP_B, limit=4, due=True, priority=5, matching=False)

    report = period_run.run()

    steps = {
        p["period_id"]: [s["step"] for c in p["channels"] for s in c["steps"]]
        for p in report["periods"]
    }
    assert steps[matching] == ["Validation", "Assignment"]
    assert steps[quality] == ["Quality Check"]
    assert sorted(period_run.probed) == list(range(601, 613))
    assert len(period_run.channels[6]["streams"]) == report["streams_analyzed"] == 4
    assert report["total_channels"] == 1


def test_due_full_check_with_no_new_matches_uses_priority_profile_once(period_run):
    assigned = list(range(601, 613))
    period_run.channels[6]["streams"] = assigned.copy()
    period_run.add_period("Full check", GROUP_B, limit=10, due=True)
    winner = period_run.add_period("New only", GROUP_B, limit=4, due=True, priority=5, check_all=False)

    report = period_run.run()

    quality_steps = [
        p["period_id"] for p in report["periods"] for c in p["channels"]
        for step in c["steps"] if step["step"] == "Quality Check"
    ]
    assert quality_steps == [winner]
    assert sorted(period_run.probed) == assigned
    assert period_run.writes == [(6, period_run.channels[6]["streams"])]
    assert len(period_run.channels[6]["streams"]) == report["streams_analyzed"] == 4
    assert report["total_channels"] == 1


def test_retry_before_matching_resumes_channels_with_matching_only_overrides(period_run):
    period = period_run.add_period("Match and check", [1, 2], limit=3, due=True)
    match_only = period_run.add_profile("Match only", 0, checking=False)
    assert period_run.config.assign_period_to_channels(period, [2], match_only)
    connectivity = period_run.checker._require_quality_check_connectivity
    connectivity.return_value = Mock(message="Dispatcharr offline")

    period_run.manager.run_automation_cycle()

    assert period_run.manager.get_run_status()["state"] == "aborted"
    retry = period_run.manager._scheduler_retry_state[period]
    assert retry["resume_stage"] == "stream_matching"
    assert retry["pending_channel_ids"] == [1, 2]
    assert period_run.writes == []

    connectivity.return_value = None
    retry["next_retry_at"] = (datetime.now() - timedelta(seconds=1)).isoformat()
    period_run.run()

    assert {cid for cid, _ in period_run.writes} == {1, 2}
    assert len(period_run.channels[1]["streams"]) == 3
    assert set(period_run.channels[2]["streams"]) == set(range(201, 213))
    assert sorted(period_run.probed) == list(range(101, 113))
    assert period not in period_run.manager._scheduler_retry_state


@pytest.mark.parametrize("manual", [False, True], ids=["scheduled-grace", "manual-force"])
def test_selected_checking_profile_preserves_grace_and_manual_force(period_run, manual):
    period = period_run.add_period("Check only", GROUP_B, limit=10, due=not manual, grace=True, matching=False)
    assigned = list(range(601, 613))
    period_run.channels[6]["streams"] = assigned.copy()
    period_run.checker.update_tracker.updates["channels"]["6"] = {
        "checked_stream_ids": assigned, "last_check": datetime.now().isoformat(),
    }

    report = period_run.run(manual=manual, selected_period=period if manual else None)
    quality, = [step["details"] for p in report["periods"] for c in p["channels"]
                for step in c["steps"] if step["step"] == "Quality Check"]
    assert quality["skipped_streams_count"] == (0 if manual else len(assigned))
    assert len(quality["checked_streams"]) == 10
    assert all(bool(row.get("from_cache")) is not manual for row in quality["checked_streams"])
    assert set(period_run.probed) == (set(assigned) if manual else set())
    assert len(period_run.channels[6]["streams"]) == 10
    assert {cid for cid, _ in period_run.writes} == set(GROUP_B)


@pytest.mark.parametrize("selected", [{}, {6: "deleted-profile"}], ids=["missing-id", "missing-profile"])
def test_scoped_batch_with_unavailable_profile_cannot_change_assignments(period_run, selected):
    period_run.add_period("Existing fallback profile", GROUP_B, limit=1, due=False)

    results = period_run.checker.check_channels_synchronously([6], channel_profile_ids=selected)

    assert results[6]["success"] is False
    assert results[6]["error"] == "scheduled_profile_unavailable"
    assert period_run.probed == []
    assert period_run.writes == []
