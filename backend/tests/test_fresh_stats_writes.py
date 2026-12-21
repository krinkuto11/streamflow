"""Verify whole-field statistics writes against a changing Dispatcharr snapshot."""

from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
import requests

from apps.core import api_utils, stream_stats_snapshot
from apps.stream.stream_checker_service import StreamCheckerService
from apps.stream.stream_monitoring_service import StreamMonitoringService


BASE = "http://dispatcharr.invalid"


def response(rows, status=200):
    return Mock(status_code=status, json=Mock(return_value=rows))


def item(sid, channel=4):
    return {"stream_id": sid, "channel_id": channel, "stream_stats": {"quality_score": 0.8}}


@pytest.fixture
def remote(monkeypatch):
    cache = {i: {"id": i, "stream_stats": {"join_prebuffer_seconds": 1, "old": True}}
             for i in range(1, 5)}
    udi = Mock()
    udi.fetcher.base_url = BASE
    udi.get_stream_by_id.side_effect = cache.get
    udi.update_stream.side_effect = lambda sid, row: cache.update({sid: row})
    get = Mock()
    patch = Mock(return_value=response(None, 204))
    monkeypatch.setattr(api_utils, "_get_base_url", lambda: BASE)
    monkeypatch.setattr(api_utils, "get_udi_manager", lambda: udi)
    monkeypatch.setattr(api_utils, "patch_request", patch)
    monkeypatch.setattr(stream_stats_snapshot.http_transport, "get", get)
    monkeypatch.setattr(stream_stats_snapshot, "_get_auth_headers", lambda: {})
    return SimpleNamespace(
        udi=udi, get=get, patch=patch, bulk=udi.fetcher.fetch_streams_by_ids, cache=cache,
    )


def test_each_batch_reads_fresh_channel_stats_without_replaying_stale_metadata(remote):
    latest = {"join_prebuffer_seconds": 8.5, "extra": {"provider": 2}}
    remote.get.side_effect = [
        response([{"id": 2, "stream_stats": None}, {"id": 1, "stream_stats": latest}]),
        response([{"id": 3, "stream_stats": '{"audio_streams":[{"index":1}]}'}]),
    ]
    assert api_utils.batch_update_stream_stats([item(1), item(2), item(3)], batch_size=2) == (3, 0)
    assert [c.args[0] for c in remote.get.call_args_list] == [
        BASE + "/api/channels/channels/4/streams/stats/?ids=1,2",
        BASE + "/api/channels/channels/4/streams/stats/?ids=3",
    ]
    remote.bulk.assert_not_called()
    assert remote.cache[1]["stream_stats"] == {**latest, "quality_score": 0.8}
    assert remote.cache[2]["stream_stats"] == {"quality_score": 0.8}
    assert remote.cache[3]["stream_stats"]["audio_streams"] == [{"index": 1}]
    assert "quality_score" not in latest
    assert remote.patch.call_args_list[0].args[1] == {"stream_stats": remote.cache[1]["stream_stats"]}


@pytest.mark.parametrize("status", [404, 405])
def test_legacy_channel_route_uses_one_bulk_read(remote, status):
    remote.get.return_value = response({}, status)
    remote.bulk.return_value = [{"id": 1, "stream_stats": {"join_prebuffer_seconds": 2}}]
    assert api_utils.batch_update_stream_stats([item(1), item(2)]) == (1, 1)
    remote.bulk.assert_called_once_with([1, 2])
    assert remote.cache[1]["stream_stats"]["join_prebuffer_seconds"] == 2
    assert "quality_score" not in remote.cache[2]["stream_stats"]


def test_missing_assignment_reads_only_unassigned_ids(remote):
    remote.get.return_value = response([{"id": 1, "stream_stats": {}}])
    remote.bulk.return_value = [{"id": 2, "stream_stats": {"extra": True}}]
    assert api_utils.batch_update_stream_stats([item(1), item(2)]) == (2, 0)
    remote.bulk.assert_called_once_with([2])
    assert remote.cache[2]["stream_stats"]["extra"] is True


