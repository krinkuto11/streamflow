"""Versioned, allowlisted checker inputs. Never store source URLs, actions or headers."""

import logging
import math
import re

from apps.stream.audio_codec_scoring import AUDIO_CODEC_GROUPS, normalize_scoring_weights
from apps.stream.provider_checks import dispatcharr_scope, validate_overrides
from apps.stream.silence_settings import normalize_silence_settings
from .ranking import SORT_FIELDS
from .reliability import project_evidence
from .reliability_config import RELIABILITY_DEFAULTS, reliability_options


_LOG = logging.getLogger(__name__)
_NUMBERS = """
    stream_id bitrate_kbps scoring_bitrate_kbps fps startup_time_ms elapsed_time ffmpeg_duration
    ffmpeg_duration_seconds probe_media_seconds ffmpeg_exit_code score stability loop_duration_secs
    silent_audio_ratio silent_audio_duration_secs silent_audio_track_count silent_audio_confirmation_count
    blank_ratio blank_duration_secs freeze_ratio freeze_duration_secs
""".split()
_FLAGS = """
    cached measurement_incomplete preempted ffmpeg_error_detected provider_limit_skipped
    audio_stream_present failed_quality_check blank_probe_ran blank_detected freeze_probe_ran
    freeze_detected loop_probe_ran loop_detected silent_audio_probe_ran silent_audio_confirmed
    silent_audio_detected bitrate_recheck_required bitrate_preserved_from_previous_measurement
    visual_probe_ran visual_probe_completed
""".split()
_CHECK_FLAGS = """
    enabled remove_dead_streams allow_revive require_audio_track blank_check_enabled
    freeze_check_enabled loop_check_enabled
""".split()
_WEIGHTS = ('bitrate', 'resolution', 'fps', 'codec', 'hdr', 'playback_stability_weight')
_STATES = {'timeout', 'stream_timeout', 'probe_timeout', 'error', 'failed', 'cached', 'completed'}
_FORMATS = AUDIO_CODEC_GROUPS | {
    'h264', 'h265', 'h.264', 'h.265', 'avc', 'hevc', 'av1', 'av01', 'mpeg2video', 'mpeg1video',
    'vp8', 'vp9', 'mpeg4', 'vc1', 'theora', 'mjpeg', 'avc1', 'hev1', 'hvc1', 'hdr10', 'hlg',
    'sdr', 'dolby vision', 'hdr10+', 'hdr', 'ac-3', 'ec-3', 'e-ac-3', 'e-ac3', 'ac-4', 'aac-latm',
    'mp4a', 'dca', 'libmpeghdec', 'libopus', 'libvorbis', 'n/a', 'unknown', 'none',
}
_REASONS = {
    'silent_audio', 'silent_audio_recovery_pending', 'revival_disabled', 'stream_timeout',
    'error', 'probe_exited_early', 'blank_detected', 'freeze_detected', 'zero_resolution',
    'zero_resolution_dimension', 'resolution_width_below_threshold', 'resolution_height_below_threshold',
    'zero_bitrate', 'bitrate_below_threshold', 'fps_below_threshold', 'no_audio_track',
    'missing_bitrate', 'missing_bitrate_after_recheck', 'viewer_preempted', 'provider_capacity',
    'active_viewers', 'shadow_watchers', 'provider_usage_unavailable', 'stream_in_use',
}


def _number(value):
    return type(value) in (float, int) and math.isfinite(value)


def positive_id(value):
    if isinstance(value, str) and re.fullmatch('[1-9][0-9]{0,17}', value):
        value = int(value)
    if type(value) is int and 0 < value < 2 ** 63:
        return value
    raise ValueError('Invalid ID')


def _ids(values):
    if not isinstance(values, list):
        raise ValueError('Invalid list of IDs')
    return [positive_id(value) for value in values]


def _limits(source, fields):
    result = {}
    for key, low, high in fields:
        if key in source:
            if not _number(source[key]) or not low <= source[key] <= high:
                raise ValueError('Invalid scoring option')
            result[key] = source[key]
    return result


def _switches(source, keys):
    if any(type(source[key]) is not bool for key in keys if key in source):
        raise ValueError('Invalid switch')
    return {key: source[key] for key in keys if key in source}


def global_weights(scoring):
    """Map the checker's global defaults to an explicit profile without optional bonuses."""
    weights = scoring.get('weights', {})
    return {
        **{key: weights[key] for key in ('fps', 'codec', 'hdr') if key in weights},
        'bitrate': weights.get('bitrate', 0.40), 'resolution': weights.get('resolution', 0.35),
        'prefer_h265': scoring.get('prefer_h265', True),
    }


