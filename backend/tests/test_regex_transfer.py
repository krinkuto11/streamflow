"""Review, write and rollback against the isolated SQL fixture. No live requests."""

from copy import deepcopy
import json
import threading
from unittest.mock import Mock

from flask import Flask, make_response
import pytest

from apps.api import regex_transfer_handlers as api
from apps.automation.automated_stream_manager import RegexChannelMatcher
from apps.automation import regex_inventory as live
from apps.core.dispatcharr_gate import gate
from apps.database.manager import get_db_manager


def rule(text, ids=None, priority=0):
    return {"pattern": text, "m3u_accounts": ids, "priority": priority}


def channel(name, *rules):
    return {"name": name, "regex_patterns": list(rules), "enabled": True, "match_by_tvg_id": False}


@pytest.fixture
def inventory(monkeypatch):
    snapshot = {
        "channels": {"1": {"name": "Alpha", "uuid": "uuid-1"},
                     "2": {"name": "Beta", "uuid": "uuid-2"},
                     "3": {"name": "Gamma", "uuid": "uuid-3"}},
        "providers": {"8": "A", "9": "B"}, "generation": gate.generation,
    }
    monkeypatch.setattr(api, "live_inventory", lambda: deepcopy(snapshot))
    return snapshot


@pytest.fixture
def review(inventory):
    db = get_db_manager()
    assert db.upsert_channel_regex_config("1", "Alpha", True, False, [
        rule("keep", [8]), rule("old", [9], 1), rule("delete", None, 2),
    ])
    assert db.upsert_channel_regex_config("2", "Beta", True, False, [rule("Beta")])
    matcher = RegexChannelMatcher.__new__(RegexChannelMatcher)
    matcher.lock = threading.RLock()
    matcher.channel_patterns = db.regex_snapshot()

    def invoke(doc, *, operation="preview", mode="merge", expected=200, **extra):
        raw = doc if isinstance(doc, str) else json.dumps(doc)
        payload = raw.encode() if operation == "legacy" else {"document": raw, "mode": mode, **extra}
        response = make_response(api.import_regex_patterns_response(
            payload=payload, get_regex_matcher=lambda: matcher, operation=operation,
        ))
        assert response.status_code == expected, response.get_json()
        return response.get_json()

    invoke.matcher = matcher
    with Flask(__name__).app_context():
        yield invoke


def export():
    return api.export_regex_patterns_response(with_inventory=True).get_json()


def test_round_trip_and_changed_inventory(review):
    original = get_db_manager().regex_snapshot()
    assert api.export_regex_patterns_response().get_json() == original
    file = export()
    assert file["identity"] == {"channel_uuids": {"1": "uuid-1", "2": "uuid-2"},
                                "provider_names": {"8": "A", "9": "B"}, "provider_refs": {}}
    plan = review(file)
    assert plan["counts"] == {"unchanged": 2} and plan["rule_counts"] == {"unchanged": 4}
    assert not plan["conflicts"]
    review(file, operation="apply", token=plan["token"])
    assert get_db_manager().regex_snapshot() == original
    assert review.matcher.channel_patterns["patterns"]["1"]["regex"] == ["keep", "old", "delete"]


def test_merge_updates_whole_channel_and_preserves_others_and_global_settings(review):
    file = export()
    file["patterns"].pop("2")
    file["patterns"]["1"] = channel("Alpha", rule("new", [9], 5), rule("keep", [8]), rule("old", [8], 4))
    file["patterns"]["3"] = channel("Gamma", rule("^CHANNEL_NAME$"))
    file["global_settings"]["case_sensitive"] = False
    plan = review(file)
    assert plan["counts"] == {"added": 1, "changed": 1}
    assert plan["rule_counts"] == {"added": 2, "changed": 1, "deleted": 1, "unchanged": 1}
    assert plan["channels"][0]["rules"][1] == {
        "status": "changed", "before": rule("old", [9], 1), "after": rule("old", [8], 4)}
    assert plan["global_settings"]["before"] == plan["global_settings"]["after"]
    review(file, operation="apply", token=plan["token"])
    result = export()
    assert result["patterns"]["1"]["regex_patterns"] == [rule("keep", [8]), rule("old", [8], 4), rule("new", [9], 5)]
    assert result["patterns"]["2"] == channel("Beta", rule("Beta"))
    assert result["patterns"]["3"] == file["patterns"]["3"]
    assert result["global_settings"]["case_sensitive"] is True


