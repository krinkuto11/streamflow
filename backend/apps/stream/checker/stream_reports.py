"""Format current measurements consistently for batch and direct checks."""

from apps.core.stream_stats_utils import extract_stream_stats, format_stream_stats_for_display
from apps.stream.quality_report_fields import VISUAL_PROBE_REPORT_FIELDS
from apps.stream.silence_policy import SILENT_AUDIO_REPORT_FIELDS
from .provider_reports import account_fields


_FAILED = {"blank", "freeze", "low_quality", "offline", "error", "failed", "timeout"}


def _failure_status(reason):
    return reason if reason in ("blank", "freeze", "low_quality") else "dead"


def _media_fields(source):
    extracted = extract_stream_stats(source)
    formatted = format_stream_stats_for_display(extracted)
    return {
        "resolution": formatted["resolution"],
        "fps": formatted["fps"],
        "video_codec": formatted["video_codec"],
        "audio_codec": formatted.get("audio_codec", "N/A"),
        "bitrate": formatted["bitrate"],
        "hdr_format": extracted.get("hdr_format"),
    }


def probe_fields(analyzed, stored=None):
    """Direct reports may fall back to stored visual results per detector.

    The audio and admission reports always belong to the current result.
    Never reuse these from a previous measurement.
    """
    current = analyzed or {}
    fallback = stored or {}
    visual = current if stored is None or "visual_probe_ran" in current else fallback
    fields = {key: visual[key] for key in VISUAL_PROBE_REPORT_FIELDS if key in visual}
    if (current.get("_probe_checked_at") and not current.get("cached")
            and not current.get("provider_limit_skipped") and current.get("status") != "cached"):
        fields["checked_at"] = current["_probe_checked_at"]
    for key in (*SILENT_AUDIO_REPORT_FIELDS, "audio_health", "provider_check"):
        if key in current:
            fields[key] = current[key]
    for detector in ("loop", "blank", "freeze"):
        ran = f"{detector}_probe_ran"
        source = current if current.get(ran) else fallback
        if source.get(ran):
            fields[ran] = True
            for suffix in ("detected", "duration_secs", "ratio"):
                if detector == "loop" and suffix == "ratio":
                    continue
                field = f"{detector}_{suffix}"
                fields[field] = source.get(field)
    return fields


def checked_stream_row(service, analyzed, *, dead_ids, revived_ids, udi):
    """Preserve causes for removed sources and keep the resolved account name."""
    stream_id = analyzed.get("stream_id")
    media = _media_fields(analyzed)
    # A subsequent single-channel report uses this name before UDI refresh.
    analyzed["m3u_account"] = service._get_m3u_account_name(stream_id, udi)
    row = {
        "stream_id": stream_id,
        "stream_name": analyzed.get("stream_name"),
        "score_breakdown": analyzed.get("score_breakdown"),
        "m3u_account": analyzed["m3u_account"],
        **media,
    }
    if analyzed.get("cached") or analyzed.get("status") == "cached":
        row["from_cache"] = True
    if stream_id in dead_ids:
        row["status"] = _failure_status(analyzed.get("dead_reason"))
        if analyzed.get("dead_reason") == "revival_disabled":
            row.update(quality_reason="revival_disabled", quality_reason_detail="revival_disabled")
    elif stream_id in revived_ids:
        row["status"] = "revived"
        row["score"] = round(analyzed.get("score", 0), 2)
    elif analyzed.get("reason_detail") == "viewer_preempted":
        row["status"] = "viewer_preempted"
    else:
        if service._has_incomplete_bitrate_measurement(analyzed):
            service._apply_incomplete_bitrate_status(row, analyzed)
        else:
            row["status"] = "completed"
        row["score"] = round(analyzed.get("score", 0), 2)
    if analyzed.get("quality_reason") and analyzed["quality_reason"] != "none":
        for field in ("quality_reason", "quality_reason_detail", "quality_reason_context"):
            row[field] = analyzed.get(field)
    row.update(probe_fields(analyzed))
    service._copy_bitrate_recheck_report_fields(row, analyzed)
    return {key: value for key, value in row.items() if value is not None}


