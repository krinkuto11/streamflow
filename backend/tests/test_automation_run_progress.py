import ast
from pathlib import Path
from unittest.mock import Mock

from apps.automation.automated_stream_manager import AutomatedStreamManager


def test_run_progress_tracks_active_stage():
    manager = AutomatedStreamManager()

    manager._start_run_status(forced=True, forced_period_id="period-1")
    manager._update_run_status(
        stage="stream_matching",
        stage_label="Matching Streams",
        message="Matching streams",
        progress={"current": 25, "total": 100, "message": "Matching streams"},
    )

    status = manager.get_run_status()

    assert status["state"] == "running"
    assert status["stage"] == "stream_matching"
    assert status["stage_label"] == "Matching Streams"
    assert status["message"] == "Matching streams"
    assert status["progress"]["current"] == 25
    assert status["progress"]["total"] == 100
    assert status["progress"]["percent"] == 25
    assert status["forced"] is True
    assert status["forced_period_id"] == "period-1"


def test_stage_duration_updates_when_stage_changes():
    manager = AutomatedStreamManager()

    manager._start_run_status(forced=False, forced_period_id=None)
    manager._update_run_status(
        stage="m3u_refresh",
        stage_label="M3U Refresh",
        message="Refreshing playlists",
        progress={"current": 1, "total": 4, "message": "Refreshing playlists"},
    )

    status = manager.get_run_status()
    assert status["stage"] == "m3u_refresh"
    assert status["stage_started_at"] is not None
    assert status["stage_duration_seconds"] is not None

    manager._finish_run_status(
        state="completed",
        stage="completed",
        stage_label="Completed",
        message="Done",
    )

    status = manager.get_run_status()
    assert status["state"] == "completed"
    assert status["active"] is False
    assert status["status"] == "completed"
    assert status["message"] == "Done"
    assert status["stage_duration_seconds"] is not None


def test_udi_cache_sync_progress_tracks_streams_and_channels():
    manager = AutomatedStreamManager()
    manager._start_run_status(forced=True, forced_period_id="period-1")
    manager._update_run_status(
        stage="cache_sync",
        stage_label="Syncing Cache",
        message="Refreshing cache after playlist update",
    )

    observed = []
    udi = Mock()

    def refresh_streams(progress_callback=None, cancel_check=None):
        assert cancel_check is not None
        assert cancel_check() is False
        observed.append(manager.get_run_status()["progress"].copy())
        if progress_callback is not None:
            progress_callback({
                "completed_pages": 11,
                "total_pages": 44,
                "items_fetched": 55000,
                "expected_count": 217606,
            })
            observed.append(manager.get_run_status()["progress"].copy())
        return True

    def refresh_channels():
        observed.append(manager.get_run_status()["progress"].copy())
        return True

    udi.refresh_streams.side_effect = refresh_streams
    udi.refresh_channels.side_effect = refresh_channels

    assert manager._sync_udi_cache_after_playlist_refresh(udi) is True

    assert observed[0] == {
        "current": 1,
        "total": 100,
        "percent": 1,
        "message": "Syncing stream cache",
    }
    assert observed[1] == {
        "current": 20,
        "total": 100,
        "percent": 20,
        "message": "Syncing stream cache (11/44 pages, 55000/217606 streams)",
    }
    assert observed[2] == {
        "current": 90,
        "total": 100,
        "percent": 90,
        "message": "Syncing channel cache",
    }

    status = manager.get_run_status()
    assert status["stage"] == "cache_sync"
    assert status["progress"] == {
        "current": 100,
        "total": 100,
        "percent": 100,
        "message": "Syncing channel cache completed",
    }
    cache_stage = next(stage for stage in status["stages"] if stage["key"] == "cache_sync")
    assert cache_stage["current"] == 100
    assert cache_stage["total"] == 100
    assert cache_stage["percent"] == 100
    assert status["counts"]["cache_sync_successful_steps"] == 2
    assert status["counts"]["cache_sync_total_steps"] == 2
    assert status["counts"]["cache_sync_state"] == "completed"


