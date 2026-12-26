"""Small Docker Engine client restricted to inspection and restart."""

from dataclasses import dataclass
from datetime import datetime
import http.client
import json
import re
import socket


SOCKET = "/var/run/docker.sock"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
FULL_ID = re.compile(r"[a-f0-9]{64}")
HELPER_LABEL = "org.streamflow.actions.helper"
ALLOW_LABEL = "org.streamflow.actions.allow"
INSPECT_LIMIT = 1024 * 1024


class Missing(Exception):
    pass


class Denied(Exception):
    pass


class LocalConnection(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(SOCKET)


def _inspect(name):
    if not NAME.fullmatch(name):
        raise Denied
    conn = LocalConnection("localhost", timeout=3)
    try:
        conn.request("GET", f"/v1.44/containers/{name}/json")
        response = conn.getresponse()
        if response.status == 404:
            raise Missing
        if response.status != 200:
            raise OSError()
        body = response.read(INSPECT_LIMIT + 1)
        if len(body) > INSPECT_LIMIT:
            raise OSError()
        return json.loads(body)
    finally:
        conn.close()


@dataclass(frozen=True)
class Container:
    id: str
    running: bool
    started: float
    health: str


class Engine:
    def __init__(self, hostname):
        # The default Docker hostname is the short ID. Verify it rather than
        # trusting a configurable environment variable or an arbitrary name.
        if not re.fullmatch(r"[a-f0-9]{12}", hostname):
            raise Denied
        own = _inspect(hostname)
        self._own_id = own["Id"]
        if (not FULL_ID.fullmatch(self._own_id) or not self._own_id.startswith(hostname)
                or own["Config"]["Labels"].get(HELPER_LABEL) != "true"):
            raise Denied

    def inspect(self, name, alias):
        data = _inspect(name)
        labels = data["Config"].get("Labels") or {}
        container_id = data["Id"]
        if (data["Name"] != "/" + name or not FULL_ID.fullmatch(container_id)
                or container_id == self._own_id or HELPER_LABEL in labels
                or labels.get(ALLOW_LABEL) != alias):
            raise Denied
        state = data["State"]
        running = (state.get("Running") is True and state["Status"] == "running"
                   and not any(state.get(key) for key in ("Paused", "Restarting", "Dead")))
        if not running:
            return Container(container_id, False, 0, "unhealthy")
        started = datetime.fromisoformat(state["StartedAt"].replace("Z", "+00:00"))
        if started.tzinfo is None:
            raise Denied
        health = (state.get("Health") or {}).get("Status", "missing")
        if health not in {"healthy", "starting", "unhealthy", "missing"}:
            health = "unknown"
        return Container(container_id, True, started.timestamp(), health)

    def restart(self, container_id):
        # Address the exact inspected ID, even if a different container has
        # taken over its name. No caller-supplied paths, flags or parameters.
        if not FULL_ID.fullmatch(container_id) or container_id == self._own_id:
            raise Denied
        conn = LocalConnection("localhost", timeout=15)
        try:
            conn.request("POST", f"/v1.44/containers/{container_id}/restart?t=10", body=b"")
            status = conn.getresponse().status
            if status == 204:
                return "succeeded"
            return "failed" if status in {400, 403, 404, 409} else "unknown"
        finally:
            conn.close()
