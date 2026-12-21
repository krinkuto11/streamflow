"""Quality check silence detection, including the actual FFmpeg output format."""

import shutil
import subprocess
from unittest.mock import patch

import pytest

from apps.stream import stream_check_utils as probe
from apps.stream.audio_silence_probe import SilenceProbe


URL = 'http://example.invalid/channel.ts'
ENABLED = {'silent_audio_check_enabled': True}
VIDEO = "Input #0, mpegts, from 'stream':\n  Stream #0:0[0x100]: Video: h264, 160x90, 25 fps\n"
TRACK = '  Stream #0:1[0x101](eng): Audio: aac (LC), 48000 Hz, stereo, 72 kb/s\n'
OUTPUT = "Output #0, mpegts, to 'pipe:1':\n" + TRACK + "Output #1, null, to 'pipe:':\n"
DECODED = '  Stream #1:1: Audio: pcm_s16le, 48000 Hz, stereo\n'
COUNT = '[Parsed_astats_4 @ 0xabc] Number of samples: 1440000\n'
START = '[silencedetect @ 0x1234] silence_start: 0\n'
END = '[silencedetect @ 0x1234] silence_end: 30 | silence_duration: 30\n'
STATS = 'frame= 750 time=00:00:30.00 bitrate=3333.3kbits/s\n'
HEADER = VIDEO + TRACK + OUTPUT + DECODED
SILENT = HEADER + START + COUNT + END + STATS


def _process(stderr, code=0, incomplete=False):
    result = subprocess.CompletedProcess([], code, stderr=stderr)
    result.stderr_capture_incomplete = incomplete
    return result


def _probe(stderr, config=ENABLED, **kwargs):
    with patch.object(probe, '_run_ffmpeg_with_optional_fallback',
                      return_value=_process(stderr, **kwargs)) as run:
        result = probe.get_stream_info_and_bitrate(URL, duration=30, silence_config=config)
    run.assert_called_once()
    return result, run.call_args.args[0]


def test_opt_in_adds_one_null_output_to_the_same_input_and_preserves_input_codec():
    baseline, base = _probe(SILENT, None)
    off, disabled = _probe(SILENT, {'silent_audio_check_enabled': False})
    assert base == disabled
    assert not any(key.startswith('silent_audio_') for key in baseline.keys() | off.keys())
    result, command = _probe(SILENT)
    assert command[:len(base)] == base
    assert command.count('-i') == command.count(URL) == 1
    assert command[-3:] == ['-f', 'null', '-']
    assert '0:a?' in command and '0:v:0?' in command
    assert 'silencedetect=n=-50dB:d=10' in command[command.index('-af') + 1]
    assert result['audio_codec'] == 'aac'
    assert result['bitrate_kbps'] == baseline['bitrate_kbps'] == 3333.3
    assert result['silent_audio_detected'] is True
    assert result['silent_audio_track_count'] == 1
    assert result['silent_audio_duration_secs'] == 30
    assert result['silent_audio_ratio'] == 1
    assert result['silent_audio_probe_reason'] == 'none'


@pytest.mark.parametrize(('threshold', 'expected'), [(0.8, True), (0.81, False)])
def test_sums_only_qualifying_intervals_per_track_and_uses_least_silent_track(threshold, expected):
    second = TRACK.replace('#0:1', '#0:2')
    stream = (
        VIDEO + TRACK + second + OUTPUT + DECODED + DECODED.replace('#1:1', '#1:2')
        + START + '[Parsed_silencedetect_3 @ 0xdef] silence_start: 0\n'
        + '[Parsed_silencedetect_3 @ 0xdef] silence_end: 10 | silence_duration: 10\n'
        + '[Parsed_silencedetect_3 @ 0xdef] silence_start: 16\n'
        + COUNT + COUNT.replace('abc', 'cba') + END
        + '[Parsed_silencedetect_3 @ 0xdef] silence_end: 30 | silence_duration: 14\n' + STATS
    )
    result, command = _probe(stream, {
        **ENABLED, 'silent_audio_ratio_threshold': threshold,
        'silent_audio_noise_db': -60, 'silent_audio_min_duration_seconds': 8,
    })
    assert 'silencedetect=n=-60dB:d=8' in command[command.index('-af') + 1]
    assert result['silent_audio_detected'] is expected
    assert result['silent_audio_track_count'] == 2
    assert result['silent_audio_duration_secs'] == 24
    assert result['silent_audio_ratio'] == 0.8


