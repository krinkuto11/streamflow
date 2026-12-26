from unittest.mock import Mock, patch

import pytest
import requests
from flask import Flask

from apps.api import meta_handlers as meta


@pytest.fixture
def environment(monkeypatch):
    monkeypatch.setattr(meta, "_env_cache", {})
    with Flask(__name__).app_context(), patch.object(meta.requests, "get") as get:
        yield get


def reply(**data):
    response = Mock()
    response.json.return_value = data
    return response


def test_cache_country_and_ip_together(environment):
    environment.side_effect = [reply(ip="2001:db8::1", country="nl"), reply(ip="192.0.2.1")]
    result = meta.get_environment_response().get_json()
    assert result["country_code"] == "NL" and result["public_ip"] == "2001:db8::1"
    assert meta.get_environment_response().get_json() == result
    assert environment.call_count == 1
    meta._env_cache["fetched_at"] -= 901
    changed = meta.get_environment_response().get_json()
    assert changed["country_code"] is None and changed["public_ip"] == "192.0.2.1"


def test_invalid_result_falls_back_to_ip_only(environment):
    environment.side_effect = [reply(ip="not an address"), reply(ip="192.0.2.2")]
    assert meta.get_environment_response().get_json()["public_ip"] == "192.0.2.2"
    assert meta.get_environment_response().get_json()["country_code"] is None
    assert environment.call_count == 2


def test_failure_cached_without_exposing_errors(environment):
    environment.side_effect = requests.Timeout("private detail")
    for _ in range(2):
        result = meta.get_environment_response().get_json()
        assert result["public_ip"] is None and result["country_code"] is None
    assert environment.call_count == 2
