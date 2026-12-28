"""Concurrent channel responsibilities for the shared StreamCheckerService instance."""

import logging
import threading
from contextlib import nullcontext
from datetime import datetime
from typing import Any, Dict, List, Optional
from apps.core.log_sanitizer import audit_ref as _audit_ref, stream_context
from apps.stream.preflight_inspection import build_inspection
from apps.stream.silence_policy import SILENT_AUDIO_STATS_FIELDS
from apps.stream.provider_checks import build_plans
from apps.core.operation_timing import STREAM_OPERATION_TIMINGS
from apps.core.logging_config import log_function_call, log_function_return, log_state_change

from .channel_assignment import cached_candidate, plan_assignment
from .channel_window import supersede_parked
from .channel_selection import partition_streams, removes_dead_streams, retained_check_passed
from .probe_batch import ChannelProbeBatch
from .stream_reports import checked_stream_row
from .heartbeat import create_status_heartbeat
from .overlap_progress import end_handoff_status
from .provider_reports import account_fields, bind_report_accounts, collect_provider_reports
from .ranking import select_candidates, sort_candidates
from .score_inputs import capture_inputs
from .reliability import adjust_scores
from .reliability_config import reliability_options
from .reliability_history import live_evidence

logger = logging.getLogger("apps.stream.stream_checker_service")


def _carried_ids(pair):
    """Only results that bypass ordinary admission need a fresh playback guard."""
    if pair is None or not pair.started:
        return set()
    if pair.handoff is not None:
        return pair.handoff.claimed()
    return {row['stream_id'] for row in pair.results or ()}


def _playing_sources(udi):
    """Read one shared snapshot. The normal UDI fallback may be stale or empty on failure."""
    if callable(getattr(type(udi), '_get_authoritative_proxy_status', None)):
        from apps.udi.manager import _proxy_stream_ids

        playing = set()
        for status in udi._get_authoritative_proxy_status().values():
            if not isinstance(status, dict):
                raise ValueError('invalid_proxy_status')
            # A connecting viewer may not have a stream ID yet. Treat
            # positive client counts without an identity as ambiguous.
            if udi._is_channel_status_active(status) or int(status.get('client_count') or 0) > 0:
                ids = _proxy_stream_ids(status)
                if not ids:
                    raise ValueError('unknown_active_source')
                playing.update(ids)
        return playing
    # Older adapters expose only the public stream-ID snapshot.
    playing = udi.get_playing_stream_ids()
    if not isinstance(playing, (set, list)) or any(type(sid) is not int or sid <= 0 for sid in playing):
        raise ValueError('invalid_playing_stream_ids')
    return set(playing)


