"""Preserve one admission record per scheduled source, independently of rank."""


def account_fields(source):
    """Capture only the numeric account from this run's inventory, never a display name."""
    value = source.get("m3u_account_id") or source.get("m3u_account")
    if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 19:
        value = int(value)
    if type(value) is int and 0 < value < 2**63:
        return {"m3u_account_id": value}
    return {}


def bind_report_accounts(streams, *collections):
    """Cached and skipped rows may not have an admission record at all."""
    sources = {str(item["id"]): item for item in streams}
    for rows in collections:
        for row in rows:
            if (row.get("provider_check") or {}).get("account_id") or row.get("m3u_account_id"):
                continue
            sid = row.get("stream_id", row.get("id"))
            row.update(account_fields(sources.get(str(sid), {})))


def collect_provider_reports(results, stream_stats, active_skips, plans):
    """Keep cached scores in the ranked report and account for omitted probes.

    An exact-source viewer can arrive after inventory. In that case the caller
    has already added a protected row, so attach its timing without adding a
    second skip. Provider limits applied after scoring can also drop measured
    rows. Keep only the timing for these, leaving existing score counts alone.
    """
    ranked = {item["stream_id"]: item for item in stream_stats}
    skipped = {item["id"]: dict(item) for item in active_skips}
    filtered = []
    for result in results:
        stream_id = result["stream_id"]
        report = result.get("provider_check")
        if not result.get("provider_limit_skipped"):
            if stream_id not in ranked and report and not result.get("cached"):
                filtered.append(report)
            continue

        if stream_id in ranked:
            row = ranked[stream_id]
            row["from_cache"] = True
        elif stream_id in skipped:
            row = skipped[stream_id]
        else:
            row = skipped[stream_id] = {
                "id": stream_id, "stream_id": stream_id,
                "name": result.get("stream_name"), "status": "skipped",
            }
        row["provider_limit_skipped"] = True
        row.setdefault("reason_detail", result.get("reason_detail"))
        row.setdefault("skip_reason", result.get("skipped_reason") or result.get("reason_detail"))
        if report:
            row["provider_check"] = {**plans[stream_id].report, **report}
    return list(skipped.values()), filtered
