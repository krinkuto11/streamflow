"""Profile decisions and stream eligibility before any reservations."""

import logging

from apps.core.stream_stats_utils import parse_bitrate_value

logger = logging.getLogger("apps.stream.stream_checker_service")


def removes_dead_streams(checking):
    """Only explicit opt-in permits removal at matching and checking time."""
    return checking.get("remove_dead_streams") is True


def retained_check_passed(sample, *, assigned_ids, checked_ids):
    """Only a successful new measurement can clear a retained source's failure."""
    sid = sample.get('stream_id')
    return (
        sid in assigned_ids and sid in checked_ids
        and (parse_bitrate_value(sample.get('bitrate_kbps')) or 0) > 0
        and not sample.get('failed_quality_check')
        and not sample.get('error')
        and sample.get('quality_reason') in (None, '', 'none')
        and not sample.get('measurement_incomplete')
        and not sample.get('bitrate_recheck_required')
        and not sample.get('bitrate_preserved_from_previous_measurement')
        and not sample.get('preempted')
        and not (sample.get('visual_probe_ran') and sample.get('visual_probe_completed') is False)
    )


def resolve_single_profile(automation_config, channel_id, channel_name, channel_group_id,
                           *, forced_profile_id, is_epg_scheduled):
    """Prefer a selected profile, then scheduled EPG and active periods.

    The historical single-channel defaults apply only to installations without
    configured profiles. Callers must still stop on unassigned channels.
    """
    profile = None
    legacy_default_profile = False
    if forced_profile_id:
        profile = automation_config.get_profile(forced_profile_id)
        if profile:
            logger.info(
                f"Channel {channel_name}: using explicitly selected profile "
                f"'{profile.get('name')}' (id={forced_profile_id})"
            )
        else:
            logger.warning(
                f"Channel {channel_name}: forced_profile_id={forced_profile_id!r} "
                f"not found — falling back to standard resolution"
            )

    # Step 1: EPG scheduled profile override (EPG-triggered checks only)
    if profile is None and is_epg_scheduled:
        epg_profile = automation_config.get_effective_epg_scheduled_profile(channel_id, channel_group_id)
        if epg_profile:
            profile = epg_profile
            logger.info(f"Channel {channel_name}: using EPG scheduled profile '{epg_profile.get('name')}'")

    # Step 2: Active period-based profile
    if profile is None:
        config = automation_config.get_effective_configuration(channel_id, channel_group_id)
        profile = config.get('profile') if config else None

    # Preserve the existing legacy fallback for unconfigured installations.
    if profile is None:
        try:
            existing_profiles = automation_config.get_all_profiles(include_inactive=True)
        except TypeError:
            existing_profiles = automation_config.get_all_profiles()
        except Exception:
            existing_profiles = []

        if not existing_profiles:
            logger.info(
                f"Channel {channel_name}: using legacy single-channel default profile "
                "because no automation profiles are configured"
            )
            profile = {
                'name': 'Legacy Single Channel Default',
                'm3u_update': {'enabled': True},
                'stream_matching': {'enabled': True},
                'stream_checking': {
                    'enabled': True,
                    'grace_period': False,
                    'allow_revive': False,
                },
            }
            legacy_default_profile = True
    return profile, legacy_default_profile


def partition_streams(streams, *, protected_ids, target_ids, check_all, checked_ids):
    """Preserve input order and normalize mixed target IDs once per channel.

    An explicit empty target list means reuse only, even when force is set.
    Playing sources participate in neither probing nor cached ranking.
    """
    targets = None if target_ids is None else {str(item) for item in target_ids}
    pending, cached = [], []
    planned = 0
    for stream in streams:
        sid = stream["id"]
        targeted = targets is None or str(sid) in targets
        if targeted:
            planned += 1
        if sid in protected_ids:
            continue
        selected = targeted if targets is not None else check_all or sid not in checked_ids
        (pending if selected else cached).append(stream)
    return pending, cached, planned
