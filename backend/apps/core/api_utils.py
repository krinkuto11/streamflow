"""
API utilities for interacting with the Dispatcharr API.

This module provides authentication, request handling, and helper functions
for communicating with the Dispatcharr API endpoints.

Data access is handled through the Universal Data Index (UDI) system,
which serves as a single source of truth for all Dispatcharr data.
Write operations (PATCH, POST, DELETE) still use direct API calls.
"""

import os
import json
import threading
import time
from typing import Dict, List, Optional, Any, Tuple, Callable
import requests
from apps.core import http_transport
from apps.core.dispatcharr_gate import DispatcharrPaused
from apps.core.retry_after import retry_after_seconds
from apps.core.operation_timing import STREAM_OPERATION_TIMINGS
from pathlib import Path
from dotenv import load_dotenv, set_key

from apps.core.logging_config import (
    setup_logging, log_function_call, log_function_return,
    log_exception, log_api_request, log_api_response
)

# Import UDI Manager for data access
from apps.udi import get_udi_manager

# Auth primitives — all live in apps.core.auth to break the circular import
# (api_utils → apps.udi → manager → fetcher).  Import everything from there;
# do not define local copies.
from apps.core.auth import (
    _get_base_url,
    _get_auth_headers,
    _refresh_token,
    _validate_token,
    _clear_token_validation_cache,
    _token_validation_cache,
    _token_refresh_lock,
    TOKEN_VALIDATION_TTL,
    _login,
    env_path,
)

logger = setup_logging(__name__)
CONTROL_PLANE_TIMINGS = STREAM_OPERATION_TIMINGS

_stream_stats_update_lock = threading.RLock()
_channel_assignment_locks_guard = threading.Lock()
_channel_assignment_locks: Dict[int, Any] = {}
_BITRATE_INCOMPLETE_REASONS = {
    'missing_bitrate',
    'missing_bitrate_after_recheck',
}

if env_path.exists():
    load_dotenv(dotenv_path=env_path)


def login() -> bool:
    """Public alias for _login() with structured logging wrappers."""
    log_function_call(logger, "login")
    result = _login()
    log_function_return(logger, "login", result)
    return result

def fetch_data_from_url(url: str) -> Optional[Any]:
    """
    Fetch data from a given URL with authentication and retry logic.
    
    Makes an authenticated GET request to the specified URL. If the
    request fails with a 401 error, automatically refreshes the token
    and retries once.
    
    Parameters:
        url (str): The URL to fetch data from.
        
    Returns:
        Optional[Any]: JSON response data if successful, None otherwise.
    """
    log_function_call(logger, "fetch_data_from_url", url=url[:80] if len(url) > 80 else url)
    start_time = time.monotonic()
    
    try:
        log_api_request(logger, "GET", url)
        resp = http_transport.get(url, headers=_get_auth_headers(), timeout=30)
        elapsed = time.monotonic() - start_time
        log_api_response(logger, "GET", url, resp.status_code, elapsed)
        
        resp.raise_for_status()
        data = resp.json()
        
        # Log summary of response data
        if isinstance(data, dict):
            logger.debug(f"Response contains dict with {len(data)} keys")
        elif isinstance(data, list):
            logger.debug(f"Response contains list with {len(data)} items")
        
        log_function_return(logger, "fetch_data_from_url", f"<data: {type(data).__name__}>", elapsed)
        return data
    except requests.exceptions.HTTPError as e:
        if e.response.status_code == 401:
            logger.debug("Got 401 response, attempting token refresh")
            if _refresh_token():
                logger.info("Retrying request with new token...")
                retry_start = time.monotonic()
                log_api_request(logger, "GET", url)
                resp = http_transport.get(url, headers=_get_auth_headers(), timeout=30)
                retry_elapsed = time.monotonic() - retry_start
                log_api_response(logger, "GET", url, resp.status_code, retry_elapsed)
                
                resp.raise_for_status()
                data = resp.json()
                total_elapsed = time.monotonic() - start_time
                log_function_return(logger, "fetch_data_from_url", f"<data: {type(data).__name__}>", total_elapsed)
                return data
            else:
                logger.error("Token refresh failed")
                return None
        else:
            log_exception(logger, e, f"fetch_data_from_url ({url})")
            return None
    except DispatcharrPaused:
        return None
    except requests.exceptions.RequestException as e:
        log_exception(logger, e, f"fetch_data_from_url ({url})")
        return None

def _wait_before_retry(exc, status, attempt):
    delay = retry_after_seconds(exc.response) if status in {429, 503} else None
    if delay is not None and delay > 60:
        # The shared gate retains the actual deadline. Release this worker.
        raise exc
    time.sleep(delay if delay is not None else min(8.0, 2.0 ** (attempt + 1)))


def patch_request(url: str, payload: Dict[str, Any], max_retries: int = 2) -> requests.Response:
    """Write an absolute-field PATCH with bounded auth/transient retries."""
    max_retries = max(0, int(max_retries))
    for attempt in range(max_retries + 1):
        try:
            with CONTROL_PLANE_TIMINGS.measure("dispatcharr_write"):
                response = http_transport.patch(url, json=payload, headers=_get_auth_headers(), timeout=30)
            if response.status_code == 401 and attempt == 0 and _refresh_token():
                with CONTROL_PLANE_TIMINGS.measure("dispatcharr_write"):
                    response = http_transport.patch(url, json=payload, headers=_get_auth_headers(), timeout=30)
            response.raise_for_status()
            return response
        except DispatcharrPaused:
            raise
        except requests.exceptions.RequestException as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if (status is not None and status < 500 and status != 429) or attempt >= max_retries:
                raise
            _wait_before_retry(exc, status, attempt)
    raise RuntimeError("PATCH retry loop did not return a response")