def test_replace_requires_current_exact_count_and_previews_global_settings(review):
    before = export()
    file = deepcopy(before)
    file["patterns"].pop("1")
    file["global_settings"]["case_sensitive"] = False
    plan = review(file, mode="replace")
    assert plan["counts"] == {"unchanged": 1, "deleted": 1}
    assert plan["rule_counts"] == {"unchanged": 1, "deleted": 3}
    assert not plan["global_settings"]["after"]["case_sensitive"]
    for invalid in [None, False, True, 0, "1", 2]:
        review(file, mode="replace", operation="apply", token=plan["token"], confirm_replace=invalid, expected=400)
    assert export() == before
    review(file, mode="replace", operation="apply", token=plan["token"], confirm_replace=1)
    assert export()["patterns"] == file["patterns"]
    assert export()["global_settings"] == file["global_settings"]
    fresh = review(file, mode="replace")
    review(file, mode="replace", operation="apply", token=fresh["token"], expected=400)


def test_manual_identity_review_required_for_legacy_and_conflicting_ids(review):
    file = {"patterns": {
        "1": {"name": "Beta", "regex": ["^Alpha$"], "m3u_accounts": [8, 9]},
        "2": {"name": "Beta", "regex_patterns": ["B"]},
    }, "identity": {"provider_names": {"8": "Old A"}, "channel_uuids": {"2": "other"}}}
    before = export()
    plan = review(file)
    assert {item["key"]: item["reason"] for item in plan["conflicts"]} == {
        "channel:1": "name", "channel:2": "uuid", "provider:8": "name", "provider:9": "unnamed",
    }
    assert plan["channels"][0]["after"]["name"] == "Alpha"
    keys = [item["key"] for item in plan["conflicts"]]
    review(file, operation="apply", token=plan["token"], confirmations=keys[:-1], expected=409)
    review(file, operation="legacy", expected=409)
    assert export() == before
    review(file, operation="apply", token=plan["token"], confirmations=keys)
    assert export()["patterns"]["1"] == channel("Alpha", rule("^Alpha$", [8, 9]))


def test_unknown_ids_cannot_be_confirmed_or_resolved_by_name(review):
    before = export()
    file = {"patterns": {"67": channel("Alpha", rule("bad", [71]))}}
    plan = review(file)
    assert [row["reason"] for row in plan["conflicts"]] == ["unknown", "unknown"]
    review(file, operation="apply", token=plan["token"], confirmations=["channel:67", "provider:71"], expected=409)
    review(file, operation="legacy", expected=409)
    assert before == export()


def test_same_name_and_id_still_require_review_if_the_account_was_recreated(review, inventory):
    inventory["provider_refs"] = {"8": "a" * 64}
    file = export()
    inventory["provider_refs"]["8"] = "b" * 64
    plan = review(file)
    assert plan["conflicts"][0]["reason"] == "provider_changed"
    review(file, operation="apply", token=plan["token"], expected=409)
    review(file, operation="legacy", expected=409)


def test_duplicate_priorities_keep_order_and_expose_reordering(review):
    file = {"patterns": {"1": channel("Alpha", rule("first"), rule("second"), rule("second"))}}
    review(file, operation="legacy")
    file["patterns"]["1"]["regex_patterns"].reverse()
    plan = review(file)
    assert plan["rule_counts"] == {"changed": 3}
    assert plan["channels"][0]["rules"][-1]["position"] == 3
    review(file, operation="apply", token=plan["token"])
    assert export()["patterns"]["1"] == file["patterns"]["1"]


def test_reject_expansion_which_cannot_compile_in_the_stream_matcher(review):
    # A literal space expands to a whitespace quantifier, invalid inside a lookbehind.
    doc = {"patterns": {"1": channel("Alpha", rule("(?<=a b)c"))}}
    assert "after expansion" in review(doc, expected=400)["error"]


