"""Read-only automation profile assignment preview from local inventory."""


def profile_impact(profile_id, channels, periods, assignments):
    """Match channel, group and EPG mappings with the same override order as the runner."""
    target = str(profile_id)
    by_period = {str(period["id"]): period for period in periods}
    rows = []
    for channel in channels:
        cid = str(channel["id"])
        group = channel.get("channel_group_id")
        if group is None:
            group = channel.get("group_id")
        gid = str(group) if group is not None else None
        reasons = []
        for key, label in (("assignments", "Profile"), ("epg_scheduled_assignments", "EPG")):
            own = assignments["channel_" + key].get(cid)
            inherited = assignments["group_" + key].get(gid)
            if str(own or inherited) == target:
                reasons.append({"kind": label, "source": "channel" if own else "group"})

        direct = assignments["channel_period_assignments"].get(cid, {})
        inherited = assignments["group_period_assignments"].get(gid, {})
        for pid, assigned in {**inherited, **direct}.items():
            if str(assigned) != target:
                continue
            period = by_period.get(str(pid))
            if period is None:
                continue
            reasons.append({
                "kind": "Period", "source": "channel" if pid in direct else "group",
                "period_id": str(pid), "name": period.get("name"),
                "enabled": period.get("enabled") is not False,
            })
        if reasons:
            rows.append({"id": channel["id"], "name": channel.get("name"),
                         "group_id": group, "assignments": reasons})
    rows.sort(key=lambda row: (str(row["name"] or "").casefold(), str(row["id"])))
    return {"profile_id": target, "channels": rows, "total": len(rows)}
