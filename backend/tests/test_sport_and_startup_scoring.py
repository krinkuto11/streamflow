from io import BytesIO
from unittest.mock import Mock, patch

import pytest

from apps.stream.stream_checker_service import StreamCheckerService
from apps.stream.stream_check_utils import _measure_video_startup_ms


@pytest.fixture
def checker():
    service = StreamCheckerService.__new__(StreamCheckerService)
    service._is_stream_dead = Mock(return_value=(False, 'none'))
    service.config = Mock()
    service.config.get.side_effect = lambda key, default=None: default
    return service


SPORTS = dict(bitrate=.15, resolution=.35, fps=.40, codec=.10, hdr=0,
              target_fps=50, bitrate_saturation_kbps=8000, score_av1=True)


def test_sports_score_reports_each_contribution_and_keeps_density_diagnostic(checker):
    high = dict(resolution='1920x1080', fps=50, bitrate_kbps=7000, video_codec='h264')
    low = dict(resolution='1280x720', fps=30, bitrate_kbps=12000, video_codec='h264')
    score = checker._calculate_stream_score(high, priority_mode='quality', scoring_weights=SPORTS)
    assert score == .91
    assert high['score_breakdown']['bits_per_pixel_frame'] == .0675
    assert high['score_breakdown']['contributions']['fps'] == .4
    assert high['score_breakdown']['sort_mode'] == 'quality'
    lower_score = checker._calculate_stream_score(low, scoring_weights=SPORTS)
    assert lower_score == pytest.approx(.715, abs=.0051)
    low['bitrate_kbps'] *= 10
    assert checker._calculate_stream_score(low, scoring_weights=SPORTS) == lower_score


def test_av1_opt_in_and_historical_bitrate(checker):
    row = dict(resolution='1920x1080', fps=60, scoring_bitrate_kbps=5000, video_codec='av1')
    checker._calculate_stream_score(row)
    assert row['score_breakdown']['contributions']['codec'] == .05
    checker._calculate_stream_score(row, scoring_weights=SPORTS)
    assert row['score_breakdown']['contributions']['codec'] == .1
    assert row['score_breakdown']['historical_bitrate']
    assert row['score_breakdown']['bits_per_pixel_frame'] is None


def test_slow_start_penalty_is_opt_in_and_bounded(checker):
    row = dict(resolution='1920x1080', fps=50, bitrate_kbps=7000, video_codec='h264')
    baseline = checker._calculate_stream_score(row, scoring_weights=SPORTS)
    enabled = dict(SPORTS, use_startup_time=True, startup_target_ms=3000)
    for value in (None, float('nan'), 0, 1000, 3000):
        row['startup_time_ms'] = value
        assert checker._calculate_stream_score(row, scoring_weights=enabled) == baseline
    row['startup_time_ms'] = 6000
    assert checker._calculate_stream_score(row, scoring_weights=enabled) == .80
    assert checker._calculate_stream_score(row, scoring_weights=SPORTS) == baseline


def test_startup_timing_requires_a_decoded_frame_and_respects_viewers():
    with patch('apps.stream.stream_check_utils.subprocess.Popen') as launch:
        assert _measure_video_startup_ms('http://fixture.invalid', 'test', 1, lambda: True) is None
        launch.assert_not_called()
        for data in (b'', b'\x80'):
            launch.return_value.stdout = BytesIO(data)
            measured = _measure_video_startup_ms('http://fixture.invalid', 'test', 1)
            assert (measured is not None) == bool(data)
            assert launch.return_value.stdout.closed
