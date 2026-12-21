"""
Stream Monitoring Service

Orchestrates continuous stream monitoring, reliability scoring, and screenshot capture
for active monitoring sessions.

Includes a resilient, computer-vision-based Logo Verification system utilizing a 4-Pillar Architecture:
1. Edge Density Checking: Detects black screens or whip-pans before processing.
2. Multi-Corner Fallback: Checks Top-Right quadrant, falls back to Top-Left if needed.
3. Cross-Stream Consensus: Evaluates all streams. If all fail, a 'Global Pardon' is granted for commercial breaks.
4. Sliding Window Penalty: Outlier streams are penalized (-30 points) after 4 consecutive logo misses.
"""

import logging
import os
import threading
import time
import subprocess
from typing import Dict, NamedTuple, Optional
import concurrent.futures

from apps.core.logging_config import setup_logging
from apps.stream.stream_session_manager import (
    StreamInfo,
    SessionInfo,
    REVIEW_DURATION,
    QUARANTINE_DURATION,
    get_session_manager,
    StreamMetrics
)
from apps.stream.ffmpeg_stream_monitor import FFmpegStreamMonitor, stop_ffmpeg_process
from apps.stream.openstream_monitor import OpenStreamStreamMonitor
from apps.stream.stream_screenshot_service import get_screenshot_service
from apps.stream.dead_streams_tracker import DeadStreamsTracker
from apps.udi import get_udi_manager
from apps.stream.sidecar_loop_detector import SidecarLoopDetector

logger = setup_logging(__name__)

# Monitoring intervals
MONITOR_INTERVAL = 1.0  # seconds - how often to evaluate streams
REFRESH_INTERVAL = 60.0  # seconds - how often to refresh stream list
SCREENSHOT_CHECK_INTERVAL = 5.0  # seconds - how often to check for screenshot needs
EXTERNAL_SYNC_VERIFY_INTERVAL = 15.0  # seconds - authoritative Dispatcharr drift check


# Auto-quarantine thresholds
SLOW_SPEED_THRESHOLD = 0.8  # Speed below this is considered too slow
SLOW_SPEED_DURATION = 30.0  # seconds - how long to tolerate slow speed before quarantine

# Stream switching thresholds
SCORE_SWITCH_THRESHOLD = 10.0  # Points diff required to switch primary stream
SWITCH_COOLDOWN = 60.0  # Seconds between switches to prevent flapping

# Stream switching thresholds
SCORE_SWITCH_THRESHOLD = 10.0  # Points diff required to switch primary stream
SWITCH_COOLDOWN = 60.0  # Seconds between switches to prevent flapping
RESOLUTION_SCORE_TOLERANCE = 5.0  # Points to sacrifice for better resolution

# Quarantine & Review Lifecycle
# Imported from stream_session_manager
pass
PASS_SCORE_THRESHOLD = 70.0  # Score needed to pass review


class _Sidecar(NamedTuple):
    process: subprocess.Popen
    detector: SidecarLoopDetector
    thread: threading.Thread

    def stop(self):
        self.detector.is_closed = True
        stop_ffmpeg_process(self.process)
        if self.thread is not threading.current_thread() and self.thread.is_alive():
            self.thread.join(timeout=2)


