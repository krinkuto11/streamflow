"""
Universal Data Index (UDI) Manager - Single source of truth for all Dispatcharr data.

The UDIManager is a singleton class that:
- Manages all data access for channels, streams, groups, logos, and M3U accounts
- Provides cached data with configurable TTL
- Supports background refresh
- Handles data persistence via JSON storage

Usage:
    from apps.udi import get_udi_manager
    
    udi = get_udi_manager()
    
    # Initialize on startup (fetches all data)
    udi.initialize()
    
    # Get data (from cache)
    channels = udi.get_channels()
    streams = udi.get_streams()
    
    # Force refresh
    udi.refresh_all()
"""

import copy
import json
import os
import threading
import time
import requests
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Any, Set, Tuple

from apps.udi.fetcher import (
    UDIFetcher,
    FetchResult,
    FetchCancelled,
    ProxyStatusError,
    ProxyStatusPayloadError,
    ProxyStatusTransportError,
)
from apps.udi.channel_metadata import ChannelMetadataMixin
from apps.core.monitoring_channels import index_channels
from apps.core.request_coalescing import SingleFlight
from apps.udi.cache import UDICache
from apps.udi.storage import UDIStorage
from apps.core.auth import _get_auth_headers
from apps.core.dispatcharr_gate import gate
from apps.core.provider_profile_access import ProfileAccessCache, checking_account, account_access_reason
from apps.core.stream_protocols import has_supported_stream_protocol

from apps.core.logging_config import setup_logging

# Import at module level for better performance
from apps.config.dispatcharr_config import get_dispatcharr_config

logger = setup_logging(__name__)

# Constants for channel status
CHANNEL_STATE_ACTIVE = 'active'

# Minimum fraction of expected records that must be received before a fetch is
# considered potentially truncated.  0.9 means "warn if we received less than
# 90 % of what Dispatcharr told us to expect."  None / 0 disables the check.
UDI_INTEGRITY_THRESHOLD = 0.9

# When more than this fraction of stream or channel IDs have changed between
# the cached state and Dispatcharr, refresh_delta() falls back to refresh_all().
# 20 % covers large M3U imports while still catching single-item add/delete quickly.
UDI_DELTA_FALLBACK_THRESHOLD = 0.20
SHADOW_MONITOR_DEFAULT_USER_AGENT = 'StreamFlow-Shadow-Blank-Monitor/1.0'
SHADOW_MONITOR_CONFIG_FILE = Path(os.environ.get("CONFIG_DIR", "/app/data")) / "shadow_blank_monitor_config.json"
STREAMFLOW_CHANNEL_VISIBILITY_STATE_KEY = "streamflow_channel_visibility_state"


def _safe_positive_int(value: Any) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, parsed)


def _normalize_udi_identifier(value: Any) -> Optional[Any]:
    """Normalize numeric Dispatcharr identifiers without rejecting legacy IDs."""
    if value in (None, ''):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return value


def _strict_active_proxy_profile_id(value: Any) -> Optional[int]:
    """Validate a non-custom profile ID from an active proxy status.

    Dispatcharr may omit the profile field for custom streams. Once a value is
    present, capacity accounting can only remain authoritative when it is a
    positive numeric profile ID. Arbitrary strings and booleans must not be
    normalized into a lookup miss and silently counted as zero usage.
    """
    if value in (None, "") and not isinstance(value, bool):
        return None
    if isinstance(value, bool):
        raise ProxyStatusPayloadError("proxy_status_active_profile_id_invalid")
    if isinstance(value, int):
        profile_id = value
    elif isinstance(value, str) and value.strip().isdigit():
        profile_id = int(value.strip())
    else:
        raise ProxyStatusPayloadError("proxy_status_active_profile_id_invalid")
    if profile_id <= 0:
        raise ProxyStatusPayloadError("proxy_status_active_profile_id_invalid")
    return profile_id


def _check_fetch_integrity(entity: str, result: FetchResult) -> bool:
    """Evaluate whether a FetchResult looks complete.

    Logs a warning when the received count falls below the expected count by
    more than UDI_INTEGRITY_THRESHOLD.  Returns True when the result appears
    complete (or when expected_count is unknown).

    Args:
        entity:  Human-readable name used in log messages (e.g. "streams").
        result:  The FetchResult to evaluate.

    Returns:
        True if integrity check passes or cannot be determined, False if the
        result is detectably incomplete.
    """
    if result.expected_count is None:
        # Endpoint did not report a total — cannot check.
        return True

    received = len(result)
    expected = result.expected_count

    if expected == 0:
        # Dispatcharr says zero records exist — that is valid.
        return True

    ratio = received / expected
    if ratio < UDI_INTEGRITY_THRESHOLD:
        logger.warning(
            f"UDI integrity check FAILED for {entity}: "
            f"received {received} of {expected} expected records "
            f"({ratio * 100:.1f}% — threshold {UDI_INTEGRITY_THRESHOLD * 100:.0f}%)"
        )
        return False

    if received != expected:
        logger.warning(
            f"UDI integrity check FAILED for {entity}: "
            f"received {received} of {expected} expected records"
        )
        return False

    return True


def _check_nonempty_live_fetch(entity: str, result: FetchResult, existing_count: int) -> bool:
    """Reject suspicious empty live fetches before they replace a good cache.

    A confirmed ``expected_count == 0`` from Dispatcharr is valid. An empty
    result with an unknown expected count usually means the endpoint could not be
    reached or did not return the expected payload shape.
    """
    if len(result) > 0:
        return True

    if result.expected_count == 0:
        return True

    logger.warning(
        "UDI live fetch for %s returned zero records without a confirmed zero "
        "count; preserving existing cache with %s records",
        entity,
        existing_count,
    )
    return False


