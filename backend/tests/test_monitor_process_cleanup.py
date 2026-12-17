"""Process ownership during monitoring, quarantine and probe cancellation."""

import io
import subprocess
import threading
import time
from unittest.mock import Mock, call, patch

import pytest

from apps.stream import stream_monitoring_service as monitoring
from apps.stream.ffmpeg_stream_monitor import FFmpegStreamMonitor
from apps.stream.stream_check_utils import _probe_stream_for_loops
from apps.stream.stream_session_manager import SessionInfo, StreamInfo


@pytest.fixture
def process(monkeypatch):
    child = Mock(stdout=io.BytesIO(), stderr=io.BytesIO())
    child.poll.return_value = None
    monkeypatch.setattr(subprocess, 'Popen', Mock(return_value=child))
    return child


@pytest.fixture
def service(process):
    service = object.__new__(monitoring.StreamMonitoringService)
    service._running = True
    service._state_lock = threading.Lock()
    service.session_manager = Mock(scoring_windows={})
    service._update_monitoring_ranks = Mock()
    service._remove_stream_from_dispatcharr = Mock()
    stream = StreamInfo(stream_id=1, name='fixture', channel_id=1, url='http://example.invalid')
    service.session_manager.get_session.return_value = SessionInfo(
        session_id='s', channel_id=1, channel_name='fixture', regex_filter='.*',
        created_at=time.time(), streams={1: stream}, is_active=True, stagger_ms=0,
    )
    monitor = Mock(port_a=10001)
    monitor.get_stats.return_value = Mock(
        speed=1.0, is_alive=True, last_updated=time.time(), bitrate=100, fps=30,
    )
    service.monitors = {'s': {1: monitor}}
    service.sidecars = {'s': {1: monitoring._Sidecar(process, Mock(is_closed=False), Mock())}}
    return service


@pytest.mark.parametrize('case', [
    'session', 'service', 'sidecar_only', 'inactive', 'manual', 'removed', 'timeout',
    'dead', 'restart', 'slow', 'logo', 'looping', 'callback', 'callback_restart',
])
def test_stopping_a_monitor_reaps_its_detector(service, process, case):
    monitor = service.monitors['s'][1]
    sidecar = service.sidecars['s'][1]
    session = service.session_manager.get_session.return_value
    stream = session.streams[1]
    stats = monitor.get_stats.return_value
    # Stopping a process may cause an immediate callback. No wait under the lock.
    process.terminate.side_effect = lambda: assert_unlocked(service)
    if case == 'session':
        service.stop_session_monitors('s')
    elif case in ('service', 'sidecar_only'):
        if case == 'sidecar_only':
            service.monitors.clear()
        service.stop()
        service.stop()
        assert not service.monitors and not service.sidecars
    elif case in ('inactive', 'manual', 'removed'):
        if case == 'inactive':
            session.is_active = False
        elif case == 'manual':
            stream.status = 'quarantined'
        else:
            session.streams.clear()
        service._monitor_session('s')
    elif case.startswith('callback'):
        stats.is_alive = False
        stats.error_message = 'failure'
        stats.is_fatal = case == 'callback'
        service._on_stats_update('s', 1, stats, monitor)
    else:
        if case == 'slow':
            stats.speed = 0.4
            stream.low_speed_start_time = time.time() - 60
        elif case == 'timeout':
            stats.last_updated = 0
        elif case == 'logo':
            stream.consecutive_logo_misses = 4
        elif case == 'looping':
            service.session_manager.scoring_windows = {'s': {1: Mock()}}
            sidecar.detector.is_looping.return_value = True
            sidecar.detector.get_loop_duration.return_value = 30.0
            stream.status = 'review'
            stream.last_status_change = time.time() - 30
        else:
            stats.is_alive = False
            stats.is_fatal = case == 'dead'
        service._evaluate_session_streams('s')
    if case != 'sidecar_only':
        monitor.stop.assert_called_once()
    assert 1 not in service.monitors.get('s', {})
    assert 1 not in service.sidecars.get('s', {})
    assert sidecar.detector.is_closed
    process.terminate.assert_called_once()
    process.wait.assert_called_once()
    process.kill.assert_not_called()
    assert process.stdout.closed and process.stderr.closed
    subprocess.Popen.assert_not_called()


