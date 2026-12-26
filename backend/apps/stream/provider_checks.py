"""Per-account probe options, resolved once per channel before scheduling."""

import hashlib
import json
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from apps.stream.audio_health import health_settings
from apps.stream.silence_policy import SilencePolicy

_SWITCHES = {
    "blank_check_enabled": "black",
    "freeze_check_enabled": "freeze",
    "silent_audio_check_enabled": "silence",
    "audio_health_enabled": "audio health",
    "require_audio_track": "required audio",
    "bitrate_recheck_enabled": "bitrate recheck",
}
_LIMITS = {"ffmpeg_duration": (5, 120), "timeout": (5, 120), "retries": (0, 5)}
_BASIC = {
    "ffmpeg_duration": 15, "blank_check_enabled": False, "freeze_check_enabled": False,
    "silent_audio_check_enabled": False, "require_audio_track": False, "audio_health_enabled": False,
}


def _scope(url):
    endpoint = str(url or "").strip().rstrip("/")
    return hashlib.sha256(endpoint.encode()).hexdigest() if endpoint else ""


def dispatcharr_scope():
    """Guard against applying the same account numbers on another endpoint."""
    from apps.core.auth import _get_base_url

    return _scope(_get_base_url())


def current_provider_choices(fetcher_factory):
    """Never bind cached names from an earlier connection to the current endpoint."""
    scope = dispatcharr_scope()
    if not scope:
        return [], ""
    try:
        fetcher = fetcher_factory()
        if _scope(fetcher.base_url) != scope:
            return [], ""
        accounts = fetcher.fetch_m3u_accounts()
        if not accounts or dispatcharr_scope() != scope:
            return [], ""
        return [
            {"id": a["id"], "name": a.get("name")} for a in accounts
            if a.get("is_active") is True
        ], scope
    except Exception:
        # The rest of the profile can still be edited during a Dispatcharr outage.
        return [], ""


def validate_overrides(value):
    if value == {}:
        return
    if (not isinstance(value, dict) or set(value) != {"scope", "accounts"}
            or not isinstance(value["scope"], str) or not re.fullmatch("[a-f0-9]{64}", value["scope"])
            or not isinstance(value["accounts"], dict)):
        raise ValueError("provider_overrides requires an instance scope and accounts")
    for account, rule in value["accounts"].items():
        if not isinstance(account, str) or not re.fullmatch("[1-9][0-9]*", account):
            raise ValueError("provider_overrides requires positive M3U account IDs")
        if rule == {"mode": "basic"}:
            continue
        if not isinstance(rule, dict) or rule.get("mode") != "custom":
            raise ValueError("provider_overrides requires a basic or custom rule")
        for key, option in rule.items():
            if key == "mode":
                continue
            if key in _SWITCHES and type(option) is bool:
                continue
            if key in _LIMITS and type(option) is int:
                low, high = _LIMITS[key]
                if low <= option <= high:
                    continue
            if key == "hardware_acceleration" and option in ("cpu", "configured"):
                continue
            raise ValueError(f"Invalid provider_overrides option {key}")