@pytest.mark.parametrize('stderr', [
    HEADER + END + COUNT + STATS, HEADER + START + COUNT + STATS,
    HEADER + START + START + END + COUNT + STATS,
    SILENT.replace('duration: 30', 'duration: 99'),
    SILENT.replace('1440000', '1400000'),
    SILENT.replace(COUNT, ''), SILENT.replace(DECODED, ''),
    SILENT.replace(TRACK, TRACK + TRACK.replace('#0:1', '#0:2')),
    SILENT + 'Packet corrupt (stream = 1)\n',
    SILENT + '[aist#0:1/aac @ 0xABC] Error submitting packet to decoder\n',
    SILENT + 'Stream #0:2: Unknown: none\n',
    SILENT.replace(STATS, ''),
])
def test_incomplete_or_corrupt_evidence_never_causes_a_verdict(stderr):
    result, _ = _probe(stderr)
    assert result['silent_audio_detected'] is None
    assert result['silent_audio_ratio'] is None
    assert result['silent_audio_probe_reason'] == 'incomplete'


def test_video_only_is_distinct_from_silent_and_short_windows_skip_decoding():
    video_only, _ = _probe(VIDEO + OUTPUT + STATS)
    assert video_only['audio_stream_present'] is False
    assert video_only['silent_audio_probe_reason'] == 'no_audio_track'
    assert video_only['silent_audio_detected'] is None
    short, command = _probe(SILENT, {**ENABLED, 'silent_audio_min_duration_seconds': 31})
    assert '-af' not in command
    assert not short['silent_audio_probe_ran']
    assert short['silent_audio_detected'] is None
    assert short['silent_audio_probe_reason'] == 'window_too_short'


def test_bounded_capture_keeps_audio_evidence_or_marks_the_probe_incomplete():
    flood = 'decoder warning\n' * 4000
    for limit in (32, 4096):
        capture = probe._BoundedProbeStderr(visual=False, silence=True)
        capture._VISUAL_EVENT_LIMIT = limit
        for chunk in [HEADER, flood, START[:15], START[15:], COUNT, END, flood, STATS]:
            capture.feed(chunk)
        capture.finish()
        result, _ = _probe(capture.render(), incomplete=capture.incomplete)
        assert result['silent_audio_detected'] is (True if limit == 4096 else None)
        assert result['bitrate_kbps'] == 3333.3


def test_missing_filter_retries_only_the_basis_probe_but_network_failures_do_not():
    with patch.object(probe, '_run_ffmpeg_with_optional_fallback', side_effect=[
        _process("No such filter: 'silencedetect'", 1), _process(VIDEO + TRACK + OUTPUT + STATS),
    ]) as run:
        result = probe.get_stream_info_and_bitrate(URL, silence_config=ENABLED)
    first, fallback = run.call_args_list
    assert '-af' in first.args[0] and '-af' not in fallback.args[0]
    assert result['status'] == 'OK'
    assert result['silent_audio_detected'] is None
    assert result['silent_audio_probe_reason'] == 'filter_error'
    failed, _ = _probe(SILENT + 'Connection reset by peer', code=1)
    assert failed['status'] == 'Error'
    assert failed['silent_audio_detected'] is None


def test_invalid_filter_input_or_parser_errors_cannot_break_the_basis_probe():
    malformed, command = _probe(SILENT, {**ENABLED, 'silent_audio_noise_db': '-50dB,anull'})
    assert '-af' not in command and malformed['status'] == 'OK'
    with patch.object(SilenceProbe, 'measure', side_effect=ValueError('bad time')):
        parsed, _ = _probe(SILENT)
    assert parsed['status'] == 'OK'
    assert parsed['silent_audio_detected'] is None
    assert parsed['bitrate_kbps'] == malformed['bitrate_kbps']


def test_audio_analysis_still_runs_on_the_single_video_copy_probe():
    with patch.object(probe, '_run_ffmpeg_with_optional_fallback', return_value=_process(SILENT)) as run:
        result = probe.get_stream_info_and_bitrate(
            URL, silence_config=ENABLED,
            hardware_acceleration={'enabled': True, 'mode': 'auto', 'allow_fallback': True},
        )
    run.assert_called_once()
    primary = run.call_args.args[0]
    assert '-hwaccel' not in primary and run.call_args.kwargs['fallback_command'] is None
    assert primary[primary.index('-c:v') + 1] == 'copy'
    assert 'silencedetect=' in primary[primary.index('-af') + 1]
    assert result['silent_audio_detected'] is True


