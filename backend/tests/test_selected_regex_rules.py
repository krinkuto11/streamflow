"""Exercise the API, matcher cache and real SQL transaction boundary together."""

from copy import deepcopy
from unittest.mock import Mock, patch

from flask import Flask
import pytest

from apps.api import regex_handlers as api
from apps.automation.automated_stream_manager import RegexChannelMatcher
from apps.core.regex_selection import common_rules
from apps.database.manager import get_db_manager


@pytest.fixture
def matcher(monkeypatch):
    # Exercise SQL storage without compatibility imports from a test runner's
    # CONFIG_DIR. The suite supplies a fresh isolated SQLite database.
    from pathlib import Path
    monkeypatch.setattr("apps.automation.automated_stream_manager.CONFIG_DIR", Path("/app/data"))
    with Flask(__name__).app_context():
        yield RegexChannelMatcher()


def rule(text, accounts=None, priority=0):
    return {"pattern": text, "m3u_accounts": accounts, "priority": priority}


def selection(text, accounts=None, channels=(1,)):
    return {"pattern": text, "m3u_accounts": accounts, "channel_ids": list(channels)}


def remove(matcher, rows, channels=(1,)):
    return api.delete_selected_regex_patterns_response(
        payload={"channel_ids": list(channels), "selected_patterns": rows},
        get_regex_matcher=lambda: matcher,
    ).get_json()


def test_common_rows_count_channels_and_distinguish_scopes():
    patterns = {
        "1": {"regex_patterns": [rule("A", [4, 2]), rule("A", [2, 4]), rule("A", [9])]},
        "2": {"regex": ["A"], "m3u_accounts": [2, 4]},
    }
    result = common_rules(patterns, [1, "1", 2], by_playlist=True)
    assert result["total_channels"] == 2
    assert result["patterns"] == [
        {**selection("A", [2, 4], ["1", "2"]), "count": 2, "percentage": 100.0},
        {**selection("A", [9], ["1"]), "count": 1, "percentage": 50.0},
    ]
    assert common_rules(patterns, [1, 2])["total_patterns"] == 1


def test_remove_two_patterns_is_one_transaction_and_persists_after_reload(matcher):
    matcher.add_channel_pattern("1", "One", [rule("A"), rule("B", [2, 4], 3), rule("C", [9], 7)], False)
    matcher.set_match_by_tvg_id("1", True)
    matcher.add_channel_pattern("2", "Two", ["A"])
    db = get_db_manager()
    with patch.object(db, "remove_selected_regex_patterns", wraps=db.remove_selected_regex_patterns) as write:
        result = remove(matcher, [selection("A", []), selection("B", [4, 2]), selection("A")], [1, "1"])
        write.assert_called_once()
    assert result["success_count"] == 1 and result["removed_count"] == 2
    assert result["failed_count"] == result["skipped_count"] == 0
    for current in (matcher, RegexChannelMatcher()):
        config = current.get_patterns()["patterns"]["1"]
        assert config["regex_patterns"] == [rule("C", [9], 7)]
        assert config["regex"] == ["C"]
        assert config["enabled"] is False and config["match_by_tvg_id"] is True
        assert current.get_patterns()["patterns"]["2"]["regex"] == ["A"]
    assert remove(matcher, [selection("C", [9])])["removed_count"] == 1
    saved = db.get_channel_regex_config(1)
    assert saved["regex_patterns"] == [] and saved["match_by_tvg_id"] and not saved["enabled"]


def test_remove_respects_new_rules_and_playlist_variants_even_with_stale_cache(matcher):
    matcher.add_channel_pattern("1", "One", [rule("A", [1]), rule("A", [2], 3)])
    db = get_db_manager()
    retained = [rule("A", [2], 3), rule("C", [9], 8)]
    assert db.upsert_channel_regex_config(1, "New name", False, True, [rule("A", [1]), *retained])
    assert remove(matcher, [selection("A", [1])])["removed_count"] == 1
    assert db.get_channel_regex_config(1)["regex_patterns"] == retained
    assert matcher.get_patterns()["patterns"]["1"]["regex_patterns"] == retained
    assert matcher.get_patterns()["patterns"]["1"]["name"] == "New name"