def test_tvguide_only_row_has_no_patterns_and_is_still_importable(review):
    db = get_db_manager()
    assert db.update_channel_regex_tvg_id("3", True)
    doc = export()
    plan = review(doc)
    assert plan["conflicts"][0]["key"] == "channel:3"
    review(doc, operation="apply", token=plan["token"], confirmations=["channel:3"])
    assert export()["patterns"]["3"]["match_by_tvg_id"]


def test_legacy_direct_route_still_replaces_and_supports_ui_export_with_both_rule_lists(review):
    file = {"patterns": {"1": {**channel("Alpha", rule("abc", [9])), "regex": ["abc"]}}}
    assert review(file)["conflicts"][0]["reason"] == "unnamed"
    response = review(file, operation="legacy")
    assert response == {"message": "Successfully imported 1 patterns", "pattern_count": 1}
    assert export()["patterns"] == {"1": channel("Alpha", rule("abc", [9]))}


@pytest.mark.parametrize("file", [
    "", "{", "null", "[]", '{"patterns": {}, "patterns": {}}', {"patterns": {}},
    {"patterns": {"0": channel("Alpha", rule("x"))}},
    {"patterns": {"01": channel("Alpha", rule("x"))}},
    {"patterns": {"1": {"regex_patterns": []}}},
    {"patterns": {"1": {"regex": ["ok"], "enabled": 0}}},
    {"patterns": {"1": {"regex": ["ok"], "regex_patterns": ["bad"]}}},
    {"patterns": {"1": channel("Alpha", rule("x"))}, "global_settings": {"case_sensitive": "true"}},
    {"patterns": {"1": channel("Alpha", rule("x"))}, "identity": {"provider_names": {"8": False}}},
])
def test_bad_files_are_rejected_before_fetch_or_write(review, file, monkeypatch):
    before = get_db_manager().regex_snapshot()
    fetch = Mock()
    monkeypatch.setattr(api, "live_inventory", fetch)
    review(file, expected=400)
    review(file, operation="legacy", expected=400)
    fetch.assert_not_called()
    assert get_db_manager().regex_snapshot() == before


@pytest.mark.parametrize("invalid", [
    "(", " ", "(x+)+", 0, None, rule("a", [True]), rule("a", [-1]), rule("a", "8"),
    rule("a", [8, "8"]), rule("a", [], True), rule("a", [], -1), rule("a", [], 9999999999999),
])
def test_invalid_last_rule_rejects_all_channels(review, invalid):
    before = export()
    doc = {"patterns": {"1": channel("Alpha", rule("new")), "2": channel("Beta", rule("valid"), invalid)}}
    assert "Channel #2, rule 2" in review(doc, expected=400)["error"]
    review(doc, operation="legacy", expected=400)
    assert export() == before


@pytest.mark.parametrize("change", ["document", "mode", "provider", "uuid", "channel", "rules", "settings"])
def test_writes_check_both_live_lists_and_sql_state_again(review, inventory, change):
    file = export()
    token = review(file)["token"]
    db = get_db_manager()
    if change == "document":
        file["patterns"]["1"]["enabled"] = False
    elif change == "provider":
        inventory["providers"]["8"] = "New"
    elif change == "uuid":
        inventory["channels"]["1"]["uuid"] = "different"
    elif change == "channel":
        inventory["channels"].pop("2")
    elif change == "rules":
        db.delete_channel_regex_config("1")
    elif change == "settings":
        db.set_system_setting("channel_regex_global_settings", {"case_sensitive": False})
    expected = export()
    result = review(file, operation="apply", token=token, expected=409,
                    mode="replace" if change == "mode" else "merge")
    assert result["code"] == "stale_preview"
    assert export() == expected


def test_sql_race_after_inventory_refresh_preserves_the_concurrent_edit(review, monkeypatch):
    db = get_db_manager()
    original = db.commit_regex_import

    def change_during_apply(before, after):
        db.delete_channel_regex_config("1")
        original(before, after)

    monkeypatch.setattr(db, "commit_regex_import", change_during_apply)
    file = export()
    review(file, operation="apply", token=review(file)["token"], expected=409)
    assert list(export()["patterns"]) == ["2"]