def test_preemption_and_timeout_with_ffprobe_fallback_never_prove_silence():
    with patch.object(probe, '_run_ffmpeg_with_optional_fallback', side_effect=probe.StreamProbePreempted):
        preempted = probe.get_stream_info_and_bitrate(URL, silence_config=ENABLED)
    assert preempted['preempted'] is True
    assert preempted['silent_audio_detected'] is None
    with (patch.object(probe, '_run_ffmpeg_with_optional_fallback',
                       side_effect=subprocess.TimeoutExpired([], 30, stderr=SILENT)),
          patch.object(probe, '_ffprobe_media_fallback', return_value={'audio_stream_present': True})):
        fallback = probe.get_stream_info_and_bitrate(URL, silence_config=ENABLED)
    assert fallback['audio_stream_present'] is True
    assert fallback['silent_audio_detected'] is None


@pytest.mark.parametrize('retry', [False, True])
def test_short_or_cancelled_retry_cannot_persist_a_stale_verdict(retry):
    partial, _ = _probe(SILENT)
    partial['elapsed_time'] = 0.1
    with (patch.object(probe, 'get_stream_info_and_bitrate', return_value=partial),
          patch.object(probe, '_sleep_with_preemption', side_effect=probe.StreamProbePreempted)):
        result = probe.analyze_stream(URL, 42, retries=int(retry), silence_config=ENABLED)
    assert result['preempted'] is retry
    assert result['silent_audio_detected'] is None


def test_complete_analysis_carries_the_audio_result():
    full, _ = _probe(SILENT)
    full['elapsed_time'] = 30
    with patch.object(probe, 'get_stream_info_and_bitrate', return_value=full) as read:
        result = probe.analyze_stream(URL, 42, retries=0, silence_config=ENABLED)
    assert read.call_args.kwargs['silence_config'] == ENABLED
    assert result['silent_audio_detected'] is True
    assert result['silent_audio_probe_ran'] is True
    assert result['silent_audio_track_count'] == 1


@pytest.mark.skipif(not shutil.which('ffmpeg'), reason='Requires FFmpeg')
@pytest.mark.parametrize(('audio', 'expected'), [
    ([], None),
    (['sine=f=500:r=44100'], False),
    (['aevalsrc=0|0.02*sin(2*PI*440*t):s=48000'], False),
    (['anullsrc=r=48000:cl=stereo', 'anullsrc=r=44100:cl=mono'], True),
    (['anullsrc=r=48000:cl=stereo', 'sine=f=500:r=44100'], False),
    (['anullsrc=r=48000:cl=stereo', 'anullsrc=r=44100:cl=mono:d=1'], None),
])
def test_real_ffmpeg_audio_tracks_leave_mpegts_payload_intact(audio, expected):
    ffmpeg = ['ffmpeg', '-hide_banner', '-nostdin']
    generate = ffmpeg + ['-f', 'lavfi', '-i', 'testsrc2=size=128x72:rate=12']
    mapping = ['-map', '0:v']
    for i, track in enumerate(audio, 1):
        generate.extend(['-f', 'lavfi', '-i', track])
        mapping.extend(['-map', f'{i}:a'])
    generate.extend(mapping + ['-t', '4', '-c:v', 'mpeg2video', '-c:a', 'aac', '-f', 'mpegts', 'pipe:1'])
    clip = subprocess.run(generate, capture_output=True, timeout=15, check=True).stdout
    basis = ffmpeg + ['-i', 'pipe:0', '-t', '3', '-c', 'copy', '-f', 'mpegts', 'pipe:1']
    detector = SilenceProbe.from_settings({**ENABLED, 'silent_audio_min_duration_seconds': 1}, 3)
    baseline = subprocess.run(basis, input=clip, capture_output=True, timeout=15, check=True)
    measured = subprocess.run(
        basis + detector.output_args(), input=clip, capture_output=True, timeout=15, check=True,
    )
    assert baseline.stdout and measured.stdout == baseline.stdout
    result = detector.measure(measured.stderr.decode(), audio_present=bool(audio), incomplete=False)
    assert result['silent_audio_detected'] is expected
    assert result['silent_audio_track_count'] == len(audio)