class UncertainPostResult(requests.exceptions.RequestException):
    """A control-plane POST may have succeeded; repeating it is unsafe."""


def post_request(
    url: str, payload: Dict[str, Any], max_retries: int = 2, *,
    retry_safe: bool = False,
    reconcile: Optional[Callable[[], Optional[requests.Response]]] = None,
) -> requests.Response:
    """POST with operation-aware retries and optional read-only reconciliation.

    Authentication rejection and connection establishment failures can be
    retried. A read timeout, connection loss, or server error after admission
    is ambiguous for creation/start operations and must not replay the POST.
    Set retry_safe only for an explicitly idempotent operation.
    """
    max_retries = max(0, int(max_retries))
    for attempt in range(max_retries + 1):
        try:
            with CONTROL_PLANE_TIMINGS.measure("dispatcharr_write"):
                response = http_transport.post(url, json=payload, headers=_get_auth_headers(), timeout=30)
            if response.status_code == 401 and attempt == 0 and _refresh_token():
                # The unauthorized request was rejected, not accepted.
                with CONTROL_PLANE_TIMINGS.measure("dispatcharr_write"):
                    response = http_transport.post(url, json=payload, headers=_get_auth_headers(), timeout=30)
            response.raise_for_status()
            return response
        except DispatcharrPaused:
            raise
        except requests.exceptions.RequestException as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            transient = status is None or status >= 500 or status == 429
            not_admitted = isinstance(exc, requests.exceptions.ConnectTimeout) or status == 429
            if transient and not not_admitted and not retry_safe:
                if reconcile is not None:
                    try:
                        reconciled = reconcile()
                    except Exception:
                        reconciled = None
                    if reconciled is not None:
                        return reconciled
                raise UncertainPostResult(
                    "POST outcome is unknown; automatic replay was suppressed",
                    response=getattr(exc, "response", None),
                ) from exc
            if not transient or attempt >= max_retries:
                raise
            _wait_before_retry(exc, status, attempt)
    raise RuntimeError("POST retry loop did not return a response")

def fetch_channel_streams(channel_id: int) -> Optional[List[Dict[str, Any]]]:
    """
    Fetch streams for a given channel ID from the UDI cache.
    
    Parameters:
        channel_id (int): The ID of the channel.
        
    Returns:
        Optional[List[Dict[str, Any]]]: List of stream objects or None.
    """
    udi = get_udi_manager()
    streams = udi.get_channel_streams(channel_id)
    if streams:
        return streams
    # Return empty list if channel exists but has no streams
    channel = udi.get_channel_by_id(channel_id)
    if channel is not None:
        return []
    return None


def _dedupe_stream_ids(stream_ids: List[int]) -> List[int]:
    """Return stream IDs once, preserving their first-seen order."""
    deduped: List[int] = []
    seen = set()
    for stream_id in stream_ids:
        if stream_id in seen:
            continue
        seen.add(stream_id)
        deduped.append(stream_id)
    return deduped


def get_channel_assignment_lock(channel_id: int) -> threading.RLock:
    """Serialize StreamFlow assignment writers for one Dispatcharr channel."""
    channel_id = int(channel_id)
    with _channel_assignment_locks_guard:
        lock = _channel_assignment_locks.get(channel_id)
        if lock is None:
            lock = threading.RLock()
            _channel_assignment_locks[channel_id] = lock
        return lock


def _fetch_authoritative_channel_stream_ids(
    channel_id: int, *, expected_channel_uuid: Optional[str] = None, refresh_cache: bool = True,
) -> Optional[List[int]]:
    """Read the full ordered assignment directly from Dispatcharr, including UDI misses."""
    url = f"{_get_base_url()}/api/channels/channels/{channel_id}/"
    channel = fetch_data_from_url(url)
    if not isinstance(channel, dict) or not isinstance(channel.get('streams'), list):
        logger.error("Could not read authoritative assignment for channel %s", channel_id)
        return None
    if expected_channel_uuid is not None:
        # A reorder must not write or cache a different channel or silently
        # coerce malformed Dispatcharr IDs (e.g. True or 1.5) into integers.
        if (
            channel.get("uuid") != expected_channel_uuid
            or channel.get("id") != channel_id
            or any(type(sid) is not int or sid <= 0 for sid in (channel["id"], *channel["streams"]))
            or len(set(channel["streams"])) != len(channel["streams"])
        ):
            logger.warning("Unexpected channel identity or assignment for channel %s", channel_id)
            return None
    try:
        stream_ids = [int(stream_id) for stream_id in channel['streams']]
    except (TypeError, ValueError):
        logger.error("Invalid authoritative assignment for channel %s", channel_id)
        return None
    if not refresh_cache:
        return stream_ids
    try:
        cached_channel = dict(channel)
        cached_channel['streams'] = stream_ids
        get_udi_manager().update_channel(channel_id, cached_channel)
    except Exception as exc:
        logger.warning("Could not refresh channel %s in UDI after read: %s", channel_id, exc)
    return stream_ids


