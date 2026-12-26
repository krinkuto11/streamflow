"""Build the period breakdown without mutating automation or scheduling state."""

from collections import Counter

from apps.automation.run_timings import RunTimings, skipped_count
from apps.core.stream_stats_utils import format_bitrate, format_fps, parse_bitrate_value, parse_fps_value


def summarize_channel_visibility_events(events):
    hidden_channels = set()
    ready_channels = set()
    changed_events = 0
    for event in events or []:
        if not isinstance(event, dict) or not event.get("changed"):
            continue
        changed_events += 1
        channel_key = event.get("channel_id") or event.get("channel_ref")
        if channel_key in (None, ""):
            channel_key = f"event-{changed_events}"
        action = event.get("action")
        if action == "hidden":
            hidden_channels.add(str(channel_key))
        elif action == "unhidden":
            ready_channels.add(str(channel_key))
    return {
        "channels_hidden": len(hidden_channels),
        "channels_ready": len(ready_channels),
        "channel_visibility_changed": changed_events,
    }

def _step_has_impact(step):
    details = step['details']
    if step['step'] == 'Quality Check':
        return (
            any(details.get(key, 0) > 0 for key in (
                'dead_streams_count', 'blank_streams_count', 'freeze_streams_count',
                'revived_streams_count', 'skipped_streams_count',
            ))
            or any(not row.get('from_cache') or row.get('provider_limit_skipped')
                   for row in details.get('checked_streams', []))
        )
    if step['step'] == 'Validation':
        return details.get('removed_count', 0) > 0
    if step['step'] == 'Assignment':
        return details.get('added_count', 0) > 0
    return step['step'] == 'Channel Visibility' and bool(details.get('changed'))


def _scope_skips(result, targets):
    """Keep ranking rows but report skips only for streams the run selected."""
    skipped = result.get('skipped_streams')
    if not skipped:
        return result
    selected = None if targets is None else {str(sid) for sid in targets}
    rows = []
    for row in skipped:
        if selected is not None and str(row.get('id', row.get('stream_id'))) not in selected:
            continue
        # A grace skip carries only identity fields. Checkpoints omit names.
        if selected is None and row.keys() <= {'id', 'name', 'm3u_account_id'}:
            row = {**row, 'skip_reason': 'grace_period'}
        rows.append(row)
    return {**result, 'skipped_streams': rows}


