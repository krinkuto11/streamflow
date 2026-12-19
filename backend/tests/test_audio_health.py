"""Opt-in, report-only audio checks sharing a single Quality Check input."""

import json
import re
import shutil
import subprocess
from unittest.mock import patch

import pytest

from apps.api.schemas import AutomationProfileCreateSchema, AutomationProfileUpdateSchema
from apps.core.exceptions import ValidationError
from apps.stream import stream_check_utils as probe
from apps.stream.audio_health import DEFAULTS, health_settings
from apps.stream.audio_silence_probe import SilenceProbe
from tests.test_audio_silence_probe import (
    COUNT, DECODED, HEADER, OUTPUT, STATS, TRACK, URL, VIDEO, _probe, _process,
)


ENABLED = {'audio_health_enabled': True}
ALL = {**ENABLED, 'audio_health_lufs_enabled': True}
PREFIX = '[Parsed_astats_4 @ 0xabc] '
STEREO = ''.join(PREFIX + line + '\n' for line in [
    'Channel: 1', 'Peak level dB: -inf', 'Channel: 2', 'Peak level dB: -12.000',
    'Overall', 'Peak level dB: -12.000', 'RMS level dB: -18.123',
]) + COUNT
LUFS = '    I:         -15.7 LUFS\n'
FULL = HEADER + STEREO + LUFS + STATS


@pytest.mark.parametrize('schema', [AutomationProfileCreateSchema, AutomationProfileUpdateSchema])
def test_legacy_and_enabled_profiles(schema):
    legacy = {'name': 'Quality', 'stream_checking': {'enabled': True}}
    assert schema.from_payload(legacy).profile_data == legacy
    settings = {**DEFAULTS, 'audio_health_enabled': 'true', 'audio_health_stereo_enabled': 'off'}
    data = schema.from_payload({**legacy, 'stream_checking': settings}).profile_data
    assert data['stream_checking'] == {**DEFAULTS, **ENABLED, 'audio_health_stereo_enabled': False}


@pytest.mark.parametrize('key', DEFAULTS)
def test_invalid_profile_is_rejected_and_cannot_enable_filters(key):
    settings = {**ALL, key: 'anull'}
    with pytest.raises(ValidationError, match=key):
        AutomationProfileUpdateSchema.from_payload({'stream_checking': settings})
    assert not health_settings(settings)
    assert SilenceProbe.from_settings(settings, 30) is None


def test_filters_are_independently_opt_in_and_share_the_original_probe():
    baseline, base = _probe(FULL, None)
    for settings in (DEFAULTS, {'audio_health_lufs_enabled': True}, {
        **ENABLED, 'audio_health_stereo_enabled': False, 'audio_health_levels_enabled': False,
    }):
        off, command = _probe(FULL, settings)
        assert command == base and 'audio_health' not in off
    result, command = _probe(FULL, ENABLED)
    assert command[:len(base)] == base and command.count('-i') == command.count(URL) == 1
    assert command.count('-af') == 1 and command[-3:] == ['-f', 'null', '-']
    filters = command[command.index('-af') + 1]
    assert 'silencedetect' not in filters and 'ebur128' not in filters
    assert 'silent_audio_detected' not in result and 'integrated_lufs' not in result['audio_health']
    assert result['bitrate_kbps'] == baseline['bitrate_kbps'] and result['audio_codec'] == 'aac'
    result, command = _probe(FULL, {**ALL, 'silent_audio_check_enabled': True})
    assert command.count('-af') == command.count('-i') == 1
    filters = command[command.index('-af') + 1]
    assert 'silencedetect=' in filters and 'ebur128=peak=none:framelog=verbose' in filters
    assert result['silent_audio_detected'] is False
    assert result['audio_health'] == {
        'reason': 'none', 'tracks': 1, 'stereo_tracks': 1, 'warnings': ['left_silent'],
        'mean_dbfs': -18.12, 'peak_dbfs': -12, 'integrated_lufs': -15.7,
    }


@pytest.mark.parametrize('bad', [
    FULL.replace('1440000', '1439999'), FULL.replace(COUNT, ''), FULL.replace(COUNT, COUNT + COUNT),
    FULL.replace('RMS', 'Unknown'), FULL.replace('-18.123', 'nan'), FULL.replace('Channel: 1', 'Channel: 2'),
    FULL.replace(DECODED, ''), FULL.replace(STATS, ''), FULL + 'Packet corrupt\n',
    FULL.replace(TRACK, TRACK + TRACK.replace('#0:1', '#0:2')),
])
def test_inconclusive_results_never_contain_level_or_stereo_warnings(bad):
    result, _ = _probe(bad, ALL)
    assert result['audio_health'] == {'reason': 'incomplete'}