def _verify_channel_assignment_after_patch(
    channel_id: int, expected_ids: List[int], *, expected_channel_uuid: Optional[str] = None,
) -> bool:
    """Confirm that Dispatcharr applied the exact ordered list before reporting success."""
    actual_ids = None
    for attempt in range(2):
        if attempt:
            time.sleep(0.2)
        if expected_channel_uuid is None:
            actual_ids = _fetch_authoritative_channel_stream_ids(channel_id)
        else:
            actual_ids = _fetch_authoritative_channel_stream_ids(
                channel_id, expected_channel_uuid=expected_channel_uuid,
            )
        if actual_ids == expected_ids:
            return True
    logger.error(
        "Channel %s assignment readback differs after PATCH: expected %s, found %s",
        channel_id, expected_ids[:10],
        actual_ids[:10] if actual_ids is not None else None,
    )
    return False


def _verify_missing_stream_ids(
    requested_ids: List[int], cached_valid_ids: set, channel_id: int
) -> Optional[set]:
    """Verify cache misses against Dispatcharr before a channel write.

    A stale UDI stream cache must never silently turn an assignment into a
    removal. The IDs endpoint is consulted only when a requested ID is absent
    from the cache, so normal writes do not add an extra API request.
    """
    cached_valid_ids = set(cached_valid_ids)
    if all(stream_id in cached_valid_ids for stream_id in requested_ids):
        return cached_valid_ids

    url = f"{_get_base_url()}/api/channels/streams/ids/"
    try:
        authoritative_ids = fetch_data_from_url(url)
    except Exception as exc:
        logger.error("Could not verify stream IDs for channel %s: %s", channel_id, exc)
        return None
    if not isinstance(authoritative_ids, list) or not authoritative_ids:
        logger.error(
            "Cannot verify missing stream IDs for channel %s; refusing channel write",
            channel_id,
        )
        return None
    try:
        verified_ids = {int(stream_id) for stream_id in authoritative_ids}
    except (TypeError, ValueError):
        logger.error("Invalid Dispatcharr stream ID response for channel %s", channel_id)
        return None
    return verified_ids


def move_channel_stream_to_end(
    channel_id: int,
    stream_id: int,
    *,
    expected_channel_uuid: str,
    expected_stream_ids: List[int],
    before_write: Optional[Callable[[], bool]] = None,
) -> bool:
    """Move one stream to the end of a channel without changing membership.

    Compare the order from switch time with a fresh Dispatcharr read. Skip
    changes made during verification instead of undoing another writer's work.
    Dispatcharr has no conditional write, so an external edit in the remaining
    interval between this read and the PATCH can still race the reorder.
    """
    if not expected_channel_uuid or any(type(sid) is not int or sid <= 0 for sid in (channel_id, stream_id)):
        return False
    with get_channel_assignment_lock(channel_id):
        url = f"{_get_base_url()}/api/channels/channels/{channel_id}/"
        current = _fetch_authoritative_channel_stream_ids(
            channel_id, expected_channel_uuid=expected_channel_uuid, refresh_cache=False,
        )
        if current is None or current != expected_stream_ids:
            return False
        if len(current) < 2 or stream_id not in current or current[-1] == stream_id:
            return False
        desired = [sid for sid in current if sid != stream_id] + [stream_id]
        # Exactly one PATCH attempt: no auth replay or transient retry, so the
        # before_write check always immediately precedes the only write.
        try:
            headers = _get_auth_headers()
            if before_write is not None and not before_write():
                return False
            with CONTROL_PLANE_TIMINGS.measure("dispatcharr_write"):
                response = http_transport.patch(
                    url,
                    json={"streams": desired},
                    headers=headers,
                    allow_redirects=False,
                    timeout=30,
                )
        except Exception as exc:
            logger.warning("Could not reorder channel %s: %s", channel_id, exc)
            return False
        if response is None or response.status_code not in (200, 204):
            logger.warning(
                "Could not reorder channel %s: status %s",
                channel_id,
                getattr(response, "status_code", None),
            )
            return False
        return _verify_channel_assignment_after_patch(
            channel_id, desired, expected_channel_uuid=expected_channel_uuid,
        )


def update_channel_streams(
    channel_id: int, stream_ids: List[int], valid_stream_ids: Optional[set] = None,
    allow_dead_streams: bool = False,
    protected_stream_ids: Optional[set] = None,
    expected_current_stream_ids: Optional[List[int]] = None,
    assignment_counts: Optional[Dict[str, int]] = None,
) -> bool:
    """Optionally report the confirmed assignment size without another read."""
    if assignment_counts is not None:
        assignment_counts.pop("retained_streams_count", None)
    with get_channel_assignment_lock(channel_id):
        return _update_channel_streams_locked(
            channel_id,
            stream_ids,
            valid_stream_ids=valid_stream_ids,
            allow_dead_streams=allow_dead_streams,
            protected_stream_ids=protected_stream_ids,
            expected_current_stream_ids=expected_current_stream_ids,
            assignment_counts=assignment_counts,
        )


