"""Paused Full Check handoff with the real queue, mocked providers and no media."""

import threading
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from apps.stream import stream_checker_service, teamarr_preflight_service
from apps.stream.stream_checker_service import StreamCheckerService
from apps.stream.teamarr_preflight_service import TeamarrPreflightService


def wait_for(predicate):
    deadline = time.monotonic() + 3
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert predicate()


@pytest.fixture
def handoff(tmp_path, monkeypatch):
    monkeypatch.setattr(StreamCheckerService, "_refresh_hardware_acceleration_diagnostics", Mock())
    checker = StreamCheckerService()
    checker.start = Mock()
    udi = Mock()
    udi.get_channel_by_id.side_effect = lambda cid: {"id": cid, "uuid": f"game-{cid}", "streams": [cid]}
    udi.get_channel_streams.return_value = [{"id": 8}]
    udi.refresh_channel_by_id.return_value = True
    monkeypatch.setattr(stream_checker_service, "get_udi_manager", lambda: udi)
    profiles = Mock()
    profiles.get_all_profiles.return_value = []
    profiles.create_profile.return_value = "7"
    profiles.get_profile.return_value = {"id": "7", "name": "Games"}
    state = SimpleNamespace(
        checker=checker, udi=udi, clock=1_800_000_000, automation={"active": True, "state": "running"},
        events=[], calls=[], entered=threading.Event(), release=threading.Event(),
    )
    service = TeamarrPreflightService(
        config_file=tmp_path / "preflight.json", db_provider=Mock(), clock=lambda: state.clock,
        stream_checker_provider=lambda: checker, udi_provider=lambda: udi,
        automation_status_provider=lambda: {"run_status": state.automation},
        automation_config_provider=lambda: profiles, http_get=Mock(side_effect=AssertionError("unexpected HTTP")),
    )
    state.service = service
    service._config.update(enabled=True, queue_during_active_checks=True, max_concurrent_checks=1)
    service._fetch_managed_events = Mock(return_value=state.events)
    service._schedule_filter_refresh = Mock()
    monkeypatch.setattr(teamarr_preflight_service, "get_teamarr_preflight_service", lambda: service)

    def check(run, cid, **kwargs):
        state.calls.append((cid, kwargs))
        if cid == 11:
            state.first_worker = threading.current_thread()
            state.entered.set()
            assert state.release.wait(5)
        return {"success": True}

    monkeypatch.setattr(StreamCheckerService, "check_single_channel", check)
    yield state
    state.release.set()
    wait_for(lambda: not checker._parallel_preflight_runs)


def queue_behind_full_check(state, ids=(11,)):
    assert state.checker.begin_automation_cycle_operation()
    for cid in ids:
        state.events.append({
            "id": cid, "dispatcharr_channel_id": cid, "dispatcharr_uuid": f"game-{cid}",
            "event_name": f"Game {cid}", "sport": "soccer", "sync_status": "in_sync",
            "event_date": datetime.fromtimestamp(state.clock + 300, timezone.utc).isoformat(),
        })
    assert state.service.run_once()["launched"] == len(ids)
    assert set(state.checker.check_queue.queued) == set(ids)
    assert not state.calls
    assert state.checker.end_automation_cycle_operation()
    state.automation.update(active=False, state="paused")


def test_stopped_checker_releases_two_games_serially_then_allows_resume(handoff):
    state = handoff
    checker = state.checker
    queue_behind_full_check(state, (11, 12))
    assert not checker.begin_automation_cycle_operation()
    assert state.service.run_once()["success"]
    assert state.entered.wait(3)
    assert state.service.run_once()["success"]
    assert [cid for cid, _ in state.calls] == [11]
    assert not checker.begin_automation_cycle_operation()
    state.release.set()
    # No extra scan between the two games.
    wait_for(lambda: len(state.calls) == 2 and not checker._active_queue_entry_executions)
    assert [cid for cid, _ in state.calls] == [11, 12]
    assert state.udi.refresh_channel_by_id.call_args_list == [call(11), call(12)]
    for cid, kwargs in state.calls:
        assert kwargs["run_mode"] == "teamarr_preflight" and kwargs["forced_profile_id"] == "7"
        assert kwargs["_queue_entry_token"] is not None
        assert not checker.update_tracker.get_force_check_state(cid)[0]
    assert not checker.running and checker.scheduler_thread is None
    checker.start.assert_not_called()
    assert checker.begin_automation_cycle_operation()
    assert checker.end_automation_cycle_operation()