def test_unknown_layout_gated_or_ambiguous_loudness_does_not_invent_data():
    extra = LUFS.replace('-15.7', '-70.0')
    full, _ = _probe(FULL.replace(LUFS, extra + LUFS), ALL)
    assert full['audio_health']['integrated_lufs'] == -15.7
    for lufs in ('', LUFS + LUFS, LUFS.replace('-15.7', '-70.0')):
        result, _ = _probe(FULL.replace('stereo', '2 channels').replace(LUFS, lufs), ALL)
        report = result['audio_health']
        assert report['stereo_tracks'] == 0 and not report['warnings']
        assert report['integrated_lufs'] is None and report['mean_dbfs'] == -18.12


def test_health_and_silent_audio_use_independent_minimum_windows():
    config = {**ENABLED, 'silent_audio_check_enabled': True, 'silent_audio_min_duration_seconds': 31}
    result, command = _probe(FULL, config)
    assert 'silencedetect' not in command[command.index('-af') + 1]
    assert result['silent_audio_probe_reason'] == 'window_too_short'
    assert result['audio_health']['warnings'] == ['left_silent']
    short = SilenceProbe.from_settings({**config, 'silent_audio_min_duration_seconds': 1}, 2)
    assert short.check_silence and not short.health


def test_independent_lufs_and_peak_warnings_keep_other_metrics_disabled():
    only_lufs = {**ALL, 'audio_health_stereo_enabled': False, 'audio_health_levels_enabled': False}
    stream = HEADER + PREFIX + 'Overall\n' + COUNT + LUFS + STATS
    result, args = _probe(stream, only_lufs)
    filters = args[args.index('-af') + 1]
    assert 'Peak_level' not in filters and 'RMS_level' not in filters
    assert result['audio_health'] == {'reason': 'none', 'tracks': 1, 'integrated_lufs': -15.7, 'warnings': []}
    config = {**ENABLED, 'audio_health_stereo_enabled': False}
    stream = HEADER + ''.join(PREFIX + line + '\n' for line in [
        'Overall', 'Peak level dB: 0.000', 'RMS level dB: -15',
    ]) + COUNT + STATS
    result, args = _probe(stream, config)
    assert 'measure_perchannel=none' in args[args.index('-af') + 1]
    assert result['audio_health'] == {
        'reason': 'none', 'tracks': 1, 'warnings': ['full_scale'], 'mean_dbfs': -15, 'peak_dbfs': 0,
    }


@pytest.mark.parametrize(('left', 'right', 'expected'), [
    (-50, -39.9, ['left_silent']), (-37, -60, ['right_silent']),
    (-50, -40, []), (-49, -10, []), (-70, -70, []),
])
def test_stereo_requires_a_clear_signal_difference(left, right, expected):
    config = {**ENABLED, 'audio_health_levels_enabled': False}
    stream = HEADER + ''.join(PREFIX + line + '\n' for line in [
        'Channel: 1', f'Peak level dB: {left}', 'Channel: 2', f'Peak level dB: {right}', 'Overall',
    ]) + COUNT + STATS
    result, _ = _probe(stream, config)
    assert result['audio_health'] == {'reason': 'none', 'tracks': 1, 'stereo_tracks': 1, 'warnings': expected}


def test_interleaved_tracks_do_not_mix_channels_or_warn_for_a_quiet_secondary_track():
    other = STEREO.replace('abc', '123').replace('-12.000', '-75').replace('-18.123', '-78')
    stream = (
        VIDEO + TRACK + TRACK.replace('#0:1', '#0:2') + OUTPUT + DECODED + DECODED.replace('#1:1', '#1:2')
        + ''.join(a + b for a, b in zip(STEREO.splitlines(True), other.splitlines(True)))
        + LUFS + LUFS.replace('-15.7', '-70.0') + STATS
    )
    result, _ = _probe(stream, ALL)
    report = result['audio_health']
    assert report['tracks'] == report['stereo_tracks'] == 2
    assert report['warnings'] == ['left_silent']
    assert report['mean_dbfs'] == -18.12 and report['integrated_lufs'] == -15.7


def test_missing_short_and_failed_filters_preserve_ordinary_checks():
    missing, _ = _probe(VIDEO + OUTPUT + STATS, ENABLED)
    assert missing['audio_health'] == {'reason': 'no_audio_track'}
    with patch.object(probe, '_run_ffmpeg_with_optional_fallback', return_value=_process(FULL)) as run:
        short = probe.get_stream_info_and_bitrate(URL, duration=2, silence_config=ALL)
    assert '-af' not in run.call_args.args[0]
    assert short['audio_health'] == {'reason': 'window_too_short'}
    with patch.object(probe, '_run_ffmpeg_with_optional_fallback', side_effect=[
        _process("No such filter: 'ebur128'", 1), _process(VIDEO + TRACK + OUTPUT + STATS),
    ]) as run:
        result = probe.get_stream_info_and_bitrate(URL, duration=30, silence_config=ALL)
    first, fallback = run.call_args_list
    assert '-af' in first.args[0] and '-af' not in fallback.args[0]
    assert result['status'] == 'OK' and result['audio_health'] == {'reason': 'filter_error'}