@pytest.mark.parametrize("rows", [
    None, {}, [{"id": 1}], [{"id": 1, "stream_stats": "broken"}],
    [{"id": 1, "stream_stats": []}], [{"id": 2, "stream_stats": {}}],
    [{"id": True, "stream_stats": {}}], [{"id": 1, "stream_stats": {}}] * 2,
])
def test_untrusted_read_never_clears_foreign_data(remote, rows):
    remote.get.return_value = response(rows)
    assert api_utils.batch_update_stream_stats([item(1)]) == (0, 1)
    remote.patch.assert_not_called()
    remote.bulk.assert_not_called()
    remote.udi.update_stream.assert_not_called()


@pytest.mark.parametrize("status", [301, 403, 429, 500])
def test_permission_or_transport_error_does_not_fall_back_to_stale_cache(remote, status):
    remote.get.return_value = response({}, status)
    assert api_utils.batch_update_stream_stats([item(1)]) == (0, 1)
    remote.patch.assert_not_called()
    remote.bulk.assert_not_called()


def test_changed_scope_prevents_a_write(remote):
    def rotate(*args, **kwargs):
        remote.udi.fetcher.base_url = "http://new.invalid"
        return response([{"id": 1, "stream_stats": {}}])
    remote.get.side_effect = rotate
    assert api_utils.batch_update_stream_stats([item(1)]) == (0, 1)
    remote.patch.assert_not_called()


def test_ambiguous_patch_is_not_replayed_for_a_duplicate_stream(remote):
    remote.get.return_value = response([{"id": 1, "stream_stats": {}}])
    remote.patch.side_effect = requests.ReadTimeout()
    assert api_utils.batch_update_stream_stats([item(1), item(1)]) == (0, 2)
    assert remote.patch.call_count == 1
    assert remote.patch.call_args.kwargs["max_retries"] == 0
    remote.udi.update_stream.assert_not_called()


def test_single_probe_preserves_dispatcharr_prebuffer_without_channel(remote):
    service = object.__new__(StreamCheckerService)
    remote.bulk.return_value = [{"id": 1, "stream_stats": {"join_prebuffer_seconds": 7}}]
    assert service._update_stream_stats({"stream_id": 1, "bitrate_kbps": 4120})
    remote.get.assert_not_called()
    remote.bulk.assert_called_once_with([1])
    assert remote.cache[1]["stream_stats"]["join_prebuffer_seconds"] == 7
    assert remote.cache[1]["stream_stats"]["ffmpeg_output_bitrate"] == 4120


def test_quality_batch_and_monitoring_use_the_channel_and_latest_stats(remote):
    checker = object.__new__(StreamCheckerService)
    monitor = object.__new__(StreamMonitoringService)
    remote.get.side_effect = [
        response([{"id": 1, "stream_stats": {"join_prebuffer_seconds": 2}}]),
        response([{"id": 1, "stream_stats": {"join_prebuffer_seconds": 5}}]),
    ]
    payload = checker._prepare_stream_stats_for_batch({
        "stream_id": 1, "channel_id": 4, "resolution": "1920x1080",
    })
    assert api_utils.batch_update_stream_stats([payload]) == (1, 0)
    info = SimpleNamespace(is_quarantined=False, width=None, height=None, fps=None, bitrate=4180)
    monitor._sync_stream_stats([SimpleNamespace(channel_id=4, streams={1: info})])
    remote.bulk.assert_not_called()
    assert remote.get.call_count == 2
    assert remote.cache[1]["stream_stats"] == {
        "join_prebuffer_seconds": 5, "ffmpeg_output_bitrate": 4180,
    }


def test_mixed_session_writes_read_once_and_keep_acknowledged_updates(remote):
    remote.bulk.return_value = [{"id": i, "stream_stats": {}} for i in [1, 2]]
    third = {"channel_id": 5, "stream_id": 1, "stream_stats": {"resolution": "1280x720"}}
    assert api_utils.batch_update_stream_stats([item(1), item(2, 5), third]) == (3, 0)
    assert remote.bulk.call_args_list == [call([1, 2])]
    remote.get.assert_not_called()
    assert remote.cache[1]["stream_stats"] == {"quality_score": 0.8, "resolution": "1280x720"}