def build_run_report(
    *, duration_str, channels_with_periods, run_snapshot, active_periods, profiles,
    validation_details, assignment_details, channel_visibility_events, check_results,
    matching_periods, quality_periods, failed_refresh_requests, refresh_degraded,
    refresh_success, refreshed_accounts, provider_refresh_failed_count,
    target_stream_ids=None,
):
    run_results = {
        'duration': duration_str,
        'total_channels': channels_with_periods,
        'run_snapshot': run_snapshot,
        'periods': [],
        'total_streams': 0,
        'streams_analyzed': 0,
        'good_streams': 0,
        'dead_streams': 0,
        'blank_streams': 0,
        'freeze_streams': 0,
        'streams_revived': 0,
        'added_streams': 0,
        'removed_streams': 0,
        'avg_bitrate': 'N/A',
        'avg_resolution': 'N/A',
        'avg_fps': 'N/A'
    }

    # Aggregate stats counters
    agg_bitrates = []
    agg_fps = []
    agg_resolutions = []
    total_streams_count = 0
    streams_analyzed_count = 0
    good_streams_count = 0
    dead_streams_count = 0
    blank_streams_count = 0
    freeze_streams_count = 0
    revived_streams_count = 0
    added_streams_count = 0
    removed_streams_count = 0
    quality_visibility_events = []
    timings = RunTimings()

    # Map channel IDs to their results
    val_map = {str(d['channel_id']): d for d in validation_details}
    assign_map = {str(d['channel_id']): d for d in assignment_details}

    for (p_id, p_name), p_data in active_periods.items():
        period_entry = {
            'period_id': p_id,
            'period_name': p_name,
            'channels': []
        }

        for channel in p_data['channels']:
            c_id = str(channel.get('id'))
            c_name = channel.get('name', f'Channel {c_id}')

            # Fetch logo URL
            logo_url = None
            logo_id = channel.get('logo_id')
            if logo_id:
                logo_url = f"/api/channels/logos/{logo_id}/cache"

            steps = []

            # Step 1: Playlist Refresh (if relevant for this period's profile)
            profile_id = p_data['channel_profile_ids'].get(int(c_id))
            profile = profiles.get(profile_id)
            retry = p_data.get('scheduler_retry') or {}
            refresh_due = not retry or retry.get('exhausted')
            if refresh_due and profile and profile.get('m3u_update', {}).get('enabled', False):
                steps.append({
                    'step': 'Playlist Refresh',
                    'status': (
                        'warning'
                        if refresh_success and refresh_degraded
                        else 'success'
                        if refresh_success
                        else ('skipped' if not refreshed_accounts else 'failed')
                    ),
                    'details': {
                        'accounts': refreshed_accounts,
                        'failed_refresh_requests': len(failed_refresh_requests),
                        'provider_refresh_failed_count': provider_refresh_failed_count,
                        'degraded': refresh_degraded,
                    }
                })

            if matching_periods.get(int(c_id)) == p_id and c_id in val_map:
                v_detail = val_map[c_id]
                rem_count = v_detail.get('removed_count', 0)
                removed_streams_count += rem_count
                steps.append({
                    'step': 'Validation',
                    'status': 'success',
                    'details': {
                        'removed_count': rem_count,
                        'streams': v_detail.get('removed_streams', [])
                    }
                })

            if matching_periods.get(int(c_id)) == p_id and c_id in assign_map:
                a_detail = assign_map[c_id]
                add_count = a_detail.get('stream_count', 0)
                added_streams_count += add_count
                steps.append({
                    'step': 'Assignment',
                    'status': 'success',
                    'details': {
                        'added_count': add_count,
                        'streams': a_detail.get('streams', [])
                    }
                })

            if quality_periods.get(int(c_id)) == p_id and int(c_id) in check_results:
                c_result = _scope_skips(check_results[int(c_id)], (target_stream_ids or {}).get(int(c_id)))
                timings.add_channel(int(c_id), c_result)
                ch_dead = c_result.get('dead_streams_count', 0)
                ch_revived = c_result.get('revived_streams_count', 0)
                ch_analyzed = len(c_result.get('checked_streams', []))
                checked_streams = c_result.get('checked_streams', [])
                visibility_result = (
                    c_result.get('channel_visibility')
                    if isinstance(c_result.get('channel_visibility'), dict)
                    else None
                )
                if isinstance(c_result.get('channel_visibility'), dict):
                    quality_visibility_events.append(visibility_result)
                ch_good = max(
                    int(c_result.get('good_streams_count', 0) or 0),
                    sum(
                        1 for stream in checked_streams
                        if stream.get('status') in {'completed', 'incomplete_bitrate'}
                        and stream.get('blank_detected') is not True
                        and stream.get('freeze_detected') is not True
                        and stream.get('dead_reason') not in {'blank', 'freeze', 'low_quality', 'offline', 'unstable'}
                        and (
                            stream.get('status') == 'incomplete_bitrate'
                            or stream.get('quality_reason_detail') in {None, '', 'none'}
                        )
                    ),
                )
                ch_blank = max(
                    int(c_result.get('blank_streams_count', 0) or 0),
                    sum(
                        1 for stream in checked_streams
                        if stream.get('blank_detected') is True or stream.get('status') == 'blank'
                    ),
                )
                ch_freeze = max(
                    int(c_result.get('freeze_streams_count', 0) or 0),
                    sum(
                        1 for stream in checked_streams
                        if stream.get('freeze_detected') is True or stream.get('status') == 'freeze'
                    ),
                )

                good_streams_count += ch_good
                dead_streams_count += ch_dead
                blank_streams_count += ch_blank
                freeze_streams_count += ch_freeze
                revived_streams_count += ch_revived
                streams_analyzed_count += ch_analyzed

                # Collect metrics for global averages
                for s in checked_streams:
                    br = parse_bitrate_value(s.get('bitrate'))
                    if br: agg_bitrates.append(br)

                    f = parse_fps_value(s.get('fps'))
                    if f: agg_fps.append(f)

                    res = s.get('resolution')
                    if res and res != 'N/A': agg_resolutions.append(res)

                steps.append({
                    'step': 'Quality Check',
                    'status': ('failed' if c_result.get('error') is not None
                               else 'skipped' if c_result.get('skipped') else 'success'),
                    'details': {
                        'good_streams_count': ch_good,
                        'dead_streams_count': ch_dead,
                        'blank_streams_count': ch_blank,
                        'freeze_streams_count': ch_freeze,
                        'revived_streams_count': ch_revived,
                        'skipped_streams_count': skipped_count(c_result),
                        **({'skip_reason': 'max_streams_reached'}
                           if c_result.get('skip_reason') == 'max_streams_reached' else {}),
                        'dead_streams': c_result.get('dead_streams', []),
                        'revived_streams': c_result.get('revived_streams', []),
                        'skipped_streams': c_result.get('skipped_streams', []),
                        'checked_streams': c_result.get('checked_streams', []),
                        **({'score_inputs': c_result['score_inputs']} if c_result.get('score_inputs') else {}),
                        'error': c_result.get('error')
                    }
                })

                if visibility_result and visibility_result.get('changed'):
                    visibility_action = visibility_result.get('action')
                    steps.append({
                        'step': 'Channel Visibility',
                        'status': 'warning' if visibility_action == 'hidden' else 'success',
                        'details': visibility_result,
                    })

                # Total streams count for this channel
                total_streams_count += len(channel.get('streams', []))

            has_impact = any(_step_has_impact(step) for step in steps)
            if (quality_periods.get(int(c_id)) == p_id and
                    (check_results.get(int(c_id)) or {}).get('filtered_provider_checks')):
                has_impact = True
            if steps and has_impact:
                period_entry['channels'].append({
                    'channel_id': int(c_id),
                    'channel_name': c_name,
                    'logo_url': logo_url,
                    'profile_id': profile_id,
                    'profile_name': profile.get('name') if profile else 'Default',
                    'steps': steps
                })

        if period_entry['channels']:
            run_results['periods'].append(period_entry)

    # Finalize aggregate stats
    all_visibility_events = list(channel_visibility_events) + quality_visibility_events
    visibility_summary = summarize_channel_visibility_events(all_visibility_events)
    run_results['total_streams'] = total_streams_count
    run_results['streams_analyzed'] = streams_analyzed_count
    run_results['good_streams'] = good_streams_count
    run_results['dead_streams'] = dead_streams_count
    run_results['blank_streams'] = blank_streams_count
    run_results['freeze_streams'] = freeze_streams_count
    run_results['streams_revived'] = revived_streams_count
    run_results['added_streams'] = added_streams_count
    run_results['removed_streams'] = removed_streams_count
    run_results['channels_hidden'] = visibility_summary['channels_hidden']
    run_results['channels_ready'] = visibility_summary['channels_ready']
    run_results['channel_visibility_changed'] = visibility_summary['channel_visibility_changed']
    if all_visibility_events:
        run_results['channel_visibility_events'] = [
            event for event in all_visibility_events
            if isinstance(event, dict) and event.get('changed')
        ]


    if agg_bitrates:
        run_results['avg_bitrate'] = format_bitrate(sum(agg_bitrates) / len(agg_bitrates))
    if agg_fps:
        run_results['avg_fps'] = format_fps(sum(agg_fps) / len(agg_fps))
    if agg_resolutions:
        run_results['avg_resolution'] = Counter(agg_resolutions).most_common(1)[0][0]

    summary = timings.summary()
    if summary:
        run_results['check_timings'] = summary
    return run_results
