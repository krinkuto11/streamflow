"""Reliability is a bounded ranking adjustment, never a new probe or removal rule."""

import math
import re

from apps.database.repositories.playback_stability_repository import MIN_OBSERVED_SECONDS, MIN_SAMPLES
from .reliability_config import reliability_options


_QUALITY_FAILURES = {
    'resolution_width_below_threshold', 'resolution_height_below_threshold',
    'fps_below_threshold', 'bitrate_below_threshold', 'no_audio_track',
}
_COUNTS = ('checks', 'issues', 'unchecked', 'outages', 'events', 'playback_samples', 'reports')
_STATES = ('unavailable', 'unverified', 'identity_changed', 'event', 'no_measurement', 'outage')


def _number(value):
    return type(value) in (float, int) and 0 <= value < 10**12 and math.isfinite(value)


def project_evidence(raw):
    """Freeze only counters and normalized scores, never source or session identity."""
    if not isinstance(raw, dict):
        return {}
    data = {field: raw[field] for field in _COUNTS if type(raw.get(field)) is int and _number(raw[field])}
    for field in ('first', 'last', 'playback_seconds', 'playback_score'):
        if _number(raw.get(field)):
            data[field] = raw[field]
    if raw.get('state') in _STATES:
        data['state'] = raw['state']
    if raw.get('capped') is True:
        data['capped'] = True
    return data


def measurement(row):
    """Separate measured quality defects from transport and possible event placeholders."""
    status = str(row.get('status') or 'ok').lower()
    if any(row.get(k) for k in ('cached', 'provider_limit_skipped', 'preempted', 'measurement_incomplete',
                                'bitrate_recheck_required', 'bitrate_preserved_from_previous_measurement',
                                'skip_reason', 'from_cache', 'exclusion')) or status in ('cached', 'skipped'):
        return 'unchecked'
    reason = row.get('quality_reason_detail')
    if (row.get('blank_detected') or row.get('silent_audio_detected') or row.get('freeze_detected')
            or reason in ('silent_audio', 'blank_detected', 'freeze_detected')):
        return 'events'
    if (status in ('error', 'failed', 'timeout', 'stream_timeout', 'probe_timeout', 'offline')
            or row.get('ffmpeg_error_detected') or row.get('ffmpeg_exit_code') not in (0, None)
            or reason in ('stream_timeout', 'error', 'zero_bitrate', 'zero_resolution',
                          'zero_resolution_dimension', 'probe_exited_early')):
        return 'outages'
    # Disabled visual checks set both flags to False even for a complete media probe.
    ran, completed = row.get('visual_probe_ran'), row.get('visual_probe_completed')
    if (row.get('visual_probe_incomplete') or (ran and completed is not True)
            or (completed is False and ran is not False)):
        return 'unchecked'
    if (not re.fullmatch('[1-9][0-9]{0,5}x[1-9][0-9]{0,5}', str(row.get('resolution')))
            or any(not _number(row.get(k)) or row[k] <= 0 for k in ('fps', 'bitrate_kbps'))):
        return 'unchecked'
    if row.get('failed_quality_check') is True:
        return 'issues' if reason in _QUALITY_FAILURES else 'unchecked'
    if row.get('failed_quality_check') is not False or status not in ('completed', 'success', 'ok'):
        return 'unchecked'
    return 'issues' if row.get('loop_detected') is True and row.get('loop_probe_ran') is True else 'healthy'


def assess(row, evidence, options, playback_scored):
    """Apply the same post-loop calculation to a live score and an offline replay."""
    data = project_evidence(evidence)
    before = row.get('score', 0)
    weight = options['reliability_weight']
    minimum = options['reliability_min_checks']
    checks, issues = data.get('checks', 0), data.get('issues', 0)
    state = data.get('state')
    if not state:
        outcome = measurement(row)
        if outcome == 'events':
            state = 'event'
        elif outcome == 'outages':
            state = 'outage'
        elif outcome == 'unchecked':
            state = 'no_measurement'
    if not state and (checks < minimum or issues > checks):
        state = 'insufficient'
    if not state and (row.get('failed_quality_check') or not _number(before) or not before):
        state = 'failed'
    play = data.get('playback_score')
    use_playback = (
        not playback_scored and play is not None and play <= 1
        and data.get('playback_samples', 0) >= MIN_SAMPLES
        and data.get('playback_seconds', 0) >= MIN_OBSERVED_SECONDS
    )
    after, risk = before, None
    if not state:
        defect_rate = issues / checks
        # An existing Playback Stability adjustment already includes this signal.
        risk = (defect_rate + (1 - play)) / 2 if use_playback else defect_rate
        after = round(before * (1 - weight * risk), 2)
    return {
        **data, 'state': state or 'eligible', 'before': before, 'minimum': minimum, 'weight': weight,
        'score': after, 'deduction': round(before - after, 2), 'playback_used': bool(not state and use_playback),
        'playback_separate': playback_scored, 'risk': risk,
    }


def adjust_scores(rows, checking, weights, evidence=None):
    """Evidence from a live window overrides only the detached preview copy."""
    options = reliability_options(checking)
    if not options['reliability_enabled']:
        return
    separate = (weights or {}).get('use_playback_stability') is True
    for row in rows:
        observed = row.get('reliability') if evidence is None else evidence.get(row['stream_id'])
        info = assess(row, observed, options, separate)
        row['score'] = info['score']
        row['reliability'] = project_evidence(info)
        if 'decision' in row:
            row['decision']['reliability'] = info