def assert_unlocked(service):
    assert not service._state_lock.locked()


def test_stalled_detector_is_killed_and_reaped(service, process):
    process.wait.side_effect = [subprocess.TimeoutExpired('ffmpeg', 2), -9]
    service.stop_session_monitors('s')
    process.kill.assert_called_once()
    assert process.wait.call_args_list == [call(timeout=2), call(timeout=2)]


def test_disabled_detector_stops_without_stopping_monitor(service, process):
    service.session_manager.get_session.return_value.enable_looping_detection = False
    service._evaluate_session_streams('s')
    service.monitors['s'][1].stop.assert_not_called()
    process.wait.assert_called_once()
    subprocess.Popen.assert_not_called()


@pytest.mark.parametrize('port', [None, 0, -1, 65536, '10001'])
def test_invalid_udp_port_never_reaches_ffmpeg(service, port):
    service.sidecars.clear()
    service.monitors['s'][1].port_a = port
    service._evaluate_session_streams('s')
    subprocess.Popen.assert_not_called()


def test_session_ends_while_starting_primary(service):
    service.monitors.clear()
    service.sidecars.clear()
    with patch.object(monitoring, 'FFmpegStreamMonitor') as constructor:
        monitor = constructor.return_value
        monitor.start.side_effect = lambda: service.stop_session_monitors('s') or True
        service._monitor_session('s')
        monitor.stop.assert_called_once()
    assert not service.monitors and not service.sidecars


def test_session_ends_while_starting_sidecar(service, process):
    service.sidecars.clear()
    subprocess.Popen.side_effect = lambda *a, **kw: service.stop_session_monitors('s') or process
    service._evaluate_session_streams('s')
    assert not service.monitors and not service.sidecars
    process.wait.assert_called_once()


def test_stale_callback_cannot_stop_replacement(service, process):
    stats = Mock(is_alive=False, error_message='late failure')
    service._on_stats_update('s', 1, stats, Mock())
    service.monitors['s'][1].stop.assert_not_called()
    service.session_manager.quarantine_stream.assert_not_called()
    process.terminate.assert_not_called()


@pytest.mark.parametrize('source', ['monitor', 'sidecar', 'probe'])
def test_failed_reader_start_reaps_ffmpeg(service, process, source):
    with patch.object(threading.Thread, 'start', side_effect=RuntimeError('cannot start')):
        if source == 'monitor':
            monitor = FFmpegStreamMonitor('http://example.invalid')
            assert not monitor.start()
            assert monitor._process is None
        elif source == 'sidecar':
            service.sidecars.clear()
            service._evaluate_session_streams('s')
            assert not service.sidecars
        else:
            with pytest.raises(RuntimeError, match='cannot start'):
                _probe_stream_for_loops('http://example.invalid', 'fixture')
    process.wait.assert_called_once()
    assert process.stdout.closed and process.stderr.closed


def test_reader_eof_reaps_live_primary(process):
    monitor = FFmpegStreamMonitor('http://example.invalid')
    assert monitor.start()
    monitor._monitor_thread.join(timeout=2)
    assert not monitor._monitor_thread.is_alive()
    assert monitor._process is None
    process.wait.assert_called_once()


def test_loop_abort_does_not_wait_for_probe_duration_or_retry(process):
    process.wait.side_effect = [
        subprocess.TimeoutExpired('ffmpeg', 0.5),
        subprocess.TimeoutExpired('ffmpeg', 1),
        -9,
    ]
    abort = Mock(side_effect=[False, True])
    assert _probe_stream_for_loops('http://example.invalid', 'fixture', should_abort=abort) == (
        False, None, 0,
    )
    process.terminate.assert_called_once()
    process.kill.assert_called_once()
    assert process.wait.call_args_list == [call(timeout=0.5), call(timeout=1), call(timeout=1)]
    assert process.stdout.closed and process.stderr.closed
    subprocess.Popen.assert_called_once()
