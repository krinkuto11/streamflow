"""Per-channel probe dispatch with unified progress and reservation context."""

import threading
from copy import deepcopy
from functools import partial

from apps.stream.silence_policy import SILENT_AUDIO_REPORT_FIELDS

from .bitrate_progress import create_bitrate_progress
from .concurrent_progress import create_concurrent_progress


def _audio_preview(service, plans, streams_by_id):
    if not any("silence_config" in plan.params for plan in plans.values()):
        return None

    def preview_silence(sample, stream_status, result):
        """Compute live progress without advancing the final measurement."""
        source = streams_by_id.get(sample.get('stream_id'))
        if not source or sample.get('cached') or sample.get('status') == 'cached':
            return result
        if 'audio_health' in sample:
            stream_status['audio_health'] = sample['audio_health']
        plan = plans[source['id']]
        silence_policy = plan.policy
        if not silence_policy:
            return result
        preview = dict(sample)
        failure = silence_policy.evaluate(preview, source, plan.evidence(service._load_stream_stats_blob(source)))
        for field in SILENT_AUDIO_REPORT_FIELDS:
            if field in preview:
                stream_status[field] = preview[field]
        return failure if failure and not result[0] else result
    return preview_silence


class ChannelProbeBatch:
    """Keep initial probes, heartbeat and bitrate callbacks on one state revision."""

    def __init__(
        self, service, *, streams, plans, analysis_params, threshold_config,
        udi, get_account_limiter, channel_id, channel_name, update_run_progress,
        priority_m3u_ids, priority_mode, profile_progress_context, scoring_weights, transition_lock=None,
    ):
        self.service = service
        self.channel_id = channel_id
        self.streams = streams
        self.peak_probe_slots = 0
        self.by_id = {s["id"]: s for s in streams if s.get("id") is not None}
        self.plans = plans
        self.analysis_params = analysis_params
        self.threshold_config = threshold_config
        self.scoring_weights = scoring_weights
        self._statuses = {
            s["id"]: {
                "id": s["id"],
                "name": s.get("name", f"Stream {s['id']}"),
                "status": "pending",
                "provider_check": dict(plans[s["id"]].report),
                "m3u_account_id": service._get_stream_m3u_account_id(s),
                "m3u_account": service._get_m3u_account_name(s.get("id"), udi)
                if hasattr(service, "_get_m3u_account_name") else "N/A",
            }
            for s in streams
        }
        account_ids = sorted({
            row["m3u_account_id"] for row in self._statuses.values()
            if row["m3u_account_id"] not in (None, "")
        }, key=str)
        # The scheduler and heartbeat publish snapshots under the same lock.
        self._lock = transition_lock or threading.RLock()
        self._progress = dict(
            _threshold_config=threshold_config,
            analysis_params=analysis_params,
            channel_id=channel_id,
            channel_name=channel_name,
            completed_count=[0],
            priority_m3u_ids=priority_m3u_ids,
            priority_mode=priority_mode,
            profile_progress_context=profile_progress_context,
            scoring_weights=scoring_weights,
            preview_silence=_audio_preview(service, plans, self.by_id),
            plans=plans,
            stream_statuses=self._statuses,
            stream_statuses_lock=self._lock,
            total_streams=len(streams),
        )
        self.callbacks = create_concurrent_progress(
            service, **self._progress,
            get_account_limiter=get_account_limiter,
            last_published_stream_status_revision=[0],
            profile_slot_account_ids=account_ids,
            stream_status_publish_lock=threading.Lock(),
            stream_status_revision=[0],
            streams_by_id=self.by_id,
            update_run_progress=update_run_progress,
        )

    def snapshot(self):
        with self._lock:
            return deepcopy(list(self._statuses.values()))

    def planned_skipped_count(self, planned_count, results):
        """Only count in-scope grace/viewer exclusions and deferred probes."""
        before_scheduling = planned_count - len(self.streams)
        deferred = {
            row["stream_id"] for row in results
            if row.get("provider_limit_skipped") or row.get("cached") or row.get("status") == "cached"
        }
        return before_scheduling + len(deferred)

    def measure(self, scheduler, *, stagger_delay, blank_check_enabled, freeze_check_enabled,
                bitrate_recheck_enabled, channel_pair=None, incoming_pair=None):
        """Resolve provider plans inside the scheduler's exact reservation."""
        analysis_params = self.analysis_params
        first_plan = self.plans[self.streams[0]["id"]]
        audio_config = (first_plan.params.get("silence_config")
                        if all(self.plans[s["id"]] is first_plan for s in self.streams) else None)

        # Measure actual concurrent invocations in this channel, outside the
        # admission loop. Never hold a telemetry lock across probe execution.
        occupancy_lock = threading.Lock()
        active = 0

        def check_source(**kwargs):
            nonlocal active
            plan = self.plans[kwargs["stream_id"]]
            with occupancy_lock:
                active += 1
                self.peak_probe_slots = max(self.peak_probe_slots, active)
            try:
                return plan.run(self.service._checker_analyze_stream, kwargs)
            finally:
                with occupancy_lock:
                    active -= 1

        schedule = scheduler.check_streams_with_limits
        self.recheck_scheduler = schedule
        if incoming_pair is not None:
            schedule = partial(incoming_pair.dispatch, self, schedule)
        if channel_pair is not None and channel_pair.started:
            schedule = partial(channel_pair.dispatch, self, schedule)
        self.basis_params = dict(
            ffmpeg_duration=analysis_params.get('ffmpeg_duration', 30),
            minimum_probe_completion_percent=self.threshold_config.get(
                'minimum_probe_completion_percent', 80,
            ),
            timeout=analysis_params.get('timeout', 30),
            retries=analysis_params.get('retries', 1),
            retry_delay=analysis_params.get('retry_delay', 10),
            user_agent=analysis_params.get('user_agent', 'VLC/3.0.14'),
            stream_startup_buffer=analysis_params.get('stream_startup_buffer', 10),
            **({'measure_startup_time': True} if (self.scoring_weights or {}).get('use_startup_time') is True else {}),
            blank_check_enabled=blank_check_enabled,
            blank_check_min_duration=analysis_params.get('blank_check_min_duration', 2.0),
            blank_check_pixel_threshold=analysis_params.get('blank_check_pixel_threshold', 0.10),
            blank_check_ratio_threshold=analysis_params.get('blank_check_ratio_threshold', 0.80),
            freeze_check_enabled=freeze_check_enabled,
            freeze_check_min_duration=analysis_params.get('freeze_check_min_duration', 5.0),
            freeze_check_noise_threshold=analysis_params.get('freeze_check_noise_threshold', 0.001),
            freeze_check_ratio_threshold=analysis_params.get('freeze_check_ratio_threshold', 0.80),
            **({'silence_config': audio_config} if audio_config else {}),
            hardware_acceleration=analysis_params.get('hardware_acceleration'),
            defer_missing_bitrate_retry=bitrate_recheck_enabled,
            retry_missing_bitrate=bitrate_recheck_enabled,
        )
        return schedule(
            streams=self.streams,
            check_function=check_source,
            progress_callback=self.callbacks.progress_callback,
            start_callback=self.callbacks.start_callback,
            defer_callback=self.callbacks.defer_callback,
            stagger_delay=stagger_delay,
            abort_event=self.service.abort_current_check,
            provider_wait_timeout=self.service.config.get("concurrent_streams.provider_wait_timeout", 300),
            capacity_transition_lock=self._lock,
            probe_slots=getattr(self.service, "_preflight_probe_slots", None),
            **self.basis_params,
        )

    def recheck(self, scheduler, results):
        """Only eligible results enter the serial bitrate phase."""
        callbacks = create_bitrate_progress(
            self.service, **self._progress,
            apply_reserved_profile_progress=self.callbacks.apply_reserved_profile_progress,
            bitrate_recheck_progress_context={"index": 0, "total": 0},
            capture_stream_statuses=self.callbacks.capture_stream_statuses,
            publish_stream_status_progress=self.callbacks.publish_stream_status_progress,
            smart_scheduler=scheduler,
            schedule_recheck=getattr(self, "schedule_recheck", None),
        )
        self.service._run_deferred_bitrate_rechecks(
            results, self.by_id, callbacks.recheck_bitrate_stream,
            abort_event=self.service.abort_current_check,
            on_start=callbacks.bitrate_recheck_started,
            on_complete=callbacks.bitrate_recheck_completed,
        )
