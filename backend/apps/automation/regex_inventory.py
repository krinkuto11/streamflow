"""Live, minimal Dispatcharr identity inventory for regex transfer reviews."""

import hashlib
import time

from apps.automation.regex_transfer import valid_id
from apps.core import auth, http_transport
from apps.core.dispatcharr_gate import gate


class InventoryUnavailable(Exception):
    """No authoritative inventory. Never substitute cached or partial data."""


def _pages(base, path, headers, deadline):
    total = None
    seen = 0
    page = 1
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise InventoryUnavailable
        response = http_transport.get(
            base + path, headers=headers, allow_redirects=False, timeout=min(remaining, 10),
            params={"page": page, "page_size": 1000},
        )
        if response.status_code != 200:
            raise InventoryUnavailable
        payload = response.json()
        # The accounts endpoint normally returns a plain list.
        if page == 1 and isinstance(payload, list):
            yield from payload
            return
        if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
            raise InventoryUnavailable
        count = payload.get("count")
        if type(count) is not int or count < 0 or (total is not None and count != total):
            raise InventoryUnavailable
        total = count
        rows = payload["results"]
        seen += len(rows)
        if seen > total or (seen < total and not rows):
            raise InventoryUnavailable
        if "next" in payload and bool(payload["next"]) != (seen < total):
            raise InventoryUnavailable
        yield from rows
        if seen == total:
            return
        # Never forward credentials to a server-supplied next URL.
        page += 1


def _validated(rows):
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or not valid_id(row.get("id")):
            raise InventoryUnavailable
        key = str(row["id"])
        name = row.get("name")
        if key in seen or not isinstance(name, str) or not name.strip():
            raise InventoryUnavailable
        seen.add(key)
        yield key, name, row


def live_inventory():
    generation = gate.generation
    deadline = time.monotonic() + 40
    try:
        base = auth._get_base_url().rstrip("/")
        headers = auth._get_auth_headers()
        if not auth._validate_auth_headers(headers):
            raise InventoryUnavailable
        channels = {}
        rows = _pages(base, "/api/channels/channels/?visibility_filter=all", headers, deadline)
        for key, name, row in _validated(rows):
            uuid = row.get("uuid")
            if uuid is not None and not isinstance(uuid, str):
                raise InventoryUnavailable
            channels[key] = {"name": name, "uuid": uuid}
        providers, references = {}, {}
        for key, name, row in _validated(_pages(base, "/api/m3u/accounts/", headers, deadline)):
            providers[key] = name
            # A reused numeric ID may even carry the same display name. Compare
            # the origin and creation marker without exporting URLs or credentials.
            created = row.get("created_at") or ""
            if not isinstance(created, str):
                raise InventoryUnavailable
            references[key] = hashlib.sha256(f"{base}|{key}|{created}".encode()).hexdigest()
        if generation != gate.generation or time.monotonic() > deadline:
            raise InventoryUnavailable
        return dict(channels=channels, providers=providers, provider_refs=references,
                    generation=generation, target=hashlib.sha256(base.encode()).hexdigest())
    except Exception:
        # Keep network errors, endpoint URLs and credentials out of the report.
        raise InventoryUnavailable from None