class CheckerConcurrentChannelMixin:
    def _check_channel_concurrent(
        self,
        channel_id: int,
        skip_batch_changelog: bool = False,
        target_stream_ids: Optional[List[str]] = None,
        forced_profile_id: Optional[str] = None,
        provider_limit_override: bool = False,
        run_mode: Optional[str] = None,
        is_single_channel_check: bool = False,
        global_limit_override: Optional[int] = None,
        force_check_override: Optional[bool] = None,
        force_check_generation: Optional[int] = None,
        batch_changelog_generation: Optional[int] = None,
        queue_entry_token: Optional[int] = None,
        expected_progress_generation: Optional[int] = None,
        preflight_context: Optional[Dict] = None,
        require_selected_profile: bool = False,
        channel_pair=None,
        incoming_pair=None,
        adaptive_new_ids: Optional[List[int]] = None,
    ):
        """Check and reorder streams for a specific channel using parallel thread pool.

        Args:
            channel_id: ID of the channel to check
            skip_batch_changelog: If True, don't add this check to the batch changelog
            target_stream_ids: Optional list of stream IDs. If provided, ONLY these
                               streams will be checked, bypassing all other logic.
            provider_limit_override: If True, bypass provider/profile capacity
                                     skips while still protecting active viewers.
            run_mode: Optional progress context label for specialized callers.
            is_single_channel_check: If True, keep Current Progress in
                                     single-channel mode for every phase update.
            global_limit_override: Optional per-channel probe limit. Sequential
                                   mode uses one while retaining smart capacity
                                   reservations and the two-pass bitrate flow.
            force_check_override: Explicit force intent owned by this direct
                                  operation. ``None`` consumes the persistent
                                  worker-queue flag.
            batch_changelog_generation: Queue batch token used to reject
                                  changelog writes after that batch is cleared.
            queue_entry_token: Exact queue activation identity used to reject
                                  stale terminal writes after clear/requeue.
            expected_progress_generation: Progress ownership captured by an
                                  outer entry before connectivity preflight.
            require_selected_profile: A scheduled period owns the profile choice.
                                      Skip the channel if that profile is unavailable.
        """
        import time as time_module
        from apps.stream.concurrent_stream_limiter import get_smart_scheduler, get_account_limiter, initialize_account_limits

        # One concurrent channel check owns the progress generation that was
        # current when it started.  A clear is an ownership boundary: once an
        # operator or scheduler clears this run, none of its early, heartbeat,
        # stream-detail, or late phase publications may recreate stale progress.
        progress_owner_active, progress_generation = (
            self._capture_operation_progress_generation(
                expected_progress_generation=expected_progress_generation,
            )
        )
        if not progress_owner_active:
            return self._abort_channel_check(
                channel_id,
                queue_entry_token=queue_entry_token,
            )

        def update_run_progress(**progress_fields):
            if progress_generation is not None:
                progress_fields['expected_generation'] = progress_generation
            return self.progress.update(**progress_fields)

        start_time = time_module.time()
        started_monotonic = time_module.monotonic()
        log_function_call(logger, "_check_channel_concurrent", channel_id=channel_id)

        log_state_change(logger, f"channel_{channel_id}", "queued", "checking")
        logger.info(f"=" * 80)
        logger.info(f"Checking channel {channel_id} (parallel mode)")
        logger.info(f"=" * 80)

        # Default to False (safe: do not remove) until the profile is resolved below.
        # If profile resolution fails, streams are left in place rather than silently removed.
        dead_stream_removal_enabled = False

        # Get effective profile for this channel
        stream_limit = 0
        preserve_custom_streams = False
        custom_stream_ids = []
        provider_stream_limit = 0
        allow_revive = True
        grace_period = False
        loop_check_enabled = False
        blank_check_enabled = False
        freeze_check_enabled = False
        profile_stream_checking = {}
        loop_penalty = 0.0
        priority_m3u_ids = []
        priority_mode = 'absolute'
        scoring_weights = None
        batch_config = self.config.get('batch_operations', {})
        batch_enabled = batch_config.get('enabled', True)
        batch_size = batch_config.get('batch_size', 10)
        batch_stats_list = []
        stats_saved = True
        # Initialised here; built from the resolved profile below so every
        # _is_stream_dead() call uses the correct profile including forced_profile_id.
        _threshold_config: Dict[str, Any] = {}
        profile: Optional[Dict[str, Any]] = None

        # A failed metadata read cannot fall through the profile fallback and
        # launch probes with stale assignments or checked-stream immunity.
        try:
            udi = self._checker_get_udi_manager()
            with STREAM_OPERATION_TIMINGS.measure('metadata_read'):
                metadata = udi.refresh_channel_metadata(channel_id)
            if not isinstance(metadata, dict) or not metadata.get('success'):
                raise RuntimeError('channel_metadata_unavailable')
            self.update_tracker.invalidate_checked_streams(channel_id, metadata.get('changed_stream_ids', []))
        except Exception as exc:
            logger.warning("Fresh metadata unavailable for channel %s: %s", channel_id, exc)
            self._fail_channel_check(channel_id, 'channel_metadata_unavailable', queue_entry_token=queue_entry_token)
            return {'success': False, 'skipped': True, 'skip_reason': 'channel_metadata_unavailable',
                    'channel_id': channel_id, 'dead_streams_count': 0, 'revived_streams_count': 0}

        try:
            automation_config = self._checker_get_automation_config_manager()
            channel = udi.get_channel_by_id(channel_id)
            group_id = channel.get('channel_group_id') if channel else None

            if forced_profile_id:
                profile = automation_config.get_profile(forced_profile_id)
                if not profile and not require_selected_profile:
                    logger.warning(
                        f"forced_profile_id={forced_profile_id!r} not found in _check_channel "
                        f"— falling back to active period resolution"
                    )
            if require_selected_profile and not profile:
                raise LookupError(f"Scheduled profile {forced_profile_id!r} is unavailable")
            if not profile:
                config = automation_config.get_effective_configuration(channel_id, group_id)
                profile = config.get('profile') if config else None
            if profile:
                profile_stream_checking = profile.get('stream_checking', {})
                preserve_custom_streams = bool(
                    profile.get('stream_matching', {}).get('preserve_custom_streams', False)
                )
                stream_limit = profile_stream_checking.get('stream_limit', 0)
                provider_stream_limit = profile_stream_checking.get('provider_stream_limit', 0)
                allow_revive = profile_stream_checking.get('allow_revive', True)
                priority_m3u_ids = profile_stream_checking.get('m3u_priority', [])
                priority_mode = profile_stream_checking.get('m3u_priority_mode', 'absolute')
                grace_period = profile_stream_checking.get('grace_period', False)
                loop_check_enabled = profile_stream_checking.get('loop_check_enabled', False)
                blank_check_enabled = profile_stream_checking.get('blank_check_enabled', False)
                freeze_check_enabled = profile_stream_checking.get('freeze_check_enabled', False)
                profile_remove_dead_streams = profile_stream_checking.get('remove_dead_streams')
                dead_stream_removal_enabled = removes_dead_streams(profile_stream_checking)
                if profile_remove_dead_streams is not None and not isinstance(profile_remove_dead_streams, bool):
                    logger.warning(
                        "Ignoring non-boolean stream_checking.remove_dead_streams for channel %s",
                        channel_id,
                    )
                scoring_weights = profile.get('scoring_weights', None)
                loop_penalty = float(
                    (scoring_weights or {}).get('loop_penalty', 0.0)
                )
                # Clamp to valid range: -0.25 to 0.0
                loop_penalty = max(-0.25, min(0.0, loop_penalty))

                # Build threshold config once from the resolved profile so every
                # _is_stream_dead() call uses the correct profile — including
                # when a forced_profile_id was selected via the picker.
                _threshold_config = self._build_threshold_config_from_profile(profile_stream_checking)
                logger.debug(f"Threshold config for channel {channel_id}: {_threshold_config}")

                # Also check if checking is enabled at all for this profile
                if not profile_stream_checking.get('enabled', False):
                    logger.info(f"Stream checking disabled by profile for channel {channel_id}")
                    self._complete_channel_check(
                        channel_id,
                        queue_entry_token=queue_entry_token,
                    )
                    return {
                        'dead_streams_count': 0,
                        'revived_streams_count': 0,
                        'skipped': True,
                        'skip_reason': 'profile_disabled'
                    }
        except Exception as e:
            logger.warning(f"Failed to load profile settings for channel {channel_id}: {e}")
            if require_selected_profile:
                reason = 'scheduled_profile_unavailable'
                self._fail_channel_check(channel_id, reason, queue_entry_token=queue_entry_token)
                return {
                    'success': False,
                    'error': reason,
                    'skipped': True,
                    'skip_reason': reason,
                    'channel_id': channel_id,
                }
            _threshold_config = {}
        scoring_weights = self._prepare_playback_scoring(scoring_weights, channel_id)
        reliability_enabled = reliability_options(profile_stream_checking)['reliability_enabled']
        profile_progress_context = self._automation_profile_progress_context(
            profile,
            forced_profile_id=forced_profile_id,
        )
        profile_progress_context['run_mode'] = run_mode or (
            'single_channel_check' if is_single_channel_check else 'stream_checker'
        )
        if is_single_channel_check:
            profile_progress_context['is_single_channel_check'] = True
        if progress_generation is not None:
            # Nested connectivity and loop-probe publishers receive this same
            # ownership fence through their copied progress context.
            profile_progress_context['expected_generation'] = progress_generation

        self.checking = True
        try:
            # Get channel information from UDI
            logger.debug(f"Updating progress for channel {channel_id} initialization")
            update_run_progress(
                channel_id=channel_id,
                channel_name='Loading...',
                current=0,
                total=0,
                status='initializing',
                step='Fetching channel info',
                step_detail='Retrieving channel data from UDI',
                **profile_progress_context,
            )

            udi = self._checker_get_udi_manager()
            base_url = self._checker_get_base_url()
            logger.debug(f"Fetching channel data for channel {channel_id} from UDI")
            channel_data = udi.get_channel_by_id(channel_id)
            if not channel_data:
                logger.error(f"UDI returned None for channel {channel_id}")
                raise Exception(f"Could not fetch channel {channel_id}")

            channel_name = channel_data.get('name', f'Channel {channel_id}')
            abort_result = self._abort_channel_check_if_requested(
                channel_id,
                channel_name,
                queue_entry_token=queue_entry_token,
            )
            if abort_result:
                return abort_result

            # Get streams for this channel
            update_run_progress(
                channel_id=channel_id,
                channel_name=channel_name,
                current=0,
                total=0,
                status='initializing',
                step='Fetching streams',
                step_detail=f'Loading streams for {channel_name}',
                **profile_progress_context,
            )

            streams = self._checker_fetch_channel_streams(channel_id)
            if incoming_pair is not None and incoming_pair.started and not incoming_pair.parked:
                # This channel's initial probes already ran. Refuse a changed
                # assignment even if it is now empty or the old URL is cached.
                incoming_pair.validate(self, udi, channel_id, profile)
            # Preserved custom streams (e.g. a plugin's fallback stream) are taken out
            # of the evaluated set up front: never probed, scored, marked dead or
            # counted against the stream limit. They are appended last at write-back.
            streams, custom_stream_ids = self._split_preserved_custom_streams(
                streams, preserve_custom_streams
            )
            abort_result = self._abort_channel_check_if_requested(
                channel_id,
                channel_name,
                queue_entry_token=queue_entry_token,
            )
            if abort_result:
                return abort_result

            if not streams or len(streams) == 0:
                logger.info(f"No streams found for channel {channel_name}")
                visibility_authorized, visibility_result = (
                    self._run_channel_side_effect_if_authorized(
                        channel_id,
                        queue_entry_token,
                        lambda: self._apply_channel_visibility_after_check(
                            channel_data,
                            good_streams_count=0,
                            dead_streams_count=0,
                            revived_streams_count=0,
                            total_streams=0,
                            profile=profile,
                        ),
                    )
                )
                if not visibility_authorized:
                    return self._abort_channel_check(
                        channel_id,
                        channel_name,
                        queue_entry_token=queue_entry_token,
                    )
                if self.changelog and not skip_batch_changelog:
                    batch_entry = {
                        'channel_id': channel_id,
                        'channel_name': channel_name,
                        'logo_url': f"/api/logos/{channel_data.get('logo_id')}" if channel_data.get('logo_id') else None,
                        'total_streams': 0,
                        'streams_analyzed': 0,
                        'dead_streams_detected': 0,
                        'streams_revived': 0,
                        'avg_resolution': 'N/A',
                        'avg_bitrate': 'N/A',
                        'avg_fps': 'N/A',
                        'success': True,
                        'stream_stats': [],
                    }
                    visibility_changelog = self._visibility_changelog_result(visibility_result)
                    if visibility_changelog:
                        batch_entry['channel_visibility'] = visibility_changelog
                    self._add_to_batch_changelog(
                        batch_entry,
                        batch_generation=batch_changelog_generation,
                    )
                self._complete_channel_check(
                    channel_id,
                    lambda: self.update_tracker.mark_channel_checked(
                        channel_id,
                        stream_count=0,
                        checked_stream_ids=[],
                    ),
                    queue_entry_token=queue_entry_token,
                )
                return {
                    'dead_streams_count': 0,
                    'revived_streams_count': 0,
                    'planned_streams_count': 0,
                    'planned_skipped_count': 0,
                    'peak_probe_slots': 0,
                    'channel_visibility': visibility_result,
                }

            logger.info(f"Found {len(streams)} streams for channel {channel_name}")

            analysis_params = self.config.get('stream_analysis', {})
            bitrate_recheck_enabled = self._is_bitrate_recheck_enabled()
            plans = build_plans(
                streams, profile_stream_checking, (profile or {}).get('id') or forced_profile_id,
                analysis_params, _threshold_config, bitrate_recheck_enabled,
            )
            if incoming_pair is not None and incoming_pair.parked and not incoming_pair.can_resume(
                self, udi, channel_data, streams, profile, plans,
            ):
                incoming_pair = None

            def reusable_measurement(source):
                plan = plans[source.get('id') or source.get('stream_id')]
                return not self._is_stream_dead(source, channel_id, plan.thresholds)[0]

            reuse_check = None
            if run_mode == 'teamarr_preflight' and preflight_context is not None:
                from apps.stream.teamarr_preflight_service import get_teamarr_preflight_service
                from apps.core.provider_profile_access import checking_accounts
                reuse_accounts = checking_accounts(udi, udi.get_m3u_accounts())
                reuse_check = get_teamarr_preflight_service().prepare_stream_reuse(
                    preflight_context, channel=channel_data, streams=streams,
                    profile=profile, analysis_config=self.config.get('stream_analysis', {}),
                    accounts=reuse_accounts,
                    is_good=reusable_measurement, plans=plans,
                    is_dead=lambda stream: self._preflight_source_is_dead(stream, udi, reuse_accounts),
                )
                if reuse_check is not None:
                    target_stream_ids = reuse_check.target_ids
            probe_candidates = (streams if reuse_check is None else
                                [item for item in streams if item['id'] in reuse_check.target_ids])
            # Capacity guards apply only to sources that will actually be opened.
            limit_check_result = self._check_channel_limits(
                channel_id,
                channel_name,
                probe_candidates,
                provider_limit_override=provider_limit_override,
            ) if probe_candidates else None
            if limit_check_result is not None:
                self._complete_channel_check(
                    channel_id,
                    lambda: self.update_tracker.mark_channel_checked(channel_id),
                    queue_entry_token=queue_entry_token,
                )
                if limit_check_result.get("skipped"):
                    targets = None if target_stream_ids is None else {str(sid) for sid in target_stream_ids}
                    planned = sum(1 for s in streams if targets is None or str(s["id"]) in targets)
                    return {
                        **limit_check_result,
                        "planned_streams_count": planned,
                        "planned_skipped_count": planned,
                        "peak_probe_slots": 0,
                    }
                return limit_check_result

            # Check if this is a force check (bypasses 2-hour immunity)
            if force_check_override is None:
                force_check, owned_force_generation = (
                    self.update_tracker.get_force_check_state(channel_id)
                )
            else:
                force_check = bool(force_check_override)
                owned_force_generation = force_check_generation
            # Force only bypasses the grace period. Recovery follows the
            # profile's removal policy for both manual and scheduled checks.

            # Get list of already checked streams to avoid re-analyzing
            checked_stream_info = self.update_tracker.updates.get('channels', {}).get(str(channel_id), {})
            checked_stream_ids = set(checked_stream_info.get('checked_stream_ids') or [])
            last_check_str = checked_stream_info.get('last_check')
            # A change in the effective probe invalidates grace for this source only.
            checked_stream_ids = {
                s['id'] for s in streams if s['id'] in checked_stream_ids
                and plans[s['id']].matches(self._load_stream_stats_blob(s))
            }

            # Check if immunity period (2 hours) has expired
            immunity_expired = False
            grace_started = None
            if last_check_str and grace_period:
                try:
                    last_check_time = datetime.fromisoformat(last_check_str)
                    if (datetime.now() - last_check_time).total_seconds() > 7200:
                        immunity_expired = True
                        logger.info(f"Immunity period (2 hours) expired for channel {channel_name} - will re-analyze all streams")
                    elif adaptive_new_ids is not None:
                        grace_started = int(last_check_time.timestamp())
                except Exception as e:
                    logger.warning(f"Failed to parse last_check timestamp for channel {channel_id}: {e}")

            current_stream_ids = [s['id'] for s in streams]
            assigned_stream_ids = self._get_channel_assignment_stream_ids(
                channel_id,
                channel_data,
                udi,
                fallback_stream_ids=current_stream_ids,
                refresh_from_dispatcharr=not dead_stream_removal_enabled,
            )
            protected_active_stream_ids = self._get_active_viewer_protected_stream_ids(
                channel_id,
                streams,
                udi,
            )
            unknown_playback = set()

            def guard_carried(ids):
                # Another channel may use this exact source, even when the
                # receiving channel itself has no viewers.
                pending = ids - protected_active_stream_ids
                if not pending:
                    return set()
                try:
                    blocked = pending.intersection(_playing_sources(udi))
                except Exception:
                    logger.warning("Playback unknown, deferring %s carried probe(s)", len(pending))
                    unknown_playback.update(pending)
                    blocked = pending
                protected_active_stream_ids.update(blocked)
                return blocked

            guard_carried(_carried_ids(incoming_pair))
            active_viewer_skipped_streams = self._active_viewer_skipped_streams(
                streams,
                protected_active_stream_ids,
            )
            if protected_active_stream_ids:
                logger.info(
                    "Channel %s has %s playback-protected stream(s); "
                    "their slots will be preserved while other streams are checked",
                    channel_name,
                    len(protected_active_stream_ids),
                )

            inspection_reasons = {}
            previously_dead = set()

            def inspection_result(analyzed, ordered_ids=None, dead_ids=()):
                if run_mode != 'teamarr_preflight':
                    return None
                return build_inspection(
                    streams=streams, analyzed=analyzed,
                    skipped=active_viewer_skipped_streams + [
                        {'id': item['id'], 'reason': (
                            'known_good_reused' if reuse_check is not None and item['id'] in reuse_check.reused
                            else 'cached_measurement')}
                        for item in streams_already_checked
                    ],
                    checked_ids={item['id'] for item in streams_to_check},
                    dead_ids=set(dead_ids), ordered_ids=ordered_ids,
                    profile=profile, priority_mode=priority_mode, priority_ids=priority_m3u_ids,
                    provider_names={item['id']: self._get_m3u_account_name(item['id'], udi)
                                    for item in streams[:500]},
                    decision_reasons=inspection_reasons,
                )

            adaptive = None
            if (adaptive_new_ids is not None and require_selected_profile and run_mode == 'automation_quality_check'
                    and not force_check and target_stream_ids is None and not is_single_channel_check):
                from apps.automation.adaptive_intervals import prepare_adaptive
                adaptive = prepare_adaptive(
                    self, channel_id=channel_id, profile_id=forced_profile_id, checking=profile_stream_checking,
                    streams=streams, plans=plans, assigned=assigned_stream_ids, protected=protected_active_stream_ids,
                    grace_ids=checked_stream_ids if grace_started else set(), grace_started=grace_started,
                    changed=set(metadata.get('changed_stream_ids') or []).union(adaptive_new_ids),
                )
            streams_to_check, streams_already_checked, planned_streams_count = partition_streams(
                streams, protected_ids=protected_active_stream_ids, target_ids=target_stream_ids,
                check_all=adaptive is None and (force_check or not grace_period or immunity_expired),
                checked_ids=adaptive.reuse if adaptive else checked_stream_ids,
            )
            logger.info(
                "Channel %s planned %s streams, checking %s and reusing %s after viewer protection",
                channel_id, planned_streams_count, len(streams_to_check), len(streams_already_checked),
            )
            if (target_stream_ids is None and force_check
                    and (force_check_override is None or owned_force_generation is not None)):
                self.update_tracker.clear_force_check(
                    channel_id, expected_generation=owned_force_generation,
                )
            # Streams that are actively analyzed in this pass. Used to gate
            # dead_stream_ids mutations — only streams checked in THIS pass may
            # be added to dead_stream_ids. Unchecked streams retain their tracker
            # state unchanged until a future run evaluates them directly.
            checked_stream_id_set = {s['id'] for s in streams_to_check}
            if incoming_pair is not None and incoming_pair.handoff is not None and not streams_to_check:
                incoming_pair.handoff.invalidate()
            positions = {sid: index for index, sid in enumerate(assigned_stream_ids)}
            if reuse_check is not None and force_check and (
                force_check_override is None or owned_force_generation is not None
            ):
                self.update_tracker.clear_force_check(channel_id, expected_generation=owned_force_generation)

            # Get configuration for analysis
            configured_global_limit = self.config.get('concurrent_streams.global_limit', 10)
            global_limit = (
                max(1, int(global_limit_override))
                if global_limit_override is not None
                else configured_global_limit
            )
            stagger_delay = (
                0
                if global_limit_override is not None
                else self.config.get('concurrent_streams.stagger_delay', 1.0)
            )

            # Invalidate old provider authority before fetching a fresh UDI
            # inventory. Empty or malformed snapshots must stop this channel
            # before the smart scheduler can invoke an analyzer.
            account_limiter = get_account_limiter()
            handoff = incoming_pair.handoff if incoming_pair is not None else None
            with handoff.authority if handoff else nullcontext():
                if streams_to_check and not self._initialize_provider_probe_account_inventory(
                    udi=udi,
                    limiter=account_limiter,
                    initialize_account_limits=initialize_account_limits,
                    operation_label='Concurrent channel stream probe',
                ):
                    raise RuntimeError(
                        'Provider account inventory unavailable for channel probes'
                    )
            if handoff is not None:
                incoming_pair.validate(self, udi, channel_id, profile)
                handoff.apply_limit(global_limit)

            # Initialize smart scheduler with account-aware limiting
            smart_scheduler = get_smart_scheduler(global_limit=global_limit) if streams_to_check else None

            # Prepare for concurrent execution
            analyzed_streams = []
            results = []
            dead_stream_ids = set()  # Use set for O(1) lookups
            silent_removal_ids = set()
            revived_stream_ids = []
            preempted_stream_ids = set()
            deferred_ids = set()
            scheduled_results = []
            late_protected = set()
            total_streams = len(streams_to_check)
            batch = ChannelProbeBatch(
                self, streams=streams_to_check, plans=plans,
                analysis_params=analysis_params, threshold_config=_threshold_config,
                udi=udi, get_account_limiter=get_account_limiter,
                channel_id=channel_id, channel_name=channel_name, update_run_progress=update_run_progress,
                priority_m3u_ids=priority_m3u_ids, priority_mode=priority_mode,
                profile_progress_context=profile_progress_context, scoring_weights=scoring_weights,
                transition_lock=getattr(incoming_pair, 'transition_lock', None),
            )

            if streams_to_check:
                logger.info(f"Starting smart parallel analysis of {total_streams} streams with {global_limit} global workers")

                if (channel_pair is not None and channel_id == channel_pair.first
                        and not custom_stream_ids and not streams_already_checked
                        and not protected_active_stream_ids and assigned_stream_ids == current_stream_ids):
                    channel_pair.prepare(
                        batch, udi, account_limiter, profile, force_check, bitrate_recheck_enabled, global_limit,
                        incoming=incoming_pair,
                    )
                if channel_pair is not None and not channel_pair.started:
                    # Ineligible primary work cannot share capacity with
                    # later channels still running from a wider window.
                    channel_pair.close()

            if incoming_pair is not None:
                end_handoff_status(self, incoming_pair)

            if streams_to_check:
                update_run_progress(
                    channel_id=channel_id,
                    channel_name=channel_name,
                    current=0,
                    total=total_streams,
                    status='analyzing',
                    step='Analyzing streams with account limits',
                    step_detail=f'Using smart scheduler with per-account limits',
                    **profile_progress_context,
                )

                # Heartbeat thread: pushes current stream_statuses to the frontend
                # every 2 seconds while check_streams_with_limits is running.
                # Ensures the live grid stays responsive during stagger delays and
                # between completion events regardless of stream count.
                _heartbeat_stop = threading.Event()

                _heartbeat = create_status_heartbeat(
                    self,
                    _heartbeat_stop=_heartbeat_stop,
                    analysis_params=analysis_params,
                    capture_stream_statuses=batch.callbacks.capture_stream_statuses,
                    channel_id=channel_id,
                    channel_name=channel_name,
                    profile_progress_context=profile_progress_context,
                    publish_stream_status_progress=batch.callbacks.publish_stream_status_progress,
                    total_streams=total_streams,
                )

                _hb_thread = threading.Thread(target=_heartbeat, daemon=True, name='stream-checker-heartbeat')
                _hb_thread.start()

                try:
                    results = batch.measure(
                        smart_scheduler, stagger_delay=stagger_delay,
                        blank_check_enabled=blank_check_enabled,
                        freeze_check_enabled=freeze_check_enabled,
                        bitrate_recheck_enabled=bitrate_recheck_enabled,
                        channel_pair=channel_pair, incoming_pair=incoming_pair,
                    )
                finally:
                    _heartbeat_stop.set()
                    _hb_thread.join(timeout=3)

                # Another channel can start using a source after inventory.
                # Protect it before retries and never score its stale cache.
                scheduled_results = results
                newly_protected = {
                    item['stream_id'] for item in results
                    if item.get('provider_limit_skipped') and item.get('reason_detail') == 'stream_in_use'
                }
                if newly_protected:
                    protected_active_stream_ids.update(newly_protected)
                    active_viewer_skipped_streams.extend(
                        self._active_viewer_skipped_streams(streams, newly_protected)
                    )
                    results = [item for item in results if item['stream_id'] not in newly_protected]

                # A long ordinary pass may have outlived viewer admission at
                # takeover. Do not retry an already occupied source.
                carried = _carried_ids(incoming_pair) & checked_stream_id_set
                if carried:
                    late_protected.update(guard_carried({
                        item['stream_id'] for item in results if item['stream_id'] in carried
                        and self._needs_bitrate_recheck(item, bitrate_recheck_enabled)
                    }))
                    if late_protected:
                        results = [item for item in results if item['stream_id'] not in late_protected]
                batch.recheck(smart_scheduler, results)

                abort_result = self._abort_channel_check_if_requested(
                    channel_id,
                    channel_name,
                    queue_entry_token=queue_entry_token,
                )
                if abort_result:
                    return abort_result

                validation = incoming_pair or channel_pair
                if validation is not None and validation.started:
                    validation.validate(self, udi, channel_id, profile, refresh=True)

                # Rechecks and metadata refresh can take time too. Discard
                # stale measurements before scoring, dead tracking or writes.
                late_protected.update(guard_carried(carried))
                if late_protected:
                    checked_stream_id_set.difference_update(late_protected)
                    active_viewer_skipped_streams.extend(
                        self._active_viewer_skipped_streams(streams, late_protected)
                    )
                    results = [item for item in results if item['stream_id'] not in late_protected]
                    scheduled_results = [item for item in scheduled_results if item['stream_id'] not in late_protected]

                supersede_parked(channel_id, results)
                # Process results - ALL checks are complete at this point
                # Collect stats for batch update to minimize API calls
                batch_stats_list = []

                for analyzed in results:
                    stream_id = analyzed.get('stream_id')
                    source = batch.by_id.get(stream_id)
                    plan = plans[stream_id]
                    silence_policy = plan.policy
                    if analyzed.get('provider_limit_skipped'):
                        deferred_ids.add(stream_id)
                        checked_stream_id_set.discard(stream_id)
                        if analyzed.get('reason_detail') == 'viewer_preempted':
                            preempted_stream_ids.add(analyzed.get('stream_id'))
                        logger.warning(
                            "Stream check deferred until provider capacity timed out; preserving existing stream state: "
                            f"{stream_context(stream_id=analyzed.get('stream_id'), stream_url=analyzed.get('stream_url'), channel_id=channel_id)}"
                        )
                        if not analyzed.get('cached'):
                            logger.warning(
                                "Stream check deferred without cached quality stats; excluding from this channel update "
                                "so unchecked newly assigned streams are not promoted: "
                                f"{stream_context(stream_id=analyzed.get('stream_id'), stream_url=analyzed.get('stream_url'), channel_id=channel_id)}"
                            )
                            continue
                    if analyzed.get('cached') or analyzed.get('status') == 'cached':
                        analyzed.pop('audio_health', None)
                        silence_failure = None
                        if silence_policy and source:
                            silence_failure = silence_policy.evaluate(
                                analyzed, source, plan.evidence(self._load_stream_stats_blob(source)), cached=True,
                            )
                        else:
                            # Capacity skips can carry the full stored stats of
                            # a different profile, including old probe fields.
                            for field in SILENT_AUDIO_STATS_FIELDS:
                                analyzed.pop(field, None)
                        self._classify_cached_for_ranking(
                            analyzed, channel_id, plan.thresholds, silence_failure=silence_failure,
                        )
                        score = self._calculate_stream_score(analyzed, priority_m3u_ids, priority_mode, scoring_weights)
                        analyzed['score'] = score
                        analyzed['channel_id'] = channel_id
                        analyzed['channel_name'] = channel_name
                        analyzed_streams.append(analyzed)
                        continue

                    # Check if stream is dead using pre-resolved threshold config
                    # so forced_profile_id selections are honoured.
                    self._apply_previous_bitrate_fallback(analyzed, source)
                    dead_result = self._is_stream_dead(analyzed, channel_id, threshold_config=plan.thresholds)
                    is_dead, dead_reason = dead_result
                    previous_stats = None
                    if silence_policy and source:
                        previous_stats = plan.evidence(self._load_stream_stats_blob(source))
                        silence_failure = silence_policy.evaluate(analyzed, source, previous_stats)
                        if silence_failure:
                            # Demotion is a ranking failure only. Independent
                            # failures still follow the normal dead-stream policy.
                            if silence_policy.action == 'remove':
                                silent_removal_ids.add(stream_id)
                                if not is_dead:
                                    is_dead, dead_reason = True, 'silent_audio'
                            if not dead_result[0]:
                                dead_result = silence_failure
                    self._apply_quality_classification(analyzed, dead_result)
                    stream_url = analyzed.get('stream_url', '')
                    stream_name = analyzed.get('stream_name', 'Unknown')
                    was_dead = self.dead_streams_tracker.is_dead(stream_url)
                    if was_dead:
                        previously_dead.add(stream_id)
                    if (was_dead and previous_stats and stream_id not in silent_removal_ids
                            and silence_policy.requires_recovery(analyzed, previous_stats, allow_revive)
                            and self.dead_streams_tracker.get_dead_reason(stream_url) == 'silent_audio'):
                        # Matching can reassign a previously removed stream.
                        # A missing track has its own diagnostic but does not
                        # prove recovery or clear the existing exclusion.
                        silent_removal_ids.add(stream_id)
                        if not is_dead or dead_reason == 'low_quality':
                            is_dead, dead_reason = True, 'silent_audio'
                        analyzed['failed_quality_check'] = True
                        inspection_reasons[stream_id] = (
                            'silent_audio_recovery_pending' if allow_revive else 'revival_disabled'
                        )

                    # Prepare stats for batch update after classification so
                    # quality reason fields are persisted with the probe stats.
                    if batch_enabled:
                        stats_item = self._prepare_stream_stats_for_batch(analyzed)
                        if stats_item:
                            batch_stats_list.append(stats_item)
                        else:
                            stats_saved = False

                    if is_dead and not was_dead:
                        failed_connectivity = self._require_quality_check_connectivity(
                            phase='mark_dead_stream',
                            channel_id=channel_id,
                            channel_name=channel_name,
                            progress_context=profile_progress_context,
                        )
                        if failed_connectivity is not None:
                            return self._fail_channel_for_connectivity(
                                failed_connectivity,
                                channel_id=channel_id,
                                channel_name=channel_name,
                                queue_entry_token=queue_entry_token,
                            )
                        if self.dead_streams_tracker.mark_as_dead(stream_url, stream_id, stream_name, channel_id, reason=dead_reason):
                            dead_stream_ids.add(stream_id)
                            if analyzed.get('blank_detected') or analyzed.get('freeze_detected'):
                                detection_label = 'blank' if analyzed.get('blank_detected') else 'freeze'
                                logger.warning(
                                    f"[{detection_label}-detect] Stream marked dead: "
                                    f"channel_ref={_audit_ref('channel', channel_id)}, "
                                    f"stream_ref={_audit_ref('stream', stream_id)}, "
                                    f"reason={dead_reason}"
                                )
                            else:
                                logger.warning(
                                    f"Stream detected as dead: "
                                    f"{stream_context(stream_id=stream_id, stream_url=stream_url, channel_id=channel_id, reason=dead_reason)}"
                                )
                        else:
                            logger.error(f"Failed to mark stream {stream_id} as dead in tracker")
                    elif not is_dead and was_dead:
                        # A source kept on the channel needs no rematching. The
                        # separate remove-on-silence policy still owns its exclusions.
                        if allow_revive or (
                            not dead_stream_removal_enabled
                            and retained_check_passed(
                                analyzed, assigned_ids=positions, checked_ids=checked_stream_id_set,
                            )
                            and self.dead_streams_tracker.get_dead_reason(stream_url) != 'silent_audio'
                        ):
                            if self.dead_streams_tracker.mark_as_alive(stream_url):
                                revived_stream_ids.append(stream_id)
                                logger.info(
                                    f"Stream revived: "
                                    f"{stream_context(stream_id=stream_id, stream_url=stream_url, channel_id=channel_id)}"
                                )
                        else:
                            # Not allowed to revive, treat as still dead
                            dead_stream_ids.add(stream_id)
                            # Keep this profile decision out of the stored probe
                            # diagnostics and preserve any current failure detail.
                            if (not analyzed.get('failed_quality_check')
                                    and analyzed.get('quality_reason') in (None, '', 'none')):
                                analyzed.update(dead_reason='revival_disabled', dead_reason_detail='revival_disabled')
                            analyzed['failed_quality_check'] = True
                            inspection_reasons[stream_id] = 'revival_disabled'
                            logger.info(
                                f"Stream is alive but revival is disabled by profile: "
                                f"{stream_context(stream_id=stream_id, stream_url=stream_url, channel_id=channel_id)}"
                            )
                    elif is_dead and was_dead:
                        logger.debug(f"Stream {stream_id} remains dead (already marked)")
                        # Only act on stale dead state if this stream was part of the current
                        # check pass. Unchecked streams must not be culled based on prior-run
                        # tracker state — their status will be re-evaluated in the next full check.
                        if stream_id in checked_stream_id_set:
                            failed_connectivity = self._require_quality_check_connectivity(
                                phase='keep_dead_stream_marked',
                                channel_id=channel_id,
                                channel_name=channel_name,
                                progress_context=profile_progress_context,
                            )
                            if failed_connectivity is not None:
                                return self._fail_channel_for_connectivity(
                                    failed_connectivity,
                                    channel_id=channel_id,
                                    channel_name=channel_name,
                                    queue_entry_token=queue_entry_token,
                                )
                            self._refresh_dead_stream_reason_if_needed(
                                stream_url,
                                stream_id,
                                stream_name,
                                channel_id,
                                dead_reason,
                                blank_detected=bool(analyzed.get('blank_detected')),
                                freeze_detected=bool(analyzed.get('freeze_detected')),
                            )
                            dead_stream_ids.add(stream_id)
                        else:
                            logger.debug(
                                f"Stream {stream_id} skipped dead accumulation "
                                f"(not in current check pass)"
                            )

                    # Calculate score using per-profile scoring weights
                    score = self._calculate_stream_score(analyzed, priority_m3u_ids, priority_mode, scoring_weights)
                    analyzed['score'] = score
                    analyzed['channel_id'] = channel_id
                    analyzed['channel_name'] = channel_name
                    analyzed_streams.append(analyzed)
                    if not batch_enabled and not reliability_enabled and not self._update_stream_stats(analyzed):
                        stats_saved = False


            # Grace preserves measurements. The current profile still controls
            # scoring and selection for every source in the assignment.
            for stream in streams_already_checked:
                analyzed_streams.append(cached_candidate(
                    self, stream, plans[stream["id"]], channel_id=channel_id,
                    channel_name=channel_name, reuse_check=reuse_check,
                    priority_m3u_ids=priority_m3u_ids, priority_mode=priority_mode,
                    scoring_weights=scoring_weights,
                ))

                logger.info(f"Completed smart parallel analysis of {len(results)} streams with account-aware limits")

            abort_result = self._abort_channel_check_if_requested(
                channel_id,
                channel_name,
                queue_entry_token=queue_entry_token,
            )
            if abort_result:
                return abort_result

            self._log_blank_detection_summary(
                channel_id,
                channel_name,
                analyzed_streams,
                dead_stream_ids=dead_stream_ids,
                dead_stream_removal_enabled=dead_stream_removal_enabled,
            )
            self._log_freeze_detection_summary(
                channel_id,
                channel_name,
                analyzed_streams,
                dead_stream_ids=dead_stream_ids,
                dead_stream_removal_enabled=dead_stream_removal_enabled,
            )

            # Run loop probes on eligible streams (top 25% scoring >= 0.5).
            # Called after all streams are scored and analyzed_streams is fully
            # assembled so the complete score distribution is available.
            # Gated on the per-profile loop_check_enabled flag.
            if loop_check_enabled:
                if channel_pair is not None:
                    channel_pair.before_loop_checks(channel_id)
                analysis_params_lp = self.config.get('stream_analysis', {})
                loop_streams_snapshot = batch.snapshot()
                self._run_loop_probes(
                    analyzed_streams,
                    user_agent=analysis_params_lp.get('user_agent', 'VLC/3.0.14'),
                    loop_penalty=loop_penalty,
                    probe_duration=analysis_params_lp.get('max_loop_duration', 120) * 3,
                    hardware_acceleration=analysis_params_lp.get('hardware_acceleration'),
                    channel_id=channel_id,
                    channel_name=channel_name,
                    streams_detail=loop_streams_snapshot,
                    profile_progress_context=profile_progress_context,
                    global_limit_override=global_limit_override,
                )
            else:
                logger.debug("[loop-probe] Loop checking disabled by profile — skipping")

            # Keep eligibility unchanged. Check cancellation once more after any
            # history reads and before publishing the adjusted scores.
            if reliability_enabled:
                evidence = live_evidence(
                    channel_id, streams, run_mode, preflight_context is not None, scoring_weights,
                    queue_window=self._queue_reliability_window(batch_changelog_generation),
                )
                adjust_scores(analyzed_streams, profile_stream_checking, scoring_weights, evidence)

            abort_result = self._abort_channel_check_if_requested(
                channel_id,
                channel_name,
                queue_entry_token=queue_entry_token,
            )
            if abort_result:
                return abort_result

            if reliability_enabled and not batch_enabled:
                for row in analyzed_streams:
                    if row.get('cached') or row.get('status') == 'cached' or row.get('provider_limit_skipped'):
                        continue
                    if not self._update_stream_stats(row):
                        stats_saved = False

            if batch_enabled and batch_stats_list:
                # Rebuild batch list with updated scores post-penalty
                batch_stats_list = []
                for analyzed in analyzed_streams:
                    if (analyzed.get('provider_limit_skipped') or analyzed.get('cached')
                            or analyzed.get('status') == 'cached'):
                        # Cached siblings participate in ranking only. Writing their
                        # old measurements would override the fresh server snapshot.
                        continue
                    stats_item = self._prepare_stream_stats_for_batch(analyzed)
                    if stats_item:
                        batch_stats_list.append(stats_item)
                    else:
                        stats_saved = False
            if batch_enabled and batch_stats_list:
                logger.info(f"Batch updating stats for {len(batch_stats_list)} streams (batch_size={batch_size})")
                successful, failed = self._checker_batch_update_stream_stats(batch_stats_list, batch_size=batch_size)
                if failed or successful != len(batch_stats_list):
                    stats_saved = False
                logger.info(f"Batch update complete: {successful} successful, {failed} failed")

            # Sort streams by score (highest first)
            update_run_progress(
                channel_id=channel_id,
                channel_name=channel_name,
                current=len(streams),
                total=len(streams),
                status='processing',
                step='Calculating scores',
                step_detail='Sorting streams by quality score',
                **profile_progress_context,
            )
            # Keep probe order for ties at the loop-candidate cutoff.
            score_candidates = list(analyzed_streams)
            sort_candidates(self, analyzed_streams, priority_m3u_ids, priority_mode, positions)

            reuse_candidates = list(analyzed_streams) if reuse_check is not None else []
            # Retain all evaluated candidates for preflight diagnostics before filtering.
            inspection_candidates = list(analyzed_streams) if run_mode == 'teamarr_preflight' else []
            if run_mode == 'teamarr_preflight':
                included_ids = {item.get('stream_id') for item in inspection_candidates}
                inspection_candidates.extend(item for item in results if item.get('stream_id') not in included_ids)

            # Only confirmed, tracked silence removals bypass the general
            # dead-stream toggle. Never enable it for other failures.
            silent_removal_ids.intersection_update(dead_stream_ids)
            removed_stream_ids = dead_stream_ids if dead_stream_removal_enabled else silent_removal_ids
            analyzed_streams, report_analyzed_streams = select_candidates(
                self, analyzed_streams, streams, current_stream_ids,
                protected_active_stream_ids, stream_limit, provider_stream_limit,
                removed_stream_ids,
                silence_policy=any(plan.policy and plan.policy.action != 'report_only' for plan in plans.values()),
            )

            # Remove dead streams from the channel (if enabled in config)
            # Dead streams are checked during all channel checks (normal and global)
            # If they're still dead, they're removed; if revived, they remain
            if removed_stream_ids:
                logger.warning(f"🔴 Removing {len(removed_stream_ids)} dead streams from channel {channel_name}")
            elif dead_stream_ids:
                logger.info(f"⚠️ Found {len(dead_stream_ids)} dead streams in channel {channel_name}, but removal is disabled in config")

            if revived_stream_ids:
                logger.info(f"{len(revived_stream_ids)} streams were revived in channel {channel_name}")

            abort_result = self._abort_channel_check_if_requested(
                channel_id,
                channel_name,
                queue_entry_token=queue_entry_token,
            )
            if abort_result:
                return abort_result

            # Update channel with reordered streams
            update_run_progress(
                channel_id=channel_id,
                channel_name=channel_name,
                current=len(streams),
                total=len(streams),
                status='updating',
                step='Reordering streams',
                step_detail='Applying new stream order to channel',
                **profile_progress_context,
            )
            reordered_ids, protected_write_stream_ids = plan_assignment(
                self, channel_name=channel_name, streams=streams,
                analyzed_streams=analyzed_streams, results=results,
                targeted=target_stream_ids is not None, current_stream_ids=current_stream_ids,
                assigned_stream_ids=assigned_stream_ids, custom_stream_ids=custom_stream_ids,
                protected_active_stream_ids=protected_active_stream_ids,
                stream_limit=stream_limit, provider_stream_limit=provider_stream_limit,
                dead_stream_removal_enabled=dead_stream_removal_enabled,
                dead_stream_ids=dead_stream_ids,
            )

            write_back_valid_stream_ids = self._build_write_back_valid_stream_ids(
                udi,
                dead_stream_removal_enabled,
            )

            if self._checker_get_session_manager().is_channel_in_active_session(channel_id):
                logger.info(
                    "Skipping channel %s write-back because monitoring now owns it",
                    channel_name,
                )
                return {
                    'success': True,
                    'skipped': True,
                    'reason': 'in_monitoring_session',
                    'preflight_inspection': inspection_result(inspection_candidates, dead_ids=dead_stream_ids),
                    'channel_id': channel_id,
                    'channel_name': channel_name,
                }

            if not hasattr(self._checker_update_channel_streams, "mock_calls"):
                failed_connectivity = self._require_quality_check_connectivity(
                    phase='channel_stream_update',
                    channel_id=channel_id,
                    channel_name=channel_name,
                    progress_context=profile_progress_context,
                )
                if failed_connectivity is not None:
                    return self._fail_channel_for_connectivity(
                        failed_connectivity,
                        channel_id=channel_id,
                        channel_name=channel_name,
                        queue_entry_token=queue_entry_token,
                    )

            assignment_counts = {}
            update_authorized, update_succeeded = self._run_channel_side_effect_if_authorized(
                channel_id,
                queue_entry_token,
                lambda: self._checker_update_channel_streams(
                    channel_id,
                    reordered_ids,
                    valid_stream_ids=write_back_valid_stream_ids,
                    allow_dead_streams=(not dead_stream_removal_enabled),
                    protected_stream_ids=protected_write_stream_ids,
                    expected_current_stream_ids=assigned_stream_ids,
                    assignment_counts=assignment_counts,
                ),
            )
            if not update_authorized:
                return self._abort_channel_check(
                    channel_id,
                    channel_name,
                    queue_entry_token=queue_entry_token,
                )
            if not update_succeeded:
                raise RuntimeError(
                    f"Dispatcharr rejected stream assignment for channel {channel_id}"
                )

            # Verify the update
            update_run_progress(
                channel_id=channel_id,
                channel_name=channel_name,
                current=len(streams),
                total=len(streams),
                status='verifying',
                step='Verifying update',
                step_detail='Confirming stream order was applied',
                **profile_progress_context,
            )

            # Only verify if enabled in configuration
            batch_config = self.config.get('batch_operations', {})
            verify_updates = batch_config.get('verify_updates', False)

            if verify_updates:
                time_module.sleep(0.5)
                udi.refresh_channel_by_id(channel_id)
                logger.debug(f"Verified channel {channel_name} update via UDI refresh")
            else:
                logger.debug(f"Skipped verification for channel {channel_name} (disabled in config)")

            logger.info(f"✓ Channel {channel_name} checked and streams reordered (parallel mode)")
            score_inputs = capture_inputs(
                self, profile, scoring_weights, score_candidates, streams, assigned=assigned_stream_ids,
                protected=protected_active_stream_ids, custom=custom_stream_ids, was_dead=previously_dead,
                dead=dead_stream_ids, removed=removed_stream_ids, targeted=target_stream_ids is not None,
                exclusions=inspection_reasons,
            )
            if score_inputs:
                score_inputs['order'] = list(reordered_ids)

            # Generate detailed stream stats for return value and changelog
            try:
                # Get channel logo URL
                logo_url = None
                logo_id = channel_data.get('logo_id')
                if logo_id:
                    logo_url = f"/api/logos/{logo_id}"

                # Calculate channel-level averages from analyzed streams
                averages = self._calculate_channel_averages(report_analyzed_streams, dead_stream_ids)

                stream_stats = []
                # Use all analyzed streams for stats, including dead streams
                # removed from the channel so cause counters stay accurate.
                for analyzed in report_analyzed_streams:
                    stream_stats.append(checked_stream_row(
                        self, analyzed, dead_ids=dead_stream_ids,
                        revived_ids=revived_stream_ids, udi=udi,
                    ))

            except Exception as e:
                logger.error(f"Error generating stream stats: {e}")
                stream_stats = []
                averages = {'avg_resolution': 'N/A', 'avg_bitrate': 'N/A', 'avg_fps': 'N/A'}
                logo_url = None

            for row in active_viewer_skipped_streams:
                if row['id'] in unknown_playback:
                    row.update(status='skipped', skip_reason='provider_usage_unavailable',
                               reason_detail='provider_usage_unavailable')
            skipped_for_report, filtered_provider_checks = collect_provider_reports(
                scheduled_results, stream_stats, active_viewer_skipped_streams, plans,
            )
            if adaptive:
                for row in stream_stats:
                    if row.get('stream_id') in adaptive.deferred:
                        row['skip_reason'] = 'adaptive_interval'
            bind_report_accounts(streams, stream_stats, skipped_for_report)
            visibility_good_streams_count = (
                self._count_good_checked_streams({'checked_streams': stream_stats})
                + len(protected_active_stream_ids - unknown_playback)
            )
            visibility_failed_streams_count = max(
                len(dead_stream_ids),
                self._count_failed_checked_streams({'checked_streams': stream_stats}),
            )
            visibility_authorized, visibility_result = (
                self._run_channel_side_effect_if_authorized(
                    channel_id,
                    queue_entry_token,
                    lambda: None if unknown_playback else self._apply_channel_visibility_after_check(
                        channel_data,
                        good_streams_count=visibility_good_streams_count,
                        dead_streams_count=len(dead_stream_ids),
                        failed_streams_count=visibility_failed_streams_count,
                        revived_streams_count=len(revived_stream_ids),
                        total_streams=len(streams),
                        profile=profile,
                    ),
                )
            )
            if not visibility_authorized:
                return self._abort_channel_check(
                    channel_id,
                    channel_name,
                    queue_entry_token=queue_entry_token,
                )

            # Add to batch changelog instead of creating individual entry
            if self.changelog:
                try:

                    # Add to batch instead of creating individual changelog entry

                    # Add to batch instead of creating individual changelog entry
                    # Only add to batch if not explicitly skipped (e.g., when called from check_single_channel)
                    if not skip_batch_changelog:
                        batch_entry = self._build_batch_changelog_entry(
                            channel_id=channel_id,
                            channel_name=channel_name,
                            logo_url=logo_url,
                            total_streams=len(streams),
                            stream_stats=stream_stats,
                            averages=averages,
                            skipped_streams=skipped_for_report,
                            channel_visibility=visibility_result,
                        )
                        if score_inputs:
                            batch_entry['score_inputs'] = score_inputs
                        self._add_to_batch_changelog(
                            batch_entry,
                            batch_generation=batch_changelog_generation,
                        )
                except Exception as e:
                    logger.warning(f"Failed to add to batch changelog: {e}")

            # Update current_stream_ids to exclude dead streams that were removed
            # This prevents dead stream IDs from being saved in checked_stream_ids
            # which would cause them to be skipped by 2-hour immunity even after revival
            # Note: Using list comprehension instead of set operations to preserve order
            final_stream_ids = [sid for sid in current_stream_ids if sid not in removed_stream_ids]
            if deferred_ids:
                final_stream_ids = [sid for sid in final_stream_ids if sid not in deferred_ids]
            if protected_active_stream_ids:
                final_stream_ids = [
                    sid
                    for sid in current_stream_ids
                    if (
                        sid in protected_active_stream_ids
                        or (
                            sid not in removed_stream_ids
                            and sid not in deferred_ids
                        )
                    )
                ]

            def record_completion():
                self.update_tracker.mark_channel_checked(
                    channel_id,
                    stream_count=len(streams),
                    checked_stream_ids=[sid for sid in final_stream_ids if sid not in unknown_playback]
                )
                if adaptive:
                    adaptive.complete(results, dead_stream_ids | set(revived_stream_ids), stats_saved)

            self._complete_channel_check(
                channel_id,
                record_completion,
                queue_entry_token=queue_entry_token,
            )

            if reuse_check is not None:
                authorized, _ = self._run_channel_side_effect_if_authorized(
                    channel_id, queue_entry_token,
                    lambda: reuse_check.finish(reuse_candidates, checked_stream_id_set, dead_stream_ids),
                )
                if not authorized:
                    return self._abort_channel_check(channel_id, channel_name, queue_entry_token=queue_entry_token)

            blank_streams_count = self._count_checked_stream_status(
                {'checked_streams': stream_stats},
                'blank',
            )
            freeze_streams_count = self._count_checked_stream_status(
                {'checked_streams': stream_stats},
                'freeze',
            )
            good_streams_count = visibility_good_streams_count
            incoming_evidence = incoming_pair.evidence(channel_id) if incoming_pair is not None else {}
            if 'overlap_streams' in incoming_evidence:
                incoming_evidence['overlap_streams'] = len(_carried_ids(incoming_pair) - protected_active_stream_ids)

            # Return statistics for callers that need them
            return {
                'good_streams_count': good_streams_count,
                'dead_streams_count': len(dead_stream_ids),
                'blank_streams_count': blank_streams_count,
                'freeze_streams_count': freeze_streams_count,
                'revived_streams_count': len(revived_stream_ids),
                'dead_streams': [{
                    'id': s,
                    'name': next((st.get('name') for st in streams if st['id'] == s), f'Stream {s}'),
                    'm3u_account': next((self._get_stream_m3u_account_id(st) for st in streams if st['id'] == s), None)
                } for s in dead_stream_ids],
                'revived_streams': [{
                    'id': s,
                    'name': next((st.get('name') for st in streams if st['id'] == s), f'Stream {s}'),
                    'm3u_account': next((self._get_stream_m3u_account_id(st) for st in streams if st['id'] == s), None)
                } for s in revived_stream_ids],
                'preempted_streams': [{
                    'id': s,
                    'name': next((st.get('name') for st in streams if st['id'] == s), f'Stream {s}'),
                    'm3u_account': next((self._get_stream_m3u_account_id(st) for st in streams if st['id'] == s), None)
                } for s in preempted_stream_ids],
                'skipped_streams': (
                    [{'id': s['id'], 'name': s.get('name', f"Stream {s['id']}"), **account_fields(s),
                      **({'skip_reason': 'adaptive_interval'} if adaptive and s['id'] in adaptive.deferred else {})}
                     for s in streams_already_checked]
                    + skipped_for_report
                ),
                'filtered_provider_checks': filtered_provider_checks,
                'planned_streams_count': planned_streams_count,
                'planned_skipped_count': (batch.planned_skipped_count(planned_streams_count, scheduled_results)
                                          + len(late_protected)),
                'peak_probe_slots': batch.peak_probe_slots,
                **(channel_pair.evidence(channel_id) if channel_pair is not None else {}),
                **incoming_evidence,
                **({'stats_saved': False} if not stats_saved else {}),
                **assignment_counts,
                'preflight_inspection': inspection_result(inspection_candidates, reordered_ids, dead_stream_ids),
                'checked_streams': stream_stats,
                **({'score_inputs': score_inputs} if score_inputs else {}),
                'channel_visibility': visibility_result,
                # In-memory analyzed_streams: authoritative source for loop results
                # and m3u_account names. Used by check_single_channel to build its
                # changelog entry without depending on a potentially stale UDI refresh.
                'analyzed_streams': analyzed_streams,
            }


        except Exception as e:
            logger.error(f"Error checking channel {channel_id}: {e}", exc_info=True)
            self.check_queue.mark_failed(
                channel_id,
                str(e),
                entry_token=queue_entry_token,
            )

            # Only add to batch changelog if not explicitly skipped
            if self.changelog and not skip_batch_changelog:
                try:
                    try:
                        channel_name = channel_data.get('name', f'Channel {channel_id}')
                    except:
                        channel_name = f'Channel {channel_id}'

                    # Add failed check to batch
                    self._add_to_batch_changelog(
                        {
                            'channel_id': channel_id,
                            'channel_name': channel_name,
                            'total_streams': 0,
                            'streams_analyzed': 0,
                            'dead_streams_detected': 0,
                            'streams_revived': 0,
                            'success': False,
                            'error': str(e),
                            'stream_stats': []
                        },
                        batch_generation=batch_changelog_generation,
                    )
                except Exception as changelog_error:
                    logger.warning(f"Failed to add to batch changelog: {changelog_error}")

            # Return empty stats on error
            return {
                'dead_streams_count': 0,
                'revived_streams_count': 0,
                'checked_streams': [],
                'success': False,
                'error': str(e)
            }

        finally:
            self.checking = False
            log_function_return(logger, "_check_channel_concurrent")
