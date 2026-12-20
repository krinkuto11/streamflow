"""Probe the local StreamFlow API without requiring downstream services."""

from http.client import HTTPConnection, HTTPException
import json
import os


def healthy() -> bool:
    try:
        port = int(os.environ.get("API_PORT") or "5000")
        if not 1 <= port <= 65535:
            return False

        # A direct connection ignores proxy settings and never follows redirects.
        connection = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            connection.request("GET", "/api/health")
            with connection.getresponse() as response:
                if response.status != 200:
                    return False
                data = json.loads(response.read(4096))
                return isinstance(data, dict) and data.get("status") == "healthy"
        finally:
            connection.close()
    except (OSError, HTTPException, ValueError):
        return False


if __name__ == "__main__":
    raise SystemExit(0 if healthy() else 1)
