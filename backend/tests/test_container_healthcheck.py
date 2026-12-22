from http.client import BadStatusLine
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts import healthcheck


REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def connection(monkeypatch):
    monkeypatch.delenv("API_PORT", raising=False)
    monkeypatch.setenv("http_proxy", "http://proxy.invalid:8080")
    with patch.object(healthcheck, "HTTPConnection") as factory:
        yield factory


@pytest.mark.parametrize("configured, expected", [(None, 5000), ("", 5000), ("8123", 8123)])
def test_healthcheck_connects_directly_to_local_api(connection, monkeypatch, configured, expected):
    if configured is not None:
        monkeypatch.setenv("API_PORT", configured)
    client = connection.return_value
    response = client.getresponse.return_value.__enter__.return_value
    response.status = 200
    response.read.return_value = b'{"status":"healthy","live":true}'

    assert healthcheck.healthy()
    connection.assert_called_once_with("127.0.0.1", expected, timeout=5)
    client.request.assert_called_once_with("GET", "/api/health")
    client.close.assert_called_once()


@pytest.mark.parametrize("status, body", [
    (503, b'{"status":"healthy"}'),
    (302, b'{"status":"healthy"}'),
    (200, b'{"status":"unhealthy"}'),
    (200, b"<html>wrong service</html>"),
])
def test_healthcheck_rejects_errors_and_unexpected_responses(connection, status, body):
    response = connection.return_value.getresponse.return_value.__enter__.return_value
    response.status = status
    response.read.return_value = body
    assert not healthcheck.healthy()
    connection.return_value.close.assert_called_once()


@pytest.mark.parametrize("error", [ConnectionRefusedError(), TimeoutError(), BadStatusLine("oops")])
def test_healthcheck_fails_on_unreachable_or_wrong_port(connection, monkeypatch, error):
    monkeypatch.setenv("API_PORT", "8124")
    connection.return_value.request.side_effect = error
    assert not healthcheck.healthy()
    connection.return_value.close.assert_called_once()


@pytest.mark.parametrize("port", ["0", "65536", "5000/elsewhere"])
def test_healthcheck_rejects_invalid_port_before_connecting(connection, monkeypatch, port):
    monkeypatch.setenv("API_PORT", port)
    assert not healthcheck.healthy()
    connection.assert_not_called()


@pytest.mark.parametrize("compose", ["docker-compose.yml", "docker-compose.dev.yml"])
def test_compose_uses_python_healthcheck(compose):
    content = (REPO_ROOT / compose).read_text(encoding="utf-8")
    assert 'test: ["CMD", "python3", "scripts/healthcheck.py"]' in content
    assert "timeout: 10s" in content
