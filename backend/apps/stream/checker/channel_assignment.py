"""Reconstruct cached candidates and plan assignment IDs without publishing changes."""

import logging

from apps.core.stream_stats_utils import extract_stream_stats

logger = logging.getLogger("apps.stream.stream_checker_service")


def cached_candidate(
    service, stream, plan, *, channel_id, channel_name, reuse_check,
    priority_m3u_ids, priority_mode, scoring_weights,
):
    """Evaluate the old measurement with current thresholds without renewing grace."""
    stream_id = stream['id']
    # Reconstruct a minimal 'analyzed' object from stored stats
    # This allows standard scoring and sorting logic to work
    stream_stats = service._load_stream_stats_blob(stream)
    extracted_cached_stats = extract_stream_stats(stream)
    current_cached_bitrate = extracted_cached_stats.get(
        'bitrate_kbps'
    )

    # Map stored stats back to analysis keys. A bitrate kept
    # in Dispatcharr beside an incomplete marker is ranking
    # history only, never the current cached measurement.
    cached_analyzed = {
        'stream_id': stream_id,
        'stream_url': stream.get('url'),
        'stream_name': stream.get('name'),
        'bitrate_kbps': current_cached_bitrate,
        'scoring_bitrate_kbps': (
            service._previous_stream_bitrate(stream)
            if current_cached_bitrate is None
            else None
        ),
        'resolution': stream_stats.get('resolution', 'N/A'),
        'fps': stream_stats.get('source_fps', 0),
        'startup_time_ms': stream_stats.get('startup_time_ms'),
        'video_codec': extracted_cached_stats['video_codec'],
        'audio_codec': stream_stats.get('audio_codec', 'N/A'),
        'audio_stream_present': stream_stats.get('audio_stream_present'),
        'hdr_format': stream_stats.get('hdr_format'),
        'blank_probe_ran': stream_stats.get('blank_probe_ran', False),
        'blank_detected': stream_stats.get('blank_detected', False),
        'blank_duration_secs': stream_stats.get('blank_duration_secs'),
        'blank_ratio': stream_stats.get('blank_ratio'),
        'freeze_probe_ran': stream_stats.get('freeze_probe_ran', False),
        'freeze_detected': stream_stats.get('freeze_detected', False),
        'freeze_duration_secs': stream_stats.get('freeze_duration_secs'),
        'freeze_ratio': stream_stats.get('freeze_ratio'),
        'status': 'cached',
        'channel_id': channel_id,
        'channel_name': channel_name,
        'score': 0.0 # Will be calculated below
    }
    for field in (
        'quality_reason',
        'quality_reason_detail',
        'quality_reason_context',
    ):
        if field in stream_stats:
            cached_analyzed[field] = stream_stats.get(field)
    service._copy_bitrate_recheck_report_fields(
        cached_analyzed,
        stream_stats,
    )

    if reuse_check is not None and stream_id in reuse_check.reused:
        cached_analyzed['measurement_checked_at'] = reuse_check.checked_at(stream_id)

    # Check cached measurements against today's profile without
    # updating the tracker or treating them as freshly probed.
    silence_policy = plan.policy
    silence_failure = silence_policy.evaluate(
        cached_analyzed, stream, plan.evidence(stream_stats), cached=True,
    ) if silence_policy else None
    service._classify_cached_for_ranking(
        cached_analyzed, channel_id, plan.thresholds, silence_failure=silence_failure,
    )
    score = service._calculate_stream_score(cached_analyzed, priority_m3u_ids, priority_mode, scoring_weights)
    cached_analyzed['score'] = score
    return cached_analyzed


def plan_assignment(
    service, *, channel_name, streams, analyzed_streams, results, targeted,
    current_stream_ids, assigned_stream_ids, custom_stream_ids, protected_active_stream_ids,
    stream_limit, provider_stream_limit, dead_stream_removal_enabled, dead_stream_ids,
):
    """Apply membership, viewer protections and limits before the guarded write."""
    reordered_ids = [s.get('stream_id') for s in analyzed_streams if s.get('stream_id') is not None]
    # Keep unmeasured assignments in place on a normal check. A
    # targeted new-source check must still avoid promoting them.
    unmeasured = {
        row['stream_id'] for row in results
        if row.get('provider_limit_skipped') and not row.get('cached')
        and row.get('reason_detail') in {
            'provider_capacity', 'active_viewers', 'shadow_watchers',
            'provider_usage_unavailable', 'viewer_preempted',
        }
    } if not targeted else set()
    reordered_ids = service._merge_protected_stream_order(
        current_stream_ids,
        reordered_ids,
        protected_active_stream_ids | unmeasured,
    )
    # Dead streams have already been filtered from analyzed_streams if removal is enabled
    # If removal is disabled, allow them to remain in the channel

    # Compare with the loaded cache IDs, not reordered_ids: the latter has
    # already been truncated by the profile stream limit.
    _uncached_ids = service._get_uncached_channel_stream_ids(
        assigned_stream_ids,
        set(current_stream_ids) | set(custom_stream_ids),
        dead_stream_removal_enabled,
        dead_stream_ids,
    )
    if _uncached_ids:
        logger.warning(
            f"Channel {channel_name}: {len(_uncached_ids)} stream ID(s) were assigned "
            f"to the channel but absent from the UDI stream cache (stale cache?). "
            f"Preserving in write-back to avoid accidental removal: "
            f"{_uncached_ids[:5]}{'...' if len(_uncached_ids) > 5 else ''}"
        )
        reordered_ids.extend(_uncached_ids)
    reordered_ids = service._limit_write_back_stream_ids(
        reordered_ids,
        stream_limit,
        protected_active_stream_ids,
        provider_stream_limit=provider_stream_limit,
        stream_provider_ids={item['id']: service._get_stream_m3u_account_id(item)
                             for item in streams},
    )

    protected_write_stream_ids = set(protected_active_stream_ids)
    if custom_stream_ids:
        reordered_ids = service._append_custom_stream_ids(reordered_ids, custom_stream_ids)
        protected_write_stream_ids |= set(custom_stream_ids)
    return reordered_ids, protected_write_stream_ids
