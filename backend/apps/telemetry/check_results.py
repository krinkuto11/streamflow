"""One immutable changelog run per dashboard result query. Never probe live streams."""

import json
from datetime import timezone

RUN_TYPES = ("automation_run", "batch_stream_check", "single_channel_check")
PROBES = {"silence": "silent_audio", "blank": "blank", "freeze": "freeze"}
CATEGORIES = ("working", "failed", "quality", *PROBES, "unchecked")
PAGE_SIZE = 50


def _items(value):
    return (v for v in value if isinstance(v, dict)) if isinstance(value, list) else ()


def _groups(run):
    if run.run_type == "automation_run":
        details = json.loads(run.raw_details or "{}")
        periods = details.get("periods") or (details.get("summary") or {}).get("periods")
        for period in _items(periods):
            for channel in _items(period.get("channels")):
                for step in _items(channel.get("steps")):
                    if step.get("step") == "Quality Check":
                        yield channel, step.get("details") or {}, "checked_streams"
    else:
        for group in _items(json.loads(run.raw_subentries or "[]")):
            if group.get("group") == "check":
                for channel in _items(group.get("items")):
                    yield channel, channel.get("stats") or {}, "stream_details"


def _classify(row, skipped):
    """Report the saved outcome. Optional detectors need positive evidence of a test."""
    status = row.get("status")
    if (skipped or row.get("from_cache") or row.get("provider_limit_skipped")
            or row.get("skip_reason") or status in ("cached", "skipped", "viewer_preempted")):
        return ["unchecked"], list(PROBES)
    causes = {row.get(key) for key in ("quality_reason", "quality_reason_detail", "reason",
                                     "reason_detail", "dead_reason")}
    causes.difference_update((None, "", "none"))
    tags, unknown = [], []
    for tag, field in PROBES.items():
        detected = row.get(field + "_detected")
        if detected is True or status == tag or field in causes:
            tags.append(tag)
        elif (detected is not False or row.get(field + "_probe_ran") is False
              or (tag != "silence" and row.get("visual_probe_incomplete"))):
            unknown.append(tag)
    if status in ("dead", "error", "failed", "offline", "timeout", "unstable", "probe_failed"):
        tags.append("failed")
    if (status in ("low_quality", "incomplete_bitrate", "loop_detected")
            or row.get("loop_detected") or row.get("failed_quality_check")
            or any(t in tags for t in ("blank", "freeze"))
            or causes.intersection({"low_quality", "silent_audio", "blank", "freeze",
                                    "missing_bitrate", "missing_bitrate_after_recheck"})):
        tags.append("quality")
    if not {"failed", "quality"}.intersection(tags):
        if status in ("completed", "revived") and not causes:
            tags.append("working")
        else:
            tags.append("unchecked")
    return tags, unknown


def _rows(run):
    for channel, stats, key in _groups(run):
        # A skipped stream may also be retained as a cached ranking candidate.
        # Avoid counting it twice. Keep independent rows on different channels.
        seen = set()
        for collection in (key, "skipped_streams"):
            for stream in _items(stats.get(collection)):
                sid = stream.get("stream_id", stream.get("id"))
                if sid is not None and str(sid) in seen:
                    continue
                seen.add(str(sid))
                tags, unknown = _classify(stream, collection == "skipped_streams")
                yield channel, stream, sid, tags, unknown


def _name(value):
    if isinstance(value, str) and "://" not in value:
        return value[:256]
    return None


def check_results(run, category=None, page=1):
    """Compute counts and the selected page from the same rows and predicate."""
    counts = dict.fromkeys(CATEGORIES, 0)
    missing = dict.fromkeys(PROBES, 0)
    items, total, matches = [], 0, 0
    start = (page - 1) * PAGE_SIZE
    for channel, stream, sid, tags, unknown in _rows(run):
        total += 1
        for tag in tags:
            counts[tag] += 1
        for tag in unknown:
            missing[tag] += 1
        if category not in tags and category not in ("unchecked_" + tag for tag in unknown):
            continue
        matches += 1
        if start < matches <= start + PAGE_SIZE:
            items.append({
                "channel_id": channel.get("channel_id"), "channel": _name(channel.get("channel_name")),
                "stream_id": sid, "stream": _name(stream.get("stream_name") or stream.get("name")),
                "outcomes": tags, "unverified": unknown,
            })
    timestamp = run.timestamp
    if timestamp and timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    return {
        "run_id": run.id, "type": run.run_type, "timestamp": timestamp.isoformat() if timestamp else None,
        "total": total, "counts": counts, "unverified": missing,
        "category": category, "matches": matches, "page": page, "page_size": PAGE_SIZE,
        "items": items,
    }
