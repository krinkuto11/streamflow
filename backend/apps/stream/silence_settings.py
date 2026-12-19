"""Profile settings for silence detection during a normal quality probe."""

SILENCE_DEFAULTS = {
    "silent_audio_check_enabled": False,
    "silent_audio_noise_db": -50,
    "silent_audio_min_duration_seconds": 10,
    "silent_audio_ratio_threshold": 0.9,
    "silent_audio_confirmations": 2,
    "silent_audio_action": "report_only",
}

_BOUNDS = {
    "silent_audio_noise_db": (-90, -20),
    "silent_audio_min_duration_seconds": (1, 120),
    "silent_audio_ratio_threshold": (0.01, 1),
    "silent_audio_confirmations": (1, 10),
}


def normalize_silence_settings(config, *, strict=False):
    """Reject invalid API values. A malformed stored policy cannot remove streams."""
    settings = SILENCE_DEFAULTS.copy()
    if not isinstance(config, dict):
        return settings
    settings.update((key, config[key]) for key in settings if key in config)
    try:
        if type(settings["silent_audio_check_enabled"]) is not bool:
            raise ValueError("silent_audio_check_enabled must be a boolean")
        if settings["silent_audio_action"] not in ("report_only", "demote", "remove"):
            raise ValueError("silent_audio_action must be report_only, demote or remove")
        for key, (low, high) in _BOUNDS.items():
            value = settings[key]
            integer = isinstance(SILENCE_DEFAULTS[key], int)
            if type(value) not in (int, float) or not low <= value <= high or (integer and int(value) != value):
                kind = "an integer" if integer else "a number"
                raise ValueError(f"{key} must be {kind} between {low} and {high}")
            settings[key] = int(value) if integer else float(value)
    except ValueError:
        if strict:
            raise
        return SILENCE_DEFAULTS.copy()
    return settings