def _update_channel_streams_locked(
    channel_id: int, stream_ids: List[int], valid_stream_ids: Optional[set] = None,
    allow_dead_streams: bool = False,
    protected_stream_ids: Optional[set] = None,
    expected_current_stream_ids: Optional[List[int]] = None,
    assignment_counts: Optional[Dict[str, int]] = None,
) -> bool:
    """
    Update the streams for a given channel ID.
    
    Filters out stream IDs that no longer exist in Dispatcharr and dead streams
    to prevent adding dead/removed streams back to channels.
    
    Parameters:
        channel_id (int): The ID of the channel to update.
        stream_ids (List[int]): List of stream IDs to assign.
        valid_stream_ids (Optional[set]): Set of valid stream IDs. If None,
            will fetch from API. Pass this to avoid redundant API calls when
            updating multiple channels.
        allow_dead_streams (bool): If True, allows dead streams (used during
            global checks to give dead streams a second chance). Default False.
        protected_stream_ids (Optional[set]): Stream IDs that must survive the
            dead-stream filter because an active viewer is currently using them.
        expected_current_stream_ids (Optional[List[int]]): When supplied, refuse
            to overwrite a channel whose authoritative assignment changed after
            the caller calculated its desired full list.
        assignment_counts: Optional output for the final count after filtering.
        
    Returns:
        bool: True if update successful, False otherwise.
        
    Raises:
        Exception: If the API request fails.
    """
    def confirmed(ids, *, unchanged=False):
        if not unchanged and not _verify_channel_assignment_after_patch(channel_id, ids):
            return False
        if assignment_counts is not None:
            assignment_counts["retained_streams_count"] = len(ids)
        return True

    # Filter out stream IDs that no longer exist in Dispatcharr
    if valid_stream_ids is None:
        valid_stream_ids = get_valid_stream_ids()

    if stream_ids:
        valid_stream_ids = _verify_missing_stream_ids(stream_ids, valid_stream_ids, channel_id)
        if valid_stream_ids is None:
            return False
    
    original_count = len(stream_ids)
    valid_filtered_stream_ids = [sid for sid in stream_ids if sid in valid_stream_ids]
    filtered_stream_ids = _dedupe_stream_ids(valid_filtered_stream_ids)
    
    non_existent_count = original_count - len(valid_filtered_stream_ids)
    if non_existent_count > 0:
        logger.warning(
            f"Filtered out {non_existent_count} non-existent stream(s) for channel {channel_id}"
        )
    duplicate_count = len(valid_filtered_stream_ids) - len(filtered_stream_ids)
    if duplicate_count > 0:
        logger.warning(
            f"Filtered out {duplicate_count} duplicate stream assignment(s) for channel {channel_id}"
        )
    
    protected_stream_ids = set(protected_stream_ids or set())

    # Filter out dead streams unless allow_dead_streams is True (e.g., during global checks)
    if not allow_dead_streams:
        if protected_stream_ids:
            filter_candidates = [sid for sid in filtered_stream_ids if sid not in protected_stream_ids]
            filtered_candidates, dead_count = filter_dead_streams(filter_candidates)
            filtered_candidate_set = set(filtered_candidates)
            filtered_stream_ids = [
                sid
                for sid in filtered_stream_ids
                if sid in protected_stream_ids or sid in filtered_candidate_set
            ]
        else:
            filtered_stream_ids, dead_count = filter_dead_streams(filtered_stream_ids)
        if dead_count > 0:
            logger.warning(
                f"Filtered out {dead_count} dead stream(s) for channel {channel_id}"
            )
    
    url = f"{_get_base_url()}/api/channels/channels/{channel_id}/"
    data = {"streams": filtered_stream_ids}

    if expected_current_stream_ids is not None:
        current_stream_ids = _fetch_authoritative_channel_stream_ids(channel_id)
        if current_stream_ids is None:
            return False
        try:
            expected_ids = [int(stream_id) for stream_id in expected_current_stream_ids]
        except (TypeError, ValueError):
            logger.error("Invalid expected assignment for channel %s", channel_id)
            return False
        if current_stream_ids != expected_ids:
            logger.warning(
                "Channel %s assignment changed before write: expected %s, found %s; refusing stale PATCH",
                channel_id, expected_ids[:10], current_stream_ids[:10],
            )
            return False
        if current_stream_ids == filtered_stream_ids:
            return confirmed(current_stream_ids, unchanged=True)
    
    try:
        response = patch_request(url, data)
        if response and response.status_code in [200, 204]:
            logger.debug(
                f"Successfully updated channel {channel_id} with "
                f"{len(filtered_stream_ids)} streams"
            )

            return confirmed(filtered_stream_ids)
        else:
            status = response.status_code if response else 'None'
            logger.warning(
                f"Unexpected response for channel {channel_id}: "
                f"{status}"
            )
            return False
    except requests.exceptions.HTTPError as e:
        # Handle "Invalid pk" errors by refreshing UDI and retrying with validated IDs
        if e.response.status_code == 400 and 'Invalid pk' in str(e.response.text):
            logger.warning(
                f"Stream ID validation failed for channel {channel_id}. "
                f"Refreshing UDI and retrying with valid IDs only..."
            )
            try:
                # Refresh streams in UDI to get latest data
                udi = get_udi_manager()
                udi.refresh_streams()
                
                # Re-validate stream IDs with fresh data
                current_valid_ids = udi.get_valid_stream_ids()
                revalidated_stream_ids = _dedupe_stream_ids(
                    [sid for sid in filtered_stream_ids if sid in current_valid_ids]
                )
                
                invalid_count = len(filtered_stream_ids) - len(revalidated_stream_ids)
                if invalid_count > 0:
                    logger.info(
                        f"Filtered out {invalid_count} invalid stream ID(s) after UDI refresh "
                        f"for channel {channel_id}"
                    )
                
                # Retry with validated IDs
                if revalidated_stream_ids:
                    if expected_current_stream_ids is not None:
                        current_stream_ids = _fetch_authoritative_channel_stream_ids(channel_id)
                        if current_stream_ids != expected_ids:
                            logger.warning(
                                "Channel %s changed before assignment retry; refusing stale PATCH",
                                channel_id,
                            )
                            return False
                    retry_data = {"streams": revalidated_stream_ids}
                    retry_response = patch_request(url, retry_data)
                    if retry_response and retry_response.status_code in [200, 204]:
                        logger.info(
                            f"✓ Successfully updated channel {channel_id} with "
                            f"{len(revalidated_stream_ids)} validated streams (after retry)"
                        )
                        return confirmed(revalidated_stream_ids)
                else:
                    logger.warning(
                        f"No valid streams remaining for channel {channel_id} after UDI refresh"
                    )
                    return False
            except Exception as retry_error:
                logger.error(
                    f"Retry failed for channel {channel_id} after UDI refresh: {retry_error}"
                )
                raise
        else:
            logger.error(
                f"Failed to update channel {channel_id} streams: {e}"
            )
            raise
    except Exception as e:
        logger.error(
            f"Failed to update channel {channel_id} streams: {e}"
        )
        raise