def test_udi_cache_sync_progress_reports_partial_warning():
    manager = AutomatedStreamManager()
    manager._start_run_status(forced=True, forced_period_id="period-1")
    manager._update_run_status(stage="cache_sync", stage_label="Syncing Cache")

    udi = Mock()
    udi.refresh_streams.return_value = True
    udi.refresh_channels.return_value = False

    assert manager._sync_udi_cache_after_playlist_refresh(udi) is False

    status = manager.get_run_status()
    assert status["progress"] == {
        "current": 100,
        "total": 100,
        "percent": 100,
        "message": "Syncing channel cache reported warnings",
    }
    cache_stage = next(stage for stage in status["stages"] if stage["key"] == "cache_sync")
    assert cache_stage["current"] == 100
    assert cache_stage["total"] == 100
    assert cache_stage["percent"] == 100
    assert status["counts"]["cache_sync_successful_steps"] == 1
    assert status["counts"]["cache_sync_total_steps"] == 2
    assert status["counts"]["cache_sync_state"] == "warning"


def test_automation_duration_start_variables_are_defined_before_use():
    source_path = (
        Path(__file__).resolve().parents[1]
        / "apps"
        / "automation"
        / "automated_stream_manager.py"
    )
    tree = ast.parse(source_path.read_text(encoding="utf-8"))

    manager_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "AutomatedStreamManager"
    )
    run_cycle = next(
        node
        for node in manager_class.body
        if isinstance(node, ast.FunctionDef) and node.name == "_execute_automation_cycle"
    )

    assignments = {}
    usages = []

    for node in ast.walk(run_cycle):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id.endswith("_started"):
                    assignments.setdefault(target.id, []).append(node.lineno)
        elif isinstance(node, ast.AnnAssign):
            target = node.target
            if isinstance(target, ast.Name) and target.id.endswith("_started"):
                assignments.setdefault(target.id, []).append(node.lineno)
        elif (
            isinstance(node, ast.BinOp)
            and isinstance(node.op, ast.Sub)
            and isinstance(node.right, ast.Name)
            and node.right.id.endswith("_started")
        ):
            usages.append((node.right.id, node.lineno))

    missing = [
        f"{name} used at line {line}"
        for name, line in usages
        if not any(assigned_line < line for assigned_line in assignments.get(name, []))
    ]

    assert usages
    assert missing == []


def _quality_report(result, *, targets=None):
    from apps.automation.run_report import build_run_report

    return build_run_report(
        duration_str="60s", channels_with_periods=1, run_snapshot={},
        active_periods={("period", "Example"): {
            "channels": [{"id": 1, "streams": [1, 2]}],
            "channel_profile_ids": {1: "profile"},
        }}, profiles={"profile": {}}, validation_details=[], assignment_details=[],
        channel_visibility_events=[], check_results={1: result},
        matching_periods={}, quality_periods={1: "period"}, failed_refresh_requests=[],
        target_stream_ids=targets,
        refresh_degraded=False, refresh_success=True, refreshed_accounts=[],
        provider_refresh_failed_count=0,
    )


def test_automation_run_status_tracks_freeze_stream_counts():
    report = _quality_report({"checked_streams": [{"status": "freeze"}, {"freeze_detected": True}]})
    details = report["periods"][0]["channels"][0]["steps"][0]["details"]
    assert report["freeze_streams"] == details["freeze_streams_count"] == 2
    assert report["good_streams"] == 0


def test_automation_run_status_tracks_good_stream_counts():
    report = _quality_report({"checked_streams": [{"status": "completed"}, {"status": "incomplete_bitrate"}]})
    details = report["periods"][0]["channels"][0]["steps"][0]["details"]
    assert report["good_streams"] == details["good_streams_count"] == 2
    assert report["freeze_streams"] == 0
    assert "check_timings" not in report


def test_capacity_only_run_is_visible_without_reusing_cached_probe_time():
    report = _quality_report({
        "checked_streams": [
            {"from_cache": True, "provider_check": {"analysis_s": 99, "wait_s": 99}},
            {"from_cache": True, "provider_limit_skipped": True, "provider_check": {"wait_s": 1}},
        ],
        "skipped_streams": [{"provider_check": {"wait_s": 3, "wait_reasons_s": {
            "active_viewers": 2, "provider_capacity": 1, "untrusted-string": 30,
        }}}],
    })
    timings = report["check_timings"]
    assert report["periods"][0]["channels"][0]["channel_id"] == 1
    assert timings["counts"]["skipped"] == 2
    assert timings["phases"]["wait_s"]["median"] == 2
    assert timings["phases"]["wait_s"]["p95"] == 3
    assert "analysis_s" not in timings["phases"]
    assert report["periods"][0]["channels"][0]["steps"][0]["details"]["skipped_streams_count"] == 2
    assert timings["wait_reasons_s"] == {"active_viewers": 2, "provider_capacity": 1}


