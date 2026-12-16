"""Only persist verified Shadow switches against the original channel assignment."""

from unittest.mock import Mock

import pytest
import requests

from apps.core import api_utils
from apps.stream import shadow_blank_monitor_service as monitor
from tests.test_shadow_blank_monitor_service import FakeUdi, active_status, make_service


@pytest.fixture
def channel():
    return {"id": 1, "uuid": "uuid-1", "streams": [10, 11, 12]}


@pytest.fixture
def endpoint(monkeypatch, channel):
    """Keep the live Dispatcharr channel independent of StreamFlow's UDI cache."""
    live = {**channel, "streams": list(channel["streams"])}
    fetch = Mock(side_effect=lambda url: dict(live))
    patch = Mock(return_value=Mock(status_code=204))
    udi = Mock()
    monkeypatch.setattr(api_utils, "_get_base_url", lambda: "http://dispatcharr.local")
    monkeypatch.setattr(api_utils, "_get_auth_headers", lambda: {})
    monkeypatch.setattr(api_utils, "fetch_data_from_url", fetch)
    monkeypatch.setattr(api_utils.http_transport, "patch", patch)
    monkeypatch.setattr(api_utils, "get_udi_manager", lambda: udi)
    return live, fetch, patch, udi


def _move(channel):
    return api_utils.move_channel_stream_to_end(
        1, 10, expected_channel_uuid=channel["uuid"], expected_stream_ids=channel["streams"],
    )


def _monitor(tmp_path, channel):
    udi = FakeUdi(statuses=[{"uuid-1": active_status()}], channels=[channel])
    service = make_service(tmp_path, udi=udi, blank_probe=lambda *_: {"blank_detected": True})

    def switch(channel_uuid, *, stream_id):
        # The real verifier must observe the replacement in the proxy status.
        udi.statuses = [{channel_uuid: active_status(stream_id)}]
        return True

    service.switch_stream = switch
    service._uses_default_switch_stream = True
    service.update_config({
        "dry_run": False,
        "confirmation_count": 1,
        "demote_faulty_stream_on_switch": True,
    })
    return service


def _switch_details(service):
    event = service.run_once(force=True)["recent_events"][0]
    assert event["type"] == "switch_success"
    return event["details"]


def test_verified_id_reorders_once_and_refreshes_cache(tmp_path, endpoint, channel):
    live, fetch, patch, udi = endpoint

    def apply(url, *, json, **kw):
        live.update(json)
        return Mock(status_code=204)

    patch.side_effect = apply
    details = _switch_details(_monitor(tmp_path, channel))
    assert details["post_switch_verification_mode"] == "status_stream_id"
    assert details["origin_stream_demoted"] is True
    assert fetch.call_count == 2  # one fresh read, one readback
    patch.assert_called_once_with(
        "http://dispatcharr.local/api/channels/channels/1/",
        headers={}, json={"streams": [11, 12, 10]}, timeout=30, allow_redirects=False,
    )
    udi.update_channel.assert_called_once_with(1, live)


@pytest.mark.parametrize("streams", [[10, 11, 12, 13], [10, 12], [10, 12, 11]])
def test_concurrent_assignment_edit_during_verification_is_preserved(
    tmp_path, endpoint, channel, streams,
):
    live, fetch, patch, _ = endpoint
    service = _monitor(tmp_path, channel)
    verify = service._verify_active_stream_after_switch

    def edit_while_verifying(*args, **kwargs):
        live["streams"] = list(streams)
        channel["streams"][:] = streams  # concurrent UDI refresh must not mutate snapshot
        return verify(*args, **kwargs)

    service._verify_active_stream_after_switch = edit_while_verifying
    assert _switch_details(service)["origin_stream_demoted"] is False
    assert fetch.call_count == 1
    patch.assert_not_called()


@pytest.mark.parametrize("observed", [None, 10, 12])
def test_proxy_recovery_with_unconfirmed_target_does_not_reorder(
    tmp_path, endpoint, channel, observed,
):
    _, fetch, patch, _ = endpoint
    service = _monitor(tmp_path, channel)
    service._verify_active_stream_after_switch = lambda *a, **kw: (
        True, observed, {"post_switch_proxy_probe_accepted": True},
    )
    assert _switch_details(service)["origin_stream_demoted"] is False
    fetch.assert_not_called()
    patch.assert_not_called()


