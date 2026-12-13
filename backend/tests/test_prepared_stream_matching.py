"""Membership, priority and run isolation across discovery and API previews."""

import threading
from unittest.mock import Mock, patch

import pytest
from flask import Flask

from apps.api.match_preview_handlers import bulk_match_count_response, test_match_live_response as preview
from apps.automation.automated_stream_manager import AutomatedStreamManager, RegexChannelMatcher
from apps.automation.regex_validation import is_dangerous_regex


def manager_for(patterns, groups=None):
    manager = AutomatedStreamManager.__new__(AutomatedStreamManager)
    matcher = manager.regex_matcher = RegexChannelMatcher.__new__(RegexChannelMatcher)
    matcher.lock = threading.RLock()
    matcher.channel_patterns = {"patterns": patterns, "global_settings": {"case_sensitive": False}}
    matcher.group_patterns = groups or {}
    return manager


def test_prepared_plan_reuses_only_current_scope_and_refreshes_between_runs():
    patterns = {
        "1": {"regex": ["^CHANNEL_NAME HD$"], "m3u_accounts": [1]},
        "2": {"enabled": False, "match_by_tvg_id": True, "regex_patterns": [".*"]},
        "3": {},  # Explicit empty channel config overrides its group.
        "5": {"regex_patterns": [".*"]},
    }
    manager = manager_for(patterns, {"8": {"regex_patterns": ["^CHANNEL_NAME HD$"]}})
    matcher = manager.regex_matcher
    matcher._get_effective_channel_config = Mock(wraps=matcher._get_effective_channel_config)
    channels = {str(i): set() for i in range(1, 6)}
    args = ({"2": "target"}, {"1": ["regex"]}, {"3": 8, "4": 8}, {"1": "A+B", "4": "A+B"}, {"1", "2", "3", "4"})
    plan = matcher.prepare_match_plan(*args)
    assert matcher._get_effective_channel_config.call_count == 4
    patterns["1"]["m3u_accounts"].append(2)
    matcher.group_patterns["8"]["regex_patterns"].clear()
    for _ in range(2):
        assigned, details = manager._match_streams_batch(
            [
                {"id": 1, "name": "a+b\tHD", "m3u_account": 1},
                {"id": 2, "name": "a+b\tHD", "m3u_account": 2, "tvg_id": "target"},
                {"id": 3, "name": "a+b\tHD", "m3u_account": 1},
                {"id": 4, "name": "A+B HD", "m3u_account": None},
            ],
            channels, False, match_plan=plan,
        )
        assert assigned == {"1": [1, 3], "2": [2], "4": [1, 2, 3, 4]}
        assert [row["stream_id"] for row in details["4"]] == [1, 2, 3, 4]
    assert matcher._get_effective_channel_config.call_count == 4
    assert matcher.prepare_match_plan(*args).match("A+B HD", 2, None) == ["1"]


def test_tvg_and_provider_indexes_preserve_the_original_channel_iteration_order():
    patterns = {
        str(i): {"match_by_tvg_id": i % 2 == 0, "regex_patterns": [
            {"pattern": "^News", "m3u_accounts": [2] if i % 3 else []}
        ]}
        for i in range(1, 41)
    }
    tvg = {str(i): "station" for i in range(1, 48)}
    groups = {str(i): 8 for i in range(41, 48)}
    matcher = manager_for(patterns, {"8": {"match_by_tvg_id": True}}).regex_matcher
    expected = set(patterns.keys())
    expected.update(str(cid) for cid in tvg.keys())
    expected.update(str(cid) for cid in groups.keys())
    plan = matcher.prepare_match_plan(tvg, None, groups)
    assert plan.match("News", 2, "station") == list(expected)
    assert plan.match("News", 1, None) == [cid for cid in expected if int(cid) <= 40 and int(cid) % 3 == 0]


