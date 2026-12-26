"""Pure validation and review of channel regex configuration transfers."""

from collections import Counter, defaultdict, deque
import hashlib
import json
import re

from apps.automation.intentional_user_regex import compile_user_regex
from apps.automation.regex_settings import normalize_channel_regex_global_settings
from apps.automation.regex_validation import is_dangerous_regex
from apps.automation.stream_matching import _search_pattern

MAX_BYTES = 8 * 1024 * 1024


class InvalidImport(ValueError):
    """Only operator-safe messages, never expressions, URLs or response bodies."""


def _require(condition, message):
    if not condition:
        raise InvalidImport(message)


def _unique_keys(items):
    result = {}
    for key, value in items:
        _require(key not in result, "Duplicate JSON key. Each channel and field must appear only once.")
        result[key] = value
    return result


def read_json(text):
    _require(isinstance(text, str), "Provide the original JSON file as text.")
    try:
        _require(len(text.encode("utf-8")) <= MAX_BYTES, "The file exceeds 8 MiB.")
        return json.loads(text.lstrip("\ufeff"), object_pairs_hook=_unique_keys)
    except InvalidImport:
        raise
    except (ValueError, RecursionError):
        raise InvalidImport("Select a nonempty UTF-8 JSON file.") from None


def valid_id(value):
    return (type(value) in (str, int) and bool(re.fullmatch(r"[1-9][0-9]{0,15}", str(value)))
            and int(value) <= 9007199254740991)


def _accounts(ids, where):
    if ids is None:
        return None
    _require(isinstance(ids, list) and all(valid_id(i) for i in ids),
             f"{where} must have a list of positive M3U account IDs or null.")
    result = [int(i) for i in ids]
    _require(len(set(result)) == len(result), f"{where} repeats an M3U account ID.")
    return result


def _text(value):
    return isinstance(value, str) and "\0" not in value and not re.search(r"[\ud800-\udfff]", value)


def _channel(cid, config):
    where = f"Channel #{cid}"
    fields = {"name", "enabled", "match_by_tvg_id", "regex_patterns", "regex", "m3u_accounts"}
    _require(isinstance(config, dict) and config.keys() <= fields, f"{where} has an invalid or unknown field.")
    _require(_text(config.get("name", "")), f"{where} has an invalid name.")
    for key in ("enabled", "match_by_tvg_id"):
        _require(type(config.get(key, False)) is bool, f"{where} needs a boolean {key} value.")
    raw = config.get("regex_patterns", config.get("regex"))
    # TVG-only configurations produced by StreamFlow can legitimately have no rules.
    _require(isinstance(raw, list) and (raw or "match_by_tvg_id" in config),
             f"{where} needs a list of rules or an explicit TVG-ID setting.")
    bindings = _accounts(config.get("m3u_accounts"), where)
    rules = []
    for index, value in enumerate(raw, 1):
        label = f"{where}, rule {index}"
        item = {"pattern": value} if isinstance(value, str) else value
        _require(isinstance(item, dict) and item.keys() <= {"pattern", "priority", "m3u_accounts"},
                 f"{label} has an invalid or unknown field.")
        expression = item.get("pattern")
        priority = item.get("priority", 0)
        _require(_text(expression) and expression.strip(), f"{label} needs a nonempty expression.")
        _require(type(priority) is int and 0 <= priority <= 2147483647,
                 f"{label} needs a nonnegative integer priority.")
        try:
            compile_user_regex(expression.replace("CHANNEL_NAME", "PLACEHOLDER"))
        except (re.error, ValueError, OverflowError, RecursionError):
            raise InvalidImport(f"{label} has an invalid regular expression.") from None
        _require(not is_dangerous_regex(expression), f"{label} contains unsafe nested quantifiers.")
        ids = _accounts(item.get("m3u_accounts", bindings), label)
        rules.append({"pattern": expression, "priority": priority, "m3u_accounts": ids})
    # Older UI downloads include this derived list alongside the richer objects.
    if "regex_patterns" in config and "regex" in config:
        _require(config["regex"] == [r["pattern"] for r in rules], f"{where} has conflicting rule lists.")
    return {"name": config.get("name", ""), "enabled": config.get("enabled", True),
            "match_by_tvg_id": config.get("match_by_tvg_id", False),
            "regex_patterns": sorted(rules, key=lambda rule: rule["priority"])}