def test_api_acceptance_without_verification_never_reorders(tmp_path, endpoint, channel):
    _, _, patch, _ = endpoint
    service = _monitor(tmp_path, channel)
    service._uses_default_switch_stream = False
    assert _switch_details(service)["origin_stream_demoted"] is False
    patch.assert_not_called()


@pytest.mark.parametrize("stream_id", [None, True, 10.1])
def test_missing_or_malformed_origin_does_not_demote_a_cached_id(tmp_path, endpoint, channel, stream_id):
    _, fetch, patch, _ = endpoint
    service = _monitor(tmp_path, channel)
    target = {"channel_id": 1, "channel_uuid": "uuid-1", "stream_id": 10}
    udi = service.udi_provider()
    udi.statuses = [{"uuid-1": active_status(stream_id)}]
    service._handle_confirmed_blank(udi, target, dict(service._config))
    event = service.get_status()["recent_events"][0]
    assert event["type"] == "switch_success"
    assert event["details"]["origin_stream_demoted"] is False
    fetch.assert_not_called()
    patch.assert_not_called()


@pytest.mark.parametrize("edit", ["cancel", "connection", "scope"])
def test_change_during_authentication_vetoes_write(tmp_path, endpoint, channel, monkeypatch, edit):
    _, fetch, patch, _ = endpoint
    service = _monitor(tmp_path, channel)

    def prepare_headers():
        if edit == "cancel":
            service._stop_event.set()
        elif edit == "connection":
            monkeypatch.setattr(monitor.gate, "generation", monitor.gate.generation + 1)
        else:
            service.update_config({"excluded_channel_uuids": ["uuid-1"]})
        return {}

    monkeypatch.setattr(api_utils, "_get_auth_headers", prepare_headers)
    event = service.run_once(force=True)["recent_events"][0]
    if edit == "scope":
        # The monitor excludes future events for this channel immediately.
        assert event["type"] == "switch_api_completed"
    else:
        assert event["details"]["origin_stream_demoted"] is False
    assert fetch.call_count == 1
    patch.assert_not_called()


@pytest.mark.parametrize("invalid", [
    {"id": 2}, {"id": True}, {"streams": [10, 11, 12.5]}, {"streams": [10, 11, 11]},
    {"streams": [10, True, 12]}, {"streams": [10, 11, -1]},
])
def test_invalid_assignment_never_writes_or_updates_cache(endpoint, channel, invalid):
    live, _, patch, udi = endpoint
    live.update(invalid)
    channel["streams"] = live["streams"]
    assert _move(channel) is False
    patch.assert_not_called()
    udi.update_channel.assert_not_called()


def test_readback_with_replaced_uuid_does_not_claim_success_or_pollute_cache(endpoint, channel):
    live, fetch, patch, udi = endpoint
    replacement = {**live, "uuid": "uuid-2", "streams": [11, 12, 10]}
    fetch.side_effect = [live, replacement, replacement]
    assert _move(channel) is False
    patch.assert_called_once()
    udi.update_channel.assert_not_called()


@pytest.mark.parametrize("status", [307, 401, 403, 429, 503, None])
def test_unsuccessful_or_inconclusive_patch_is_never_replayed(endpoint, channel, status):
    _, fetch, patch, _ = endpoint
    if status is None:
        patch.side_effect = requests.ReadTimeout()
    else:
        patch.return_value.status_code = status
    assert _move(channel) is False
    assert fetch.call_count == 1
    patch.assert_called_once()
    assert patch.call_args.kwargs["allow_redirects"] is False


@pytest.mark.parametrize("invalid", [2, -1, 1.1, [True], {"enabled": True}])
def test_malformed_toggle_cannot_enable_assignment_writes(invalid):
    assert monitor.normalize_config(
        {"demote_faulty_stream_on_switch": invalid}
    )["demote_faulty_stream_on_switch"] is False