def change_channel_stream(channel_id: Any, stream_id: Optional[int] = None, url: Optional[str] = None) -> bool:
    """
    Force change the currently playing stream for a channel in Dispatcharr.
    
    Parameters:
        channel_id: The numeric ID or UUID of the channel.
        stream_id (Optional[int]): The ID of the stream to change to.
        url (Optional[str]): The URL of the stream to change to.
        
    Returns:
        bool: True if the stream was successfully changed, False otherwise.
    """
    if not stream_id and not url:
        logger.error(f"Cannot change stream for channel {channel_id}: neither stream_id nor url provided")
        return False
        
    endpoint = f"{_get_base_url()}/proxy/ts/change_stream/{channel_id}"
    payload = {}
    if stream_id:
        payload["stream_id"] = stream_id
    if url:
        payload["url"] = url
        
    try:
        response = post_request(endpoint, payload)
        if response and response.status_code == 200:
            logger.info(f"Successfully forced stream change for channel {channel_id} (Target Stream ID: {stream_id})")
            return True
        else:
            status = response.status_code if response else 'None'
            logger.warning(f"Failed to force stream change for channel {channel_id}. Status: {status}")
            return False
    except Exception as e:
        logger.error(f"Error calling change_stream API for channel {channel_id}: {e}")
        return False

def refresh_m3u_playlists(
    account_id: Optional[int] = None
) -> requests.Response:
    """
    Trigger refresh of M3U playlists.
    
    If account_id is None, refreshes all M3U playlists. Otherwise,
    refreshes only the specified account.
    
    Parameters:
        account_id (Optional[int]): The account ID to refresh,
            or None for all accounts.
            
    Returns:
        requests.Response: The response object from the request.
        
    Raises:
        Exception: If the API request fails.
    """
    try:
        base_url = _get_base_url().rstrip('/')
        guard = get_m3u_refresh_guard(base_url)

        def start_account(target_id):
            response = guard.start(target_id, lambda: post_request(
                f'{base_url}/api/m3u/refresh/{target_id}/', {},
            ))
            logger.info("M3U refresh request accepted by Dispatcharr")
            return response

        if account_id is None:
            # Split bulk starts so a pending individual operation cannot be
            # bypassed by the refresh-all endpoint (or vice versa).
            accounts = fetch_data_from_url(f'{base_url}/api/m3u/accounts/')
            if not isinstance(accounts, list) or not accounts:
                raise requests.exceptions.RequestException('Could not verify M3U accounts; bulk refresh was not sent')
            responses, failed = [], []
            for account in accounts:
                if not account.get('is_active', True) or str(account.get('name', '')).lower() == 'custom':
                    continue
                try:
                    responses.append(start_account(int(account['id'])))
                except requests.exceptions.RequestException:
                    failed.append(account['id'])
            if failed:
                raise requests.exceptions.RequestException(
                    f'M3U refresh could not start for account IDs {failed}; other eligible accounts were processed'
                )
            if not responses:
                raise requests.exceptions.RequestException('No eligible accounts for bulk refresh')
            return responses[-1]
        account_id = int(account_id)
        return start_account(account_id)
    except Exception as e:
        logger.error(f"Failed to refresh M3U playlists: {e}")
        raise


def get_m3u_refresh_guard(base_url: Optional[str] = None):
    from apps.core.m3u_refresh_guard import M3URefreshGuard

    base_url = (base_url if base_url is not None else _get_base_url()).rstrip('/')
    return M3URefreshGuard(base_url, lambda account_id: fetch_data_from_url(
        f'{base_url}/api/m3u/accounts/{account_id}/',
    ))


def get_m3u_accounts() -> Optional[List[Dict[str, Any]]]:
    """
    Fetch all M3U accounts from the UDI cache.
    
    Returns:
        Optional[List[Dict[str, Any]]]: List of M3U account objects
            or None if not available.
    """
    logger.debug("get_m3u_accounts() called - fetching from UDI cache")
    udi = get_udi_manager()
    accounts = udi.get_m3u_accounts()
    return accounts

def get_streams(log_result: bool = True) -> List[Dict[str, Any]]:
    """
    Fetch all available streams from the UDI cache.
    
    Parameters:
        log_result (bool): Whether to log the number of fetched streams.
            Default is True. Set to False to avoid duplicate log entries.
    
    Returns:
        List[Dict[str, Any]]: List of all stream objects.
    """
    udi = get_udi_manager()
    streams = udi.get_streams(log_result=log_result)
    return streams