def test_expired_entry_releases_resume_without_measurement(handoff):
    state = handoff
    queue_behind_full_check(state)
    state.clock += 3600
    state.events.clear()
    state.automation.update(state="completed")
    assert state.service.run_once()["success"]
    wait_for(lambda: not state.checker._active_queue_entry_executions)
    assert not state.calls
    state.udi.refresh_channel_by_id.assert_not_called()
    result = state.service.get_status()["recent_events"][0]
    assert result["type"] == "preflight_skipped" and result["details"]["reason"] == "preflight_expired"
    assert state.checker.begin_automation_cycle_operation()
    assert state.checker.end_automation_cycle_operation()


@pytest.mark.parametrize("block", [
    "paused", "automation", "disabled", "stopped", "abort", "owner", "gate", "worker", "stopping", "ordinary",
])
def test_stopped_checker_honors_existing_owners_and_gates(handoff, block):
    state = handoff
    checker = state.checker
    queue_behind_full_check(state)
    if block == "paused":
        checker.check_queue.paused = True
    elif block == "automation":
        state.automation.update(active=True, state="running")
    elif block == "disabled":
        state.service._config["enabled"] = False
    elif block == "stopped":
        state.service.stop(persist=False)
    elif block == "abort":
        checker.abort_current_check.set()
    elif block == "owner":
        checker._automation_cycle_active = True
    elif block == "gate":
        checker.set_specialized_queue_gate("teamarr_preflight_direct", True)
    elif block == "worker":
        checker.running = True
    elif block == "stopping":
        checker.worker_thread = threading.current_thread()
    elif block == "ordinary":
        assert checker.check_queue.add_channel(77, priority=200)
    assert state.service.run_once()["success"]
    assert 11 in checker.check_queue.queued and not checker.check_queue.in_progress
    assert not state.calls
    checker.start.assert_not_called()


def test_followup_does_not_consume_unrelated_work(handoff):
    state = handoff
    queue_behind_full_check(state)
    queue = state.checker.check_queue
    assert queue.add_channel(71, priority=10)
    assert queue.add_channel(72, priority=20, metadata={"source": "auto_create"})
    assert state.service.run_once()["success"]
    assert state.entered.wait(3)
    state.release.set()
    wait_for(lambda: not state.checker._active_queue_entry_executions)
    assert set(queue.queued) == {71, 72}
    assert [cid for cid, _ in state.calls] == [11]
    state.checker.start.assert_not_called()


@pytest.mark.parametrize("block", ["automation", "stopped", "pause", "worker"])
def test_next_game_rechecks_admission_when_the_previous_slot_is_released(handoff, block):
    state = handoff
    queue_behind_full_check(state, (11, 12))
    assert state.service.run_once()["success"]
    assert state.entered.wait(3)
    if block == "automation":
        state.automation.update(active=True, state="running")
    elif block == "stopped":
        state.service.stop(persist=False)
    elif block == "pause":
        state.checker.check_queue.paused = True
    else:
        state.checker.running = True
    state.release.set()
    state.first_worker.join(3)
    assert not state.first_worker.is_alive()
    assert set(state.checker.check_queue.queued) == {12}
    assert not state.checker._active_queue_entry_executions
    assert [cid for cid, _ in state.calls] == [11]


def test_other_entry_between_dequeue_and_claim_keeps_ownership(handoff):
    state = handoff
    queue_behind_full_check(state)
    queue = state.checker.check_queue
    assert queue.add_channel(77, priority=200)
    assert queue.get_next_entry(timeout=0)["channel_id"] == 77
    assert state.service.run_once()["success"]
    assert set(queue.queued) == {11} and set(queue.in_progress) == {77}
    assert not state.calls