def test_includes_filtered_probes_and_combines_rechecks_once():
    report = _quality_report({
        "planned_streams_count": 2, "retained_streams_count": 1,
        "checked_streams": [{"status": "completed", "provider_check": {
            "account_id": 25, "analysis_s": 4, "queue_s": .3, "wait_s": .1, "recheck_wait_s": .2,
            "recheck_s": 2, "preemptions": 1, "recheck_wait_reasons_s": {"global_worker_limit": .2},
        }}],
        "filtered_provider_checks": [{"account_id": 25, "analysis_s": 5, "wait_s": .05}],
    })
    data = report["check_timings"]
    assert data["counts"]["measured"] == 2
    assert data["counts"]["retained_streams_count"] == 1
    assert data["phases"]["analysis_s"]["median"] == 5.5
    assert data["wait_by_account"]["25"]["max"] == .3
    assert data["wait_reasons_s"]["global_worker_limit"] == .2
    assert data["longest_waits"] == [{"channel_id": 1, "seconds": .3}]
    assert data["counts"]["preemptions"] == 1
    assert report["streams_analyzed"] == 1  # Retain the old ranking count.


def test_protected_only_channels_keep_zero_coverage_without_inventing_timings():
    report = _quality_report({
        'planned_streams_count': 1, 'planned_skipped_count': 1, 'peak_probe_slots': 0,
        'skipped_streams': [{'id': 42, 'skip_reason': 'active_viewer_protected'}, {'id': 43}],
    }, targets={1: ['42']})
    metrics = report['check_timings']
    assert metrics['counts']['skipped'] == 1
    assert metrics['counts']['measured'] == metrics['counts']['peak_per_channel'] == 0
    assert not metrics['phases']
    details = report['periods'][0]['channels'][0]['steps'][0]['details']
    assert details['skipped_streams'] == [{'id': 42, 'skip_reason': 'active_viewer_protected'}]


def test_targeted_capacity_skip_keeps_cached_ranking_but_omits_non_target_from_skips():
    result = {
        'planned_streams_count': 1, 'planned_skipped_count': 1,
        'skipped_streams': [{'id': 43, 'name': 'Out of scope'}],
        'checked_streams': [
            {'stream_id': 43, 'from_cache': True},
            {'stream_id': 42, 'from_cache': True, 'provider_limit_skipped': True,
             'provider_check': {'wait_s': 5}},
        ],
    }
    report = _quality_report(result, targets={1: [42]})
    details = report['periods'][0]['channels'][0]['steps'][0]['details']
    assert details['skipped_streams_count'] == 1
    assert details['skipped_streams'] == []
    assert details['checked_streams'] == result['checked_streams']
    assert report['check_timings']['phases']['wait_s']['count'] == 1
    assert result['skipped_streams'] == [{'id': 43, 'name': 'Out of scope'}]


def test_normal_grace_skips_are_identified_without_modifying_checker_results():
    result = {'skipped_streams': [
        {'id': 43, 'name': 'Feed'},
        {'id': 44, 'name': 'Feed', 'm3u_account_id': 9},
        {'id': 45, 'm3u_account_id': 9},
        {'id': 46, 'm3u_account_id': 9, 'skip_reason': 'active_viewer_protected'},
    ]}
    report = _quality_report(result)
    details = report['periods'][0]['channels'][0]['steps'][0]['details']
    assert details['skipped_streams'] == [
        *[dict(row, skip_reason='grace_period') for row in result['skipped_streams'][:3]],
        result['skipped_streams'][3],
    ]
    assert all('skip_reason' not in row for row in result['skipped_streams'][:3])


def test_early_account_limit_is_visible_as_skipped():
    report = _quality_report({
        'planned_streams_count': 2, 'planned_skipped_count': 2,
        'skipped': True, 'skip_reason': 'max_streams_reached',
    })
    step = report['periods'][0]['channels'][0]['steps'][0]
    assert step['status'] == 'skipped'
    assert step['details']['skip_reason'] == 'max_streams_reached'
    assert step['details']['skipped_streams_count'] == 2