def validate_document(data):
    _require(isinstance(data, dict) and data.keys() <= {"patterns", "global_settings", "identity"},
             "Expected a regex export with no unknown fields.")
    patterns = data.get("patterns")
    _require(isinstance(patterns, dict) and patterns, "The file must contain at least one channel in patterns.")
    _require(all(valid_id(cid) for cid in patterns), "Channel IDs must be positive integers without leading zeros.")
    settings = data.get("global_settings", {})
    _require(isinstance(settings, dict) and settings.keys() <= {"case_sensitive", "require_exact_match"}
             and all(type(value) is bool for value in settings.values()), "Invalid global matching settings.")
    identity = data.get("identity", {})
    _require(isinstance(identity, dict) and identity.keys() <= {"channel_uuids", "provider_names", "provider_refs"},
             "Invalid identity section.")
    for field in ("channel_uuids", "provider_names", "provider_refs"):
        entries = identity.get(field, {})
        _require(isinstance(entries, dict) and all(valid_id(k) and _text(v) and v.strip() for k, v in entries.items()),
                 f"Invalid {field} in the identity section.")
    _require(all(re.fullmatch(r"[a-f0-9]{64}", ref) for ref in identity.get("provider_refs", {}).values()),
             "Invalid provider reference.")
    return {**data, "patterns": {cid: _channel(cid, cfg) for cid, cfg in patterns.items()}}


def referenced_accounts(patterns):
    references = defaultdict(set)
    for cid, config in patterns.items():
        for rule in config["regex_patterns"]:
            for aid in rule["m3u_accounts"] or []:
                references[str(aid)].add(cid)
    return references


def export_identity(patterns, inventory):
    channels, providers = inventory["channels"], inventory["providers"]
    references = inventory.get("provider_refs", {})
    ids = referenced_accounts(patterns)
    return {
        "channel_uuids": {cid: channels[cid]["uuid"] for cid in patterns if channels.get(cid, {}).get("uuid")},
        "provider_names": {aid: providers[aid] for aid in ids if aid in providers},
        "provider_refs": {aid: references[aid] for aid in ids if aid in references},
    }


def _conflicts(document, inventory):
    identity = document.get("identity", {})
    for cid, config in document["patterns"].items():
        channel = inventory["channels"].get(cid)
        uuid = identity.get("channel_uuids", {}).get(cid)
        reason = None
        if not channel:
            reason = "unknown"
        elif uuid and uuid != channel["uuid"]:
            reason = "uuid"
        elif not config["name"].strip():
            reason = "unnamed"
        elif config["name"] != channel["name"]:
            reason = "name"
        if reason:
            yield dict(key=f"channel:{cid}", reason=reason, previous=config["name"],
                       current=channel["name"] if channel else None, channels=[cid])
    for aid, ids in referenced_accounts(document["patterns"]).items():
        previous = identity.get("provider_names", {}).get(aid)
        current = inventory["providers"].get(aid)
        ref = identity.get("provider_refs", {}).get(aid)
        different = ref and ref != inventory.get("provider_refs", {}).get(aid)
        if not current or previous != current or different:
            reason = ("unknown" if not current else "provider_changed" if different else
                      "name" if previous else "unnamed")
            yield dict(key=f"provider:{aid}", reason=reason, previous=previous, current=current,
                       channels=sorted(ids, key=int))