def get_valid_stream_ids() -> set:
    """
    Get a set of all valid stream IDs from the UDI cache.
    
    This is used to filter out stream IDs that no longer exist (e.g., removed
    from M3U playlists) before updating channels.
    
    Returns:
        set: Set of valid stream IDs.
    """
    udi = get_udi_manager()
    return udi.get_valid_stream_ids()


def get_dead_stream_urls() -> set:
    """
    Get a set of URLs for streams marked as dead in the DeadStreamsTracker.
    
    This is used to filter out dead streams before updating channels, except
    during global checks where dead streams are given a second chance.
    
    Returns:
        set: Set of dead stream URLs.
    """
    try:
        from apps.stream.dead_streams_tracker import DeadStreamsTracker
        tracker = DeadStreamsTracker()
        dead_streams = tracker.get_dead_streams()
        return set(dead_streams.keys())
    except Exception as e:
        logger.warning(f"Could not load dead streams tracker: {e}")
        # Return empty set if tracker not available
        return set()


def filter_dead_streams(stream_ids: List[int], stream_id_to_url: Optional[Dict[int, str]] = None, only_offline: bool = True) -> Tuple[List[int], int]:
    """
    Filter out dead streams from a list of stream IDs.
    
    By default (only_offline=True), this function only removes streams that are 
    marked as 'offline' (truly dead). If only_offline=False, it removes ALL 
    dead streams regardless of reason.
    
    Parameters:
        stream_ids: List of stream IDs to filter
        stream_id_to_url: Optional mapping of stream IDs to URLs.
        only_offline: If True (default), only filters out truly offline streams.
                      If False, filters out all streams in the dead tracker.
    
    Returns:
        Tuple of (filtered_stream_ids, count_filtered)
    """
    if not stream_ids:
        return stream_ids, 0
    
    # Get stream ID to URL mapping if not provided
    if stream_id_to_url is None:
        all_streams = get_streams(log_result=False)
        stream_id_to_url = {s['id']: s.get('url') for s in all_streams if isinstance(s, dict) and 'id' in s}
    
    # Get tracker
    try:
        from apps.stream.dead_streams_tracker import DeadStreamsTracker
        tracker = DeadStreamsTracker()
    except Exception as e:
        raise RuntimeError("Dead stream tracker unavailable; refusing channel write") from e

    # The previous per-stream calls performed one SQL query for each URL; the
    # offline branch even reloaded the entire dead-stream table each time.
    # Keep the snapshot local to this write so changes made by subsequent
    # checks/revival operations are visible to the next call.
    try:
        dead_reasons = tracker.get_dead_stream_reasons(
            {stream_id_to_url.get(sid) for sid in stream_ids if stream_id_to_url.get(sid)}
        )
    except Exception as e:
        raise RuntimeError("Dead stream snapshot unavailable; refusing channel write") from e
    if not isinstance(dead_reasons, dict):
        raise RuntimeError("Invalid dead stream snapshot; refusing channel write")
    
    filtered_stream_ids = []
    count_filtered = 0
    
    for sid in stream_ids:
        url = stream_id_to_url.get(sid)
        if url is None:
            # Keep for safety, will be filtered by existence check elsewhere
            filtered_stream_ids.append(sid)
            continue
            
        is_dead = dead_reasons.get(url) == 'offline' if only_offline else url in dead_reasons
            
        if is_dead:
            count_filtered += 1
        else:
            filtered_stream_ids.append(sid)
            
    return filtered_stream_ids, count_filtered

def has_custom_streams() -> bool:
    """
    Check if any custom streams exist in the UDI cache.
    
    Returns:
        bool: True if at least one custom stream exists, False otherwise.
    """
    udi = get_udi_manager()
    return udi.has_custom_streams()

def create_channel_from_stream(
    stream_id: int,
    channel_number: Optional[int] = None,
    name: Optional[str] = None,
    channel_group_id: Optional[int] = None
) -> requests.Response:
    """
    Create a new channel from an existing stream.
    
    Parameters:
        stream_id (int): The ID of the stream to create channel from.
        channel_number (Optional[int]): The channel number to assign.
        name (Optional[str]): The name for the new channel.
        channel_group_id (Optional[int]): The channel group ID.
        
    Returns:
        requests.Response: The response object from the request.
    """
    url = f"{_get_base_url()}/api/channels/channels/from-stream/"
    data: Dict[str, Any] = {"stream_id": stream_id}
    
    if channel_number is not None:
        data["channel_number"] = channel_number
    if name:
        data["name"] = name
    if channel_group_id:
        data["channel_group_id"] = channel_group_id
    
    fetcher = get_udi_manager().fetcher
    baseline = fetcher.fetch_channel_ids()

    def reconcile_created_channel():
        if baseline is None:
            return None
        current = fetcher.fetch_channel_ids()
        if current is None:
            return None
        candidates = []
        for candidate_id in current - baseline:
            channel = fetcher.fetch_channel_by_id(candidate_id)
            if not channel or int(stream_id) not in {int(sid) for sid in channel.get('streams') or []}:
                continue
            if name and channel.get('name') != name:
                continue
            if channel_number is not None and str(channel.get('channel_number')) != str(channel_number):
                continue
            if channel_group_id and str(channel.get('channel_group_id')) != str(channel_group_id):
                continue
            candidates.append(channel)
        if len(candidates) != 1:
            return None
        response = requests.Response()
        response.status_code = 201
        response.headers['Content-Type'] = 'application/json'
        response._content = json.dumps(candidates[0]).encode('utf-8')
        response.url = url
        return response

    return post_request(url, data, reconcile=reconcile_created_channel)