class UDIManager(ChannelMetadataMixin):
    """
    Universal Data Index Manager - Singleton class for all Dispatcharr data access.
    
    This class provides:
    - Centralized data access for all Dispatcharr entities
    - Automatic cache management with configurable TTL
    - Background refresh capability
    - Thread-safe operations
    """

    # Consumers must check the concrete class marker rather than trusting a
    # dynamically-created Mock attribute before relying on lease semantics.
    supports_account_authority_lease = True
    supports_provider_profile_access = True
    
    def __init__(self):
        """Initialize the UDI Manager (pure in-memory, no local persistence)."""
        self.fetcher = UDIFetcher()
        self._provider_profile_access = ProfileAccessCache()
        self.cache = UDICache()
        
        self._initialized = False
        self._network_ready = False  # True only after a successful refresh_all() from Dispatcharr network
        self._last_refresh_duration_seconds: float = 0.0  # Duration of last successful refresh_all()
        self._last_refresh_time: Optional[datetime] = None  # Wall-clock time of last successful refresh_all()

        # Automation busy flag — set while a cycle or single-channel check is running.
        # The scheduled UDI refresh worker checks this before firing to avoid
        # replacing the cache mid-pipeline. Cleared before any background sync fires.
        self._automation_busy: bool = False
        self._automation_busy_count: int = 0
        self._automation_busy_lock = threading.Lock()
        self._automation_busy_since: Optional[datetime] = None
        # If busy flag is not cleared within this window (e.g. due to a crash),
        # is_automation_busy() auto-clears it to prevent permanent deadlock.
        # Full quality runs can legitimately take several hours on large
        # channel sets, so this must be longer than a normal overnight run.
        self._automation_busy_timeout_seconds: int = 24 * 60 * 60

        # Last run timestamp for the scheduled UDI refresh worker.
        # In-memory only — resets on restart, which is correct behaviour.
        self._udi_refresh_last_run: Optional[datetime] = None

        # Re-entrant because account-authority leases deliberately keep this
        # lock held while consumers may perform read-only UDI helper calls.
        self._lock = threading.RLock()
        self._channel_reads = SingleFlight()
        self._metadata_reads = SingleFlight()
        self._refresh_thread = None
        self._refresh_running = False       # controls background refresh loop thread
        self._init_in_progress = False      # re-entry guard for initialize()
        
        # In-memory caches for faster access
        self._channels_cache: List[Dict[str, Any]] = []
        self._monitoring_channels = None
        self._streams_cache: List[Dict[str, Any]] = []
        self._channel_groups_cache: List[Dict[str, Any]] = []
        self._logos_cache: List[Dict[str, Any]] = []
        self._m3u_accounts_cache: List[Dict[str, Any]] = []
        self._channel_profiles_cache: List[Dict[str, Any]] = []
        self._profile_channels_cache: Dict[int, Dict[str, Any]] = {}
        
        # Index caches for fast lookups
        self._channels_by_id: Dict[int, Dict[str, Any]] = {}
        self._streams_by_id: Dict[int, Dict[str, Any]] = {}
        self._streams_by_url: Dict[str, Dict[str, Any]] = {}
        self._valid_stream_ids: Set[int] = set()
        self._profiles_by_id: Dict[int, Dict[str, Any]] = {}
        self._channel_groups_by_id: Dict[int, Dict[str, Any]] = {}
        self._logos_by_id: Dict[int, Dict[str, Any]] = {}
        self._m3u_accounts_by_id: Dict[int, Dict[str, Any]] = {}
        # group_id -> [channel, ...] for O(1) get_channels_by_group()
        self._channels_by_group_id: Dict[int, List[Dict[str, Any]]] = {}
        # stream_id -> account_id (derived from stream['m3u_account'])
        self._stream_account_id: Dict[int, int] = {}
        # profile_id -> preferred current/last-known account_id. Candidate owner
        # sets below preserve both old and new accounts during an ID-reuse race:
        # one proxy status profile ID cannot reveal which generation owns an
        # already-open session, so capacity is charged conservatively to every
        # observed owner for the remainder of this process.
        self._profile_to_account_id: Dict[int, int] = {}
        self._profile_account_id_candidates: Dict[int, Set[int]] = {}
        # account_id -> list of stream dicts
        self._streams_by_account_id: Dict[int, List[Dict[str, Any]]] = {}
        # maintained flag so has_custom_streams() is O(1)
        self._has_custom_streams: bool = False
        
        # Initialization progress tracking
        self._init_progress = {
            'status': 'idle',       # idle, in_progress, completed, failed
            'percentage': 0,
            'message': '',
            'current_step': '',
            'started_at': None,
            'total_steps': 6,       # channels, streams, groups, logos, m3u_accounts, profiles
            # entity_counts is populated after each full refresh_all() run.
            # Each entry: { 'received': int, 'expected': int | None }
            # 'expected' is None when the Dispatcharr endpoint did not report a total.
            'entity_counts': {},
        }
        
        # Proxy status cache for real-time stream viewer information
        self._proxy_status_cache: Dict[str, Any] = {}
        self._proxy_status_last_fetch: float = 0
        self._proxy_status_ttl: float = 1.0  # Cache proxy status for 1 second to match FFmpeg stats update frequency
        self._proxy_status_cache_authoritative: bool = False
        self._proxy_status_last_error: Optional[str] = None
        self._proxy_status_last_error_type: Optional[type] = None
        self._proxy_status_last_error_at: float = 0
        # Capacity polls use a separate, deliberately tiny freshness bound.
        # Concurrent polls coalesce into one request, but a normal one-second
        # UI cache can never authorize a materially later provider probe.
        self._proxy_status_authoritative_ttl: float = 0.075
        self._proxy_status_condition = threading.Condition(threading.Lock())
        self._proxy_status_fetch_in_progress: bool = False
        self._proxy_status_fetch_generation: int = 0
        self._proxy_status_completed_generation: int = 0
        self._proxy_status_fetch_results: Dict[int, Tuple[bool, Optional[type], Optional[str]]] = {}
        self._proxy_status_waiter_count: int = 0
        self._proxy_status_waiters_by_generation: Dict[int, int] = {}
        
        logger.info("UDI Manager created")
    
    def initialize(self, force_refresh: bool = False) -> bool:
        """
        Initialize the UDI Manager by loading or fetching all data.
        
        This should be called on application startup. It will:
        1. Load existing data from storage if available
        2. Fetch fresh data from the API if storage is empty or force_refresh is True
        
        Args:
            force_refresh: If True, always fetch fresh data from API
            
        Returns:
            True if initialization successful
        """
        # 1. State check with lock
        wait_for_existing_init = False
        with self._lock:
            if self._initialized and not force_refresh:
                logger.debug("UDI Manager already initialized")
                return True

            if self._init_in_progress:
                logger.info("UDI Manager initialization already in progress; waiting for completion")
                wait_for_existing_init = True
                existing_generation = self._init_generation
            else:
                config = get_dispatcharr_config()
                if not config.is_configured():
                    logger.warning("Cannot initialize UDI: Dispatcharr credentials not configured")
                    self._initialized = True
                    return False

                self._init_in_progress = True
                self._init_generation = gate.generation

        if wait_for_existing_init:
            success = self._wait_for_initialization_completion(force_refresh=force_refresh)
            if force_refresh and existing_generation != gate.generation:
                # A save during a previous generation needs a fresh fetch. Do
                # not duplicate work when a second waiter has already started it.
                with self._lock:
                    retry = not self._init_in_progress and self._init_generation != gate.generation
                if retry:
                    return self.initialize(force_refresh=True)
            return success

        # 2. Fetch fresh data from API (OUTSIDE Lock)
        logger.debug("Fetching fresh data from API...")
        try:
            success = self.refresh_all()
            with self._lock:
                if success:
                    self._initialized = True
                return success
        except Exception as e:
            logger.error(f"Error initializing UDI Manager: {e}")
            return False
        finally:
            with self._lock:
                self._init_in_progress = False

    def _wait_for_initialization_completion(self, *, force_refresh: bool, timeout_seconds: int = 300) -> bool:
        """Wait for a concurrent initialization instead of reporting success early."""
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            with self._lock:
                if not self._init_in_progress:
                    if force_refresh:
                        return bool(
                            self._initialized
                            and self._network_ready
                            and self._init_progress.get("status") == "completed"
                        )
                    return bool(self._initialized)
            time.sleep(0.25)

        logger.warning("Timed out waiting for concurrent UDI initialization to complete")
        return False

    def _load_legacy_storage_snapshot(self) -> bool:
        """Load old single-file UDI storage for compatibility tests/migrations.

        Runtime V2 data is intentionally in-memory and refreshed from Dispatcharr.
        This fallback only activates for an overridden storage directory, or when
        explicitly enabled, so a normal container does not silently prefer stale
        `/app/data/udi_data.json` over the live API.
        """
        try:
            from apps.udi import storage as udi_storage

            storage_dir = Path(getattr(udi_storage, "CONFIG_DIR", Path("/app/data")))
            if (
                storage_dir == Path("/app/data")
                and os.environ.get("STREAMFLOW_ENABLE_LEGACY_UDI_STORAGE") != "1"
            ):
                return False

            snapshot_path = storage_dir / "udi_data.json"
            if not snapshot_path.exists():
                return False

            data = json.loads(snapshot_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return False

            channels = data.get("channels", []) if isinstance(data.get("channels"), list) else []
            streams = data.get("streams", []) if isinstance(data.get("streams"), list) else []
            channel_groups = (
                data.get("channel_groups", []) if isinstance(data.get("channel_groups"), list) else []
            )
            logos = data.get("logos", []) if isinstance(data.get("logos"), list) else []
            m3u_accounts = (
                data.get("m3u_accounts", []) if isinstance(data.get("m3u_accounts"), list) else []
            )
            channel_profiles = data.get("channel_profiles", data.get("profiles", []))
            channel_profiles = channel_profiles if isinstance(channel_profiles, list) else []
            profile_channels = data.get("profile_channels", {})
            profile_channels = profile_channels if isinstance(profile_channels, dict) else {}

            with self._lock:
                self._channels_cache = channels
                self._streams_cache = streams
                self._channel_groups_cache = channel_groups
                self._logos_cache = logos
                self._m3u_accounts_cache = m3u_accounts
                self._channel_profiles_cache = channel_profiles
                self._profile_channels_cache = profile_channels
                self._build_indexes_locked()
                self._initialized = True
                self._network_ready = False
                self._last_refresh_time = None
                self._init_progress.update(
                    {
                        "status": "completed",
                        "percentage": 100,
                        "message": "Loaded legacy UDI storage snapshot",
                        "current_step": "legacy_storage",
                        "entity_counts": {
                            "channels": {"received": len(channels), "expected": None},
                            "streams": {"received": len(streams), "expected": None},
                            "groups": {"received": len(channel_groups), "expected": None},
                            "logos": {"received": len(logos), "expected": None},
                            "m3u_accounts": {"received": len(m3u_accounts), "expected": None},
                            "profiles": {"received": len(channel_profiles), "expected": None},
                        },
                    },
                )
            logger.info("Loaded legacy UDI storage snapshot from %s", snapshot_path)
            return True
        except Exception as exc:
            logger.warning("Failed to load legacy UDI storage snapshot: %s", exc)
            return False
    
    def _remember_profile_account_mappings(
        self,
        current_mapping: Dict[Any, Any],
    ) -> None:
        """Atomically record current owners while retaining ambiguous history.

        A profile can be removed or its numeric ID can be reused while an older
        proxy session is still open. Proxy status exposes only the profile ID,
        not its account generation, so every observed owner remains a capacity
        candidate for the remainder of this process. Even an authoritative
        idle snapshot cannot prove which account generation a later reused
        numeric profile ID belongs to, so absence does not prune history.
        Callers already holding ``self._lock`` may use this helper; it performs
        only in-memory assignments and deliberately does not acquire the lock.
        """
        normalized_current: Dict[Any, Any] = {}
        for raw_profile_id, raw_account_id in current_mapping.items():
            profile_id = _normalize_udi_identifier(raw_profile_id)
            account_id = _normalize_udi_identifier(raw_account_id)
            if profile_id is None or account_id is None:
                continue
            normalized_current[profile_id] = account_id

        retained_preferred = dict(self._profile_to_account_id)
        owner_candidates = {
            profile_id: set(account_ids)
            for profile_id, account_ids in self._profile_account_id_candidates.items()
        }
        for profile_id, account_id in retained_preferred.items():
            owner_candidates.setdefault(profile_id, set()).add(account_id)
        for profile_id, account_id in normalized_current.items():
            retained_preferred[profile_id] = account_id
            owner_candidates.setdefault(profile_id, set()).add(account_id)

        self._profile_to_account_id = retained_preferred
        self._profile_account_id_candidates = owner_candidates

    def _build_indexes(self) -> None:
        """Build index caches atomically under the shared UDI state lock."""
        with self._lock:
            self._build_indexes_locked()

    def _build_indexes_locked(self) -> None:
        """Build index caches while ``self._lock`` is held by the caller."""
        self._monitoring_channels = None
        self._channels_by_id = {ch.get('id'): ch for ch in self._channels_cache if ch.get('id') is not None}
        self._streams_by_id = {st.get('id'): st for st in self._streams_cache if st.get('id') is not None}
        self._streams_by_url = {st.get('url'): st for st in self._streams_cache if st.get('url')}
        self._valid_stream_ids = set(self._streams_by_id.keys())
        self._profiles_by_id = {p.get('id'): p for p in self._channel_profiles_cache if p.get('id') is not None}
        self._channel_groups_by_id = {g.get('id'): g for g in self._channel_groups_cache if g.get('id') is not None}
        self._logos_by_id = {lo.get('id'): lo for lo in self._logos_cache if lo.get('id') is not None}

        # account_id -> [stream, ...] and stream_id -> account_id
        self._streams_by_account_id = {}
        self._stream_account_id = {}
        for st in self._streams_cache:
            sid = st.get('id')
            aid = self._get_stream_m3u_account_id(st)
            if sid is not None and aid is not None:
                self._stream_account_id[sid] = aid
                self._streams_by_account_id.setdefault(aid, []).append(st)

        # profile_id -> account_id (profiles are nested inside m3u_accounts).
        current_profile_to_account_id = {}
        for account in self._m3u_accounts_cache:
            aid = _normalize_udi_identifier(account.get('id'))
            if aid is None:
                continue
            for profile in account.get('profiles', []):
                if isinstance(profile, dict):
                    pid = _normalize_udi_identifier(profile.get('id'))
                    if pid is not None:
                        current_profile_to_account_id[pid] = aid
        self._remember_profile_account_mappings(current_profile_to_account_id)

        self._has_custom_streams = any(st.get('is_custom', False) for st in self._streams_cache)

        self._m3u_accounts_by_id = {
            a.get('id'): a for a in self._m3u_accounts_cache if a.get('id') is not None
        }

        self._channels_by_group_id = {}
        for ch in self._channels_cache:
            gid = ch.get('channel_group_id')
            if gid is not None:
                self._channels_by_group_id.setdefault(gid, []).append(ch)

    @staticmethod
    def _extract_managed_hidden_channel_ids(state: Any) -> Set[int]:
        """Return StreamFlow-owned hidden channel IDs from the persisted visibility state."""
        if not isinstance(state, dict):
            return set()

        channel_ids: Set[int] = set()
        for raw_key, entry in state.items():
            if not isinstance(entry, dict) or entry.get("hidden_by") != "streamflow":
                continue
            raw_id = entry.get("channel_id", raw_key)
            try:
                channel_ids.add(int(raw_id))
            except (TypeError, ValueError):
                continue
        return channel_ids

    def _get_managed_hidden_channel_ids(self) -> Set[int]:
        """Read StreamFlow-managed hidden channel IDs from system settings."""
        try:
            from apps.database.manager import get_db_manager

            state = get_db_manager().get_system_setting(
                STREAMFLOW_CHANNEL_VISIBILITY_STATE_KEY,
                {},
            )
            return self._extract_managed_hidden_channel_ids(state)
        except Exception as exc:
            logger.debug("Could not read channel visibility state for UDI rehydrate: %s", exc)
            return set()

    @staticmethod
    def _merge_channel_list_with_rehydrated(
        channels: List[Dict[str, Any]],
        rehydrated: List[Dict[str, Any]],
    ) -> Tuple[List[Dict[str, Any]], int]:
        """Merge individually fetched hidden channels into a channel list by ID."""
        if not rehydrated:
            return channels, 0

        merged = list(channels)
        positions: Dict[Any, int] = {
            channel.get("id"): index
            for index, channel in enumerate(merged)
            if channel.get("id") is not None
        }
        changed = 0
        for channel in rehydrated:
            channel_id = channel.get("id")
            if channel_id is None:
                continue
            if channel_id in positions:
                merged[positions[channel_id]] = channel
            else:
                positions[channel_id] = len(merged)
                merged.append(channel)
            changed += 1
        return merged, changed

    def _rehydrate_managed_hidden_channels(
        self,
        channels: List[Dict[str, Any]],
    ) -> Tuple[List[Dict[str, Any]], int]:
        """Keep StreamFlow-hidden Dispatcharr channels in UDI even when list APIs hide them.

        Dispatcharr's normal channel list and ids endpoints can omit channels
        hidden from output. StreamFlow must still know about channels it hid so
        later automation can match/check them and unhide them after recovery.
        """
        managed_ids = self._get_managed_hidden_channel_ids()
        if not managed_ids:
            return channels, 0

        cached_ids = {
            channel.get("id")
            for channel in channels
            if channel.get("id") is not None
        }
        missing_ids = sorted(managed_ids - cached_ids)
        if not missing_ids:
            return channels, 0

        rehydrated = self.fetcher.fetch_channels_by_ids(missing_ids)
        if not rehydrated:
            logger.warning(
                "UDI could not rehydrate %s StreamFlow-managed hidden channel(s): %s",
                len(missing_ids),
                missing_ids[:10],
            )
            return channels, 0

        merged, changed = self._merge_channel_list_with_rehydrated(channels, rehydrated)
        fetched_ids = {channel.get("id") for channel in rehydrated}
        still_missing = [channel_id for channel_id in missing_ids if channel_id not in fetched_ids]
        if still_missing:
            logger.warning(
                "UDI rehydrated %s StreamFlow-managed hidden channel(s); %s still missing: %s",
                changed,
                len(still_missing),
                still_missing[:10],
            )
        else:
            logger.info(
                "UDI rehydrated %s StreamFlow-managed hidden channel(s) omitted by list APIs",
                changed,
            )
        return merged, changed

    def _rehydrate_missing_channel_ids(
        self,
        channels: List[Dict[str, Any]],
        expected_ids: Optional[Set[int]],
        *,
        reason: str,
    ) -> Tuple[List[Dict[str, Any]], int]:
        """Fetch channels that are present in Dispatcharr IDs but absent from the list API.

        Dispatcharr may hide ``hidden_from_output`` channels from normal list
        responses in some deployments. The /ids/ endpoint with
        ``visibility_filter=all`` is the broader oracle; when it reports IDs
        that the list response omitted, fetch those channels individually so
        StreamFlow can still rematch/check and restore them.
        """
        if not expected_ids:
            return channels, 0

        cached_ids = {
            channel.get("id")
            for channel in channels
            if channel.get("id") is not None
        }
        missing_ids = sorted(expected_ids - cached_ids)
        if not missing_ids:
            return channels, 0

        rehydrated = self.fetcher.fetch_channels_by_ids(missing_ids)
        if not rehydrated:
            logger.warning(
                "UDI could not rehydrate %s channel(s) omitted by channel list (%s): %s",
                len(missing_ids),
                reason,
                missing_ids[:10],
            )
            return channels, 0

        merged, changed = self._merge_channel_list_with_rehydrated(channels, rehydrated)
        fetched_ids = {channel.get("id") for channel in rehydrated}
        still_missing = [channel_id for channel_id in missing_ids if channel_id not in fetched_ids]
        if still_missing:
            logger.warning(
                "UDI rehydrated %s channel(s) omitted by channel list (%s); %s still missing: %s",
                changed,
                reason,
                len(still_missing),
                still_missing[:10],
            )
        else:
            logger.info(
                "UDI rehydrated %s channel(s) omitted by channel list (%s)",
                changed,
                reason,
            )
        return merged, changed

    @staticmethod
    def _get_stream_m3u_account_id(stream: Dict[str, Any]) -> Optional[Any]:
        """Return a stream's M3U account id across legacy and SQL payloads."""
        if not isinstance(stream, dict):
            return None
        account_id = stream.get('m3u_account_id')
        if account_id in (None, ''):
            account_id = stream.get('m3u_account')
        try:
            return int(account_id) if account_id not in (None, '') else None
        except (TypeError, ValueError):
            return account_id

    # === Data Access Methods ===
    
    def get_init_progress(self) -> Dict[str, Any]:
        """Get the current initialization progress.
        
        Returns:
            Dictionary with status, percentage, message, and entity_counts.
        """
        progress = self._init_progress.copy()
        progress['entity_counts'] = self._init_progress.get('entity_counts', {}).copy()
        progress['api_timing'] = self.get_api_timing_summary()
        progress['last_refresh_duration_seconds'] = round(self._last_refresh_duration_seconds, 3)
        progress['last_refresh_time'] = self._last_refresh_time.isoformat() if self._last_refresh_time else None
        started_at = self._init_progress.get('started_at')
        progress['elapsed_seconds'] = round((datetime.now() - started_at).total_seconds(), 3) if started_at else None
        progress['started_at'] = started_at.isoformat() if started_at else None
        return progress
    
    def _update_init_progress(
        self,
        status: str = None,
        percentage: int = None,
        message: str = None,
        current_step: str = None,
        entity_counts: Dict[str, Any] = None,
    ):
        """Update the initialization progress.
        
        Args:
            status:        New status (idle, in_progress, completed, failed)
            percentage:    Progress percentage (0-100)
            message:       Progress message
            current_step:  Name of the current step
            entity_counts: Dict of entity -> {received, expected} counts from
                           the most recent full refresh.  Merged into the
                           existing dict so partial updates are safe.
        """
        if status:
            if status == 'in_progress':
                current_status = self._init_progress.get('status')
                if current_status != 'in_progress' or not self._init_progress.get('started_at'):
                    self._init_progress['started_at'] = datetime.now()
            elif status in {'idle', 'completed', 'failed'}:
                self._init_progress['started_at'] = None
            self._init_progress['status'] = status
        if percentage is not None:
            self._init_progress['percentage'] = percentage
        if message:
            self._init_progress['message'] = message
        if current_step:
            self._init_progress['current_step'] = current_step
        if entity_counts is not None:
            self._init_progress['entity_counts'].update(entity_counts)
            
        logger.debug(f"UDI Init Progress: {self._init_progress['percentage']}% - {self._init_progress['message']}")

    def is_initialized(self) -> bool:
        """Check if the UDI Manager has been initialized.
        
        Returns:
            True if initialized, False otherwise
        """
        return self._initialized

    def is_network_ready(self) -> bool:
        """Check if the UDI Manager has completed a successful live refresh from Dispatcharr.

        Distinct from is_initialized() which returns True even when data was loaded
        from SQL storage at startup (potentially stale — zero streams, zero M3U accounts).

        Background workers, scheduled event processors, automation loops, and queue
        workers must use this guard before operating against the stream pool to avoid
        acting on empty or stale startup cache state.

        Returns:
            True only after refresh_all() completed successfully from the Dispatcharr
            network. False during startup before the network refresh finishes.
        """
        return (self._network_ready and getattr(self, "_network_generation", gate.generation) == gate.generation
                and not gate.paused(self.fetcher.base_url))

    def is_initialization_pending(self) -> bool:
        """Return True while the startup/live UDI refresh is actively building caches."""
        with self._lock:
            return bool(
                self._init_in_progress
                or self._init_progress.get("status") == "in_progress"
            )

    def get_last_refresh_duration(self) -> float:
        """Return seconds taken by the last successful refresh_all().

        Used to calibrate the post-provider-fetch poll timeout in
        _wait_for_udi_stream_count_stabilise(). Returns 0.0 if refresh_all()
        has never completed successfully (e.g. before startup init finishes).
        """
        return self._last_refresh_duration_seconds

    def get_api_timing_summary(self) -> Dict[str, Any]:
        """Return recent Dispatcharr API latency metrics from the fetcher."""
        getter = getattr(self.fetcher, "get_api_timing_summary", None)
        if callable(getter):
            return getter()
        return {
            "sample_count": 0,
            "failure_count": 0,
            "p95_seconds": None,
            "p99_seconds": None,
            "slowest": [],
        }

    def get_observability_status(self) -> Dict[str, Any]:
        """Return UI-safe UDI timing and cache status details."""
        now = datetime.now()
        age_seconds = None
        if self._last_refresh_time:
            age_seconds = round((now - self._last_refresh_time).total_seconds(), 3)
        return {
            "network_ready": self._network_ready,
            "refresh_running": self._refresh_running,
            "init_in_progress": self._init_in_progress,
            "last_refresh_time": self._last_refresh_time.isoformat() if self._last_refresh_time else None,
            "last_refresh_age_seconds": age_seconds,
            "last_refresh_duration_seconds": round(self._last_refresh_duration_seconds, 3),
            "cache_age_description": self.get_cache_age_description(),
            "api_timing": self.get_api_timing_summary(),
            "init_progress": self.get_init_progress(),
        }

    def get_cache_age_description(self) -> str:
        """Return a human-readable description of UDI cache age and last sync time.

        Format: 'last synced Xm Ys ago (HH:MM:SS) — N streams'
        Returns 'not yet synced from network' if refresh_all() has never completed.
        Used for diagnostic log lines at the start of automation cycles and
        single-channel health checks.
        """
        if self._last_refresh_time is None:
            return "not yet synced from network"

        now = datetime.now()
        elapsed = int((now - self._last_refresh_time).total_seconds())
        hours = elapsed // 3600
        minutes = (elapsed % 3600) // 60
        seconds = elapsed % 60

        if hours > 0:
            age_str = f"{hours}h {minutes}m ago"
        elif minutes > 0:
            age_str = f"{minutes}m {seconds}s ago"
        else:
            age_str = f"{seconds}s ago"

        time_str = self._last_refresh_time.strftime("%H:%M:%S")
        stream_count = len(self._streams_cache)

        return f"last synced {age_str} ({time_str}) — {stream_count:,} streams"

    def set_automation_busy(self) -> None:
        """Mark automation as busy — a cycle or single-channel check is running.

        The scheduled UDI refresh worker checks this flag before firing.
        If set, the worker skips the current slot and waits for the next
        scheduled time rather than replacing the cache mid-pipeline.

        Must be called at the start of run_automation_cycle() and
        check_single_channel(). Clear with clear_automation_busy() before
        any post-completion background sync fires.
        """
        with self._automation_busy_lock:
            self._automation_busy_count += 1
            self._automation_busy = True
            if self._automation_busy_since is None:
                self._automation_busy_since = datetime.now()

    def clear_automation_busy(self) -> None:
        """Clear the automation busy flag.

        Call at the natural completion point of run_automation_cycle() and
        check_single_channel() — before starting any background UDI sync
        thread, so the sync does not hold the busy flag.
        """
        with self._automation_busy_lock:
            self._automation_busy_count = max(0, self._automation_busy_count - 1)
            if self._automation_busy_count == 0:
                self._automation_busy = False
                self._automation_busy_since = None

    def is_automation_busy(self) -> bool:
        """Return True if a cycle or single-channel check is currently running.

        Auto-clears the flag if it has been held longer than
        _automation_busy_timeout_seconds (default 3600s) to recover from
        crashes that prevented clear_automation_busy() from executing.
        Does not block — caller decides what to do.
        """
        with self._automation_busy_lock:
            if not self._automation_busy:
                return False
            if self._automation_busy_since is not None:
                elapsed = (datetime.now() - self._automation_busy_since).total_seconds()
                if elapsed > self._automation_busy_timeout_seconds:
                    logger.warning(
                        f"Automation busy flag timed out after {elapsed:.0f}s — "
                        "auto-clearing to recover from stale lock. "
                        "This usually means automation crashed without calling clear_automation_busy()."
                    )
                    self._automation_busy = False
                    self._automation_busy_count = 0
                    self._automation_busy_since = None
                    return False
            return True

    def get_udi_refresh_last_run(self) -> Optional[datetime]:
        """Return the timestamp of the last scheduled UDI refresh run.

        In-memory only — resets to None on restart. Used by the UDI refresh
        worker to determine if the schedule is due.
        """
        return self._udi_refresh_last_run

    def set_udi_refresh_last_run(self, ts: Optional[datetime] = None) -> None:
        """Record that the scheduled UDI refresh just ran.

        Args:
            ts: Timestamp to record. Defaults to datetime.now().
        """
        self._udi_refresh_last_run = ts if ts is not None else datetime.now()

    def get_monitoring_channels(self):
        """Publish immutable UUID and numeric ID lookups once per channel snapshot."""
        self._ensure_initialized()
        with self._lock:
            if self._monitoring_channels is None:
                self._monitoring_channels = index_channels(self._deduplicated_channels())
            return self._monitoring_channels

    def get_channels(self) -> List[Dict[str, Any]]:
        """Get all channels.

        Returns:
            List of channel dictionaries.
        """
        self._ensure_initialized()
        return self._deduplicated_channels()

    def _deduplicated_channels(self):
        result: List[Dict[str, Any]] = []
        positions_by_id: Dict[Any, int] = {}
        duplicate_count = 0

        for channel in self._channels_cache:
            channel_id = channel.get('id')
            if channel_id is None:
                result.append(channel)
                continue

            if channel_id in positions_by_id:
                result[positions_by_id[channel_id]] = channel
                duplicate_count += 1
            else:
                positions_by_id[channel_id] = len(result)
                result.append(channel)

        if duplicate_count:
            logger.warning(
                "UDI channels cache deduplicated %s duplicate channel entries",
                duplicate_count,
            )

        return result
    
    def get_channel_by_id(self, channel_id: int, fetch_if_missing: bool = True) -> Optional[Dict[str, Any]]:
        """Get a specific channel by ID.
        
        If the channel is not in the cache and fetch_if_missing is True,
        attempts to fetch it from the API and add it to the cache.
        
        Args:
            channel_id: The channel ID
            fetch_if_missing: If True, fetch from API when not in cache (default: True)
            
        Returns:
            Channel dictionary or None if not found
        """
        self._ensure_initialized()
        channel = self._channels_by_id.get(channel_id)
        
        if channel is None and fetch_if_missing:
            # Channel not in cache, try fetching from API
            logger.debug(f"Channel {channel_id} not in cache, fetching from API")
            try:
                # Fetch channel from Dispatcharr API (returns channel dict or None)
                channel = self._fetch_channel_read(channel_id)
                if channel:
                    # Add to caches under lock to ensure thread safety
                    with self._lock:
                        # Only add if still not in cache (could have been added by another thread)
                        if channel_id not in self._channels_by_id:
                            self._channels_by_id[channel_id] = channel
                            self._channels_cache.append(channel)
                            self._monitoring_channels = None
                        else:
                            # Already in cache, use the cached version
                            channel = self._channels_by_id[channel_id]
                    logger.info(f"Fetched and cached channel {channel_id}")
            except Exception as e:
                logger.warning(f"Failed to fetch channel {channel_id} from API: {e}")
                channel = None
        
        return channel
    
    def get_channel_streams(self, channel_id: int) -> List[Dict[str, Any]]:
        """Get streams for a specific channel.
        
        Args:
            channel_id: The channel ID
            
        Returns:
            List of stream dictionaries for the channel
        """
        self._ensure_initialized()
        channel = self._channels_by_id.get(channel_id)
        if not channel:
            return []
        
        stream_ids = channel.get('streams', [])
        # Build the result in a single pass; track any IDs absent from the cache
        # so they can be logged without iterating stream_ids a second time.
        result = []
        missing = []
        for sid in stream_ids:
            stream = self._streams_by_id.get(sid)
            if stream is not None:
                result.append(stream)
            else:
                missing.append(sid)
        if missing:
            logger.warning(
                f"Channel {channel_id}: {len(missing)} stream ID(s) not in UDI stream cache "
                f"(stale cache? IDs: {missing[:10]}{'...' if len(missing) > 10 else ''}). "
                "Consider refreshing streams."
            )
        return result
    
    def get_streams(self, log_result: bool = True) -> List[Dict[str, Any]]:
        """Get all streams.
        
        Args:
            log_result: Whether to log the number of streams returned
            
        Returns:
            List of stream dictionaries
        """
        self._ensure_initialized()
        if log_result:
            logger.debug(f"Returning {len(self._streams_cache)} streams from UDI")
        return self._streams_cache
    
    def get_stream_by_id(self, stream_id: int) -> Optional[Dict[str, Any]]:
        """Get a specific stream by ID.
        
        Args:
            stream_id: The stream ID
            
        Returns:
            Stream dictionary or None if not found
        """
        self._ensure_initialized()
        return self._streams_by_id.get(stream_id)
    
    def get_stream_by_url(self, url: str) -> Optional[Dict[str, Any]]:
        """Get a specific stream by URL.
        
        Args:
            url: The stream URL
            
        Returns:
            Stream dictionary or None if not found
        """
        self._ensure_initialized()
        return self._streams_by_url.get(url)
    
    def get_valid_stream_ids(self) -> Set[int]:
        """Get a set of all valid stream IDs.
        
        Returns:
            Set of valid stream IDs
        """
        self._ensure_initialized()
        return self._valid_stream_ids.copy()
    
    def get_channel_groups(self) -> List[Dict[str, Any]]:
        """Get all channel groups that have associated channels.
        
        Only returns groups where channel_count > 0 to avoid cluttering
        the Group Management UI.
        
        Returns:
            List of channel group dictionaries with channels
        """
        self._ensure_initialized()
        # Filter out groups with no channels
        return [
            group for group in self._channel_groups_cache 
            if group.get('channel_count', 0) > 0
        ]
    
    def get_channel_group_by_id(self, group_id: int) -> Optional[Dict[str, Any]]:
        """Get a specific channel group by ID.

        Args:
            group_id: The channel group ID

        Returns:
            Channel group dictionary or None if not found
        """
        self._ensure_initialized()
        return self._channel_groups_by_id.get(group_id)
    
    def get_channels_by_group(self, group_id: int) -> Optional[List[Dict[str, Any]]]:
        """Get all channels that belong to a specific channel group.
        
        Args:
            group_id: The channel group ID
            
        Returns:
            List of channel dictionaries or None if group not found
        """
        self._ensure_initialized()
        
        # Verify group exists
        group = self.get_channel_group_by_id(group_id)
        if not group:
            return None

        return list(self._channels_by_group_id.get(group_id, []))
    
    def get_logos(self) -> List[Dict[str, Any]]:
        """Get all logos.
        
        Returns:
            List of logo dictionaries
        """
        self._ensure_initialized()
        return self._logos_cache.copy()
    
    def get_logo_by_id(self, logo_id: int) -> Optional[Dict[str, Any]]:
        """Get a specific logo by ID.

        Args:
            logo_id: The logo ID

        Returns:
            Logo dictionary or None if not found
        """
        self._ensure_initialized()
        return self._logos_by_id.get(logo_id)
    
    def get_provider_profile_access(self, force=False):
        return self._provider_profile_access.get(force=force)

    def get_m3u_accounts(self) -> List[Dict[str, Any]]:
        """Get all M3U accounts with priority_mode merged from local config.
        
        Returns:
            List of M3U account dictionaries with priority_mode included
        """
        self._ensure_initialized()
        with self._lock:
            logger.debug(f"Returning {len(self._m3u_accounts_cache)} M3U accounts from UDI cache")
            accounts = copy.deepcopy(self._m3u_accounts_cache)
        return accounts
    
    def get_m3u_account_by_id(self, account_id: int) -> Optional[Dict[str, Any]]:
        """Get a specific M3U account by ID with priority_mode merged.
        
        Args:
            account_id: M3U account ID
            
        Returns:
            M3U account dictionary or None if not found
        """
        self._ensure_initialized()
        normalized_account_id = (
            None
            if isinstance(account_id, bool)
            else _normalize_udi_identifier(account_id)
        )
        with self._lock:
            account = self._m3u_accounts_by_id.get(normalized_account_id)
            if account is not None:
                return copy.deepcopy(account)
        logger.debug(f"M3U account {account_id} not found in UDI")
        return None

    @contextmanager
    def account_authority_lease(self, account_id: int):
        """Hold the current M3U account generation stable for one admission.

        The yielded account is a private deep snapshot, so callers cannot
        mutate UDI-owned profile lists and a later pointer swap cannot alter the
        snapshot. The shared state lock remains held until context exit; every
        production account cache/index swap uses this same lock. Callers may
        derive secret-free hashes from route data but must not log the snapshot.

        ``None`` is yielded for an invalid or currently absent account. The
        context itself never logs account payloads, URLs, or credentials.
        """
        self._ensure_initialized()
        normalized_account_id = (
            None
            if isinstance(account_id, bool)
            else _normalize_udi_identifier(account_id)
        )
        with self._provider_profile_access.lease() as access, self._lock:
            account = self._m3u_accounts_by_id.get(normalized_account_id)
            yield access.project_account(account)
    
    def get_channel_profiles(self) -> List[Dict[str, Any]]:
        """Get all channel profiles.
        
        Returns:
            List of channel profile dictionaries
        """
        self._ensure_initialized()
        return self._channel_profiles_cache.copy()
    
    def get_channel_profile_by_id(self, profile_id: int) -> Optional[Dict[str, Any]]:
        """Get a specific channel profile by ID.
        
        Args:
            profile_id: The profile ID
            
        Returns:
            Profile dictionary or None if not found
        """
        self._ensure_initialized()
        return self._profiles_by_id.get(profile_id)
    
    def get_profile_channels(self, profile_id: int) -> Optional[Dict[str, Any]]:
        """Get channel associations for a specific profile.
        
        Args:
            profile_id: The profile ID
            
        Returns:
            Profile channel data or None if not cached
        """
        self._ensure_initialized()
        return self._profile_channels_cache.get(profile_id)
    
    def has_custom_streams(self) -> bool:
        """Check if any custom streams exist.
        
        Returns:
            True if at least one custom stream exists
        """
        self._ensure_initialized()
        if not self._has_custom_streams and self._streams_cache:
            self._has_custom_streams = any(st.get('is_custom', False) for st in self._streams_cache)
        return self._has_custom_streams

    def get_stream_count(self) -> int:
        """Return the number of cached streams without copying the list."""
        self._ensure_initialized()
        return len(self._streams_cache)

    # === Refresh Methods ===
    
    def refresh_all(self) -> bool:
        """Refresh all data from the API.
        
        Returns:
            True if refresh successful
        """
        logger.debug("Refreshing all UDI data...")
        self._update_init_progress(status='in_progress', percentage=0, message='Starting refresh...', current_step='start')
        
        # Check if Dispatcharr is configured before attempting API calls
        config = get_dispatcharr_config()
        if not config.is_configured():
            logger.warning("Cannot refresh data: Dispatcharr credentials not configured")
            self._update_init_progress(status='failed', message='Dispatcharr not configured')
            return False
        generation = gate.generation
        self.fetcher.refresh_config()
        # Validate once before the parallel fetch wave. A revoked key must not
        # produce seven simultaneous failures or replace good data with empties.
        if config.get_auth_mode() == "api_key" and not self.fetcher.test_connection(fresh=True):
            self._update_init_progress(status='failed', message='Check Dispatcharr access in Settings → Connection')
            return False

        try:
            _refresh_start = datetime.now()

            # Fetch all entity types concurrently — none depend on each other,
            # and pre_counts (the integrity oracle) is only consumed after all
            # fetches complete, so it can run in the same wave.
            # Progress advances as each future lands via as_completed so the
            # frontend bar still moves steadily.
            _fetch_tasks = {
                'pre_ids':      self.fetcher.fetch_all_ids,
                'channels':     self.fetcher.fetch_channels,
                'streams':      self.fetcher.fetch_streams,
                'groups':       self.fetcher.fetch_channel_groups,
                'logos':        self.fetcher.fetch_logos,
                'm3u_accounts': self.fetcher.fetch_m3u_accounts,
                'profiles':     self.fetcher.fetch_channel_profiles,
            }
            _fetch_results: Dict[str, Any] = {}
            self._update_init_progress(percentage=5, message='Fetching all data...', current_step='fetch')
            with ThreadPoolExecutor(max_workers=len(_fetch_tasks)) as _executor:
                _future_to_name = {_executor.submit(fn): name for name, fn in _fetch_tasks.items()}
                for _i, _future in enumerate(as_completed(_future_to_name), 1):
                    _name = _future_to_name[_future]
                    try:
                        _fetch_results[_name] = _future.result()
                    except Exception as _exc:
                        logger.error(f"Entity fetch failed for '{_name}': {_exc}")
                        _fetch_results[_name] = None
                    self._update_init_progress(
                        percentage=5 + int(_i / len(_fetch_tasks) * 65),
                        message=f'Fetching data ({_i}/{len(_fetch_tasks)} done)...',
                        current_step='fetch',
                    )

            pre_ids         = _fetch_results.get('pre_ids') or {}
            pre_counts      = {
                'channels': len(pre_ids['channels']) if 'channels' in pre_ids else None,
                'streams': len(pre_ids['streams']) if 'streams' in pre_ids else None,
            }
            channels_result = _fetch_results.get('channels') or FetchResult()
            streams_result  = _fetch_results.get('streams')  or FetchResult()
            channel_groups  = _fetch_results.get('groups')   or []
            logos_result    = _fetch_results.get('logos')    or FetchResult()
            m3u_accounts    = _fetch_results.get('m3u_accounts') or []
            channel_profiles = _fetch_results.get('profiles') or []

            logger.info(
                f"UDI pre-fetch oracle: channels={pre_counts.get('channels')}, "
                f"streams={pre_counts.get('streams')} (from Dispatcharr /ids/ endpoints)"
            )

            # Apply /ids/ oracle when the paginated envelope omitted 'count'
            # (can happen with older Dispatcharr builds / custom pagination).
            if (
                pre_counts.get('channels') is not None
                and (
                    channels_result.expected_count is None
                    or pre_counts['channels'] > channels_result.expected_count
                )
            ):
                channels_result.expected_count = pre_counts['channels']
                logger.info(f"UDI integrity: using /ids/ oracle for channels — expected {channels_result.expected_count}")
            if streams_result.expected_count is None and pre_counts.get('streams') is not None:
                streams_result.expected_count = pre_counts['streams']
                logger.info(f"UDI integrity: using /ids/ oracle for streams — expected {streams_result.expected_count}")

            rehydrated_missing_count = 0
            channels_result.items, rehydrated_missing_count = self._rehydrate_missing_channel_ids(
                channels_result.items,
                pre_ids.get('channels') if isinstance(pre_ids, dict) else None,
                reason="dispatcharr_ids_oracle",
            )
            channels_result.items, rehydrated_hidden_count = self._rehydrate_managed_hidden_channels(
                channels_result.items,
            )

            existing_channel_count = len(self._channels_cache)
            existing_stream_count = len(self._streams_cache)
            channels_ok = (
                _check_fetch_integrity('channels', channels_result)
                and _check_nonempty_live_fetch('channels', channels_result, existing_channel_count)
            )
            streams_ok = (
                _check_fetch_integrity('streams', streams_result)
                and _check_nonempty_live_fetch('streams', streams_result, existing_stream_count)
            )
            _check_fetch_integrity('logos', logos_result)

            # Profile channels are embedded in the profiles list response — no
            # separate per-profile fetch needed.
            profile_channels = {
                p['id']: {
                    'profile': p,
                    'channels': p.get('channels') if isinstance(p.get('channels'), list) else [],
                }
                for p in channel_profiles
                if p.get('id') is not None
            }

            # Build entity_counts for the progress dict — used by the frontend
            # stats panel and the future unstable-state check.
            # 'expected' reflects the best oracle available: pagination envelope
            # count if present, otherwise the pre-fetch /ids/ count.
            entity_counts = {
                'channels': {
                    'received': len(channels_result),
                    'expected': channels_result.expected_count,
                },
                'streams': {
                    'received': len(streams_result),
                    'expected': streams_result.expected_count,
                },
                'logos': {
                    'received': len(logos_result),
                    'expected': logos_result.expected_count,
                },
                'm3u_accounts': {
                    'received': len(m3u_accounts),
                    'expected': None,  # non-paginated, no oracle available
                },
            }
            if rehydrated_missing_count:
                entity_counts['channels']['rehydrated_missing'] = rehydrated_missing_count
            if rehydrated_hidden_count:
                entity_counts['channels']['rehydrated_hidden'] = rehydrated_hidden_count

            integrity_ok = channels_ok and streams_ok
            if not integrity_ok:
                self._update_init_progress(
                    status='failed',
                    percentage=100,
                    message='Initialization failed integrity check — retry the data refresh',
                    current_step='failed',
                    entity_counts=entity_counts,
                )
                return False

            new_channels = channels_result.items
            if rehydrated_missing_count or rehydrated_hidden_count:
                entity_counts['channels']['received'] = len(new_channels)

            self._update_init_progress(percentage=85, message='Building indexes...', current_step='index')

            # ----------------------------------------------------------------
            # Swap-pointer pattern: build everything in local variables so
            # the lock is held only for the pointer swap (microseconds), not
            # for index construction or storage writes (potentially seconds).
            # ----------------------------------------------------------------
            new_streams     = streams_result.items
            new_groups      = channel_groups
            new_logos       = logos_result.items
            new_accounts    = m3u_accounts
            new_profiles    = channel_profiles
            new_prof_chans  = profile_channels

            # Build every index in local scope — no readers can see these yet.
            new_channels_by_id = {
                ch.get('id'): ch for ch in new_channels if ch.get('id') is not None
            }
            new_streams_by_id = {
                st.get('id'): st for st in new_streams if st.get('id') is not None
            }
            new_streams_by_url = {
                st.get('url'): st for st in new_streams if st.get('url')
            }
            new_valid_stream_ids: Set[int] = set(new_streams_by_id.keys())
            new_profiles_by_id = {
                p.get('id'): p for p in new_profiles if p.get('id') is not None
            }
            new_groups_by_id = {
                g.get('id'): g for g in new_groups if g.get('id') is not None
            }
            new_logos_by_id = {
                lo.get('id'): lo for lo in new_logos if lo.get('id') is not None
            }
            new_accounts_by_id = {
                a.get('id'): a for a in new_accounts if a.get('id') is not None
            }
            new_channels_by_group: Dict[int, List[Dict[str, Any]]] = {}
            for ch in new_channels:
                gid = ch.get('channel_group_id')
                if gid is not None:
                    new_channels_by_group.setdefault(gid, []).append(ch)
            new_streams_by_account: Dict[int, List[Dict[str, Any]]] = {}
            new_stream_account_id: Dict[int, int] = {}
            for st in new_streams:
                sid = st.get('id')
                aid = self._get_stream_m3u_account_id(st)
                if sid is not None and aid is not None:
                    new_stream_account_id[sid] = aid
                    new_streams_by_account.setdefault(aid, []).append(st)
            new_profile_to_account: Dict[int, int] = {}
            for account in new_accounts:
                aid = account.get('id')
                if aid is None:
                    continue
                for profile in account.get('profiles', []):
                    if isinstance(profile, dict):
                        pid = profile.get('id')
                        if pid is not None:
                            new_profile_to_account[pid] = aid
            new_has_custom = any(st.get('is_custom', False) for st in new_streams)

            if generation != gate.generation:
                self._update_init_progress(status='failed', message='Dispatcharr access changed during refresh')
                return False

            # Automation is blocked only for the pointer swap — O(1) assignments.
            self.set_automation_busy()

            with self._lock:
                self._channels_cache          = new_channels
                self._monitoring_channels     = None
                self._streams_cache           = new_streams
                self._channel_groups_cache    = new_groups
                self._logos_cache             = new_logos
                self._m3u_accounts_cache      = new_accounts
                self._channel_profiles_cache  = new_profiles
                self._profile_channels_cache  = new_prof_chans

                self._channels_by_id          = new_channels_by_id
                self._streams_by_id           = new_streams_by_id
                self._streams_by_url          = new_streams_by_url
                self._valid_stream_ids        = new_valid_stream_ids
                self._profiles_by_id          = new_profiles_by_id
                self._channel_groups_by_id    = new_groups_by_id
                self._logos_by_id             = new_logos_by_id
                self._m3u_accounts_by_id      = new_accounts_by_id
                self._channels_by_group_id    = new_channels_by_group
                self._streams_by_account_id   = new_streams_by_account
                self._stream_account_id       = new_stream_account_id
                self._remember_profile_account_mappings(new_profile_to_account)
                self._has_custom_streams      = new_has_custom
                self._initialized             = True

            now = datetime.now()

            # Mark all caches as refreshed
            for entity_type in ['channels', 'streams', 'channel_groups', 'logos', 'm3u_accounts', 'channel_profiles', 'profile_channels']:
                self.cache.mark_refreshed(entity_type, now)

            
            logger.info(
                f"UDI initialized: {len(self._channels_cache)} channels, {len(self._streams_cache)} streams, "
                f"{len(self._channel_groups_cache)} groups, {len(self._m3u_accounts_cache)} M3U accounts, "
                f"{len(self._channel_profiles_cache)} profiles"
            )

            self._update_init_progress(
                status='completed',
                percentage=100,
                message='Initialization complete',
                current_step='done',
                entity_counts=entity_counts,
            )
            # Record duration and completion time for poll timeout calibration
            # and cache age visibility. In-memory only — resets on restart.
            _refresh_end = datetime.now()
            self._last_refresh_duration_seconds = (_refresh_end - _refresh_start).total_seconds()
            self._last_refresh_time = _refresh_end
            # Seed the scheduled UDI refresh last-run timestamp so the first
            # scheduled slot waits the full interval from startup rather than
            # firing immediately (startup refresh counts as the first run).
            self._udi_refresh_last_run = _refresh_end
            # Mark network as ready — distinguishes a live Dispatcharr fetch from
            # a load from SQL storage at startup (which may have stale/empty data).
            self._network_generation = generation
            self._network_ready = True
            return True
            
        except Exception as e:
            logger.error(f"Error refreshing UDI data: {e}")
            self._update_init_progress(status='failed', message=f'Refresh failed: {str(e)}')
            return False

        finally:
            self.clear_automation_busy()

    def refresh_delta(self) -> bool:
        """Incremental refresh: detect and apply stream/channel structural changes.

        Uses the /ids/ endpoints to diff Dispatcharr's current ID set against
        the UDI cache.  Only add/delete events are handled — field-level updates
        (e.g. a stream's URL changing) require a full refresh_all().

        Falls back to refresh_all() when:
        - The UDI is not yet network-ready (no prior live fetch)
        - Either /ids/ endpoint is unreachable
        - The change ratio exceeds UDI_DELTA_FALLBACK_THRESHOLD (bulk import, etc.)

        Newly added streams are inserted into all stream indexes.  The embedded
        channel.streams ID lists are NOT updated for new streams (they reflect the
        last full refresh); use refresh_all() periodically to re-sync assignments.
        Deleted streams ARE stripped from channel.streams lists immediately.

        Returns:
            True if the refresh succeeded (delta applied or full fallback).
        """
        if not self._initialized or not self._network_ready:
            logger.info("Delta refresh: not network-ready, falling back to full refresh")
            return self.refresh_all()

        config = get_dispatcharr_config()
        if not config.is_configured():
            logger.warning("Delta refresh: Dispatcharr not configured")
            return False

        logger.info("Starting delta refresh...")

        # ---- Step 1: fetch current ID sets (two concurrent /ids/ calls) ----
        current_ids = self.fetcher.fetch_all_ids()
        if not current_ids:
            logger.warning("Delta refresh: /ids/ endpoints unreachable, falling back to full refresh")
            return self.refresh_all()

        dispatcharr_stream_ids:  Set[int] = current_ids.get('streams',  set())
        dispatcharr_channel_ids: Set[int] = current_ids.get('channels', set())

        # ---- Step 2: compute delta ----
        cached_stream_ids:  Set[int] = self._valid_stream_ids.copy()
        cached_channel_ids: Set[int] = set(self._channels_by_id.keys())

        added_stream_ids    = dispatcharr_stream_ids  - cached_stream_ids
        deleted_stream_ids  = cached_stream_ids       - dispatcharr_stream_ids
        added_channel_ids   = dispatcharr_channel_ids - cached_channel_ids
        deleted_channel_ids = cached_channel_ids      - dispatcharr_channel_ids
        managed_hidden_channel_ids = self._get_managed_hidden_channel_ids()
        managed_hidden_deleted_ids = deleted_channel_ids & managed_hidden_channel_ids
        missing_managed_hidden_ids = managed_hidden_channel_ids - cached_channel_ids
        if managed_hidden_deleted_ids:
            deleted_channel_ids -= managed_hidden_deleted_ids

        stream_change_ratio  = (len(added_stream_ids)  + len(deleted_stream_ids))  / max(len(dispatcharr_stream_ids),  1)
        channel_change_ratio = (len(added_channel_ids) + len(deleted_channel_ids)) / max(len(dispatcharr_channel_ids), 1)

        logger.info(
            f"Delta: streams +{len(added_stream_ids)} -{len(deleted_stream_ids)} "
            f"({stream_change_ratio:.1%}), "
            f"channels +{len(added_channel_ids)} -{len(deleted_channel_ids)} "
            f"({channel_change_ratio:.1%})"
        )

        # ---- Step 3: fall back if the delta is too large ----
        if (stream_change_ratio  > UDI_DELTA_FALLBACK_THRESHOLD or
                channel_change_ratio > UDI_DELTA_FALLBACK_THRESHOLD):
            logger.info(
                f"Delta too large (streams {stream_change_ratio:.1%}, "
                f"channels {channel_change_ratio:.1%}) — falling back to full refresh"
            )
            return self.refresh_all()

        if not any([
            added_stream_ids,
            deleted_stream_ids,
            added_channel_ids,
            deleted_channel_ids,
            managed_hidden_deleted_ids,
            missing_managed_hidden_ids,
        ]):
            logger.info("Delta refresh: no structural changes detected")
            return True

        # ---- Step 4: fetch new items — both concurrently (outside the lock) ----
        new_streams:  List[Dict[str, Any]] = []
        new_channels: List[Dict[str, Any]] = []
        hidden_channel_ids_to_rehydrate = sorted(
            (managed_hidden_deleted_ids | missing_managed_hidden_ids) - added_channel_ids
        )

        if added_stream_ids or added_channel_ids:
            with ThreadPoolExecutor(max_workers=2) as _ex:
                _st_future = (
                    _ex.submit(self.fetcher.fetch_streams_by_ids, list(added_stream_ids))
                    if added_stream_ids else None
                )
                _ch_future = (
                    _ex.submit(self.fetcher.fetch_channels_by_ids, list(added_channel_ids))
                    if added_channel_ids else None
                )
                if _st_future is not None:
                    new_streams = _st_future.result()
                    logger.info(f"Fetched {len(new_streams)}/{len(added_stream_ids)} new streams")
                if _ch_future is not None:
                    new_channels = _ch_future.result()
                    logger.info(f"Fetched {len(new_channels)}/{len(added_channel_ids)} new channels")
        if hidden_channel_ids_to_rehydrate:
            hidden_channels = self.fetcher.fetch_channels_by_ids(hidden_channel_ids_to_rehydrate)
            new_channels, rehydrated_hidden_count = self._merge_channel_list_with_rehydrated(
                new_channels,
                hidden_channels,
            )
            logger.info(
                "Delta refresh rehydrated %s/%s StreamFlow-managed hidden channel(s)",
                rehydrated_hidden_count,
                len(hidden_channel_ids_to_rehydrate),
            )

        # ---- Step 5: apply delta atomically under lock ----
        with self._lock:
            # Stream additions
            for st in new_streams:
                sid = st.get('id')
                if sid is None:
                    continue
                self._streams_cache.append(st)
                self._streams_by_id[sid] = st
                if st.get('url'):
                    self._streams_by_url[st['url']] = st
                self._valid_stream_ids.add(sid)
                aid = self._get_stream_m3u_account_id(st)
                if aid is not None:
                    self._stream_account_id[sid] = aid
                    self._streams_by_account_id.setdefault(aid, []).append(st)
                if st.get('is_custom'):
                    self._has_custom_streams = True

            # Stream deletions
            if deleted_stream_ids:
                self._streams_cache = [
                    st for st in self._streams_cache
                    if st.get('id') not in deleted_stream_ids
                ]
                for sid in deleted_stream_ids:
                    st = self._streams_by_id.pop(sid, None)
                    if st and st.get('url'):
                        self._streams_by_url.pop(st['url'], None)
                    self._valid_stream_ids.discard(sid)
                    aid = self._stream_account_id.pop(sid, None)
                    if aid is not None and aid in self._streams_by_account_id:
                        self._streams_by_account_id[aid] = [
                            s for s in self._streams_by_account_id[aid]
                            if s.get('id') != sid
                        ]
                # Strip deleted IDs from channel.streams lists for cache consistency.
                # Mutating ch['streams'] in-place is reflected in _channels_by_id
                # automatically (both hold references to the same dict objects).
                for ch in self._channels_cache:
                    ch_streams = ch.get('streams')
                    if isinstance(ch_streams, list):
                        ch['streams'] = [s for s in ch_streams if s not in deleted_stream_ids]
                self._has_custom_streams = any(
                    st.get('is_custom', False) for st in self._streams_cache
                )

            # Channel additions
            for ch in new_channels:
                cid = ch.get('id')
                if cid is None:
                    continue
                replaced = False
                for index, cached_channel in enumerate(self._channels_cache):
                    if cached_channel.get('id') == cid:
                        self._channels_cache[index] = ch
                        replaced = True
                        break
                if not replaced:
                    self._channels_cache.append(ch)

            # Channel deletions
            if deleted_channel_ids:
                for cid in deleted_channel_ids:
                    ch = self._channels_by_id.pop(cid, None)
                    if ch:
                        gid = ch.get('channel_group_id')
                        if gid is not None and gid in self._channels_by_group_id:
                            self._channels_by_group_id[gid] = [
                                c for c in self._channels_by_group_id[gid]
                                if c.get('id') != cid
                            ]
                self._channels_cache = [
                    ch for ch in self._channels_cache
                    if ch.get('id') not in deleted_channel_ids
                ]
            self._build_indexes()

        logger.info(
            f"Delta refresh complete — "
            f"streams +{len(new_streams)} -{len(deleted_stream_ids)}, "
            f"channels +{len(new_channels)} -{len(deleted_channel_ids)} "
            f"(protected hidden {len(managed_hidden_deleted_ids)})"
        )
        return True

    def refresh_channels(self) -> bool:
        """Refresh only channels data.
        
        Returns:
            True if refresh successful
        """
        # Check if Dispatcharr is configured
        config = get_dispatcharr_config()
        if not config.is_configured():
            logger.warning("Cannot refresh channels: Dispatcharr credentials not configured")
            return False
        
        logger.info("Refreshing channels...")
        try:
            result = self.fetcher.fetch_channels()
            channel_ids: Optional[Set[int]] = None
            try:
                channel_ids = self.fetcher.fetch_channel_ids()
            except Exception as exc:
                logger.debug("Channel refresh could not fetch channel IDs oracle: %s", exc)
            channels, rehydrated_missing_count = self._rehydrate_missing_channel_ids(
                result.items,
                channel_ids,
                reason="refresh_channels_ids_oracle",
            )
            channels, rehydrated_hidden_count = self._rehydrate_managed_hidden_channels(channels)
            with self._lock:
                self._channels_cache = channels
                self._build_indexes()
            if rehydrated_missing_count or rehydrated_hidden_count:
                logger.info(
                    "Channel refresh retained %s omitted channel(s), including %s StreamFlow-managed hidden channel(s)",
                    rehydrated_missing_count,
                    rehydrated_hidden_count,
                )
            self.cache.mark_refreshed('channels')
            return True
        except Exception as e:
            logger.error(f"Error refreshing channels: {e}")
            return False
    
    def refresh_channel_by_id(self, channel_id: int) -> bool:
        """Refresh a single channel by ID from the API.

        This is more efficient than refreshing all channels when only one channel
        needs to be updated (e.g., after modifying its stream list).

        Args:
            channel_id: The channel ID to refresh

        Returns:
            True if refresh successful
        """
        logger.debug(f"Refreshing channel {channel_id}...")
        try:
            channel = self._fetch_channel_read(channel_id)
            if channel:
                with self._lock:
                    self._publish_channel(channel)
                logger.debug(f"Channel {channel_id} refreshed successfully")
                return True
            else:
                logger.warning(f"Failed to refresh channel {channel_id}: channel not found")
                return False
        except Exception as e:
            logger.error(f"Error refreshing channel {channel_id}: {e}")
            return False
    
    def refresh_streams(self, progress_callback=None, cancel_check=None) -> bool:
        """Refresh only streams data.
        
        Returns:
            True if refresh successful
        """
        logger.info("Refreshing streams...")
        try:
            result = self.fetcher.fetch_streams(
                progress_callback=progress_callback,
                cancel_check=cancel_check,
            )
            existing_stream_count = len(self._streams_cache)
            if not (
                _check_fetch_integrity('streams', result)
                and _check_nonempty_live_fetch('streams', result, existing_stream_count)
            ):
                logger.warning(
                    "Preserving existing stream cache with %s records after "
                    "incomplete refresh_streams() result (%s/%s)",
                    existing_stream_count,
                    len(result),
                    result.expected_count,
                )
                return False
            with self._lock:
                self._streams_cache = result.items
                self._streams_by_id = {
                    st.get('id'): st for st in result.items if st.get('id') is not None
                }
                self._streams_by_url = {st.get('url'): st for st in result.items if st.get('url')}
                self._valid_stream_ids = set(self._streams_by_id.keys())
                self._streams_by_account_id = {}
                self._stream_account_id = {}
                for st in result.items:
                    sid = st.get('id')
                    aid = self._get_stream_m3u_account_id(st)
                    if sid is not None and aid is not None:
                        self._stream_account_id[sid] = aid
                        self._streams_by_account_id.setdefault(aid, []).append(st)
                self._has_custom_streams = any(st.get('is_custom', False) for st in result.items)
            self.cache.mark_refreshed('streams')
            return True
        except FetchCancelled:
            logger.info("Stream cache refresh cancelled")
            raise
        except Exception as e:
            logger.error(f"Error refreshing streams: {e}")
            return False
    
    def refresh_channel_groups(self) -> bool:
        """Refresh only channel groups data.
        
        Returns:
            True if refresh successful
        """
        logger.info("Refreshing channel groups...")
        try:
            groups = self.fetcher.fetch_channel_groups()
            with self._lock:
                self._channel_groups_cache = groups
                self._channel_groups_by_id = {
                    g.get('id'): g for g in groups if g.get('id') is not None
                }
            self.cache.mark_refreshed('channel_groups')
            return True
        except Exception as e:
            logger.error(f"Error refreshing channel groups: {e}")
            return False
    
    def refresh_m3u_accounts(self) -> bool:
        """Refresh only M3U accounts data.
        
        Returns:
            True if refresh successful
        """
        logger.info("Refreshing M3U accounts...")
        try:
            accounts = self.fetcher.fetch_m3u_accounts()
            with self._lock:
                self._m3u_accounts_cache = accounts
                self._m3u_accounts_by_id = {
                    a.get('id'): a for a in accounts if a.get('id') is not None
                }
                # Refresh current owners while retaining ambiguous prior owners
                # conservatively for this process.
                current_profile_to_account_id = {}
                for account in accounts:
                    aid = _normalize_udi_identifier(account.get('id'))
                    if aid is None:
                        continue
                    for profile in account.get('profiles', []):
                        if isinstance(profile, dict):
                            pid = _normalize_udi_identifier(profile.get('id'))
                            if pid is not None:
                                current_profile_to_account_id[pid] = aid
                self._remember_profile_account_mappings(
                    current_profile_to_account_id
                )
            self.cache.mark_refreshed('m3u_accounts')
            return True
        except Exception as e:
            logger.error(f"Error refreshing M3U accounts: {e}")
            return False
    
    def refresh_channel_profiles(self) -> bool:
        """Refresh only channel profiles data and their channel associations.
        
        Returns:
            True if refresh successful
        """
        logger.info("Refreshing channel profiles...")
        try:
            profiles = self.fetcher.fetch_channel_profiles()
            with self._lock:
                self._channel_profiles_cache = profiles
                self._profiles_by_id = {
                    p.get('id'): p for p in profiles if p.get('id') is not None
                }
            self.cache.mark_refreshed('channel_profiles')

            profile_channels = {
                p['id']: {
                    'profile': p,
                    'channels': p.get('channels') if isinstance(p.get('channels'), list) else [],
                }
                for p in profiles
                if p.get('id') is not None
            }
            with self._lock:
                self._profile_channels_cache = profile_channels
            self.cache.mark_refreshed('profile_channels')

            return True
        except Exception as e:
            logger.error(f"Error refreshing channel profiles: {e}")
            return False
    
    def invalidate_cache(self, entity_type: Optional[str] = None) -> None:
        """Invalidate cache for entity type(s).
        
        Args:
            entity_type: Specific type to invalidate, or None for all
        """
        if entity_type:
            self.cache.invalidate(entity_type)
        else:
            self.cache.invalidate_all()
    
    # === Background Refresh ===
    
    def start_background_refresh(self, interval_seconds: int = 300) -> None:
        """Start background refresh thread.
        
        Args:
            interval_seconds: Seconds between refresh cycles
        """
        if self._refresh_running:
            logger.warning("Background refresh already running")
            return
        
        self._refresh_running = True
        
        def refresh_loop():
            logger.info(f"Starting background refresh (interval: {interval_seconds}s)")
            while self._refresh_running:
                time.sleep(interval_seconds)
                if self._refresh_running:
                    try:
                        # Refresh data that needs updating based on TTL
                        for entity_type in ['channels', 'streams', 'channel_groups', 'logos', 'm3u_accounts', 'channel_profiles']:
                            if self.cache.needs_refresh(entity_type):
                                getattr(self, f'refresh_{entity_type}')()
                    except Exception as e:
                        logger.error(f"Error in background refresh: {e}")
            logger.info("Background refresh stopped")
        
        self._refresh_thread = threading.Thread(target=refresh_loop, daemon=True)
        self._refresh_thread.start()
        logger.info("Background refresh thread started")
    
    def stop_background_refresh(self) -> None:
        """Stop background refresh thread."""
        if self._refresh_running:
            self._refresh_running = False
            if self._refresh_thread:
                self._refresh_thread.join(timeout=5)
            logger.info("Background refresh stopped")
    
    # === Update Methods (for write-through) ===
    
    def update_channel(self, channel_id: int, channel_data: Dict[str, Any]) -> bool:
        """Update a channel in the cache.

        This is called after a successful API update to keep the cache in sync.

        Args:
            channel_id: The channel ID
            channel_data: The updated channel data

        Returns:
            True if successful
        """
        with self._lock:
            is_new = channel_id not in self._channels_by_id
            self._monitoring_channels = None
            self._channels_by_id[channel_id] = channel_data
            if is_new:
                self._channels_cache.append(channel_data)
            else:
                for i, ch in enumerate(self._channels_cache):
                    if ch.get('id') == channel_id:
                        self._channels_cache[i] = channel_data
                        break
            return True
    
    def update_stream(self, stream_id: int, stream_data: Dict[str, Any]) -> bool:
        """Update a stream in the cache.

        This is called after a successful API update to keep the cache in sync.

        Args:
            stream_id: The stream ID
            stream_data: The updated stream data

        Returns:
            True if successful
        """
        with self._lock:
            existing = self._streams_by_id.get(stream_id)
            is_new = existing is None
            incoming = dict(stream_data)
            incoming['id'] = stream_id
            previous_url = existing.get('url') if existing else None
            previous_account = self._stream_account_id.get(stream_id)
            account = self._get_stream_m3u_account_id(incoming)
            if existing is None:
                existing = incoming
                self._streams_cache.append(existing)
                self._valid_stream_ids.add(stream_id)
            else:
                existing.clear()
                existing.update(incoming)
            self._streams_by_id[stream_id] = existing
            if previous_url != existing.get('url') and self._streams_by_url.get(previous_url) is existing:
                self._streams_by_url.pop(previous_url, None)
            if existing.get('url'):
                self._streams_by_url[existing['url']] = existing
            if previous_account != account:
                previous = self._streams_by_account_id.get(previous_account, [])
                self._streams_by_account_id[previous_account] = [item for item in previous if item.get('id') != stream_id]
                self._stream_account_id.pop(stream_id, None)
            if account is not None:
                self._stream_account_id[stream_id] = account
                account_streams = self._streams_by_account_id.setdefault(account, [])
                if is_new or previous_account != account:
                    if not any(item.get('id') == stream_id for item in account_streams):
                        account_streams.append(existing)
            if is_new or previous_account != account:
                self._has_custom_streams = any(self._get_stream_m3u_account_id(item) is None for item in self._streams_by_id.values())
            return True

    def update_profile_channels(self, profile_id: int, profile_channels_data: Dict[str, Any]) -> bool:
        """Update profile channels data in the cache.
        
        This is called after fetching profile channels to keep the cache in sync.
        
        Args:
            profile_id: The profile ID
            profile_channels_data: The profile channels data (dict with 'profile' and 'channels' keys)
            
        Returns:
            True if successful
        """
        with self._lock:
            self._profile_channels_cache[profile_id] = profile_channels_data
        return True
    
    # === Status Methods ===
    
    def get_status(self) -> Dict[str, Any]:
        """Get the current UDI Manager status.
        
        Returns:
            Dictionary with status information
        """
        return {
            'initialized': self._initialized,
            'background_refresh_running': self._refresh_running,
            'data_counts': {
                'channels': len(self._channels_cache),
                'streams': len(self._streams_cache),
                'channel_groups': len(self._channel_groups_cache),
                'logos': len(self._logos_cache),
                'm3u_accounts': len(self._m3u_accounts_cache),
                'channel_profiles': len(self._channel_profiles_cache)
            },
            'cache_status': self.cache.get_status(),
        }
    
    def get_cache_last_refresh(self, entity_type: str) -> Optional[Any]:
        """Get the last refresh time for a specific entity type from cache.
        
        Args:
            entity_type: The entity type to query (e.g., 'channel_profiles')
            
        Returns:
            The last refresh datetime or None if never refreshed
        """
        return self.cache.get_last_refresh(entity_type)
    
    def _find_account_for_profile(self, profile_id: int) -> Optional[int]:
        """Find the current or last-known M3U account for a profile.

        Args:
            profile_id: M3U account profile ID

        Returns:
            M3U account ID or None if the profile has never been observed
        """
        normalized_profile_id = _normalize_udi_identifier(profile_id)
        return self._profile_to_account_id.get(normalized_profile_id)

    def _profile_account_owners(self) -> Dict[Any, Set[Any]]:
        """Return conservative current and last-known capacity owners.

        Proxy-status health now distinguishes idle from unavailable, but an
        idle moment still cannot disambiguate a later reused numeric profile
        ID. Retaining candidates in memory can make that rare reuse wait on
        both accounts, but it cannot hide an upstream session and overbook
        provider credentials.
        """
        with self._lock:
            return {
                profile_id: set(account_ids)
                for profile_id, account_ids in self._profile_account_id_candidates.items()
            }
    
    def _is_channel_status_active(self, status: Dict[str, Any]) -> bool:
        """Check if a channel status indicates it's active.
        
        Args:
            status: Channel status dictionary from proxy
            
        Returns:
            True if channel is active, False otherwise
        """
        if not isinstance(status, dict):
            return False
            
        # Check the 'state' field (newer API format)
        state = status.get('state')
        if state == CHANNEL_STATE_ACTIVE:
            return True
            
        # Check various indicators of activity (legacy formats)
        if status.get('current_stream'):
            return True
        if status.get('active'):
            return True
            
        # Check if there are active clients
        clients = status.get('clients')
        if clients and len(clients) > 0:
            return True
            
        return False

    @staticmethod
    def _client_text(client: Any) -> str:
        if isinstance(client, dict):
            values = [
                client.get("user_agent"),
                client.get("client_id"),
                client.get("username"),
                client.get("user"),
                client.get("ip"),
            ]
            return " ".join(str(value) for value in values if value is not None)
        return str(client)

    @staticmethod
    def _clients_from_status(status: Dict[str, Any]) -> Optional[List[Any]]:
        clients = status.get("clients") if isinstance(status, dict) else None
        if isinstance(clients, dict):
            return list(clients.values())
        if isinstance(clients, list):
            return clients
        return None

    def _shadow_watcher_user_agent(self) -> str:
        """Return the configured Shadow watcher marker without importing stream services."""
        try:
            if SHADOW_MONITOR_CONFIG_FILE.exists():
                with open(SHADOW_MONITOR_CONFIG_FILE, "r", encoding="utf-8") as handle:
                    payload = json.load(handle)
                marker = str(payload.get("watcher_user_agent") or "").strip()
                if marker:
                    return marker
        except Exception as exc:
            logger.debug("Could not read Shadow watcher user-agent config: %s", exc)
        return SHADOW_MONITOR_DEFAULT_USER_AGENT

    def _split_status_profile_usage(self, status: Dict[str, Any], watcher_marker: str) -> Dict[str, int]:
        """Split a proxy status into capacity slots, real viewers, and Shadow watchers."""
        clients = self._clients_from_status(status)
        marker = str(watcher_marker or "").lower().strip()

        if clients is None:
            active_streams = 1 if self._is_channel_status_active(status) else 0
            real_viewers = 0
            for key in ("real_client_count", "client_count", "current_viewers", "viewer_count"):
                count = _safe_positive_int(status.get(key))
                if count > 0:
                    real_viewers = count
                    break
            if real_viewers == 0 and active_streams:
                real_viewers = 1
            return {
                "active_streams": active_streams,
                "real_viewers": real_viewers,
                "real_viewer_streams": 1 if active_streams and real_viewers else 0,
                "shadow_watchers": 0,
            }

        real_viewers = 0
        shadow_watchers = 0
        for client in clients:
            text = self._client_text(client).lower()
            if marker and marker in text:
                shadow_watchers += 1
            else:
                real_viewers += 1

        return {
            # Dispatcharr's upstream state is authoritative for the provider
            # slot. The client list only classifies downstream consumers and
            # may be briefly empty while an upstream session remains active.
            "active_streams": 1 if self._is_channel_status_active(status) else 0,
            "real_viewers": real_viewers,
            "real_viewer_streams": 1 if real_viewers > 0 else 0,
            "shadow_watchers": shadow_watchers,
        }
    
    def _get_proxy_status(
        self,
        force_refresh: bool = False,
        require_authoritative: bool = False,
    ) -> Dict[str, Any]:
        """Get cached proxy status or fetch fresh if needed.
        
        Args:
            force_refresh: If True, always fetch fresh data
            require_authoritative: If True, propagate health failures instead
                of returning a stale protective cache or an empty fallback.
            
        Returns:
            Dictionary with proxy status information

        Raises:
            ProxyStatusError: No fresh authoritative status is available and
                ``require_authoritative`` is true.
        """
        freshness_ttl = (
            self._proxy_status_authoritative_ttl
            if require_authoritative
            else self._proxy_status_ttl
        )

        def cache_is_fresh_locked() -> bool:
            if not self._proxy_status_cache_authoritative:
                return False
            age = time.time() - self._proxy_status_last_fetch
            return 0 <= age < freshness_ttl

        def failure_for_generation_locked(generation: int) -> Optional[ProxyStatusError]:
            result = self._proxy_status_fetch_results.get(generation)
            if not result or result[0]:
                return None
            failure_type = result[1] or ProxyStatusTransportError
            reason = result[2] or "proxy_status_fetch_failed"
            return failure_type(reason)

        with self._proxy_status_condition:
            if (
                require_authoritative
                and not force_refresh
                and self._proxy_status_last_error
                and self._proxy_status_last_error_type
                and self._proxy_status_last_error_at
                >= self._proxy_status_last_fetch
                and 0 <= (
                    time.time() - self._proxy_status_last_error_at
                ) < self._proxy_status_authoritative_ttl
            ):
                raise self._proxy_status_last_error_type(
                    self._proxy_status_last_error
                )
            if not force_refresh and cache_is_fresh_locked():
                age = time.time() - self._proxy_status_last_fetch
                logger.debug("Using cached proxy status (age: %.3fs)", age)
                return copy.deepcopy(self._proxy_status_cache)

            if self._proxy_status_fetch_in_progress:
                observed_generation = self._proxy_status_fetch_generation
                self._proxy_status_waiter_count += 1
                self._proxy_status_waiters_by_generation[observed_generation] = (
                    self._proxy_status_waiters_by_generation.get(
                        observed_generation,
                        0,
                    )
                    + 1
                )
                self._proxy_status_condition.notify_all()
                try:
                    self._proxy_status_condition.wait_for(
                        lambda: self._proxy_status_completed_generation
                        >= observed_generation
                    )
                finally:
                    self._proxy_status_waiter_count -= 1
                    remaining_waiters = (
                        self._proxy_status_waiters_by_generation.get(
                            observed_generation,
                            1,
                        )
                        - 1
                    )
                    if remaining_waiters > 0:
                        self._proxy_status_waiters_by_generation[
                            observed_generation
                        ] = remaining_waiters
                    else:
                        self._proxy_status_waiters_by_generation.pop(
                            observed_generation,
                            None,
                        )

                joined_failure = failure_for_generation_locked(
                    observed_generation
                )
                if joined_failure is not None:
                    if require_authoritative:
                        raise joined_failure
                    if self._proxy_status_cache_authoritative:
                        return copy.deepcopy(self._proxy_status_cache)
                    return {}
                return copy.deepcopy(self._proxy_status_cache)

            self._proxy_status_fetch_in_progress = True
            self._proxy_status_fetch_generation += 1
            fetch_generation = self._proxy_status_fetch_generation

        proxy_status: Optional[Dict[str, Any]] = None
        failure: Optional[ProxyStatusError] = None
        try:
            logger.debug("Fetching fresh proxy status")
            proxy_status = self.fetcher.fetch_proxy_status()
            if not isinstance(proxy_status, dict):
                raise ProxyStatusPayloadError("proxy_status_mapping_invalid")
        except ProxyStatusError as exc:
            failure = exc
        except Exception:
            failure = ProxyStatusTransportError("proxy_status_fetch_failed")

        with self._proxy_status_condition:
            if failure is None:
                # The cache is an authority boundary. Neither the fetcher's
                # mutable response nor any public snapshot may share nested
                # channel/client objects with it.
                self._proxy_status_cache = copy.deepcopy(proxy_status or {})
                self._proxy_status_last_fetch = time.time()
                self._proxy_status_cache_authoritative = True
                self._proxy_status_last_error = None
                self._proxy_status_last_error_type = None
                self._proxy_status_last_error_at = 0
                self._proxy_status_fetch_results[fetch_generation] = (
                    True,
                    None,
                    None,
                )
            else:
                self._proxy_status_last_error = failure.reason
                self._proxy_status_last_error_type = type(failure)
                self._proxy_status_last_error_at = time.time()
                self._proxy_status_fetch_results[fetch_generation] = (
                    False,
                    type(failure),
                    failure.reason,
                )
            self._proxy_status_completed_generation = fetch_generation
            self._proxy_status_fetch_in_progress = False
            removable_generations = sorted(
                generation
                for generation in self._proxy_status_fetch_results
                if generation not in self._proxy_status_waiters_by_generation
            )
            while (
                len(self._proxy_status_fetch_results) > 16
                and removable_generations
            ):
                oldest_generation = removable_generations.pop(0)
                self._proxy_status_fetch_results.pop(oldest_generation, None)
            self._proxy_status_condition.notify_all()

            if failure is None:
                return copy.deepcopy(self._proxy_status_cache)
            if require_authoritative:
                logger.warning("Proxy status unavailable (%s)", failure.reason)
                raise failure
            logger.warning("Proxy status unavailable (%s)", failure.reason)
            # Stale status remains useful to fail conservatively for
            # non-capacity callers, but strict callers never use it.
            if self._proxy_status_cache_authoritative:
                return copy.deepcopy(self._proxy_status_cache)
            return {}

    def _get_authoritative_proxy_status(self) -> Dict[str, Any]:
        """Fetch status that is fresh enough to authorize provider capacity."""
        return self._get_proxy_status(
            require_authoritative=True,
        )
    
    def _count_active_streams(self, account_id: int) -> int:
        """Count streams with active viewers for an account.
        
        This method uses real-time proxy status from /proxy/ts/status to determine 
        which streams are actually running. It correlates the m3u_profile_id from 
        active channels to find which profiles (and their parent accounts) are in use.
        
        Args:
            account_id: M3U account ID
            
        Returns:
            Number of active streams for this account
        """
        # Get real-time proxy status
        proxy_status = self._get_authoritative_proxy_status()
        profile_account_owners = self._profile_account_owners()
        normalized_account_id = _normalize_udi_identifier(account_id)
        
        # Count active channels that are using profiles from this account
        active_count = 0
        active_profiles = set()
        
        for channel_id_str, status in proxy_status.items():
            if not self._is_channel_status_active(status):
                continue
            
            # Get the m3u_profile_id from the proxy status
            profile_id = _strict_active_proxy_profile_id(
                status.get('m3u_profile_id')
            )
            if profile_id is None:
                logger.debug(f"Channel {channel_id_str} has no m3u_profile_id in proxy status")
                continue

            # During profile removal or ID reuse, one status can conservatively
            # consume capacity from more than one observed owner.
            profile_account_ids = profile_account_owners.get(profile_id, set())
            if not profile_account_ids:
                raise ProxyStatusPayloadError(
                    "proxy_status_active_profile_unowned"
                )

            # If this profile belongs to the account we're checking, count it
            if normalized_account_id in profile_account_ids:
                active_count += 1
                active_profiles.add(profile_id)
                profile_name = status.get('m3u_profile_name', f'Profile {profile_id}')
                logger.debug(
                    f"Channel {channel_id_str} is using profile {profile_id} ({profile_name}) "
                    f"from account {account_id}"
                )
        
        logger.debug(
            f"Account {account_id} has {active_count} active streams across "
            f"{len(active_profiles)} profile(s): {sorted(active_profiles)}"
        )
        return active_count
    
    def _sum_total_viewers(self, account_id: int) -> int:
        """Sum all current_viewers for an account.
        
        Args:
            account_id: M3U account ID
            
        Returns:
            Total number of viewers
        """
        return sum(
            st.get('current_viewers', 0)
            for st in self._streams_by_account_id.get(account_id, [])
        )
    
    def get_active_streams_for_profile(self, profile_id: int) -> int:
        """Calculate the number of active streams for a specific M3U account profile.
        
        Uses real-time proxy status to count channels that are actively using this profile.
        
        Args:
            profile_id: M3U account profile ID
            
        Returns:
            Number of active streams using this profile
        """
        self._ensure_initialized()
        
        # Find the account that contains this profile
        account_id = self._find_account_for_profile(profile_id)
        
        if not account_id:
            logger.warning(f"Profile {profile_id} not found in any M3U account")
            return 0
        
        profile_counts = self.get_active_stream_context_per_profile(account_id)
        usage = profile_counts.get(profile_id, {})
        active_count = (
            usage.get('active_streams', 0)
            if isinstance(usage, dict)
            else usage
        )
        logger.debug(f"Profile {profile_id} has {active_count} active streams")
        return _safe_positive_int(active_count)
    
    def get_active_streams_for_account(self, account_id: int) -> int:
        """Calculate the number of active streams for an M3U account.
        
        Uses real-time proxy status to count channels that are actively using
        profiles from this account.
        
        Args:
            account_id: M3U account ID
            
        Returns:
            Number of active streams for this account
        """
        self._ensure_initialized()
        
        # Count active streams for this account
        active_count = self._count_active_streams(account_id)
        logger.debug(f"Account {account_id} has {active_count} active streams")
        return active_count
    
    def is_channel_active(self, channel_id: int) -> bool:
        """Check if a channel currently has active viewers.
        
        Uses real-time proxy status to determine if the channel is currently streaming.
        
        Args:
            channel_id: Channel ID to check
            
        Returns:
            True if channel has active viewers, False otherwise
        """
        self._ensure_initialized()
        
        # Get real-time proxy status
        proxy_status = self._get_proxy_status()
        
        # Dispatcharr proxy status has existed in both numeric-ID keyed and
        # UUID-keyed shapes. Match both so active viewers reliably protect the
        # channel from quality checks.
        channel_id_str = str(channel_id)
        channel = self._channels_by_id.get(channel_id)
        channel_uuid = None
        if isinstance(channel, dict):
            channel_uuid = channel.get('uuid') or channel.get('channel_uuid')
            if channel_uuid is not None:
                channel_uuid = str(channel_uuid)

        candidate_keys = {channel_id_str}
        if channel_uuid:
            candidate_keys.add(channel_uuid)

        for key in candidate_keys:
            if key not in proxy_status:
                continue
            status = proxy_status[key]
            is_active = self._is_channel_status_active(status)
            logger.debug(
                f"Channel {channel_id} is {'active' if is_active else 'inactive'} "
                f"(from proxy status key {key})"
            )
            return is_active

        for key, status in proxy_status.items():
            if not isinstance(status, dict):
                continue
            status_identifiers = {
                str(value)
                for value in (
                    status.get('channel_id'),
                    status.get('channel_uuid'),
                    status.get('uuid'),
                    status.get('id'),
                )
                if value not in (None, '')
            }
            if channel_id_str in status_identifiers or (channel_uuid and channel_uuid in status_identifiers):
                is_active = self._is_channel_status_active(status)
                logger.debug(
                    f"Channel {channel_id} is {'active' if is_active else 'inactive'} "
                    f"(from proxy status entry {key})"
                )
                return is_active
        
        logger.debug(f"Channel {channel_id} is not in proxy status, assuming inactive")
        return False

    def get_active_stream_ids_for_channel(self, channel_id: int) -> Set[int]:
        """Return stream IDs currently watched for a channel.

        Dispatcharr proxy status has existed in numeric channel ID, channel UUID,
        and list-like shapes. This mirrors ``is_channel_active`` matching but
        returns the concrete stream IDs so quality checks can protect only the
        watched stream while still checking the rest of the channel.
        """
        self._ensure_initialized()
        proxy_status = self._get_proxy_status()

        channel_id_str = str(channel_id)
        channel = self._channels_by_id.get(channel_id)
        channel_uuid = None
        if isinstance(channel, dict):
            channel_uuid = channel.get('uuid') or channel.get('channel_uuid')
            if channel_uuid is not None:
                channel_uuid = str(channel_uuid)

        candidate_keys = {channel_id_str}
        if channel_uuid:
            candidate_keys.add(channel_uuid)

        def status_matches_channel(status: Dict[str, Any]) -> bool:
            status_identifiers = {
                str(value)
                for value in (
                    status.get('channel_id'),
                    status.get('channel_uuid'),
                    status.get('uuid'),
                    status.get('id'),
                )
                if value not in (None, '')
            }
            return channel_id_str in status_identifiers or bool(channel_uuid and channel_uuid in status_identifiers)

        def collect_stream_ids(value: Any) -> Set[int]:
            collected: Set[int] = set()
            if value in (None, ''):
                return collected
            if isinstance(value, dict):
                for item_key in ('stream_id', 'id'):
                    collected.update(collect_stream_ids(value.get(item_key)))
                return collected
            if isinstance(value, (list, tuple, set)):
                for item in value:
                    collected.update(collect_stream_ids(item))
                return collected
            try:
                collected.add(int(value))
            except (TypeError, ValueError):
                pass
            return collected

        active_stream_ids: Set[int] = set()
        stream_keys = ('stream_id', 'stream', 'streams', 'active_streams')
        for key in candidate_keys:
            status = proxy_status.get(key)
            if isinstance(status, dict) and self._is_channel_status_active(status):
                for stream_key in stream_keys:
                    active_stream_ids.update(collect_stream_ids(status.get(stream_key)))

        for key, status in proxy_status.items():
            if not isinstance(status, dict):
                continue
            if status_matches_channel(status) and self._is_channel_status_active(status):
                for stream_key in stream_keys:
                    active_stream_ids.update(collect_stream_ids(status.get(stream_key)))

        logger.debug(
            "Channel %s active stream IDs from proxy status: %s",
            channel_id,
            sorted(active_stream_ids),
        )
        return active_stream_ids
    
    def get_total_viewers_for_profile(self, profile_id: int) -> int:
        """Calculate the total number of viewers for a specific M3U account profile.
        
        This sums all current_viewers across all streams for the given profile.
        
        Args:
            profile_id: M3U account profile ID
            
        Returns:
            Total number of current viewers
        """
        self._ensure_initialized()
        
        # Find the account that contains this profile
        account_id = self._find_account_for_profile(profile_id)
        
        if not account_id:
            logger.warning(f"Profile {profile_id} not found in any M3U account")
            return 0
        
        # Sum viewers for this account
        total_viewers = self._sum_total_viewers(account_id)
        logger.debug(f"Profile {profile_id} has {total_viewers} total viewers")
        return total_viewers
    
    def get_total_viewers_for_account(self, account_id: int) -> int:
        """Calculate the total number of viewers for an M3U account.
        
        This sums all current_viewers across all streams for the given account.
        
        Args:
            account_id: M3U account ID
            
        Returns:
            Total number of current viewers
        """
        self._ensure_initialized()
        
        # Sum viewers for this account
        total_viewers = self._sum_total_viewers(account_id)
        logger.debug(f"Account {account_id} has {total_viewers} total viewers")
        return total_viewers
    
    def get_active_stream_context_per_profile(self, account_id: int) -> Dict[int, Dict[str, int]]:
        """Get active profile capacity context for an account.

        ``active_streams`` preserves the historical slot-count semantics used
        for profile capacity. ``real_viewer_streams`` counts those upstream slots
        that have at least one real client, while ``real_viewers`` and
        ``shadow_watchers`` expose downstream client counts.
        
        Args:
            account_id: M3U account ID
            
        Returns:
            Dictionary mapping profile_id to active stream context
        """
        self._ensure_initialized()
        
        # Get real-time proxy status
        proxy_status = self._get_authoritative_proxy_status()
        profile_account_owners = self._profile_account_owners()
        normalized_account_id = _normalize_udi_identifier(account_id)
        watcher_marker = self._shadow_watcher_user_agent()
        
        # Count active streams per profile
        profile_counts: Dict[int, Dict[str, int]] = {}
        
        for channel_id_str, status in proxy_status.items():
            if not self._is_channel_status_active(status):
                continue
            
            # Get the m3u_profile_id from the proxy status
            profile_id = _strict_active_proxy_profile_id(
                status.get('m3u_profile_id')
            )
            if profile_id is None:
                continue

            profile_account_ids = profile_account_owners.get(profile_id, set())
            if not profile_account_ids:
                raise ProxyStatusPayloadError(
                    "proxy_status_active_profile_unowned"
                )
            if normalized_account_id not in profile_account_ids:
                continue

            usage = self._split_status_profile_usage(status, watcher_marker)
            if usage.get("active_streams", 0) <= 0:
                continue

            current = profile_counts.setdefault(
                profile_id,
                {
                    "active_streams": 0,
                    "real_viewers": 0,
                    "real_viewer_streams": 0,
                    "shadow_watchers": 0,
                },
            )
            current["active_streams"] += usage.get("active_streams", 0)
            current["real_viewers"] += usage.get("real_viewers", 0)
            current["real_viewer_streams"] += usage.get("real_viewer_streams", 0)
            current["shadow_watchers"] += usage.get("shadow_watchers", 0)
        
        logger.debug(f"Account {account_id} profile usage: {profile_counts}")
        return profile_counts

    def get_active_streams_count_per_profile(self, account_id: int) -> Dict[int, int]:
        """Get the count of active streams for each profile in an account.

        Kept as the legacy integer API for callers that only need capacity slot
        counts. Use ``get_active_stream_context_per_profile`` when client class
        context matters.
        """
        profile_context = self.get_active_stream_context_per_profile(account_id)
        return {
            profile_id: _safe_positive_int(context.get("active_streams", 0))
            for profile_id, context in profile_context.items()
            if isinstance(context, dict)
        }
    
    def find_available_profile_for_stream(self, stream: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Find an available profile that can serve this stream.
        
        Profiles use search_pattern/replace_pattern to transform stream URLs.
        This method finds a profile from the stream's M3U account that:
        1. Is active
        2. Has available slots (active_count < max_streams)
        3. Can serve this stream (URL pattern matching if needed)
        
        Args:
            stream: Stream dictionary with 'm3u_account' and 'url' fields
            
        Returns:
            Profile dictionary if available, None otherwise
        """
        self._ensure_initialized()
        
        account_id = self._get_stream_m3u_account_id(stream)
        stream_id = stream.get('id')
        
        if not account_id:
            logger.debug(f"Stream {stream_id} has no m3u_account")
            return None
        
        # Get the account and its profiles
        account = checking_account(self, account_id)
        if not account or account_access_reason(account):
            logger.warning(f"Account {account_id} unavailable for stream {stream_id}")
            return None
        
        account_name = account.get('name', f'Account {account_id}')
        profiles = account.get('profiles', [])
        if not profiles:
            logger.debug(f"Account {account_id} ({account_name}) has no profiles")
            return None
        
        # Get current usage per profile
        profile_usage = self.get_active_streams_count_per_profile(account_id)
        
        logger.debug(
            f"Finding available profile for stream {stream_id} in account {account_id} ({account_name}): "
            f"{len(profiles)} profile(s), current usage: {profile_usage}"
        )
        
        # Find the first available profile
        for profile in profiles:
            if not isinstance(profile, dict):
                continue
            
            profile_id = profile.get('id')
            profile_name = profile.get('name', f'Profile {profile_id}')
            
            if not profile_id:
                continue
            
            # Skip inactive profiles
            if not profile.get('is_active', True):
                logger.debug(f"Profile {profile_id} ({profile_name}) is inactive, skipping")
                continue

            route_eligible, _resolved_url, route_reason = self.resolve_profile_stream_url(
                stream,
                profile,
            )
            if not route_eligible:
                logger.debug(
                    "Profile %s cannot serve stream %s (%s), skipping",
                    profile_id,
                    stream_id,
                    route_reason,
                )
                continue
            
            # Check if profile has available slots
            max_streams = _safe_positive_int(profile.get('max_streams', 0))
            active_count = _safe_positive_int(profile_usage.get(profile_id, 0))
            
            if max_streams == 0:
                # Unlimited streams
                logger.debug(
                    f"Profile {profile_id} ({profile_name}) has unlimited streams, selecting it for stream {stream_id}"
                )
                return profile
            
            if active_count < max_streams:
                logger.debug(
                    f"Profile {profile_id} ({profile_name}) has {active_count}/{max_streams} active streams, "
                    f"selecting it for stream {stream_id}"
                )
                return profile
            else:
                logger.debug(
                    f"Profile {profile_id} ({profile_name}) is at capacity ({active_count}/{max_streams} streams)"
                )
        
        logger.warning(
            f"No available profile found for stream {stream_id} in account {account_id} ({account_name}). "
            f"All {len(profiles)} profile(s) are either inactive or at capacity."
        )
        return None
    
    def check_stream_can_run(self, stream: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
        """Check if a stream can run based on its M3U account profile availability.
        
        Args:
            stream: Stream dictionary with 'm3u_account' and other fields
            
        Returns:
            Tuple of (can_run: bool, reason: Optional[str])
            - (True, None) if stream can run
            - (False, reason) if stream cannot run with explanation
        """
        self._ensure_initialized()
        
        account_id = self._get_stream_m3u_account_id(stream)
        if not account_id:
            # Custom stream without M3U account - can always run
            return (True, None)

        account = checking_account(self, account_id)
        access_reason = account_access_reason(account)
        if access_reason:
            return (False, access_reason)
        active_profiles = [
            profile
            for profile in (account.get('profiles', []) if isinstance(account, dict) else [])
            if isinstance(profile, dict) and profile.get('is_active', True)
        ]
        if not active_profiles:
            # Accounts without active profile credentials use their account-level
            # max_streams fallback. The AccountStreamLimiter performs that atomic
            # admission check together with current viewer/checker usage; this
            # legacy preflight must not reject the stream before it gets there.
            return (True, None)
        
        # Try to find an available profile
        available_profile = self.find_available_profile_for_stream(stream)
        
        if available_profile:
            return (True, None)
        else:
            account_name = account.get('name', f'Account {account_id}') if account else f'Account {account_id}'
            return (False, f"All profiles in {account_name} are at capacity")
    
    def resolve_profile_stream_url(
        self,
        stream: Dict[str, Any],
        profile: Dict[str, Any],
    ) -> Tuple[bool, str, str]:
        """Resolve one explicit profile to the exact URL it can serve.

        This is the fail-closed counterpart to
        :meth:`apply_profile_url_transformation`. A profile with no rewrite is
        the default credential route and may use the stored URL. A non-default
        profile is eligible only when both patterns are usable, the search
        pattern matches this stream, and the rewrite produces a changed, valid
        URL. Dispatcharr default profiles may explicitly rewrite to the unchanged
        stored URL. Pattern values and URLs are deliberately never logged.

        Returns:
            ``(eligible, url, reason)``. ``url`` is empty when the profile is
            ineligible.
        """
        import re

        original_url = stream.get('url', '') if isinstance(stream, dict) else ''
        if not isinstance(original_url, str) or not original_url:
            return (False, '', 'missing_stream_url')
        if not isinstance(profile, dict):
            return (False, '', 'missing_profile')

        raw_is_default = profile.get('is_default')
        if raw_is_default is not None and not isinstance(raw_is_default, bool):
            logger.warning(
                "Profile %s has a non-boolean default flag",
                profile.get('id'),
            )
            return (False, '', 'invalid_profile_default_flag')

        raw_search_pattern = profile.get('search_pattern')
        raw_replace_pattern = profile.get('replace_pattern')
        search_present = raw_search_pattern not in (None, '')
        replace_present = raw_replace_pattern not in (None, '')

        if not search_present and not replace_present:
            if raw_is_default is False:
                return (False, '', 'nondefault_profile_missing_url_transformation')
            return (True, original_url, 'default_profile_url')
        if not search_present or not replace_present:
            logger.warning(
                "Profile %s has an incomplete URL transformation",
                profile.get('id'),
            )
            return (False, '', 'incomplete_profile_url_transformation')
        if not isinstance(raw_search_pattern, str) or not isinstance(raw_replace_pattern, str):
            logger.warning(
                "Profile %s has non-string URL transformation values",
                profile.get('id'),
            )
            return (False, '', 'invalid_profile_url_transformation_type')

        search_pattern = raw_search_pattern.strip()
        replace_pattern = raw_replace_pattern.strip()
        if not search_pattern or not replace_pattern:
            logger.warning(
                "Profile %s has an empty URL transformation",
                profile.get('id'),
            )
            return (False, '', 'empty_profile_url_transformation')

        try:
            if not re.search(search_pattern, original_url):
                return (False, '', 'profile_url_pattern_mismatch')

            python_replace_pattern = replace_pattern
            for i in range(99, 0, -1):
                python_replace_pattern = python_replace_pattern.replace(f'${i}', f'\\{i}')

            transformed_url = re.sub(search_pattern, python_replace_pattern, original_url)
        except re.error:
            logger.error(
                "Invalid URL transformation regex for profile %s",
                profile.get('id'),
            )
            return (False, '', 'invalid_profile_url_regex')
        except Exception as exc:
            logger.error(
                "URL transformation failed for profile %s: %s",
                profile.get('id'),
                type(exc).__name__,
            )
            return (False, '', 'profile_url_transformation_failed')

        if not has_supported_stream_protocol(transformed_url):
            logger.error(
                "Profile %s URL transformation produced an invalid protocol",
                profile.get('id'),
            )
            return (False, '', 'invalid_profile_url_protocol')
        if transformed_url == original_url:
            if raw_is_default is True:
                return (True, original_url, 'default_profile_url')
            logger.warning(
                "Profile %s URL transformation did not change the route",
                profile.get('id'),
            )
            return (False, '', 'profile_url_unchanged')

        return (True, transformed_url, 'profile_url_transformed')

    def apply_profile_url_transformation(self, stream: Dict[str, Any], profile: Optional[Dict[str, Any]] = None) -> str:
        """Apply search/replace pattern transformation to a stream URL.
        
        When using M3U account profiles with search_pattern and replace_pattern,
        this method transforms the stream URL according to the profile configuration.
        This is essential for free profiles that need different URL formats than
        the main account URL.
        
        Args:
            stream: Stream dictionary with 'url' and optionally 'm3u_account'
            profile: Optional profile dictionary. If not provided, will find available profile for stream
            
        Returns:
            Transformed URL string. If no transformation is needed, returns original URL.
        """
        original_url = stream.get('url', '')
        if not original_url:
            return original_url
        
        account_id = self._get_stream_m3u_account_id(stream)
        if account_id is not None:
            access = self.get_provider_profile_access()
            if not access.verified or (profile is not None and not access.allows(profile.get('id'))):
                return ''

        # If no profile provided, try to find one
        if profile is None:
            profile = self.find_available_profile_for_stream(stream)
        
        # If still no profile, return original URL. Capacity-controlled callers
        # must pass their explicit reservation and use resolve_profile_stream_url
        # so they can fail closed rather than auto-selecting another credential.
        if not profile:
            return original_url if account_id is None or access.allowed_ids is None else ''

        eligible, resolved_url, _reason = self.resolve_profile_stream_url(stream, profile)
        return resolved_url if eligible else (original_url if account_id is None or access.allowed_ids is None else '')
    
    def _ensure_initialized(self) -> None:
        """Ensure UDI Manager is initialized before data access.
        
        This will auto-initialize if not already done, loading from storage
        if available, or fetching from API if configured.
        """
        if not self._initialized:
            config = get_dispatcharr_config()
            if not config.is_configured():
                logger.warning("UDI Manager not initialized and Dispatcharr not configured — skipping auto-init.")
                return
            if self._load_legacy_storage_snapshot():
                return
            logger.info("UDI Manager not initialized, auto-initializing from API...")
            self.initialize()
    
    def get_proxy_status(self) -> Dict[str, Any]:
        """
        Get the current proxy status showing which streams are actively playing.
        
        Returns:
            Dictionary with proxy status information including:
            - channels: List of active channels with stream info
            - count: Number of active channels
        """
        self._ensure_initialized()
        return self._get_proxy_status()
    
    def get_playing_stream_ids(self) -> Set[int]:
        """
        Get the set of stream IDs that are currently being played.
        
        Returns:
            Set of stream IDs currently active in the proxy
        """
        self._ensure_initialized()
        proxy_status = self._get_proxy_status()
        
        playing_stream_ids = set()
        
        # proxy_status is a dict with channel_id -> status mapping
        for channel_id_str, channel_data in proxy_status.items():
            if self._is_channel_status_active(channel_data):
                stream_id = channel_data.get('stream_id')
                if stream_id:
                    playing_stream_ids.add(stream_id)
        
        return playing_stream_ids
    
    def bulk_delete_streams(self, stream_ids: List[int]) -> bool:
        """
        Delete multiple streams from Dispatcharr by their IDs.

        Args:
            stream_ids: List of stream IDs to delete

        Returns:
            True if deletion successful, False otherwise
        """
        if not stream_ids:
            logger.debug("No stream IDs provided for bulk delete")
            return True

        try:
            config = get_dispatcharr_config()
            base_url = config.get_base_url()

            if not base_url:
                logger.error("DISPATCHARR_BASE_URL not set, cannot delete streams")
                return False

            url = f"{base_url}/api/channels/streams/bulk-delete/"
            headers = _get_auth_headers()
            payload = {"stream_ids": stream_ids}

            logger.info(f"Bulk deleting {len(stream_ids)} streams from Dispatcharr")
            response = gate.send(requests.delete, url, headers=headers, json=payload, timeout=30)

            if response.status_code == 204:
                logger.info(f"Successfully deleted {len(stream_ids)} streams from Dispatcharr")
                self._invalidate_streams_cache(deleted_stream_ids=set(stream_ids))
                return True
            else:
                logger.error(f"Failed to delete streams: HTTP {response.status_code}")
                return False

        except Exception as e:
            logger.error(f"Error deleting streams from Dispatcharr: {e}", exc_info=True)
            return False

    def _invalidate_streams_cache(self, deleted_stream_ids: Optional[set] = None) -> None:
        """Invalidate streams cache after modification operations.

        If deleted_stream_ids is provided, also strips those IDs from the
        embedded stream lists in _channels_cache so subsequent get_channel_streams()
        calls don't emit stale-ID warnings.
        """
        with self._lock:
            self._streams_cache = []
            self._streams_by_id = {}
            self._streams_by_url = {}
            self._valid_stream_ids = set()
            self._streams_by_account_id = {}
            self._stream_account_id = {}
            self._has_custom_streams = False

            if deleted_stream_ids:
                for ch in self._channels_cache:
                    streams_list = ch.get('streams')
                    if isinstance(streams_list, list):
                        ch['streams'] = [sid for sid in streams_list if sid not in deleted_stream_ids]
                # Rebuild id→channel index to reflect updated stream lists
                self._channels_by_id = {
                    ch.get('id'): ch
                    for ch in self._channels_cache
                    if ch.get('id') is not None
                }


# Global singleton instance
_udi_manager: Optional[UDIManager] = None
_udi_lock = threading.Lock()


def get_udi_manager() -> UDIManager:
    """Get the global UDI Manager singleton instance.
    
    Returns:
        The UDI Manager instance
    """
    global _udi_manager
    with _udi_lock:
        if _udi_manager is None:
            _udi_manager = UDIManager()
        return _udi_manager