def _rule_diff(before, after):
    """Pair exact rules first. Never let an insertion shift every subsequent comparison."""
    remaining = set(range(len(before)))
    paired = {}
    for key in (lambda r: (r["pattern"], r["priority"], tuple(r["m3u_accounts"] or ())),
                lambda r: r["pattern"], lambda r: r["priority"]):
        candidates = defaultdict(deque)
        for i in sorted(remaining):
            candidates[key(before[i])].append(i)
        for j, rule in enumerate(after):
            if j not in paired and candidates[key(rule)]:
                i = candidates[key(rule)].popleft()
                paired[j] = i
                remaining.remove(i)
    # Equal priorities use insertion order. Show changes of that order even
    # when each rule considered in isolation is an exact match.
    old_rank = _tie_positions(before)
    new_rank = _tie_positions(after)
    for j, rule in enumerate(after):
        i = paired.get(j)
        old = before[i] if i is not None else None
        state = "added" if old is None else "unchanged" if old == rule else "changed"
        change = dict(status=state, before=old, after=rule)
        if old is not None and old["priority"] == rule["priority"] and old_rank[i] != new_rank[j]:
            change.update(status="changed", previous_position=old_rank[i], position=new_rank[j])
        yield change
    for i in sorted(remaining):
        yield dict(status="deleted", before=before[i], after=None)


def _tie_positions(rules):
    positions = []
    seen = Counter()
    for rule in rules:
        seen[rule["priority"]] += 1
        positions.append(seen[rule["priority"]])
    return positions


def _info(config):
    if config is not None:
        return {key: config[key] for key in ("name", "enabled", "match_by_tvg_id")}


def prepare_import(document, mode, current, inventory):
    """Build the review and the exact prospective SQL state from one snapshot."""
    _require(mode in ("merge", "replace"), "Choose merge or replace.")
    incoming = document["patterns"]
    old = current["patterns"]
    updated = dict(old) if mode == "merge" else {}
    for cid, config in incoming.items():
        channel = inventory["channels"].get(cid)
        # A conflicting identity still requires an explicit approval before commit.
        updated[cid] = {**config, "name": channel["name"] if channel else config["name"]}
    settings = current["global_settings"]
    if mode == "replace" and "global_settings" in document:
        settings = normalize_channel_regex_global_settings(document["global_settings"])
    # Validate what the matcher will actually see, including expansion of
    # CHANNEL_NAME and literal spaces, without performing any stream searches.
    for cid in incoming:
        for index, rule in enumerate(updated[cid]["regex_patterns"], 1):
            expanded = _search_pattern(rule["pattern"], updated[cid]["name"])
            if expanded != rule["pattern"]:
                try:
                    compile_user_regex(expanded, case_sensitive=settings["case_sensitive"])
                except (re.error, ValueError, OverflowError, RecursionError):
                    raise InvalidImport(f"Channel #{cid}, rule {index} is invalid after expansion.") from None
                _require(not is_dangerous_regex(expanded),
                         f"Channel #{cid}, rule {index} has unsafe nested quantifiers after expansion.")
    channels = []
    counts = Counter()
    rule_counts = Counter()
    for cid in sorted(set(incoming) | (old.keys() - updated.keys())):
        previous, new = old.get(cid), updated.get(cid)
        state = ("added" if previous is None else "deleted" if new is None else
                 "unchanged" if previous == new else "changed")
        counts[state] += 1
        rules = list(_rule_diff((previous or {}).get("regex_patterns", []), (new or {}).get("regex_patterns", [])))
        rule_counts.update(row["status"] for row in rules)
        channels.append(dict(id=cid, status=state, before=_info(previous), after=_info(new), rules=rules))
    references = referenced_accounts(old) | referenced_accounts(incoming)
    fingerprint = json.dumps([mode, document, current, inventory], sort_keys=True, separators=(",", ":"))
    review = {
        "mode": mode, "token": hashlib.sha256(fingerprint.encode()).hexdigest(),
        "counts": dict(counts), "rule_counts": dict(rule_counts), "channels": channels,
        "conflicts": list(_conflicts(document, inventory)),
        "providers": {aid: inventory["providers"].get(aid) for aid in references},
        "global_settings": {"before": current["global_settings"], "after": settings},
    }
    return review, {"patterns": updated, "global_settings": settings}
