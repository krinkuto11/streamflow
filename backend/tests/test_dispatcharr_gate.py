"""Cross-worker admission, credential rotation and restart recovery."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from unittest.mock import Mock

import pytest
import requests
from flask import Flask

from apps.api import dispatcharr_handlers
from apps.config.dispatcharr_config import DispatcharrConfig
from apps.core import auth, http_transport
from apps.core.dispatcharr_gate import DispatcharrHeaders, DispatcharrPaused, SETTING, gate

BASE = "http://dispatcharr.test"
URL = BASE + "/api/channels/channels/"


def reply(status, data=None, delay=None):
    response = requests.Response()
    response.url = URL
    response.status_code = status
    response._content = json.dumps(data or {}).encode()
    if delay is not None:
        response.headers["Retry-After"] = str(delay)
    return response


@pytest.fixture
def connection(monkeypatch):
    for name in ("API_KEY", "API_KEY_FILE", "AUTH_MODE", "BASE_URL", "USER", "PASS", "PASS_FILE", "TOKEN"):
        monkeypatch.setenv("DISPATCHARR_" + name, "")
        monkeypatch.delenv("DISPATCHARR_" + name)
    settings = {"dispatcharr_config": {"base_url": BASE, "auth_mode": "api_key", "api_key": "old-secret"}}
    db = Mock()
    db.get_system_setting.side_effect = settings.get
    db.set_system_setting.side_effect = lambda name, value: settings.update({name: value}) or True
    monkeypatch.setattr("apps.database.manager.get_db_manager", lambda: db)
    config = DispatcharrConfig()
    monkeypatch.setattr(auth, "get_dispatcharr_config", lambda: config)
    monkeypatch.setattr(gate, "_pause", None)
    monkeypatch.setattr(gate, "_cooldowns", {})
    monkeypatch.setattr(gate, "_pending", False)
    monkeypatch.setattr(gate, "_target", None)
    monkeypatch.setattr(gate, "generation", 0)
    monkeypatch.setattr(auth, "_token_validation_cache", {})
    monkeypatch.setattr(dispatcharr_handlers, "threading", Mock())
    with Flask(__name__).app_context():
        yield config, settings


def save(config, **fields):
    return dispatcharr_handlers.update_dispatcharr_config_response(
        payload=fields, get_dispatcharr_config=lambda: config, get_udi_manager=Mock(),
    )


def test_repeated_settings_edits_do_not_create_external_overrides(connection, monkeypatch):
    config, settings = connection
    for secret in ("key-a", "key-b", "key-c"):
        assert save(config, api_key=secret, password=secret).status_code == 200
        assert config.get_api_key() == config.get_password() == secret
        assert "DISPATCHARR_API_KEY" not in os.environ and "DISPATCHARR_PASS" not in os.environ
    monkeypatch.setenv("DISPATCHARR_API_KEY", "external")
    assert save(config, api_key="ignored")[1] == 409
    assert settings["dispatcharr_config"]["api_key"] == "key-c"
    assert config.get_api_key() == "external"


def test_rejection_pauses_reads_and_writes_across_restart_without_exposing_credentials(connection, monkeypatch):
    config, settings = connection
    session = Mock()
    session.get.return_value = reply(401)
    monkeypatch.setattr(http_transport, "get_session", lambda url: session)
    assert http_transport.get(URL, headers=auth._get_auth_headers()).status_code == 401
    assert gate.status(config)["reason"] == "invalid_api_key"
    assert "old-secret" not in json.dumps([settings[SETTING], gate.status(config)])
    gate._pause = None  # reload persisted state as at process startup
    for method in (http_transport.get, http_transport.post, http_transport.patch, http_transport.delete):
        with pytest.raises(DispatcharrPaused):
            method(URL, headers=auth._get_auth_headers())
    with pytest.raises(DispatcharrPaused):
        http_transport.get(BASE + "/proxy/ts/status", headers=auth._get_auth_headers())
    assert len(session.method_calls) == 1
    # Another connector's headers are intentionally not tagged.
    assert http_transport.get(URL, headers={"X-API-Key": "watcher"}).status_code == 401
    assert len(session.method_calls) == 2


@pytest.mark.parametrize('rotated', [False, True])
def test_startup_respects_rejected_key_and_accepts_replacement(connection, monkeypatch, rotated):
    from apps.udi import startup

    config, _ = connection
    gate.reject(BASE, auth._get_auth_headers(), "invalid_api_key")
    gate._pause = None
    if rotated:
        monkeypatch.setenv("DISPATCHARR_API_KEY", "replacement")
    probe = Mock(return_value=reply(200, {"user_level": 10}))
    monkeypatch.setattr(requests, "get", probe)
    monkeypatch.setattr(startup, "get_dispatcharr_config", lambda: config)
    manager, udi = Mock(), Mock()
    manager.full_check.restart_candidate.return_value = None
    monkeypatch.setattr(startup, "get_udi_manager", lambda: udi)
    startup.startup_udi_refresh(manager)
    assert gate.status(config)["paused"] is not rotated
    assert probe.call_count == udi.initialize.call_count == int(rotated)
    if rotated:
        assert probe.call_args.kwargs["headers"]["X-API-Key"] == "replacement"


def test_new_key_requires_one_admin_probe_before_parallel_writes(connection, monkeypatch):
    config, _ = connection
    gate.reject(BASE, auth._get_auth_headers(), "invalid_api_key")
    save(config, api_key="new-key")
    probe = Mock(return_value=reply(200, {"user_level": 10}))
    monkeypatch.setattr(requests, "get", probe)
    writes = Mock(return_value=reply(200))
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: gate.send(writes, URL, headers=auth._get_auth_headers()), range(12)))
    assert all(r.status_code == 200 for r in results)
    assert writes.call_count == 12
    probe.assert_called_once()
    assert probe.call_args.kwargs["headers"]["X-API-Key"] == "new-key"
    assert not gate.status(config)["paused"]


def test_manual_test_cannot_release_an_unrelated_saved_key(connection, monkeypatch):
    config, _ = connection
    gate.reject(BASE, auth._get_auth_headers(), "invalid_api_key")
    recovered = Mock()
    get = Mock(return_value=reply(200, {"user_level": 10}))
    monkeypatch.setattr(requests, "get", get)
    for secret, paused in (("unsaved", True), ("old-secret", False)):
        result = dispatcharr_handlers.test_dispatcharr_connection_response(
            payload={"api_key": secret}, get_dispatcharr_config=lambda: config, on_recovered=recovered,
        )
        assert result.status_code == 200
        assert gate.status(config)["paused"] == paused
        assert recovered.call_count == int(not paused)
    assert get.call_count == 2


def test_role_failure_blocks_write_but_endpoint_permission_error_does_not(connection, monkeypatch):
    config, _ = connection
    get = Mock(side_effect=[reply(200, {"user_level": 10}), reply(200, {"user_level": 1})])
    monkeypatch.setattr(requests, "get", get)
    access = Mock(return_value=reply(403))
    assert gate.send(access, URL, headers=auth._get_auth_headers()).status_code == 403
    assert not gate.status(config)["paused"]
    gate.reject(BASE, auth._get_auth_headers(), "invalid_api_key")
    save(config, api_key="nonadmin")
    with pytest.raises(DispatcharrPaused):
        gate.send(access, URL, headers=auth._get_auth_headers())
    assert gate.status(config)["reason"] == "admin_required"
    access.assert_called_once()


def test_stale_rejection_and_bearer_expiry_do_not_pause_new_key(connection):
    config, _ = connection
    old = auth._get_auth_headers()
    save(config, api_key="replacement")
    gate.reject(BASE, old, "invalid_api_key")
    assert not gate.status(config)["paused"]
    denied = Mock(return_value=reply(401))
    with pytest.raises(DispatcharrPaused):
        gate.send(denied, URL, headers=old)
    gate.send(denied, URL, headers=DispatcharrHeaders({"Authorization": "Bearer expired"}))
    assert not gate.status(config)["paused"]
    denied.assert_called_once()


@pytest.mark.parametrize("status", [429, 503])
def test_server_delay_shared_by_all_methods_and_probes(connection, monkeypatch, status):
    config, _ = connection
    clock = [1000]
    monkeypatch.setattr("apps.core.dispatcharr_gate.time.monotonic", lambda: clock[0])
    call = Mock(side_effect=[reply(status, delay=127), reply(200), reply(200)])
    gate.send(call, URL, headers=auth._get_auth_headers())
    clock[0] += 126
    assert gate.status(config)["retry_after"] == 1
    with pytest.raises(DispatcharrPaused):
        gate.send(call, BASE + "/proxy/ts/change_stream/5", headers=auth._get_auth_headers())
    for headers in (auth._get_auth_headers(), DispatcharrHeaders({}, manual=True, preview=True)):
        with pytest.raises(DispatcharrPaused):
            gate.send(call, URL, headers=headers)
    assert gate.send(call, "http://another.test/api/test/", headers=auth._get_auth_headers()).ok
    clock[0] += 1
    assert gate.send(call, URL, headers=auth._get_auth_headers()).ok
    assert call.call_count == 3


def test_backoff_is_bounded_and_reset_on_success(connection, monkeypatch):
    config, _ = connection
    clock = [1000]
    monkeypatch.setattr("apps.core.dispatcharr_gate.time.monotonic", lambda: clock[0])
    call = Mock(side_effect=[requests.Timeout(), *[reply(502) for _ in range(7)], reply(200), reply(500)])
    with pytest.raises(requests.Timeout):
        gate.send(call, URL, headers=auth._get_auth_headers())
    for delay in (1, 2, 4, 8, 16, 32, 60, 60):
        assert gate.status(config)["retry_after"] == delay
        assert not gate.status(config)["paused"]
        clock[0] += delay
        gate.send(call, URL, headers=auth._get_auth_headers())
    assert gate.status(config)["retry_after"] == 0
    gate.send(call, URL, headers=auth._get_auth_headers())
    assert gate.status(config)["retry_after"] == 1



@pytest.mark.parametrize("failure", [requests.Timeout(), reply(503)])
def test_rotation_blocks_old_target_and_failed_preflight_cannot_send_post(connection, monkeypatch, failure):
    from apps.core.api_utils import post_request
    config, _ = connection
    save(config, api_key="replacement", base_url="http://new.test")
    probe = Mock(side_effect=[failure])
    session = Mock()
    monkeypatch.setattr(requests, "get", probe)
    monkeypatch.setattr(http_transport, "get_session", lambda url: session)
    with pytest.raises(DispatcharrPaused):
        post_request(URL, {})
    probe.assert_not_called()
    with pytest.raises(DispatcharrPaused):
        post_request("http://new.test/api/test/", {})
    assert probe.call_args.args[0] == "http://new.test/api/accounts/users/me/"
    assert session.method_calls == []


def test_failed_followup_preserves_original_permission_error(connection, monkeypatch):
    monkeypatch.setattr(requests, "get", Mock(side_effect=requests.Timeout()))
    rejected = reply(403)
    assert gate.send(Mock(return_value=rejected), URL, headers=auth._get_auth_headers()) is rejected


def test_connection_change_during_refresh_starts_new_generation(connection, monkeypatch):
    from apps.udi.manager import UDIManager
    config, _ = connection
    manager = UDIManager()
    manager._init_in_progress = True
    manager._init_generation = gate.generation

    def finish_previous(**kwargs):
        save(config, api_key="replacement")
        manager._init_in_progress = False
        return False

    monkeypatch.setattr("apps.udi.manager.get_dispatcharr_config", lambda: config)
    monkeypatch.setattr(manager, "_wait_for_initialization_completion", finish_previous)
    monkeypatch.setattr(manager, "refresh_all", Mock(return_value=True))
    assert manager.initialize(force_refresh=True)
    manager.refresh_all.assert_called_once()
    assert manager._init_generation == gate.generation



@pytest.mark.parametrize("during_fetch", [False, True])
def test_save_resumes_after_real_login_throttle(connection, monkeypatch, during_fetch):
    config, _ = connection
    clock = [1000]
    monkeypatch.setattr("apps.core.dispatcharr_gate.time.monotonic", lambda: clock[0])
    monkeypatch.setattr(dispatcharr_handlers.time, "sleep", lambda delay: clock.__setitem__(0, clock[0] + delay))
    post = Mock(return_value=reply(429, delay=64))
    monkeypatch.setattr(requests, "post", post)

    def test_login():
        response, status = dispatcharr_handlers.test_dispatcharr_connection_response(
            payload={"auth_mode": "credentials", "username": "admin", "password": "fixture"},
            get_dispatcharr_config=lambda: config,
        )
        assert status == 429
        assert response.headers["Retry-After"] == "64"
        assert response.get_json()["retry_after"] == 64

    calls = []

    def initialize(**kwargs):
        calls.append(clock[0])
        if during_fetch and len(calls) == 1:
            test_login()
            return False
        return True

    if not during_fetch:
        test_login()
    save(config, api_key="replacement")
    monkeypatch.setattr(dispatcharr_handlers, "initialize_setup_data", initialize)
    assert dispatcharr_handlers._refresh_saved_connection(
        udi=Mock(), base=BASE, generation=gate.generation, on_initialized=None,
    )
    assert calls == ([1000, 1064] if during_fetch else [1064])
    post.assert_called_once()


def test_superseded_save_does_not_refresh_after_wait(connection, monkeypatch):
    config, _ = connection
    gate.send(Mock(return_value=reply(429, delay=64)), URL, headers=auth._get_auth_headers())
    monkeypatch.setattr(dispatcharr_handlers.time, "sleep", lambda delay: save(config, api_key="another-key"))
    udi = Mock()
    assert not dispatcharr_handlers._refresh_saved_connection(
        udi=udi, base=BASE, generation=gate.generation, on_initialized=None,
    )
    udi.initialize.assert_not_called()