def test_stale_selection_skips_entire_channel_and_last_default_rule_restores_inheritance(matcher):
    for cid in ("1", "2"):
        matcher.add_channel_pattern(cid, "Example", ["A"])
    data = remove(matcher, [selection("A", channels=[1, 2]), selection("B")], [1, 2, 3])
    assert data["skipped_channels"] == [1, 3] and data["success_count"] == 1
    assert RegexChannelMatcher().get_patterns()["patterns"]["1"]["regex"] == ["A"]
    assert get_db_manager().get_channel_regex_config(2) is None


@pytest.mark.parametrize("selected", [True, False])
def test_last_rule_is_not_restored_from_legacy_mirror(matcher, selected):
    matcher._save_patterns({"patterns": {"1": {"name": "One", "regex_patterns": [rule("A")]}}})
    if selected:
        assert remove(matcher, [selection("A")])["removed_count"] == 1
    else:
        matcher.delete_channel_pattern("1")
    assert RegexChannelMatcher().get_patterns()["patterns"] == {}


def test_scoped_row_edit_keeps_other_provider_variants(matcher):
    matcher.add_channel_pattern("1", "Test", [rule("A", [1], 2), rule("A", [2], 9)])
    udi = Mock()
    udi.get_channel_by_id.return_value = {"id": 1, "name": "Test"}
    response = api.bulk_edit_regex_pattern_response(
        payload={"channel_ids": [1], "old_pattern": "A", "old_m3u_accounts": [1],
                 "new_pattern": "B", "new_m3u_accounts": []},
        get_regex_matcher=lambda: matcher, get_udi_manager=lambda: udi,
    )
    assert response.get_json()["success_count"] == 1
    assert get_db_manager().get_channel_regex_config(1)["regex_patterns"] == [
        rule("B", [], 2), rule("A", [2], 9),
    ]


def test_failed_commit_rolls_back_only_that_channel_and_does_not_publish(matcher, monkeypatch):
    for cid in ("1", "2"):
        matcher.add_channel_pattern(cid, "Example", ["A", "B"])
    db = get_db_manager()
    session = db._get_session()
    original = db.session_factory
    def fail_commit():
        session.flush()
        raise RuntimeError("private failure")
    monkeypatch.setattr(session, "commit", fail_commit)
    with patch.object(db, "session_factory", side_effect=[session, original()]):
        data = remove(matcher, [selection("A", channels=[1, 2])], [1, 2])
    assert data["success_count"] == data["failed_count"] == 1
    assert data["failed_channels"][0]["channel_id"] == 1 and "private failure" not in str(data)
    for current in (matcher, RegexChannelMatcher()):
        assert current.get_patterns()["patterns"]["1"]["regex"] == ["A", "B"]
        assert current.get_patterns()["patterns"]["2"]["regex"] == ["B"]


@pytest.mark.parametrize("operation", ["upsert", "delete", "tvg"])
def test_failed_database_methods_keep_cache_and_report_errors(matcher, operation):
    matcher.add_channel_pattern("1", "One", ["A"])
    before = deepcopy(matcher.get_patterns())
    db = get_db_manager()
    if operation == "tvg":
        with patch.object(db, "update_channel_regex_tvg_id", return_value=False), pytest.raises(RuntimeError):
            matcher.set_match_by_tvg_id(1, True)
    else:
        with patch.object(db, f"{operation}_channel_regex_config", return_value=False):
            if operation == "upsert":
                _, status = api.add_regex_pattern_response(
                    payload={"channel_id": 1, "name": "New", "regex": ["B"]},
                    get_regex_matcher=lambda: matcher,
                )
            else:
                matcher.reload_patterns()
                before = deepcopy(matcher.get_patterns())
                _, status = api.delete_regex_pattern_response(channel_id="1", get_regex_matcher=lambda: matcher)
            assert status == 500
    assert matcher.get_patterns() == before
    assert RegexChannelMatcher().get_patterns()["patterns"]["1"]["regex"] == ["A"]


@pytest.mark.parametrize("rows", [
    [], [{"pattern": "A", "channel_ids": [1]}], [selection("A", [True])],
    [selection("A", channels=[2])], [selection("", [])], [selection("A", channels=[False])],
])
def test_invalid_or_unscoped_request_cannot_write(rows, matcher):
    factory = Mock()
    _, status = api.delete_selected_regex_patterns_response(
        payload={"channel_ids": [1], "selected_patterns": rows}, get_regex_matcher=factory,
    )
    assert status == 400
    factory.assert_not_called()