def add_streams_to_channel(
    channel_id: int, stream_ids: List[int], valid_stream_ids: Optional[set] = None,
    allow_dead_streams: bool = False, *, preserve_custom_streams: bool = False,
) -> int:
    with get_channel_assignment_lock(channel_id):
        return _add_streams_to_channel_locked(
            channel_id, stream_ids, valid_stream_ids, allow_dead_streams,
            preserve_custom_streams=preserve_custom_streams,
        )


def _add_streams_to_channel_locked(
    channel_id: int, stream_ids: List[int], valid_stream_ids: Optional[set] = None,
    allow_dead_streams: bool = False, *, preserve_custom_streams: bool = False,
) -> int:
    """
    Add new streams to an existing channel.
    
    Fetches the current streams for the channel, adds new streams
    while avoiding duplicates, and updates the channel. Filters out
    stream IDs that no longer exist in Dispatcharr and dead streams.
    
    Parameters:
        channel_id (int): The ID of the channel to update.
        stream_ids (List[int]): List of stream IDs to add.
        valid_stream_ids (Optional[set]): Set of valid stream IDs. If None,
            will fetch from API. Pass this to avoid redundant API calls when
            updating multiple channels.
        allow_dead_streams (bool): If True, allows dead streams (used during
            global checks to give dead streams a second chance). Default False.
        
    Returns:
        int: Number of new streams actually added.
        
    Raises:
        ValueError: If current streams cannot be fetched.
    """
    # A UDI snapshot can lag behind a manual edit or another StreamFlow writer.
    # Read the complete assignment inside the channel lock before appending.
    current_stream_ids = _fetch_authoritative_channel_stream_ids(channel_id)
    if current_stream_ids is None:
        raise ValueError(
            f"Could not fetch current assignment for channel "
            f"{channel_id}"
        )
    current_stream_ids = _dedupe_stream_ids(current_stream_ids)
    
    # Filter out stream IDs that no longer exist in Dispatcharr
    if valid_stream_ids is None:
        valid_stream_ids = get_valid_stream_ids()
    if stream_ids or current_stream_ids:
        valid_stream_ids = _verify_missing_stream_ids(
            current_stream_ids + stream_ids, valid_stream_ids, channel_id
        )
        if valid_stream_ids is None:
            raise RuntimeError(
                f"Could not verify stream IDs for channel {channel_id} before assignment"
            )
    
    current_stream_id_set = set(current_stream_ids)
    valid_new_stream_ids = _dedupe_stream_ids([
        sid for sid in stream_ids
        if sid in valid_stream_ids and sid not in current_stream_id_set
    ])
    
    # Log if any stream IDs were filtered out as non-existent
    non_existent_count = len([sid for sid in stream_ids if sid not in valid_stream_ids])
    if non_existent_count > 0:
        logger.warning(
            f"Filtered out {non_existent_count} non-existent stream(s) "
            f"before adding to channel {channel_id}"
        )
    
    # Filter out dead streams unless allow_dead_streams is True
    if not allow_dead_streams and valid_new_stream_ids:
        valid_new_stream_ids, dead_count = filter_dead_streams(valid_new_stream_ids)
        if dead_count > 0:
            logger.warning(
                f"Filtered out {dead_count} dead stream(s) "
                f"before adding to channel {channel_id}"
            )
    
    if valid_new_stream_ids:
        custom_ids = []
        if preserve_custom_streams:
            udi = get_udi_manager()
            for stream_id in current_stream_ids:
                if stream_id not in valid_stream_ids:
                    continue
                stream = udi.get_stream_by_id(stream_id)
                if stream is None:
                    raise RuntimeError(f"Cannot verify custom status for stream {stream_id}")
                if stream.get('is_custom'):
                    custom_ids.append(stream_id)

        protected_ids = set(custom_ids)
        updated_streams = [sid for sid in current_stream_ids if sid not in protected_ids]
        updated_streams.extend(valid_new_stream_ids)
        updated_streams.extend(custom_ids)
        if not update_channel_streams(
            channel_id, updated_streams, valid_stream_ids, allow_dead_streams,
            expected_current_stream_ids=current_stream_ids,
            **({"protected_stream_ids": protected_ids} if protected_ids else {}),
        ):
            raise RuntimeError(f"Dispatcharr rejected stream assignment for channel {channel_id}")
        logger.info(
            f"Added {len(valid_new_stream_ids)} new streams to channel "
            f"{channel_id}"
        )
        return len(valid_new_stream_ids)
    else:
        logger.info(
            f"No new streams to add to channel {channel_id}"
        )
        return 0