def test_bounded_capture_preserves_or_discards_the_entire_sample():
    for limit in (48, 4096):
        capture = probe._BoundedProbeStderr(visual=False, silence=True)
        capture._VISUAL_EVENT_LIMIT = limit
        flood = 'decoder warning\n' * 4000
        for chunk in [HEADER, flood, STEREO[:7], STEREO[7:], LUFS, flood, STATS]:
            capture.feed(chunk)
        capture.finish()
        result, _ = _probe(capture.render(), ALL, incomplete=capture.incomplete)
        if limit == 4096:
            assert result['audio_health']['integrated_lufs'] == -15.7
        else:
            assert result['audio_health'] == {'reason': 'incomplete'}


@pytest.mark.parametrize('elapsed', [0.2, 30])
def test_only_completed_analysis_propagates_warnings(elapsed):
    sample, _ = _probe(FULL, ALL)
    sample['elapsed_time'] = elapsed
    with patch.object(probe, 'get_stream_info_and_bitrate', return_value=sample):
        result = probe.analyze_stream(URL, 1, retries=0, silence_config=ALL)
    assert result['audio_health'] == (sample['audio_health'] if elapsed == 30 else {'reason': 'incomplete'})


@pytest.mark.skipif(not shutil.which('ffmpeg'), reason='Requires FFmpeg')
@pytest.mark.parametrize(('audio', 'warnings', 'stereo_tracks'), [
    (['0|0.1*sin(2*PI*440*t)'], ['left_silent'], 1),
    (['0.1*sin(2*PI*440*t)|0'], ['right_silent'], 1),
    (['0|0.015*sin(2*PI*440*t)'], ['left_silent', 'quiet'], 1),
    (['0|0'], ['quiet'], 1),
    (['0.001*sin(2*PI*440*t)'], ['quiet'], 0),
    (['0.85*sin(2*PI*440*t)'], ['loud'], 0),
    (['0|0|0.2*sin(2*PI*440*t)|0|0|0'], [], 0),
    (['0|0.1*sin(2*PI*440*t)', '0'], ['left_silent'], 1),
])
def test_real_ffmpeg_stereo_levels_loudness_and_unchanged_transport(audio, warnings, stereo_tracks):
    ffmpeg = ['ffmpeg', '-hide_banner', '-nostdin']
    generate = ffmpeg + ['-f', 'lavfi', '-i', 'testsrc2=size=128x72:rate=12']
    mapping = ['-map', '0:v']
    for index, signal in enumerate(audio, 1):
        generate.extend(['-f', 'lavfi', '-i', f'aevalsrc={signal}:s=48000'])
        mapping.extend(['-map', f'{index}:a'])
    generate.extend(mapping + ['-t', '4', '-c:v', 'mpeg2video', '-c:a', 'aac', '-f', 'mpegts', 'pipe:1'])
    clip = subprocess.run(generate, capture_output=True, timeout=15, check=True).stdout
    basis = ffmpeg + ['-i', 'pipe:0', '-t', '3', '-c', 'copy', '-f', 'mpegts', 'pipe:1']
    detector = SilenceProbe.from_settings({**ALL, 'silent_audio_check_enabled': True,
                                           'silent_audio_min_duration_seconds': 1}, 3)
    baseline = subprocess.run(basis, input=clip, capture_output=True, timeout=15, check=True)
    measured = subprocess.run(basis + detector.output_args(), input=clip, capture_output=True, timeout=15, check=True)
    assert baseline.stdout and measured.stdout == baseline.stdout
    result = detector.measure(measured.stderr.decode(), audio_present=True, incomplete=False)
    report = result['audio_health']
    assert report['reason'] == 'none', measured.stderr.decode()
    # Lossy AAC can overshoot full scale with some FFmpeg builds. Test the
    # flag against the independently measured peak, keeping the loud check.
    if warnings == ['loud']:
        peaks = re.findall(r'Peak level dB: (-?[0-9.]+)', measured.stderr.decode())
        assert peaks
        if max(map(float, peaks)) >= 0:
            warnings = [*warnings, 'full_scale']
    assert report['warnings'] == warnings
    assert report['stereo_tracks'] == stereo_tracks
    assert result['silent_audio_detected'] is (warnings == ['quiet'])
    if audio == ['0|0']:
        assert report['mean_dbfs'] is report['peak_dbfs'] is report['integrated_lufs'] is None
    else:
        assert report['peak_dbfs'] >= report['mean_dbfs']
        assert -70 < report['integrated_lufs'] < 0
    json.dumps(result, allow_nan=False)