def test_preview_and_apply_only_edit_selected_playlist_variant(matcher):
    other = rule("A", [2], 9)
    matcher.add_channel_pattern("1", "Test", [rule("A", [1], 2), other])
    udi = Mock()
    udi.get_channel_by_id.return_value = {"id": 1, "name": "Test"}
    kwargs = dict(
        payload={"channel_ids": [1], "selected_patterns": [selection("A", [1])],
                 "find_pattern": "A", "replace_pattern": "C", "new_m3u_accounts": [3]},
        get_regex_matcher=lambda: matcher, get_udi_manager=lambda: udi, is_dangerous_regex=lambda _: False,
    )
    preview = api.mass_edit_preview_response(**kwargs).get_json()
    assert preview["total_patterns_affected"] == 1
    change = preview["affected_channels"][0]["affected_patterns"][0]
    assert change["m3u_accounts"] == [1] and change["new_m3u_accounts"] == [3]
    assert api.mass_edit_regex_patterns_response(**kwargs).get_json()["total_patterns_updated"] == 1
    assert get_db_manager().get_channel_regex_config(1)["regex_patterns"] == [rule("C", [3], 2), other]


@pytest.mark.parametrize("kind", ["row", "mass"])
@pytest.mark.parametrize("concurrent", ["add", "delete", "tvg"])
def test_stale_edit_cannot_overwrite_intervening_sql_change(matcher, kind, concurrent):
    matcher.add_channel_pattern("1", "One", [rule("A", [1], 3)])
    db = get_db_manager()

    def update_during_lookup(channel_id):
        # A second matcher can commit while this request is preparing its edit.
        if concurrent == "delete":
            assert db.delete_channel_regex_config(1)
        elif concurrent == "tvg":
            assert db.update_channel_regex_tvg_id(1, True)
        else:
            assert db.upsert_channel_regex_config(
                1, "One", True, False, [rule("A", [1], 3), rule("B", [2], 7)]
            )
        return {"id": 1, "name": "One"}

    udi = Mock()
    udi.get_channel_by_id.side_effect = update_during_lookup
    args = dict(get_udi_manager=lambda: udi, get_regex_matcher=lambda: matcher)
    if kind == "row":
        data = api.bulk_edit_regex_pattern_response(
            payload={"channel_ids": [1], "old_pattern": "A", "new_pattern": "C", "old_m3u_accounts": [1]},
            **args,
        ).get_json()
    else:
        data = api.mass_edit_regex_patterns_response(
            payload={"channel_ids": [1], "selected_patterns": [selection("A", [1])],
                     "find_pattern": "A", "replace_pattern": "C"},
            is_dangerous_regex=lambda _: False, **args,
        ).get_json()
    assert data["success_count"] == 0 and data["stale_channels"] == [1]
    assert data["skipped_count"] == 1 and not data.get("failed_channels")
    configs = matcher.get_patterns()["patterns"]
    assert configs == RegexChannelMatcher().get_patterns()["patterns"]
    if concurrent == "delete":
        assert not configs
    else:
        assert configs["1"]["regex"] == (["A", "B"] if concurrent == "add" else ["A"])
        assert configs["1"]["match_by_tvg_id"] == (concurrent == "tvg")


def test_bulk_add_appends_after_sparse_priorities_in_sql_and_cache(matcher):
    matcher.add_channel_pattern("1", "One", [rule("B", [2], 7), rule("A", [1], 3)])
    udi = Mock()
    udi.get_channel_by_id.return_value = {"id": 1, "name": "One"}
    result = api.add_bulk_regex_patterns_response(
        payload={"channel_ids": [1], "regex_patterns": ["C", "D"]},
        get_regex_matcher=lambda: matcher, get_udi_manager=lambda: udi,
    ).get_json()
    assert result["success_count"] == 1
    for current in (matcher, RegexChannelMatcher()):
        saved = current.get_patterns()["patterns"]["1"]
        assert saved["regex"] == ["A", "B", "C", "D"]
        assert [p["priority"] for p in saved["regex_patterns"]] == [3, 7, 8, 9]