def score_profile(profile, *, recorded=False):
    """Keep the effective account rules but never the Dispatcharr endpoint or scope."""
    checking = profile['stream_checking']
    if not isinstance(checking, dict):
        raise ValueError('Missing stream checks')
    options = _switches(checking, _CHECK_FLAGS)
    if any(key in checking for key in RELIABILITY_DEFAULTS):
        options.update(reliability_options(checking, strict=not recorded))
    options.update(_limits(checking, [
        ('stream_limit', 0, 10**8), ('provider_stream_limit', 0, 10**8),
        ('min_bitrate', 0, 10**9), ('min_fps', 0, 10**6), ('minimum_probe_completion_percent', 0, 100),
    ]))
    for key in ('stream_limit', 'provider_stream_limit'):
        if type(options.get(key, 0)) is not int:
            raise ValueError('Invalid stream limit')
    options.update(normalize_silence_settings(checking, strict=True))
    for key, default in {
        'minimum_probe_completion_percent': 80, 'min_fps': 0, 'min_bitrate': 0,
        'stream_limit': 0, 'provider_stream_limit': 0, 'allow_revive': True,
        'require_audio_track': False, 'blank_check_enabled': False, 'freeze_check_enabled': False,
        'remove_dead_streams': False, 'loop_check_enabled': False,
    }.items():
        options.setdefault(key, default)
    options['m3u_priority'] = _ids(checking.get('m3u_priority', []))
    options['m3u_priority_mode'] = checking.get('m3u_priority_mode', 'absolute')
    options['min_resolution'] = checking.get('min_resolution') or 'any'
    if (options['m3u_priority_mode'] not in SORT_FIELDS
            or options['min_resolution'] not in ('any', '0x0', '360p', '480p', '720p', '1080p', '2160p', '4k')):
        raise ValueError('Invalid ranking option')
    if recorded:
        rules = profile.get('provider_rules', {})
        validate_overrides({'scope': '0' * 64, 'accounts': rules})
    else:
        overrides = checking.get('provider_overrides') or {}
        validate_overrides(overrides)
        rules = overrides['accounts'] if overrides and overrides['scope'] == dispatcharr_scope() else {}
    weights = normalize_scoring_weights(profile.get('scoring_weights'), strict=True)
    selected = None
    if weights is not None:
        selected = _switches(weights, ('prefer_h265', 'score_av1', 'use_playback_stability', 'use_startup_time'))
        selected.update(_limits(weights, [(key, 0, 1) for key in _WEIGHTS] + [
            ('loop_penalty', -0.25, 0), ('target_fps', 0, 10**6), ('bitrate_saturation_kbps', 0, 10**9),
            ('startup_target_ms', 0, 10**8),
        ]))
        if weights.get('audio_codecs'):
            selected['audio_codecs'] = weights['audio_codecs']
    return {
        'id': positive_id(profile['id']) if str(profile.get('id')).isdigit() else None,
        'stream_checking': options, 'scoring_weights': selected, 'provider_rules': rules,
    }


def project_sample(row):
    sample = {key: row[key] for key in _NUMBERS if _number(row.get(key))}
    if 'reliability' in row:
        sample['reliability'] = project_evidence(row['reliability'])
    sample.update({key: row[key] for key in _FLAGS if type(row.get(key)) is bool})
    for key in ('video_codec', 'audio_codec', 'hdr_format'):
        value = row.get(key)
        if isinstance(value, str) and (value.lower() in _FORMATS or re.fullmatch(r'pcm_[suf][0-9]{1,2}(le|be)|wma(v1|v2|pro)', value)):
            sample[key] = value
    if re.fullmatch(r'[0-9]{1,6}x[0-9]{1,6}', str(row.get('resolution'))):
        sample['resolution'] = row['resolution']
    if row.get('status') in _STATES:
        sample['status'] = row['status']
    for key in ('quality_reason_detail', 'dead_reason', 'reason_detail', 'exclusion'):
        if row.get(key) in _REASONS:
            sample[key] = row[key]
    return sample


def project_inputs(data):
    """Apply the same allowlist at capture, checkpoint and replay boundaries."""
    if not isinstance(data, dict) or data.get('version') != 1:
        return None
    try:
        return {
            'version': 1,
            'profile': score_profile(data['profile'], recorded=True),
            'samples': [project_sample(row) for row in data['samples']],
            'sources': [[positive_id(sid), positive_id(pid) if pid else None] for sid, pid in data['sources']],
            'targeted': data.get('targeted') is True,
            **{name: _ids(data[name]) for name in (
                'assigned', 'order', 'protected', 'custom', 'removed', 'dead', 'was_dead',
            )},
        }
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return None


def capture_inputs(checker, profile, weights, rows, streams, *, assigned, protected, custom, was_dead,
                   dead, removed, targeted, exclusions):
    """Capture pre-sort inputs including candidates absent from the final report."""
    try:
        if not profile:
            return None
        if weights is None:
            # Reproduce the global fallback without consulting live settings during replay.
            weights = global_weights({'weights': checker.config.get('scoring.weights', {}),
                                      'prefer_h265': checker.config.get('scoring.prefer_h265', True)})
        rules = score_profile({**profile, 'scoring_weights': weights})
        history = weights.get('_playback_stability', {})
        return project_inputs({
            'version': 1, 'profile': rules, 'samples': [
                {**row, 'stability': history.get(row['stream_id']), 'exclusion': exclusions.get(row['stream_id'])}
                for row in rows
            ],
            'sources': [[s['id'], checker._get_stream_m3u_account_id(s)] for s in streams],
            'assigned': assigned, 'protected': sorted(protected), 'custom': list(custom), 'targeted': targeted,
            'was_dead': sorted(was_dead), 'dead': sorted(dead), 'removed': sorted(removed), 'order': [],
        })
    except Exception:
        # A legacy profile or stream shape must never fail a live quality check.
        _LOG.warning('Unable to capture scoring inputs for this channel')
        return None