def _single_score(service, stream, stored, analyzed, profile):
    # In-memory scoring includes the current profile, loop penalties and
    # source priority. Only unmeasured sources require a fallback calculation.
    if analyzed and analyzed.get("score") is not None:
        return analyzed["score"], analyzed.get("score_breakdown") or None
    sample = {
        "stream_id": stream.get("id"),
        "stream_name": stream.get("name", "Unknown"),
        "stream_url": stream.get("url", ""),
        "resolution": stored.get("resolution", "0x0"),
        "fps": stored.get("source_fps", 0),
        "video_codec": stored.get("video_codec", "N/A"),
        "audio_codec": stored.get("audio_codec", "N/A"),
        "audio_stream_present": stored.get("audio_stream_present"),
        "bitrate_kbps": stored.get("ffmpeg_output_bitrate", 0),
        "blank_probe_ran": stored.get("blank_probe_ran", False),
        "blank_detected": stored.get("blank_detected", False),
        "freeze_probe_ran": stored.get("freeze_probe_ran", False),
        "freeze_detected": stored.get("freeze_detected", False),
    }
    weights = (profile or {}).get("scoring_weights") or {}
    if weights.get("audio_codecs"):
        score = service._calculate_stream_score(sample, scoring_weights=weights)
    else:
        score = service._calculate_stream_score(sample)
    return score, (analyzed or {}).get("score_breakdown") or sample.get("score_breakdown")


def _single_outcome(service, row, analyzed, dead_entry):
    current, dead = analyzed or {}, dead_entry or {}
    quality = current.get("quality_reason")
    detail = current.get("quality_reason_detail")
    if quality == "none":
        quality = None
    if detail == "none":
        detail = None
    reason = current.get("dead_reason") or dead.get("reason") or dead.get("dead_reason")
    reason_detail = (current.get("dead_reason_detail") or detail or
                     dead.get("reason_detail") or dead.get("dead_reason_detail"))
    if current.get("reason_detail") == "viewer_preempted":
        row.update(status="viewer_preempted", reason="viewer_preempted", reason_detail="viewer_preempted")
    elif reason:
        row.update(status=_failure_status(reason), reason=reason, reason_detail=reason_detail or reason,
                   quality_reason=quality or reason, quality_reason_detail=detail or reason_detail or reason)
    elif quality in _FAILED:
        row.update(status=_failure_status(quality), reason=quality, reason_detail=detail or quality,
                   quality_reason=quality, quality_reason_detail=detail or quality)
    elif row.get("blank_detected") is True or row.get("freeze_detected") is True:
        cause = "blank" if row.get("blank_detected") is True else "freeze"
        row.update(status=cause, reason=cause, reason_detail=cause, quality_reason=cause,
                   quality_reason_detail=cause)
    elif service._has_incomplete_bitrate_measurement(analyzed):
        service._apply_incomplete_bitrate_status(row, analyzed)
    else:
        row["status"] = "completed"
        if quality:
            row.update(quality_reason=quality, quality_reason_detail=detail)


def single_stream_row(service, stream, analyzed, dead_entry, *, profile, udi):
    """Combine post-check assignment metadata with authoritative in-memory probes."""
    media = _media_fields(service._current_probe_stats_source(stream, analyzed))
    stored = service._load_stream_stats_blob(stream)
    score, breakdown = _single_score(service, stream, stored, analyzed, profile)
    account = (analyzed or {}).get("m3u_account") or None
    if not account and service._get_stream_m3u_account_id(stream):
        account = service._get_m3u_account_name(stream.get("id"), udi)
    row = {
        "stream_id": stream.get("id"),
        "stream_name": stream.get("name", "Unknown"),
        **media,
        "score": score,
        "score_breakdown": breakdown,
        "m3u_account": account,
        **account_fields(stream),
        **probe_fields(analyzed, stored),
    }
    # Viewer-protected sources can remain assigned without a probe result.
    # Render their persisted stats without renewing measurement history.
    if analyzed is None or analyzed.get("cached") or analyzed.get("status") == "cached":
        row["from_cache"] = True
    if analyzed and analyzed.get("provider_limit_skipped"):
        row["provider_limit_skipped"] = True
    if analyzed:
        service._copy_bitrate_recheck_report_fields(row, analyzed)
    _single_outcome(service, row, analyzed, dead_entry)
    return row