def test_last_sql_statement_failure_rolls_back_changes_deletions_settings_and_cache(review, clean_test_db):
    from sqlalchemy import event

    def interrupt(_connection, _cursor, statement, *_):
        if statement.startswith("INSERT INTO system_settings"):
            raise RuntimeError("credential-canary")

    before = export()
    cache = deepcopy(review.matcher.channel_patterns)
    document = {"patterns": {"1": channel("Alpha", rule("changed"))}, "global_settings": {"case_sensitive": False}}
    token = review(document, mode="replace")["token"]
    event.listen(clean_test_db, "before_cursor_execute", interrupt)
    try:
        error = review(document, mode="replace", token=token, operation="apply", confirm_replace=1, expected=500)
    finally:
        event.remove(clean_test_db, "before_cursor_execute", interrupt)
    assert "credential-canary" not in str(error)
    assert before == export() and cache == review.matcher.channel_patterns


@pytest.fixture
def transport(monkeypatch):
    monkeypatch.setattr(live.auth, "_get_base_url", lambda: "https://dispatch.invalid/")
    monkeypatch.setattr(live.auth, "_get_auth_headers", lambda: {"Authorization": "secret"})
    monkeypatch.setattr(live.auth, "_validate_auth_headers", lambda _: True)
    get = Mock()
    monkeypatch.setattr(live.http_transport, "get", get)
    return get


def reply(data):
    response = Mock(status_code=200)
    response.json.return_value = data
    return response


def test_live_inventory_follows_count_never_external_page_urls_or_raw_account_details(transport):
    transport.side_effect = [
        reply({"results": [{"id": 8, "name": "Alpha", "uuid": "a"}], "count": 2, "next": "https://invalid/"}),
        reply({"results": [{"id": 9, "name": "Beta"}], "count": 2, "next": None}),
        reply([{"id": 6, "name": "Test", "password": "no", "server_url": "private"}]),
    ]
    inventory = live.live_inventory()
    assert list(inventory["channels"]) == ["8", "9"]
    assert inventory["providers"] == {"6": "Test"}
    assert len(inventory["provider_refs"]["6"]) == 64
    assert all(value not in str(inventory) for value in ("private", "password", "dispatch.invalid", "secret"))
    assert all(call.args[0].startswith("https://dispatch.invalid/api/") for call in transport.call_args_list)
    assert transport.call_args_list[1].kwargs["params"]["page"] == 2
    assert "visibility_filter=all" in transport.call_args_list[0].args[0]


@pytest.mark.parametrize("invalid", [
    None, {"count": 2, "results": [], "next": None}, {"results": []}, [{"id": True, "name": "A"}],
    [{"id": 8, "name": "A"}, {"id": 8, "name": "B"}], [{"id": 8, "name": ""}],
])
def test_incomplete_or_duplicate_inventory_blocks_import(transport, invalid):
    transport.side_effect = [reply([]), reply(invalid)]
    with pytest.raises(live.InventoryUnavailable):
        live.live_inventory()


def test_large_import_does_not_read_each_channel_separately(review, inventory, clean_test_db):
    from sqlalchemy import event

    doc = {"patterns": {}}
    for i in range(10, 310):
        name = f"Channel {i}"
        inventory["channels"][str(i)] = {"name": name, "uuid": None}
        doc["patterns"][str(i)] = channel(name, rule(str(i)))
    review(doc, operation="legacy")
    for item in doc["patterns"].values():
        item["enabled"] = False
    statements = []

    def count_reads(_connection, _cursor, statement, *_):
        if statement.startswith("SELECT"):
            statements.append(statement)

    event.listen(clean_test_db, "before_cursor_execute", count_reads)
    try:
        review(doc, operation="legacy")
    finally:
        event.remove(clean_test_db, "before_cursor_execute", count_reads)
    assert len(statements) < 12
    assert get_db_manager().regex_snapshot()["patterns"] == doc["patterns"]