def _merge_stream_stats_update(
    existing_stats: Dict[str, Any],
    stream_stats: Dict[str, Any],
    *,
    recover_bitrate_state: bool = False,
) -> Dict[str, Any]:
    """Merge stats while conditionally clearing only current bitrate failures."""
    incoming = dict(stream_stats)
    if recover_bitrate_state:
        incomplete_reason = str(
            existing_stats.get('measurement_incomplete_reason') or ''
        ).strip().lower()
        quality_reason = str(
            existing_stats.get('quality_reason_detail')
            or existing_stats.get('quality_reason')
            or ''
        ).strip().lower()
        bitrate_recheck_required = bool(
            existing_stats.get('bitrate_recheck_required')
        )
        bitrate_incomplete = bool(
            incomplete_reason in _BITRATE_INCOMPLETE_REASONS
            or (
                bitrate_recheck_required
                and incomplete_reason in {'', 'none'}
            )
        )
        if bitrate_incomplete:
            incoming.update({
                'measurement_incomplete': False,
                'measurement_incomplete_reason': 'none',
                'measurement_incomplete_context': {},
                'bitrate_recheck_required': False,
                'bitrate_recheck_attempted': False,
                'bitrate_recheck_outcome': 'not_needed',
            })
        if quality_reason in _BITRATE_INCOMPLETE_REASONS:
            incoming.update({
                'quality_reason': 'none',
                'quality_reason_detail': 'none',
                'quality_reason_context': {},
            })
    return {**existing_stats, **incoming}


def batch_update_stream_stats(stream_stats_list: List[Dict[str, Any]], batch_size: int = 10) -> Tuple[int, int]:
    """
    Write stream stats in bounded chunks through the existing per-stream API.
    
    This function updates multiple stream stats in batches to optimize performance
    during large-scale stream checking operations. Instead of making one API call
    per stream, it groups updates to reduce network overhead.
    
    Parameters:
        stream_stats_list (List[Dict[str, Any]]): List of dicts with keys:
            - stream_id: int
            - stream_stats: dict with resolution, source_fps, video_codec, audio_codec, ffmpeg_output_bitrate
        batch_size (int): Number of streams to update per batch (default: 10)
        
    Returns:
        Tuple[int, int]: (successful_updates, failed_updates)
        
    Example:
        >>> stats = [
        ...     {'stream_id': 123, 'stream_stats': {'resolution': '1920x1080', 'source_fps': 30}},
        ...     {'stream_id': 124, 'stream_stats': {'resolution': '1280x720', 'source_fps': 25}}
        ... ]
        >>> success, failed = batch_update_stream_stats(stats, batch_size=10)
    """
    import json
    
    base_url = _get_base_url()
    if not base_url:
        logger.error("DISPATCHARR_BASE_URL not set")
        return 0, len(stream_stats_list)
    
    successful = 0
    failed = 0
    total = len(stream_stats_list)
    
    # Get UDI manager for cache updates
    try:
        udi = get_udi_manager()
        if not udi:
            logger.error("UDI manager not available, cannot perform batch update")
            return 0, total
    except Exception as e:
        logger.error(f"Failed to get UDI manager: {e}")
        return 0, total
    
    # Group sequential writes into chunks; Dispatcharr has no bulk stats endpoint here.
    for i in range(0, total, batch_size):
        batch = stream_stats_list[i:i + batch_size]
        logger.debug(f"Processing batch {i // batch_size + 1}/{(total + batch_size - 1) // batch_size} ({len(batch)} streams)")
        
        for item in batch:
            stream_id = item.get('stream_id')
            stream_stats = item.get('stream_stats', {})
            recover_bitrate_state = bool(item.get('recover_bitrate_state'))
            
            if not stream_id or not stream_stats:
                logger.warning(f"Invalid stream stats item: {item}")
                failed += 1
                continue
            
            # Construct URL for this stream
            stream_url = f"{base_url}/api/channels/streams/{int(stream_id)}/"
            
            lock_acquired = False
            try:
                _stream_stats_update_lock.acquire()
                lock_acquired = True
                # Fetch existing stream data from UDI cache
                existing_stream_data = udi.get_stream_by_id(int(stream_id))
                if not existing_stream_data:
                    logger.warning(f"Stream {stream_id} not found in UDI cache, skipping stats update")
                    failed += 1
                    continue
                
                # Get existing stats or empty dict
                existing_stats = existing_stream_data.get("stream_stats") or {}
                if isinstance(existing_stats, str):
                    try:
                        existing_stats = json.loads(existing_stats)
                    except json.JSONDecodeError:
                        existing_stats = {}
                
                # Re-evaluate conditional bitrate recovery against the final
                # cache snapshot inside the same local write transaction. This
                # prevents an earlier monitoring snapshot from erasing newer
                # visual-probe evidence written by Stream Checker.
                updated_stats = _merge_stream_stats_update(
                    existing_stats,
                    stream_stats,
                    recover_bitrate_state=recover_bitrate_state,
                )
                
                # Send PATCH request
                patch_payload = {"stream_stats": updated_stats}
                response = patch_request(stream_url, patch_payload)
                
                if response and response.status_code in [200, 204]:
                    # Update UDI cache to keep it in sync
                    updated_stream_data = existing_stream_data.copy()
                    updated_stream_data['stream_stats'] = updated_stats
                    udi.update_stream(int(stream_id), updated_stream_data)
                    successful += 1
                    logger.debug(f"Updated stats for stream {stream_id}")
                else:
                    status = response.status_code if response else 'None'
                    logger.warning(f"Failed to update stream {stream_id}: status {status}")
                    failed += 1
                    
            except Exception as e:
                logger.error(f"Error updating stream {stream_id} stats: {e}")
                failed += 1
            finally:
                if lock_acquired:
                    _stream_stats_update_lock.release()
    
    logger.debug(f"Batch stats update complete: {successful} successful, {failed} failed out of {total} total")
    return successful, failed