def test_validation_prepares_only_reviewed_channel_once_with_full_tvg_map():
    manager = manager_for({"1": {"match_by_tvg_id": True}, "2": {"regex_patterns": [".*"]}})
    matcher = manager.regex_matcher
    matcher._get_effective_channel_config = Mock(wraps=matcher._get_effective_channel_config)
    streams = [{"id": i, "name": "Other", "tvg_id": "target"} for i in range(1, 101)]
    with patch("apps.automation.automated_stream_manager.get_udi_manager") as udi:
        udi.return_value.get_channel_streams.return_value = streams
        result = manager._validate_channels_batch(
            [{"id": 1, "name": "One"}], {s["id"]: s for s in streams}, [1],
            {1: {"validate_enabled": True}}, {"1": "target", "2": "other"},
        )
    assert result["channels_checked"] == 1
    assert result["streams_removed"] == 0
    assert {call.args[0] for call in matcher._get_effective_channel_config.call_args_list} == {"1"}
    assert matcher._get_effective_channel_config.call_count <= 3


@pytest.mark.parametrize("catch_all", [".*", ".+", "^.*$", "^.+$"])
@pytest.mark.parametrize("enabled", [True, False])
def test_previews_and_discovery_agree_on_tvg_guards_providers_and_duplicate_hits(catch_all, enabled):
    config = {
        "channel_id": 1, "channel_name": "A+B", "tvg_id": "station", "case_sensitive": False,
        "enabled": enabled, "match_by_tvg_id": True, "match_priority_order": ["regex", "tvg"],
        "regex_patterns": [
            catch_all, {"pattern": "^CHANNEL_NAME HD$", "m3u_accounts": [3, 3], "priority": 1},
            {"pattern": "HD$", "m3u_accounts": [3], "priority": 7},
            {"pattern": " HD$", "m3u_accounts": [3], "priority": 7},
        ],
    }
    streams = [
        {"id": 1, "name": "A+B HD", "tvg_id": "station", "m3u_account": 3},
        {"id": 2, "name": "a+b  HD", "m3u_account": 3},
        {"id": 3, "name": "A+B HD", "m3u_account": 4},
        {"id": 4, "name": "Other", "tvg_id": "station"},
        {"id": 5, "name": "Other"},
    ]
    matcher = manager_for({"1": config}).regex_matcher
    plan = matcher.prepare_match_plan({"1": "station"}, {"1": ["regex", "tvg"]}, {}, {"1": "A+B"})
    hits = [s["id"] for s in streams if plan.match(s["name"], s.get("m3u_account"), s.get("tvg_id"))]
    assert hits == ([1, 2, 4] if enabled else [1, 4])
    context = dict(get_streams=lambda **kwargs: streams, get_m3u_accounts=lambda: [],
                   is_dangerous_regex=is_dangerous_regex)
    with Flask(__name__).app_context():
        matches = preview(payload=config, **context).get_json()["matches"]
        bulk = bulk_match_count_response(payload={"channels": [config]}, **context).get_json()
    assert [s["stream_id"] for s in matches] == hits
    assert bulk == {"total_streams": 5, "counts": {"1": len(hits)}}
    assert matches[-1]["source"] == "tvg_id" and matches[-1]["priority"] == 0
    if enabled:
        assert matches[0]["priority"] == 7 and matches[0]["matched_pattern"] == " HD$"
        assert matcher.match_stream_to_channels_with_priority(
            "A+B HD", 3, "station", {"1": "station"}, {"1": ["regex", "tvg"]}, {}, {"1": "A+B"}
        ) == [{"channel_id": "1", "priority": 1, "source": "regex"}]


def test_preview_validates_expanded_expressions_once_and_never_reuses_a_safety_verdict():
    config = {"channel_name": "A+B", "regex_patterns": ["^CHANNEL_NAME HD$", "[", "(a+)+$"], "max_matches": 3}
    validator = Mock(side_effect=is_dangerous_regex)
    streams = [{"name": "A+B HD", "id": i} for i in range(500)]
    with Flask(__name__).app_context():
        def request():
            return preview(payload=config, get_streams=lambda: streams, get_m3u_accounts=lambda: [],
                           is_dangerous_regex=validator).get_json()
        first = request()
        assert [s["stream_id"] for s in first["matches"]] == [0, 1, 2]
        assert first["total_matches"] == 3 and first["total_tested_streams"] == 500
        assert [call.args[0] for call in validator.call_args_list] == [r"^A\+B\s+HD$", "[", "(a+)+$"]
        validator.side_effect = lambda pattern: True
        assert request()["matches"] == []
        assert validator.call_count == 6