@dataclass(frozen=True)
class ProbePlan:
    thresholds: dict
    params: dict
    policy: object
    report: dict
    fingerprint: str

    def matches(self, stats):
        # Pre-upgrade default checks have no key. Never reuse them as an override.
        previous = stats.get("provider_check_fingerprint")
        return previous == self.fingerprint if previous else self.report["mode"] == "standard"

    def evidence(self, stats):
        return stats if self.matches(stats) else {}

    def run(self, analyze, kwargs, *, recheck=False):
        kwargs = dict(kwargs)
        for key, value in self.params.items():
            if not recheck or key in ("ffmpeg_duration", "timeout", "hardware_acceleration"):
                kwargs[key] = value
        if not recheck and "silence_config" not in self.params:
            kwargs.pop("silence_config", None)
        started = time.monotonic()
        result = analyze(**kwargs)
        if isinstance(result, dict) and not result.get("cached"):
            # Timestamp the original probe, independent of later bitrate-only retries.
            if (not recheck and not result.get("provider_limit_skipped")
                    and result.get("status") not in ("cached", "skipped", "viewer_preempted")):
                result["_probe_checked_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            report = dict(self.report, analysis_s=round(time.monotonic() - started, 3))
            for key, field in (
                ("media_s", "probe_media_seconds"), ("probe_s", "elapsed_time"),
                ("visual_s", "visual_probe_elapsed_time"), ("fallback_s", "ffprobe_fallback_elapsed_time"),
            ):
                if type(result.get(field)) in (int, float):
                    report[key] = round(result[field], 3)
            report["retries"] = max(0, (result.get("attempts") or 1) - 1)
            result["_allow_bitrate_recheck"] = self.params["retry_missing_bitrate"]
            result["provider_check"] = report
            result["provider_check_fingerprint"] = self.fingerprint
        return result


def provider_options(rule):
    """Resolve the same per-account settings for a live probe and an offline replay."""
    return _BASIC if rule.get("mode") == "basic" else rule


def build_plans(streams, checking, profile_id, analysis, thresholds, recheck_enabled):
    """Keep reservation, URL rewriting and viewer preemption in the shared scheduler."""
    overrides = checking.get("provider_overrides", {})
    try:
        validate_overrides(overrides)
    except ValueError:
        overrides = {}
    rules = overrides["accounts"] if overrides and overrides["scope"] == dispatcharr_scope() else {}
    plans, by_account = {}, {}
    for stream in streams:
        account = stream.get("m3u_account_id")
        if account in (None, ""):
            account = stream.get("m3u_account")
        key = str(account) if str(account) in rules else None
        if key not in by_account:
            rule = rules.get(key, {})
            mode = rule.get("mode", "standard")
            options = provider_options(rule)
            effective = {**checking, **options}
            recheck = options.get("bitrate_recheck_enabled", recheck_enabled)
            params = {name: options[name] for name in _LIMITS if name in options}
            if "hardware_acceleration" in options:
                params["hardware_acceleration"] = {
                    **(analysis.get("hardware_acceleration") or {}),
                    "enabled": options["hardware_acceleration"] == "configured",
                }
            limits = dict(thresholds)
            for name, threshold in (("blank_check_enabled", "treat_blank_as_dead"),
                                    ("freeze_check_enabled", "treat_freeze_as_dead"),
                                    ("require_audio_track", "require_audio_track")):
                if name in options:
                    limits[threshold] = options[name]
            params.update(
                blank_check_enabled=effective.get("blank_check_enabled") is True,
                freeze_check_enabled=effective.get("freeze_check_enabled") is True,
                defer_missing_bitrate_retry=recheck,
                retry_missing_bitrate=recheck,
            )
            switches = {name: effective.get(name) is True for name in _SWITCHES}
            switches["bitrate_recheck_enabled"] = recheck
            health = health_settings(effective)
            switches["audio_health_enabled"] = bool(health)
            report = {
                "mode": mode, "duration_s": params.get("ffmpeg_duration", analysis.get("ffmpeg_duration", 30)),
                "skipped": [label for name, label in _SWITCHES.items() if not switches[name]],
            }
            policy = None
            if switches["silent_audio_check_enabled"]:
                candidate = SilencePolicy(profile_id, effective)
                if candidate.config["silent_audio_check_enabled"]:
                    policy = candidate
            if health or policy:
                params["silence_config"] = {**(policy.config if policy else {}), **health}
            signature = [key, overrides.get("scope") if key else None, mode, switches, limits,
                         {**analysis, **params}]
            fingerprint = hashlib.sha256(json.dumps(signature, sort_keys=True, default=str).encode()).hexdigest()
            if key and policy:
                # A changed sample window or provider must begin a new confirmation streak.
                policy = SilencePolicy([profile_id, fingerprint], effective)
            by_account[key] = ProbePlan(limits, params, policy, report, fingerprint)
        plans[stream["id"]] = by_account[key]
    return plans
