"""Turn a completed, multi-track audio measurement into a profile decision."""

import hashlib
import json
import math

from apps.core.probe_completion import probe_window_completion
from apps.core.stream_stats_utils import DeadStreamResult
from apps.stream.silence_settings import normalize_silence_settings


_MEASUREMENT_FIELDS = (
    "silent_audio_probe_ran", "silent_audio_detected", "silent_audio_duration_secs",
    "silent_audio_ratio", "silent_audio_track_count", "silent_audio_probe_reason",
)
SILENT_AUDIO_REPORT_FIELDS = _MEASUREMENT_FIELDS + (
    "silent_audio_confirmation_count", "silent_audio_confirmed",
    "silent_audio_action", "silent_audio_confirmations",
)
SILENT_AUDIO_STATS_FIELDS = SILENT_AUDIO_REPORT_FIELDS + ("silent_audio_confirmation_fingerprint",)


def _finite(value):
    return type(value) is int or (type(value) is float and math.isfinite(value))


class SilencePolicy:
    """Evaluate only the final sample, always against the persisted prior sample.

    The evidence lives in stream_stats, never in the progress callbacks or a
    process-local counter. A retry or repeated rendering cannot advance it.
    """

    def __init__(self, profile_id, checking):
        self.config = normalize_silence_settings(checking)
        self.action = self.config["silent_audio_action"]
        self.required = self.config["silent_audio_confirmations"]
        self._profile_key = json.dumps(
            [profile_id, self.config, checking.get("minimum_probe_completion_percent", 80)],
            sort_keys=True, separators=(",", ":"),
        )

    def _fingerprint(self, source):
        # A provider may replace the URL while keeping the Dispatcharr id.
        # Store only a digest, never the URL or any provider credentials.
        key = json.dumps([self._profile_key, source["id"], source.get("url")])
        return hashlib.sha256(key.encode()).hexdigest()

    def requires_recovery(self, sample, previous, allow_revive):
        """A rematched source stays removed until a permitted, audible check."""
        return (self.action == "remove"
                and previous.get("silent_audio_confirmation_fingerprint")
                == sample["silent_audio_confirmation_fingerprint"]
                and (not allow_revive or sample.get("silent_audio_detected") is not False))

    def _detected(self, sample):
        tracks = sample.get("silent_audio_track_count")
        ratio = sample.get("silent_audio_ratio")
        duration = sample.get("silent_audio_duration_secs")
        detected = sample.get("silent_audio_detected")
        if (sample.get("silent_audio_probe_ran") is not True
                or sample.get("audio_stream_present") is not True
                or sample.get("silent_audio_probe_reason") not in (None, "none")
                or type(tracks) is not int or tracks < 1
                or not _finite(ratio) or not 0 <= ratio <= 1
                or not _finite(duration) or duration < 0
                or type(detected) is not bool):
            return None
        if detected != (ratio >= self.config["silent_audio_ratio_threshold"]):
            return None
        if detected and duration < self.config["silent_audio_min_duration_seconds"]:
            return None
        return detected

    def evaluate(self, sample, source, previous, *, cached=False):
        """Stamp report fields and return the ranking failure, if any.

        A cached result can maintain an existing demotion but can never count
        as a new confirmation or authorize a tracker/assignment change.
        """
        fingerprint = self._fingerprint(source)
        matches = previous.get("silent_audio_confirmation_fingerprint") == fingerprint
        count = previous.get("silent_audio_confirmation_count")
        if (not matches or type(count) is not int or not 0 < count <= self.required
                or self._detected(previous) is not True):
            count = 0

        if cached:
            for key in SILENT_AUDIO_STATS_FIELDS:
                sample.pop(key, None)
            if not matches:
                return None
            sample.update({key: previous[key] for key in _MEASUREMENT_FIELDS if key in previous})
        else:
            complete = (not sample.get("measurement_incomplete") and not sample.get("preempted")
                        and probe_window_completion(sample)[0])
            detected = self._detected(sample) if complete else None
            # Unknown or missing audio breaks the streak. It is neither
            # affirmative evidence of silence nor proof that sound returned.
            sample["silent_audio_detected"] = detected
            count = min(self.required, count + 1) if detected is True else 0
            sample["silent_audio_confirmation_fingerprint"] = fingerprint

        confirmed = count == self.required
        sample.update(
            silent_audio_confirmation_count=count,
            silent_audio_confirmed=confirmed,
            silent_audio_action=self.action,
            silent_audio_confirmations=self.required,
        )
        if not confirmed or self.action == "report_only":
            return None

        return DeadStreamResult(True, "low_quality", "silent_audio", {
            "action": self.action, "confirmations": count,
            "ratio": sample.get("silent_audio_ratio"),
            "duration_secs": sample.get("silent_audio_duration_secs"),
            "track_count": sample.get("silent_audio_track_count"),
        })
