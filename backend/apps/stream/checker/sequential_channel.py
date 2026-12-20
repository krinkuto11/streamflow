"""Sequential channel responsibilities for the shared StreamCheckerService instance."""

from typing import List, Optional


class CheckerSequentialChannelMixin:
    def _probe_sequential_stream(self, *, stream, udi, **params):
        # Production sequential probes use the same admission and exact URL
        # reservation as parallel/one-off checks, including bitrate retries.
        if getattr(type(udi), 'supports_provider_profile_access', False) is not True:
            return self._checker_analyze_stream(**params)
        for key in ('stream_url', 'stream_id', 'stream_name'):
            params.pop(key, None)
        results = self._run_capacity_limited_stream_probes([stream], udi=udi, **params)
        if results:
            return results[0]
        return {'stream_id': stream['id'], 'stream_name': stream.get('name'),
                'stream_url': stream.get('url'), 'status': 'SKIPPED_PROVIDER_LIMIT',
                'provider_limit_skipped': True, 'cached': False,
                'skipped_reason': 'provider_permissions_unverified'}

    def _check_channel_sequential(
        self,
        channel_id: int,
        skip_batch_changelog: bool = False,
        target_stream_ids: Optional[List[str]] = None,
        forced_profile_id: Optional[str] = None,
        provider_limit_override: bool = False,
        run_mode: Optional[str] = None,
        is_single_channel_check: bool = False,
        force_check_override: Optional[bool] = None,
        force_check_generation: Optional[int] = None,
        batch_changelog_generation: Optional[int] = None,
        queue_entry_token: Optional[int] = None,
    ):
        """Check and reorder streams for a specific channel using sequential checking.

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
            force_check_override: Explicit force intent owned by this direct
                                  operation. ``None`` consumes the persistent
                                  worker-queue flag.
            batch_changelog_generation: Queue batch token used to reject
                                  changelog writes after that batch is cleared.
            queue_entry_token: Exact queue activation identity used to reject
                                  stale terminal writes after clear/requeue.
        """
        # Use the shared profile reservations and queue ownership with a single slot.
        return self._check_channel_concurrent(
            channel_id,
            skip_batch_changelog=skip_batch_changelog,
            target_stream_ids=target_stream_ids,
            forced_profile_id=forced_profile_id,
            provider_limit_override=provider_limit_override,
            run_mode=run_mode,
            is_single_channel_check=is_single_channel_check,
            global_limit_override=1,
            force_check_override=force_check_override,
            force_check_generation=force_check_generation,
            batch_changelog_generation=batch_changelog_generation,
            queue_entry_token=queue_entry_token,
        )
