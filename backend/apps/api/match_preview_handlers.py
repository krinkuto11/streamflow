"""Live match preview API handler functions extracted from web_api."""

from typing import Any, Callable

from flask import jsonify

from apps.automation.stream_matching import MatchPlan, prepare_channel
from apps.core.logging_config import setup_logging

logger = setup_logging(__name__)


def _preview_rules(config, is_dangerous_regex):
    return prepare_channel(
        config,
        name=config.get("channel_name", "Unknown Channel"),
        tvg_id=config.get("tvg_id"),
        order=config.get("match_priority_order", ["tvg", "regex"]),
        case_sensitive=config.get("case_sensitive", True),
        is_dangerous_regex=is_dangerous_regex,
    )


def test_match_live_response(
    *,
    payload: Any,
    get_streams: Callable[[], Any],
    get_m3u_accounts: Callable[[], Any],
    is_dangerous_regex: Callable[[str], bool],
):
    """Handle live stream matching preview with regex and TVG-ID priority."""
    try:
        data = payload
        if not data:
            return jsonify({"error": "Missing request body"}), 400

        max_matches = data.get("max_matches", 100)

        all_streams = get_streams()
        if not all_streams:
            return jsonify({"matches": [], "total_streams": 0})

        m3u_accounts_list = get_m3u_accounts() or []
        m3u_account_map = {
            account.get("id"): account.get("name", f"Account {account.get('id')}")
            for account in m3u_accounts_list
            if account.get("id") is not None
        }

        rules = _preview_rules(data, is_dangerous_regex)
        matches = []

        for stream in all_streams:
            if not isinstance(stream, dict):
                continue

            stream_name = stream.get("name", "")
            stream_id = stream.get("id")
            if not stream_name:
                continue

            stream_tvg_id = stream.get("tvg_id")
            stream_m3u_account = stream.get("m3u_account")

            detail = rules.match_details(stream_name, stream_m3u_account, stream_tvg_id, preview=True)
            if detail:
                match_source, priority, matched_pattern = detail
                matches.append(
                    {
                        "stream_id": stream_id,
                        "stream_name": stream_name,
                        "stream_tvg_id": stream_tvg_id,
                        "m3u_account_name": m3u_account_map.get(stream_m3u_account),
                        "source": match_source,
                        "priority": priority,
                        "matched_pattern": matched_pattern,
                    }
                )

                if len(matches) >= max_matches:
                    break

        return jsonify(
            {
                "matches": matches,
                "total_tested_streams": len(all_streams),
                "total_matches": len(matches),
            }
        )
    except Exception as exc:
        logger.error(f"Error testing match live: {exc}")
        return jsonify({"error": "Internal Server Error"}), 500


def bulk_match_count_response(
    *,
    payload: Any,
    get_streams: Callable[[], Any],
    get_m3u_accounts: Callable[[], Any],
    is_dangerous_regex: Callable[[str], bool],
):
    """Handle bulk regex match count for multiple channels in one stream pool scan.

    Accepts an array of channel configs and returns per-channel match counts.
    The stream pool is fetched once and shared across all channel evaluations,
    making this significantly cheaper than N individual test-match-live calls.

    Request body:
        {
            "channels": [
                {
                    "channel_id": 7200,
                    "channel_name": "Fox News",
                    "tvg_id": "FoxNews.us",
                    "match_by_tvg_id": false,
                    "regex_patterns": [{"pattern": "Fox News.*", "m3u_accounts": null}],
                    "match_priority_order": ["tvg", "regex"],
                    "case_sensitive": true
                },
                ...
            ]
        }

    Response:
        {
            "counts": {"7200": 47, "7201": 12},
            "total_streams": 12847
        }

    Channels with no effective patterns are omitted from counts entirely;
    the frontend handles the display of '—' for those.
    """
    try:
        data = payload
        if not data:
            return jsonify({"error": "Missing request body"}), 400

        channel_configs = data.get("channels", [])
        if not channel_configs:
            return jsonify({"counts": {}, "total_streams": 0})

        # Fetch stream pool once — shared across all channel evaluations
        all_streams = get_streams(log_result=False)
        if not all_streams:
            return jsonify({"counts": {}, "total_streams": 0})

        channels = {}
        for config in channel_configs:
            channel_id = config.get("channel_id")
            if channel_id is None:
                continue
            # Keep zero counts for invalid or suppressed rules and omit unconfigured channels.
            patterns = config.get("regex_patterns")
            if patterns is None:
                patterns = config.get("regex", [])
            has_regex = any(isinstance(p, (str, dict)) for p in patterns)
            if not has_regex and not (config.get("match_by_tvg_id") and config.get("tvg_id")):
                continue
            channels[str(channel_id)] = _preview_rules(config, is_dangerous_regex)

        counts = dict.fromkeys(channels, 0)
        if channels:
            plan = MatchPlan(channels)
            for stream in all_streams:
                if not isinstance(stream, dict) or not stream.get("name"):
                    continue
                for channel_id in plan.match(stream["name"], stream.get("m3u_account"), stream.get("tvg_id")):
                    counts[channel_id] += 1

        return jsonify(
            {
                "counts": counts,
                "total_streams": len(all_streams),
            }
        )
    except Exception as exc:
        logger.error(f"Error computing bulk match counts: {exc}")
        return jsonify({"error": "Internal Server Error"}), 500