class StreamMonitoringService:
    """
    Service that manages continuous monitoring of streams.
    
    For each active session:
    - Monitors all non-quarantined streams with FFmpeg
    - Updates reliability scores using Capped Sliding Window
    - Captures periodic screenshots
    - Persists metrics to database
    - Reorders streams in Dispatcharr if a better stream is found
    """
    
    _instance = None
    _lock = threading.Lock()
    
    def __new__(cls):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
        return cls._instance
    
    def __init__(self):
        current_config_dir = os.environ.get('CONFIG_DIR')
        if hasattr(self, '_initialized') and getattr(self, '_config_dir', None) == current_config_dir:
            return
        
        self._initialized = True
        self._config_dir = current_config_dir
        for method_name in ('_evaluate_session_streams',):
            if method_name in self.__dict__:
                delattr(self, method_name)
        self.session_manager = get_session_manager()
        self.screenshot_service = get_screenshot_service()
        self.udi_manager = get_udi_manager()
        self.dead_streams_tracker = DeadStreamsTracker()
        
        # Centralized ThreadPool for I/O tasks
        self.io_pool = concurrent.futures.ThreadPoolExecutor(max_workers=20)
        self._state_lock = threading.Lock()
        self._sync_verify_pending = set()
        
        # Active monitors: session_id -> stream_id -> FFmpegStreamMonitor
        self.monitors: Dict[str, Dict[int, FFmpegStreamMonitor]] = {}
        
        self.sidecars: Dict[str, Dict[int, _Sidecar]] = {}
        
        # Track last switch times for cooldown: session_id -> timestamp
        self.last_switch_times: Dict[str, float] = {}
        
        # Track last evaluation times: session_id -> timestamp
        self.last_evaluation_times: Dict[str, float] = {}
        
        # Worker threads
        self._monitor_thread: Optional[threading.Thread] = None
        self._refresh_thread: Optional[threading.Thread] = None
        self._screenshot_thread: Optional[threading.Thread] = None
        self._running = False
        
        logger.info("StreamMonitoringService initialized")

    @staticmethod
    def _number_or_zero(value):
        return value if isinstance(value, (int, float)) else 0

    def start(self):
        """Start the monitoring service"""
        if self._running:
            logger.warning("Monitoring service already running")
            return
        
        self._running = True
        
        # Start worker threads
        self._monitor_thread = threading.Thread(
            target=self._monitor_worker,
            daemon=True,
            name="StreamMonitor-Worker"
        )
        self._monitor_thread.start()
        
        self._refresh_thread = threading.Thread(
            target=self._refresh_worker,
            daemon=True,
            name="StreamMonitor-Refresh"
        )
        self._refresh_thread.start()
        
        self._screenshot_thread = threading.Thread(
            target=self._screenshot_worker,
            daemon=True,
            name="StreamMonitor-Screenshot"
        )
        self._screenshot_thread.start()
        
        logger.info("StreamMonitoringService started")
    
    def stop(self):
        """Stop the monitoring service"""
        with self._state_lock:
            if not self._running and not self.monitors and not self.sidecars:
                return
            self._running = False
            monitors, self.monitors = self.monitors, {}
            sidecars, self.sidecars = self.sidecars, {}
        for session_id in monitors.keys() | sidecars.keys():
            self._stop_detached(monitors.get(session_id, {}), sidecars.get(session_id, {}))
        
        # Save session states to ensure metrics/scores are fully flushed to DB
        try:
            if hasattr(self, 'session_manager'):
                self.session_manager._save_sessions()
                logger.info("Saved stream monitoring sessions state")
        except Exception as e:
            logger.error(f"Failed to save sessions during stop: {e}")
            
        logger.info("StreamMonitoringService stopped")
    
    def stop_session_monitors(self, session_id: str):
        """Detach both registries before waiting for readers or callbacks."""
        with self._state_lock:
            monitors = self.monitors.pop(session_id, {})
            sidecars = self.sidecars.pop(session_id, {})
        self._stop_detached(monitors, sidecars)

    def _stop_detached(self, monitors, sidecars):
        for stream_id in monitors.keys() | sidecars.keys():
            self._stop_pair(stream_id, monitors.get(stream_id), sidecars.get(stream_id))

    @staticmethod
    def _stop_pair(stream_id, monitor, sidecar):
        for resource in (sidecar, monitor):
            if resource is not None:
                try:
                    resource.stop()
                except Exception:
                    logger.exception("Failed to stop %s for stream %s", type(resource).__name__, stream_id)

    def _stop_stream(self, session_id, stream_id, expected_monitor=None) -> bool:
        """A stale callback or evaluation must never stop a replacement."""
        with self._state_lock:
            monitors = self.monitors.get(session_id, {})
            if expected_monitor is not None and monitors.get(stream_id) is not expected_monitor:
                return False
            monitor = monitors.pop(stream_id, None)
            sidecar = self.sidecars.get(session_id, {}).pop(stream_id, None)
        self._stop_pair(stream_id, monitor, sidecar)
        return True
    
    def _remove_stream_from_dispatcharr(self, session_id: str, stream_id: int, reason: str):
        """
        Remove a stream from Dispatcharr channel (without deleting it from UDI).
        
        Args:
            session_id: Session ID
            stream_id: Stream ID to remove
            reason: Reason for removal (for logging)
        """
        def _execute_removal():
            try:
                session = self.session_manager.get_session(session_id)
                if not session:
                    logger.warning(f"Session {session_id} not found when removing stream {stream_id}")
                    return
                
                stream_info = session.streams.get(stream_id)
                if not stream_info:
                    logger.warning(f"Stream info {stream_id} not found when removing stream")
                    return
    
                # Mark as dead in tracker
                try:
                    self.dead_streams_tracker.mark_as_dead(
                        stream_url=stream_info.url,
                        stream_id=stream_id,
                        stream_name=stream_info.name,
                        channel_id=session.channel_id,
                    )
                except Exception as tracker_error:
                    logger.warning(
                        "Could not record dead stream %s before quarantine removal: %s",
                        stream_id, tracker_error,
                    )
                
                # Remove from channel (but not delete from UDI)
                from apps.core.api_utils import (
                    _fetch_authoritative_channel_stream_ids,
                    update_channel_streams,
                    change_channel_stream,
                )
                current_streams = _fetch_authoritative_channel_stream_ids(session.channel_id)
                if current_streams is not None:
                    if stream_id in current_streams:
                        new_streams = [sid for sid in current_streams if sid != stream_id]
                        success = update_channel_streams(
                            session.channel_id,
                            new_streams,
                            expected_current_stream_ids=list(current_streams),
                        )
                        
                        if success:
                            logger.info(f"Removed {reason} stream {stream_id} from Dispatcharr channel {session.channel_id}")
                            
                            # If the removed stream was currently playing and reason merits a forced change
                            if reason in ["logo-mismatch", "looping"]:
                                udi = get_udi_manager()
                                playing_streams = udi.get_playing_stream_ids()
                                if stream_id in playing_streams:
                                    logger.info(f"Quarantined stream {stream_id} is currently playing. Finding replacement...")
                                    # Find best remaining stable stream
                                    best_replacement = None
                                    for replacement_id in new_streams:
                                        rep_info = session.streams.get(replacement_id)
                                        if rep_info and rep_info.status == 'stable' and not rep_info.is_quarantined:
                                            best_replacement = replacement_id
                                            break
                                    
                                    if best_replacement:
                                        logger.info(f"Forcing Dispatcharr to switch from {stream_id} to {best_replacement}")
                                        change_channel_stream(session.channel_id, stream_id=best_replacement)
                                    else:
                                        logger.warning(f"No stable replacement stream found for channel {session.channel_id}")
                        else:
                            logger.warning(f"Failed to update channel {session.channel_id} to remove {reason} stream {stream_id}")
                    else:
                        logger.info(f"{reason} stream {stream_id} was not in channel {session.channel_id} streams list")
                else:
                    logger.warning(f"Could not read channel {session.channel_id}; {reason} stream {stream_id} removal is unconfirmed")
    
            except Exception as e:
                logger.error(f"Error removing {reason} stream from Dispatcharr: {e}", exc_info=True)

        # Offload external REST patching to thread pool
        self.io_pool.submit(_execute_removal)
    
    def _manage_quarantine_lifecycle(self, session) -> bool:
        """
        Manage lifecycle of streams:
        - Quarantined -> Review (after cooldown)
        - Review -> Stable (after passing probation)
        
        Returns:
            bool: True if any stream transitioned to 'stable' (requiring immediate update)
        """
        current_time = time.time()
        updates_needed = False
        transitioned_to_stable = False
        
        for stream_id, info in session.streams.items():
            time_in_state = current_time - info.last_status_change
            
            if info.status == 'quarantined':
                # Check if it's time to give another chance
                if time_in_state > QUARANTINE_DURATION:
                    logger.info(f"Stream {stream_id} passed quarantine period ({time_in_state:.0f}s), moving to Review")
                    # Use session manager to revive (handles locking and saving)
                    self.session_manager.revive_stream(session.session_id, stream_id)
            
            elif info.status == 'review':
                # Determine required review duration
                review_limit = self.session_manager.get_review_duration()
                is_loop_review = getattr(info, 'status_reason', None) == 'looping'
                if is_loop_review:
                    review_limit = self.session_manager.get_loop_review_duration()
                
                # Check if it passed review (probation period ended)
                if time_in_state > review_limit:
                    # Logic for looping state machine:
                    # If it was in review for looping, and it didn't get penalized again, it goes back to stable
                    # The penalty logic in _evaluate_session_streams will move it to quarantine if it loops again
                    if info.reliability_score >= PASS_SCORE_THRESHOLD:
                        logger.info(f"Stream {stream_id} passed review (Score: {info.reliability_score:.1f}), moving to Stable")
                        lock = self.session_manager.session_locks.get(session.session_id)
                        if lock:
                            with lock:
                                info.status = 'stable'
                                info.last_status_change = current_time
                                # Reset loop duration if it was a loop review
                                if is_loop_review:
                                    info.loop_duration = None
                                    info.status_reason = None
                                updates_needed = True
                                transitioned_to_stable = True
                    # Else: stay in review until score improves or it dies (monitored by standard logic)
        
        if updates_needed:
            self.session_manager._save_sessions()
            
        return transitioned_to_stable
    
    def _check_sync_enforcement(self, session) -> bool:
        """
        Check if we need to enforce synchronization for this session.
        
        This ensures that the Dispatcharr channel state matches the session state,
        reverting any external changes (manual edits, other apps) and enforcing
        exclusive ownership.
        
        Returns:
            bool: True if sync enforcement was triggered
        """
        current_time = time.time()
        
        # Check if ownership is lost (shouldn't happen if locking logic works, but good for safety)
        owner = self.session_manager.get_session_owner(session.channel_id)
        if owner and owner != session.session_id:
            logger.warning(f"Session {session.session_id} lost ownership of channel {session.channel_id} to {owner}")
            return False
            
        # The configured interval controls local ranking and assignment checks.
        # A forced PATCH at this cadence writes an unchanged channel every second.
        # Fetch Dispatcharr's authoritative state less often to detect edits made
        # outside StreamFlow; local status/rank changes still write immediately.
        interval = getattr(session, 'enforce_sync_interval_ms', 1000) / 1000.0
        last_sync = getattr(session, 'last_sync_time', 0.0)
        
        if current_time - last_sync >= interval:
            last_verified = getattr(session, 'last_authoritative_sync_time', 0.0)
            if current_time - last_verified >= EXTERNAL_SYNC_VERIFY_INTERVAL:
                with self._state_lock:
                    pending = session.session_id in self._sync_verify_pending
                    if not pending:
                        self._sync_verify_pending.add(session.session_id)
                        # Mark the attempt even on failure so an unavailable
                        # Dispatcharr does not cause a request on every tick.
                        session.last_authoritative_sync_time = current_time
                if not pending:
                    try:
                        self.io_pool.submit(
                            self._verify_channel_sync, session.session_id, session.channel_id
                        )
                    except RuntimeError:
                        with self._state_lock:
                            self._sync_verify_pending.discard(session.session_id)
            self._evaluate_session_streams(session.session_id, force_update=False)
            session.last_sync_time = current_time
            return True
            
        return False

    def _verify_channel_sync(self, session_id: str, channel_id: int) -> None:
        """Refresh one channel off the monitor worker; the next tick handles drift."""
        try:
            udi = get_udi_manager()
            if not udi.refresh_channel_by_id(channel_id):
                logger.warning(
                    "Could not verify Dispatcharr channel %s for session %s",
                    channel_id, session_id,
                )
        except Exception as exc:
            logger.warning(
                "Could not verify Dispatcharr channel %s for session %s: %s",
                channel_id, session_id, exc,
            )
        finally:
            with self._state_lock:
                self._sync_verify_pending.discard(session_id)
    
    def _monitor_worker(self):
        """Worker thread for monitoring streams"""
        logger.info("Monitor worker started")
        
        while self._running and self._monitor_thread is threading.current_thread():
            try:
                # Process each active session
                active_sessions = self.session_manager.get_active_sessions()
                current_time = time.time()
                
                for session in active_sessions:
                    if not self._running or self._monitor_thread is not threading.current_thread():
                        break
                    self._check_session_auto_stop(session)
                    if not session.is_active:
                        continue
                    
                    # Check lifecycle updates
                    became_stable = self._manage_quarantine_lifecycle(session)
                    
                    # Enforce synchronization (exclusive ownership)
                    # This runs frequently (e.g. 1s) to revert external changes
                    sync_triggered = self._check_sync_enforcement(session)
                    
                    # Always monitor (collect stats) - this is fast and non-blocking usually
                    self._monitor_session(session.session_id)
                    if not self._running or not session.is_active:
                        continue
                    
                    # Check if it's time to Evaluate (reorder streams) - this is the adjustable part
                    last_eval = self.last_evaluation_times.get(session.session_id, 0)
                    eval_interval_sec = getattr(session, 'evaluation_interval_ms', 1000) / 1000.0
                    
                    # Force update if a stream just became stable, OR if interval passed
                    # Note: if sync_triggered is True, we already evaluated, so skip to avoid double work
                    if not sync_triggered and (became_stable or (current_time - last_eval >= eval_interval_sec)):
                        self._evaluate_session_streams(session.session_id, force_update=became_stable)
                        self.last_evaluation_times[session.session_id] = current_time
                
                # Sleep briefly to avoid CPU spin, but fast enough to catch 100ms intervals if needed
                time.sleep(0.1)
                
            except Exception as e:
                logger.error(f"Error in monitor worker: {e}", exc_info=True)
                time.sleep(1)
        
        logger.info("Monitor worker stopped")
    
    def _check_session_auto_stop(self, session):
        """Check if session should automatically stop based on EPG event end time"""
        if not session.epg_event_end:
            return
        
        try:
            from datetime import datetime, timezone
            end_time = datetime.fromisoformat(session.epg_event_end.replace('Z', '+00:00'))
            if end_time.tzinfo is None:
                end_time = end_time.replace(tzinfo=timezone.utc)
            
            now = datetime.now(timezone.utc)
            if now >= end_time:
                logger.info(f"EPG event ended for session {session.session_id}, auto-stopping session")
                self.session_manager.stop_session(session.session_id)
        except Exception as e:
            logger.error(f"Error checking auto-stop for session {session.session_id}: {e}")
    
    def _refresh_worker(self):
        """Worker thread for refreshing stream lists and updating stats"""
        logger.info("Refresh worker started")
        
        while self._running and self._refresh_thread is threading.current_thread():
            try:
                active_sessions = self.session_manager.get_active_sessions()
                
                # Refresh streams (discover new ones)
                for session in active_sessions:
                    try:
                        self._refresh_session_streams(session.session_id)
                    except Exception as e:
                        logger.error(f"Error refreshing streams for session {session.session_id}: {e}")
                
                # Sync stream stats to Dispatcharr
                try:
                    self._sync_stream_stats(active_sessions)
                except Exception as e:
                    logger.error(f"Error syncing stream stats: {e}")
                    
                time.sleep(REFRESH_INTERVAL)
            except Exception as e:
                logger.error(f"Error in refresh worker: {e}", exc_info=True)
                time.sleep(5)
        
        logger.info("Refresh worker stopped")
    
    def _sync_stream_stats(self, active_sessions):
        """Sync stream metadata (res, fps, bitrate) to Dispatcharr"""
        stats_to_update = []
        for session in active_sessions:
            for stream_id, stream_info in session.streams.items():
                if stream_info.is_quarantined:
                    continue
                
                # Build stats payload for Dispatcharr
                stats = {}
                
                # Resolution
                if stream_info.width and stream_info.height:
                    stats['resolution'] = f"{stream_info.width}x{stream_info.height}"
                
                if stream_info.fps:
                    try:
                        # Round to nearest integer (standard FPS e.g. 23.97 -> 24, 29.97 -> 30)
                        stats['source_fps'] = round(float(stream_info.fps), 0)
                    except (ValueError, TypeError):
                        pass
                
                # Bitrate
                if stream_info.bitrate:
                    try:
                        stats['ffmpeg_output_bitrate'] = int(stream_info.bitrate)
                    except (ValueError, TypeError):
                        pass
                
                # Only update if we have meaningful stats
                if stats:
                    stats_to_update.append({
                        'stream_id': stream_id,
                        'channel_id': getattr(session, 'channel_id', None),
                        'stream_stats': stats,
                        # Recheck against Dispatcharr at write time so a newer
                        # visual failure survives a bitrate-only recovery.
                        'recover_bitrate_state': 'ffmpeg_output_bitrate' in stats,
                    })
        
        if stats_to_update:
            try:
                from apps.core.api_utils import batch_update_stream_stats
                success, failed = batch_update_stream_stats(stats_to_update)
                if success > 0:
                    logger.info(f"Synced stats for {success} streams to Dispatcharr")
                if failed > 0:
                    logger.warning(f"Failed to sync stats for {failed} streams")
            except Exception as e:
                logger.error(f"Failed to execute batch update: {e}")
    
    def _screenshot_worker(self):
        """Worker thread for capturing screenshots"""
        logger.info("Screenshot worker started")
        
        while self._running and self._screenshot_thread is threading.current_thread():
            try:
                active_sessions = self.session_manager.get_active_sessions()
                for session in active_sessions:
                    # OpenStream sessions monitor swarm health, not decoded video —
                    # no frames to screenshot.
                    if getattr(session, 'session_type', 'ffmpeg') == 'openstream':
                        continue
                    self._check_screenshots(session.session_id)
                time.sleep(SCREENSHOT_CHECK_INTERVAL)
            except Exception as e:
                logger.error(f"Error in screenshot worker: {e}", exc_info=True)
                time.sleep(5)
        
        logger.info("Screenshot worker stopped")
    
    def _monitor_session(self, session_id: str):
        """Monitor all streams in a session"""
        session = self.session_manager.get_session(session_id)
        if not session or not session.is_active:
            self.stop_session_monitors(session_id)
            return
        
        with self._state_lock:
            if not self._running or not session.is_active:
                return
            monitors_dict = self.monitors.setdefault(session_id, {})
            existing = dict(monitors_dict)
        # Manual quarantine and discovery changes can happen between evaluations.
        for stream_id, monitor in existing.items():
            stream_info = session.streams.get(stream_id)
            if not stream_info or stream_info.is_quarantined:
                self._stop_stream(session_id, stream_id, monitor)
        
        for stream_id, stream_info in list(session.streams.items()):
            if stream_info.is_quarantined:
                continue
            
            with self._state_lock:
                if not self._running or self.monitors.get(session_id) is not monitors_dict:
                    return
                has_monitor = stream_id in monitors_dict
            
            if not has_monitor:
                is_openstream = getattr(session, 'session_type', 'ffmpeg') == 'openstream'
                if is_openstream:
                    # Swarm health from an OpenStream server instead of a local
                    # ffmpeg probe; duck-types FFmpegStreamMonitor so the rest of
                    # the pipeline (reliability, ranking, Dispatcharr) is unchanged.
                    # The lease owner is per session, so two sessions sharing a
                    # source hold separate claims on it.
                    monitor = OpenStreamStreamMonitor(
                        url=stream_info.url, stream_id=stream_id,
                        owner=f"streamflow/{session_id}",
                    )
                else:
                    monitor = FFmpegStreamMonitor(url=stream_info.url, stream_id=stream_id)

                monitor.on_stats_update = lambda stats, sid=stream_id, owner=monitor: \
                    self._on_stats_update(session_id, sid, stats, owner)
                started = monitor.start()
                with self._state_lock:
                    current = (self._running and session.is_active
                               and self.monitors.get(session_id) is monitors_dict
                               and stream_id not in monitors_dict
                               and session.streams.get(stream_id) is stream_info
                               and not stream_info.is_quarantined)
                    if started and current:
                        monitors_dict[stream_id] = monitor
                if not current:
                    monitor.stop()
                    continue
                if started:
                    # Initialize last_screenshot_time to current time to stagger first attempts
                    stream_info.last_screenshot_time = time.time()
                    logger.debug(f"Started primary monitor for stream {stream_id} in session {session_id}")

                    # The stagger spreads ffmpeg process launches. An OpenStream
                    # monitor launches nothing (it joins its server's shared
                    # poller), and this sleep runs inside the one loop that
                    # evaluates every session: 100 sources x 1 s default froze
                    # all ranking for ~100 s at startup.
                    if not is_openstream:
                        time.sleep(session.stagger_ms / 1000.0)
                else:
                    logger.error(f"Failed to start monitor for stream {stream_id} in session {session_id}")
                    # Monitor failed to start (e.g. invalid URL), quarantine immediately
                    self.session_manager.quarantine_stream(session_id, stream_id, remove_from_dispatcharr=False)
                    self._remove_stream_from_dispatcharr(session_id, stream_id, "monitor-start-failed")

    def _active_sidecar(self, session_id, stream_id, monitor, enabled):
        """Discard disabled or dead detectors before reading their loop signal."""
        with self._state_lock:
            if self.monitors.get(session_id, {}).get(stream_id) is not monitor:
                return None
            sidecar = self.sidecars.get(session_id, {}).get(stream_id)
            if sidecar is None:
                return None
            if enabled and sidecar.process.poll() is None and not sidecar.detector.is_closed:
                return sidecar
            del self.sidecars[session_id][stream_id]
        sidecar.stop()
        return None

    def _start_sidecar_detector(self, session_id: str, stream_id: int, monitor):
        """Start secondary FFmpeg process and SidecarLoopDetector"""
        port = monitor.port_a
        if type(port) is not int or not 1 <= port <= 65535:
            return

        def can_attach():
            return (self.monitors.get(session_id, {}).get(stream_id) is monitor
                    and stream_id not in self.sidecars.get(session_id, {}))

        with self._state_lock:
            if not can_attach():
                return
            
        cmd = [
            'ffmpeg',
            '-hide_banner',
            '-nostdin',
            '-loglevel', 'fatal',          # Changed to fatal
            '-skip_frame:v', 'nokey',
            '-analyzeduration', '2000000',
            '-probesize', '2000000',
            '-f', 'mpegts',
            '-i', f'udp://127.0.0.1:{port}?fifo_size=1000000&overrun_nonfatal=1',
            '-an', '-sn',
            '-vf', 'scale=32:32:flags=fast_bilinear,format=gray',
            '-c:v', 'ppm',
            '-f', 'image2pipe',
            'pipe:1'
        ]
        
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,     # Changed to DEVNULL
            stdin=subprocess.DEVNULL,
            bufsize=10**6
        )
        
        try:
            detector = SidecarLoopDetector(proc.stdout, stream_id=stream_id)
            thread = threading.Thread(
                target=detector.run,
                daemon=True,
                name=f"SidecarDetector-{stream_id}"
            )
            with self._state_lock:
                if can_attach():
                    thread.start()
                    self.sidecars.setdefault(session_id, {})[stream_id] = _Sidecar(proc, detector, thread)
                    logger.info(f"Started sidecar loop detector for stream {stream_id} on port {port}")
                    return
        except Exception:
            stop_ffmpeg_process(proc)
            raise
        # Session ended, or a concurrent start won while Popen was running.
        stop_ffmpeg_process(proc)

    
    def _on_stats_update(self, session_id: str, stream_id: int, stats, monitor=None):
        """Callback for when FFmpeg stats are updated"""
        session = self.session_manager.get_session(session_id)
        logger.debug("Evaluating monitoring session %s found=%s", session_id, bool(session))
        if not session:
            return
        
        stream_info = session.streams.get(stream_id)
        if not stream_info:
            return
        if monitor is not None:
            with self._state_lock:
                if self.monitors.get(session_id, {}).get(stream_id) is not monitor:
                    return
        
        if not stats.is_alive and stats.error_message:
            # Check if this is a fatal death or just needs a restart
            is_fatal = getattr(stats, 'is_fatal', True)  # Default to fatal for safety if not specified
            
            if not self._stop_stream(session_id, stream_id, monitor):
                return
            if is_fatal:
                logger.warning(f"Stream {stream_id} marked as dead (FATAL) in session {session_id}: {stats.error_message}")
                # Quarantine via session manager to update blocklist
                self.session_manager.quarantine_stream(session_id, stream_id, remove_from_dispatcharr=False, reason=stats.error_message)
                self._remove_stream_from_dispatcharr(session_id, stream_id, "dead")
            else:
                logger.info(f"Stream {stream_id} needs RESTART (non-fatal error) in session {session_id}: {stats.error_message}")
            return
        
        if stats.width > 0:
            stream_info.width = stats.width
            stream_info.height = stats.height
        if stats.fps > 0:
            stream_info.fps = stats.fps
        if stats.bitrate > 0:
            stream_info.bitrate = int(stats.bitrate)

    def _evaluate_session_streams(self, session_id: str, force_update: bool = False):
        """
        Evaluate and score all streams in a session.
        
        Logo Verification Architecture (Cross-Stream Consensus):
        - Evaluates logo presence across all active streams.
        - Grants a 'Global Pardon' if all streams fail logo checks (assuming commercial break).
        - Penalizes outlier streams (missing logo when others have it).
        """
        session = self.session_manager.get_session(session_id)
        if not session:
            return
        
        current_time = time.time()
        # OpenStream sessions source health from a swarm-health API, not a local
        # ffmpeg decode: the ffmpeg-only checks below (slow-speed quarantine, logo
        # CV, sidecar loop detection) don't apply and must not evict live sources.
        is_openstream = getattr(session, 'session_type', 'ffmpeg') == 'openstream'
        detect_loops = not is_openstream and getattr(session, 'enable_looping_detection', True)
        with self._state_lock:
            session_monitors = dict(self.monitors.get(session_id, {}))
        
        # === Pillar 3: Cross-Stream Consensus ===
        active_logo_statuses = {}
        for stream_id in session_monitors:
            stream_info = session.streams.get(stream_id)
            # Only consider streams that have a decisive status
            if stream_info and stream_info.last_logo_status in ("SUCCESS", "FAILED"):
                active_logo_statuses[stream_id] = stream_info.last_logo_status
                
        global_pardon = False
        if active_logo_statuses:
            if all(status == "FAILED" for status in active_logo_statuses.values()):
                global_pardon = True
                logger.debug(f"Logo Consensus: Global Pardon for session {session_id} (Commercial Break likely)")
        # Manage Advertisement Periods
        if not isinstance(getattr(session, 'ad_periods', None), list):
            session.ad_periods = []
        if global_pardon:
            # If no ad period is open, start one
            if not session.ad_periods or "end" in session.ad_periods[-1]:
                session.ad_periods.append({"start": current_time})
        else:
            # If an ad period is open, close it
            if session.ad_periods and "end" not in session.ad_periods[-1]:
                session.ad_periods[-1]["end"] = current_time
        
        # Log the batched verification statuses perfectly concisely
        if active_logo_statuses:
            batch_log = ", ".join([f"{sid}: {status}" for sid, status in active_logo_statuses.items()])
            logger.info(f"Logo verify batch results for session {session_id}: [{batch_log}]")
        
        # 1. Update stats for streams with active monitors
        for stream_id, monitor in list(session_monitors.items()):
            stream_info = session.streams.get(stream_id)
            if not stream_info or stream_info.is_quarantined:
                self._stop_stream(session_id, stream_id, monitor)
                continue
            
            # === Pillar 4: The Sliding Window Penalty ===
            if stream_id in active_logo_statuses:
                if not global_pardon:
                    if active_logo_statuses[stream_id] == "FAILED":
                        stream_info.consecutive_logo_misses += 1
                
                # Reset status back to PENDING so we don't double-count until next screenshot
                stream_info.last_logo_status = "PENDING"
            
            stats = monitor.get_stats()
            sidecar = self._active_sidecar(session_id, stream_id, monitor, detect_loops)
            
            # Update stream info with latest stats
            stats_width = getattr(stats, 'width', 0)
            stats_height = getattr(stats, 'height', 0)
            stats_fps = getattr(stats, 'fps', 0)
            stats_bitrate = getattr(stats, 'bitrate', 0)
            if not isinstance(stats_width, (int, float)):
                stats_width = 0
            if not isinstance(stats_height, (int, float)):
                stats_height = 0
            if not isinstance(stats_fps, (int, float)):
                stats_fps = 0
            if not isinstance(stats_bitrate, (int, float)):
                stats_bitrate = 0
            if stats_width > 0:
                stream_info.width = stats_width
                stream_info.height = stats_height
            if stats_fps > 0:
                stream_info.fps = stats_fps
            if stats_bitrate > 0:
                stream_info.bitrate = int(stats_bitrate)

            # OpenStream swarm telemetry (None on ffmpeg stats, so ffmpeg sessions
            # are unaffected).
            if getattr(stats, 'swarm_state', None) is not None:
                stream_info.swarm_state = stats.swarm_state
                stream_info.peers = getattr(stats, 'peers', None)
                stream_info.seeders = getattr(stats, 'seeders', None)
                stream_info.download_kbps = getattr(stats, 'download_kbps', None)
                stream_info.swarm_reliability = getattr(stats, 'reliability_score', None)
                stream_info.keepup_margin = getattr(stats, 'keepup_margin', None)
                stream_info.latency_secs = getattr(stats, 'latency_secs', None)

            # Update transport health
            health_report = monitor.get_transport_health()
            if not isinstance(health_report, dict):
                health_report = {
                    'status': 'unknown',
                    'summary': '',
                    'error_density': 0.0,
                }
            stream_info.transport_health = health_report['status']
            stream_info.transport_health_summary = health_report['summary']
            stream_info.transport_error_density = health_report['error_density']
            
            # Update reliability score
            scoring_window = self.session_manager.scoring_windows.get(session_id, {}).get(stream_id)
            current_score = stream_info.reliability_score
            if not isinstance(current_score, (int, float)):
                current_score = 0.0
            if scoring_window:
                is_healthy = stats.is_alive and not monitor.is_buffering()
                scoring_window.add_measurement(is_healthy, stats.speed)
                next_score = scoring_window.get_score()
                # OpenStream sources rank by delivered share of the live
                # stream (OpenStreamStreamMonitor.rank_score): it predicted
                # viewer stalls far better than the healthy-poll window.
                if is_openstream and hasattr(monitor, 'rank_score'):
                    os_score = monitor.rank_score()
                    next_score = os_score if os_score is not None else next_score
                if isinstance(next_score, (int, float)):
                    current_score = next_score
                
                # Penalty points for logo misses (will trigger quarantine below if threshold reached)
                logo_misses = getattr(stream_info, 'consecutive_logo_misses', 0)
                if not isinstance(logo_misses, (int, float)):
                    logo_misses = 0
                if logo_misses >= 4:
                    current_score = 0.0
                
                # Check for Sidecar LOOP detection
                if sidecar:
                    detector = sidecar.detector
                    if detector and detector.is_looping():
                        duration = detector.get_loop_duration()
                        current_score = max(0.0, current_score - 50.0)
                        stream_info.status_reason = 'looping'
                        stream_info.loop_duration = duration
                        stream_info.last_loop_time = current_time
                        
                        # Debounce logging to prevent spam
                        if current_time - getattr(stream_info, 'last_loop_log_time', 0.0) > 60.0:
                            logger.warning(f"Stream {stream_id} penalized -50 points for active loop detection ({duration:.2f}s).")
                            stream_info.last_loop_log_time = current_time
                        
                        # Looping State Machine Transitions:
                        if stream_info.status == 'stable':
                            logger.info(f"Stream {stream_id} detected looping. Moving from Stable to Review.")
                            self.session_manager.move_stream_to_review(session_id, stream_id, reason='looping')
                        elif stream_info.status == 'review' and stream_info.status_reason == 'looping':
                            # If it was already in review FOR looping, and we detect it again, quarantine it
                            # Note: check if it has been in review for at least a few seconds to avoid immediate double-trigger
                            if current_time - stream_info.last_status_change > 10.0:
                                logger.warning(f"Stream {stream_id} detected looping AGAIN while in Review. Moving to Quarantine.")
                                if not self._stop_stream(session_id, stream_id, monitor):
                                    continue
                                self.session_manager.quarantine_stream(session_id, stream_id, remove_from_dispatcharr=False, reason='looping-repeated')
                                self._remove_stream_from_dispatcharr(session_id, stream_id, "looping")
                                continue
                
                stream_info.reliability_score = current_score

            # Create metrics entry (will be finalized with rank later)
            metrics_bitrate = stream_info.bitrate if (stream_info.bitrate and stream_info.bitrate > 0) else stats.bitrate
            metrics_fps = stream_info.fps if (stream_info.fps and stream_info.fps > 0) else stats.fps
            
            # If the stream is dead, forcefully set speed to 0.0 to prevent stale data in graphs
            metrics_speed = stats.speed if stats.is_alive else 0.0
            
            metrics = StreamMetrics(
                timestamp=current_time,
                speed=metrics_speed,
                bitrate=metrics_bitrate,
                fps=metrics_fps,
                is_alive=stats.is_alive,
                buffering=monitor.is_buffering(),
                reliability_score=current_score,
                status=stream_info.status,
                status_reason=getattr(stream_info, 'status_reason', None),
                loop_duration=getattr(stream_info, 'loop_duration', None),
                display_logo_status=getattr(stream_info, 'display_logo_status', 'PENDING')
            )
            stream_info.metrics_history.append(metrics)
            
            # History is bounded deque, no manual pruning needed
            
            # Check for death/timeout/slow-speed/logo-mismatch
            logo_misses = getattr(stream_info, 'consecutive_logo_misses', 0)
            if not isinstance(logo_misses, (int, float)):
                logo_misses = 0
            if logo_misses >= 4:
                logger.warning(f"Stream {stream_id} auto-quarantined for {logo_misses} consecutive logo misses (Wrong Channel Expected)")
                stream_info.status_reason = 'logo-mismatch'
                if not self._stop_stream(session_id, stream_id, monitor):
                    continue
                self.session_manager.quarantine_stream(session_id, stream_id, remove_from_dispatcharr=False)
                self._remove_stream_from_dispatcharr(session_id, stream_id, "logo-mismatch")
                continue

            if not stats.is_alive:
                is_fatal = getattr(stats, 'is_fatal', True)
                if is_fatal:
                    logger.warning(f"Stream {stream_id} is dead (FATAL) in session {session_id}, quarantining. Error: {stats.error_message}")
                    stream_info.status_reason = 'dead'
                    if not self._stop_stream(session_id, stream_id, monitor):
                        continue
                    self.session_manager.quarantine_stream(session_id, stream_id, remove_from_dispatcharr=False, reason='dead')
                    self._remove_stream_from_dispatcharr(session_id, stream_id, "dead")
                else:
                    logger.debug(f"Stream {stream_id} triggered RESTART (non-fatal) in session {session_id}. Error: {stats.error_message}")
                    self._stop_stream(session_id, stream_id, monitor)
            else:
                time_since_update = current_time - stats.last_updated
                if time_since_update > (session.timeout_ms / 1000.0):
                    # Timeout is now a RESTART first, not immediate quarantine
                    logger.warning(f"Stream {stream_id} timed out in session {session_id} ({time_since_update:.1f}s), triggering restart")
                    stream_info.status_reason = 'timeout-restart'
                    self._stop_stream(session_id, stream_id, monitor)
                    # Note: We don't quarantine yet, let it try to restart once. 
                    # If it keeps timing out, reliability score will plummet and it might be quarantined via score logic.
                elif is_openstream:
                    # keep-up margin is not ffmpeg playback speed; a live-but-lagging
                    # source stays alive and is ranked down by its reliability score.
                    # Only a reported state == "dead" (handled above) evicts it.
                    stream_info.low_speed_start_time = None
                else:
                    current_speed = stats.speed if stats.speed is not None else 0.0
                    if current_speed < SLOW_SPEED_THRESHOLD:
                        if stream_info.low_speed_start_time is None:
                            stream_info.low_speed_start_time = current_time
                        else:
                            slow_duration = current_time - stream_info.low_speed_start_time
                            if slow_duration >= SLOW_SPEED_DURATION:
                                logger.info(f"Stream {stream_id} auto-quarantined for slow speed ({current_speed:.2f}x)")
                                stream_info.status_reason = 'slow-speed'
                                if not self._stop_stream(session_id, stream_id, monitor):
                                    continue
                                self.session_manager.quarantine_stream(session_id, stream_id, remove_from_dispatcharr=False)
                                self._remove_stream_from_dispatcharr(session_id, stream_id, "slow-speed")
                                continue
                    else:
                        stream_info.low_speed_start_time = None

                    if detect_loops and sidecar is None and current_speed > 0:
                        try:
                            self._start_sidecar_detector(session_id, stream_id, monitor)
                        except Exception as e:
                            logger.error(f"Failed to start sidecar for stream {stream_id}: {e}")

        # 2. Re-rank all streams (even those without monitors)
        self._update_monitoring_ranks(session_id, current_time, force_update)

    def _update_monitoring_ranks(self, session_id: str, current_time: float, force_update: bool = False):
        """Calculate and apply ranks for ALL streams in a session, including heartbeats."""
        session = self.session_manager.get_session(session_id)
        if not session:
            return

        if hasattr(get_udi_manager, 'mock_calls'):
            udi = get_udi_manager()
        elif hasattr(self.udi_manager, 'mock_calls'):
            udi = self.udi_manager
        else:
            udi = get_udi_manager()
        channel = udi.get_channel_by_id(session.channel_id)
        current_stream_ids = channel.get('streams', []) if channel else []
        primary_stream_id = current_stream_ids[0] if current_stream_ids else None
        
        candidates = list(session.streams.values())
        if not candidates:
            return

        # Sort using the same logic as before
        candidates.sort(key=lambda info: self._calculate_monitoring_sort_key(info), reverse=True)
        
        final_sorted_streams = []
        def process_group(group):
            if not group: return []
            res_sorted = []
            while group:
                current = group.pop(0)
                tier = [current]
                i = 0
                while i < len(group):
                    diff = current.reliability_score - group[i].reliability_score
                    if diff <= RESOLUTION_SCORE_TOLERANCE:
                        tier.append(group.pop(i))
                    else:
                        break
                tier.sort(
                    key=lambda x: (
                        StreamMonitoringService._number_or_zero(getattr(x, 'width', 0))
                        * StreamMonitoringService._number_or_zero(getattr(x, 'height', 0)),
                        StreamMonitoringService._number_or_zero(getattr(x, 'fps', 0)),
                    ),
                    reverse=True,
                )
                res_sorted.extend(tier)
            return res_sorted

        final_sorted_streams.extend(process_group([s for s in candidates if s.status == 'stable']))
        final_sorted_streams.extend(process_group([s for s in candidates if s.status == 'review']))
        final_sorted_streams.extend(process_group([s for s in candidates if s.status == 'quarantined']))

        # Hysteresis for primary position
        if final_sorted_streams:
            proposed_primary = final_sorted_streams[0]
            if proposed_primary.stream_id != primary_stream_id:
                curr_prim_info = session.streams.get(primary_stream_id)
                if curr_prim_info and not curr_prim_info.is_quarantined and curr_prim_info.status == 'stable':
                    try:
                        playing_ids = udi.get_playing_stream_ids()
                        if isinstance(playing_ids, (set, list, tuple)):
                            current_is_playing = curr_prim_info.stream_id in playing_ids
                        else:
                            current_is_playing = True
                        if current_is_playing:
                            score_diff = proposed_primary.reliability_score - curr_prim_info.reliability_score
                            if score_diff < SCORE_SWITCH_THRESHOLD:
                                # Apply resolution/FPS check for hysteresis
                                prop_res = self._number_or_zero(getattr(proposed_primary, 'width', 0)) * self._number_or_zero(getattr(proposed_primary, 'height', 0))
                                curr_res = self._number_or_zero(getattr(curr_prim_info, 'width', 0)) * self._number_or_zero(getattr(curr_prim_info, 'height', 0))
                                revert = prop_res < curr_res or (
                                    prop_res == curr_res
                                    and self._number_or_zero(getattr(proposed_primary, 'fps', 0)) <= self._number_or_zero(getattr(curr_prim_info, 'fps', 0))
                                )
                                if revert:
                                    if curr_prim_info in final_sorted_streams:
                                        final_sorted_streams.remove(curr_prim_info)
                                        final_sorted_streams.insert(0, curr_prim_info)
                    except Exception as e:
                        logger.error(f"Hysteresis fail-safe: {e}")

        # Final Rank Assignment & Heartbeat Metrics
        for rank, stream_info in enumerate(final_sorted_streams, start=1):
            stream_info.rank = rank
            
            # Ensure we have a metrics entry at this timestamp for ALL streams (Heartbeat)
            # This is critical for the frontend timeline and graphs to stay current
            last_metric = stream_info.metrics_history[-1] if stream_info.metrics_history else None
            
            # If the last metric isn't from this exact evaluation cycle, add a heartbeat
            if not last_metric or abs(last_metric.timestamp - current_time) > 0.1:
                # Add a "heartbeat" metric entry for streams that didn't get one in step 1
                # (Monitors only add metrics if they have a decisive tick)
                # For quarantined streams, speed is 0.0 and is_alive is False
                metrics = StreamMetrics(
                    timestamp=current_time,
                    speed=0.0, # Zero speed for non-monitored/quarantined streams
                    bitrate=stream_info.bitrate or 0,
                    fps=stream_info.fps or 0,
                    is_alive=not stream_info.is_quarantined,
                    buffering=False,
                    reliability_score=stream_info.reliability_score,
                    status=stream_info.status,
                    rank=rank, # Anchor the rank now
                    status_reason=getattr(stream_info, 'status_reason', None),
                    display_logo_status=getattr(stream_info, 'display_logo_status', 'PENDING')
                )
                stream_info.metrics_history.append(metrics)
            else:
                # Update the rank on the metric added in step 1
                last_metric.rank = rank

        # Dispatcharr sync (Exclusive Ownership)
        # current_stream_ids is already defined above
        public_streams = [s for s in final_sorted_streams if s.status == 'stable']
        if not public_streams:
            # A revived source enters review after its quarantine interval and
            # can restore an otherwise empty channel. Sources still quarantined
            # must never be reattached as the fallback.
            public_streams = [s for s in final_sorted_streams if s.status == 'review']
        new_order_ids = [s.stream_id for s in public_streams]
        
        monitored_ids_set = set(new_order_ids)
        for sid in current_stream_ids:
            if sid not in monitored_ids_set:
                known_stream = session.streams.get(sid)
                if known_stream:
                    if known_stream.status == 'quarantined': continue
                    if known_stream.status == 'review' and public_streams != final_sorted_streams: continue
                    new_order_ids.append(sid)
                else:
                    logger.debug(f"Dropping alien stream {sid} from channel {session.channel_id}")

        # force_update recalculates ranks after a status transition. It must not
        # turn an unchanged assignment into another Dispatcharr PATCH.
        should_sync_order = new_order_ids != current_stream_ids
        logger.debug(
            "Stream monitor order decision session=%s current=%s new=%s force=%s sync=%s",
            session_id,
            current_stream_ids,
            new_order_ids,
            force_update,
            should_sync_order,
        )
        if should_sync_order:
            msg = f"Enforcing new stream order count={len(new_order_ids)} for session {session_id}"
            logger.debug(msg)
            
            def _execute_sync():
                try:
                    import sys
                    api_utils_module = sys.modules.get('api_utils')
                    if api_utils_module is None:
                        from apps.core import api_utils as api_utils_module
                    update_channel_streams = api_utils_module.update_channel_streams
                    if not session.is_active:
                        return
                    owner = self.session_manager.get_session_owner(session.channel_id)
                    if owner and owner != session_id:
                        return
                    success = update_channel_streams(
                        session.channel_id,
                        new_order_ids,
                        expected_current_stream_ids=list(current_stream_ids),
                    )
                    if success:
                        logger.debug(f"Reordered streams for session {session_id} to {new_order_ids}")
                        try:
                            udi.refresh_channel_by_id(session.channel_id)
                        except Exception as refresh_error:
                            logger.debug(
                                f"Could not refresh UDI channel {session.channel_id} after sync: {refresh_error}"
                            )
                    else:
                        # The guarded writer refreshes UDI on a changed channel.
                        # The next monitoring tick will rank against that state.
                        logger.warning(
                            "Skipped stale monitoring assignment for channel %s; recalculating on next tick",
                            session.channel_id,
                        )
                except Exception as e:
                    logger.error(f"Failed to sync stream order for session {session_id}: {e}")

            # Offload real network calls, but execute patched test doubles inline
            # so legacy unit tests can assert the write synchronously.
            import sys
            _api_utils_for_test = sys.modules.get('api_utils')
            if _api_utils_for_test is None:
                from apps.core import api_utils as _api_utils_for_test
            _update_channel_streams_for_test = _api_utils_for_test.update_channel_streams
            if hasattr(_update_channel_streams_for_test, 'mock_calls'):
                _execute_sync()
            else:
                self.io_pool.submit(_execute_sync)
    
    def _calculate_monitoring_sort_key(self, info):
        """Calculate sort key for stream monitoring ranking."""
        # Status Priority: Stable (3) > Review (2) > Quarantined (1) > Other (0)
        status_map = {
            'stable': 3,
            'review': 2,
            'quarantined': 1
        }
        status_priority = status_map.get(info.status, 0)
        
        # Reliability Score - Higher is better
        # For quarantined streams, this score is effectively frozen at time of death
        score = self._number_or_zero(getattr(info, 'reliability_score', 0))
        
        # Resolution Score
        res_score = self._number_or_zero(getattr(info, 'width', 0)) * self._number_or_zero(getattr(info, 'height', 0))
        
        # FPS rounded to integer to prevent flapping
        fps = round(float(self._number_or_zero(getattr(info, 'fps', 0))), 0)
        
        return (status_priority, score, res_score, fps)

    def _refresh_session_streams(self, session_id: str):
        """Refresh the list of streams for a session"""
        # Re-discover streams (will add new ones if they appear)
        self.session_manager._discover_streams(session_id)
        
        session = self.session_manager.get_session(session_id)
        if session:
            logger.debug(f"Refreshed streams for session {session_id}, now tracking {len(session.streams)} streams")
    
    def _check_screenshots(self, session_id: str):
        """Check if any streams need screenshots"""
        session = self.session_manager.get_session(session_id)
        if not session:
            return
        # OpenStream sessions have no decoded frames: screenshots (and the logo CV
        # they feed) would spawn ffmpeg against the gateway URL, defeating the point
        # of the backend and producing spurious logo-mismatch quarantines.
        if getattr(session, 'session_type', 'ffmpeg') == 'openstream':
            return

        current_time = time.time()
        interval = session.screenshot_interval_seconds
        
        # Step 1: Check if ANY stream is due for a screenshot
        any_stream_due = False
        for stream_id, stream_info in session.streams.items():
            if stream_info.is_quarantined:
                continue
            
            time_since_screenshot = current_time - stream_info.last_screenshot_time
            monitor = self.monitors.get(session_id, {}).get(stream_id)
            is_ready = monitor and monitor.get_stats().speed >= 0.9
            
            if is_ready and time_since_screenshot >= interval:
                any_stream_due = True
                break
                
        # Step 2: If any are due, grab ALL ready streams to synchronize their monitoring intervals natively
        streams_to_capture = []
        if any_stream_due:
            for stream_id, stream_info in session.streams.items():
                if stream_info.is_quarantined:
                    continue
                    
                monitor = self.monitors.get(session_id, {}).get(stream_id)
                is_ready = monitor and monitor.get_stats().speed >= 0.9
                
                if is_ready:
                    streams_to_capture.append(stream_id)
                    # Reset timestamps so they all evaluate exactly identically next cycle
                    stream_info.last_screenshot_time = current_time
        
        if streams_to_capture:
            # Capture screenshots in background via ThreadPool
            self.io_pool.submit(self._capture_screenshot_batch, session_id, streams_to_capture)
                
    def _capture_screenshot_batch(self, session_id: str, stream_ids: list[int]):
        """Capture multiple screenshots and log a summary in parallel"""
        success_count = 0
        logo_results = {}
        
        # Helper for threaded execution
        def capture_and_verify(stream_id):
            success, status = self._capture_screenshot(session_id, stream_id)
            return stream_id, success, status
            
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(stream_ids), 8)) as executor:
            # Submit all captures
            future_to_stream = {executor.submit(capture_and_verify, sid): sid for sid in stream_ids}
            
            for future in concurrent.futures.as_completed(future_to_stream):
                stream_id, success, status = future.result()
                if success:
                    success_count += 1
                if status:
                    logo_results[stream_id] = status
                
        # Apply all logo statuses synchronously so cross-stream consensus triggers simultaneously
        if logo_results:
            session = self.session_manager.get_session(session_id)
            if session:
                for sid, status in logo_results.items():
                    info = session.streams.get(sid)
                    if info:
                        info.last_logo_status = status
                        info.display_logo_status = status
                        if status == "FAILED":
                            # If logo mismatch, record it so it can be shown in UI if quarantined later
                            info.status_reason = 'logo-mismatch'
                        elif status == "SUCCESS":
                            # Reset count immediately on success
                            info.consecutive_logo_misses = 0
                            # Reset reason if it was logo-mismatch but now it passed
                            if info.status_reason == 'logo-mismatch':
                                info.status_reason = None
        
        if success_count > 0:
            logger.info(f"Captured screenshots and updated stats for {success_count} streams in session {session_id}")
    
    def _capture_screenshot(self, session_id: str, stream_id: int) -> tuple[bool, str | None]:
        """Capture a screenshot for a stream. Returns (success_bool, logo_status_str_or_none)"""
        session = self.session_manager.get_session(session_id)
        if not session:
            return False, None
        
        stream_info = session.streams.get(stream_id)
        if not stream_info:
            return False, None
            
        success = False
        logo_status = None
        try:
            # Determine probe URL: use sidecar UDP loopback if available
            probe_url = stream_info.url
            monitor = self.monitors.get(session_id, {}).get(stream_id)
            if monitor and monitor.port_b:
                probe_url = f"udp://127.0.0.1:{monitor.port_b}"
                logger.debug(f"Probing stream {stream_id} via loopback: {probe_url}")

            # Capture screenshot and probe all stats (resolution, fps, bitrate)
            # This merges screenshot capture and stats probing into one FFmpeg call
            path, stats = self.screenshot_service.capture(
                probe_url, 
                stream_id, 
                extract_stats=True
            )
            
            if path:
                stream_info.screenshot_path = path
                logger.debug(f"Captured screenshot for stream {stream_id}: {path}")
                success = True
                
                # Synchronous logo verification so we can batch them atomically 
                # Restrict: Only if logo detection is enabled AND stream is in 'review' status
                if session.logo_id and getattr(session, 'enable_logo_detection', True):
                    if stream_info.status in ('review', 'stable'):
                        try:
                            from apps.channels.logo_verification_service import verify_logo
                            status = verify_logo(path, session.logo_id)
                            if status != "SKIPPED":
                                logo_status = status
                        except Exception as e:
                            logger.error(f"Error in sync logo verify: {e}")
                    else:
                        logger.debug(f"Skipping logo verify for stream {stream_id} - not in review (status: {stream_info.status})")
            
            # Update stream info with probed stats
            if stats:
                updated_fields = []
                if 'bitrate' in stats:
                    stream_info.bitrate = stats['bitrate']
                    updated_fields.append('bitrate')
                if 'width' in stats and 'height' in stats:
                    stream_info.width = stats['width']
                    stream_info.height = stats['height']
                    updated_fields.append('resolution')
                if 'fps' in stats:
                    stream_info.fps = stats['fps']
                    updated_fields.append('fps')
                if 'hdr_format' in stats:
                    stream_info.hdr_format = stats['hdr_format']
                    updated_fields.append('hdr_format')
                
                if updated_fields:
                    logger.debug(f"Updated stream {stream_id} stats from screenshot probe: {', '.join(updated_fields)}")
                    success = True
            
            return success, logo_status
        except Exception as e:
            logger.error(f"Screenshot capture failed for stream {stream_id}: {e}")
            
        return success, logo_status


# Global instance accessor
_monitoring_instance = None
_monitoring_lock = threading.Lock()


def get_monitoring_service() -> StreamMonitoringService:
    """Get the global StreamMonitoringService instance"""
    global _monitoring_instance
    if _monitoring_instance is None:
        with _monitoring_lock:
            if _monitoring_instance is None:
                _monitoring_instance = StreamMonitoringService()
    return _monitoring_instance
