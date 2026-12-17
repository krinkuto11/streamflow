"""Optional, additive audio codec points for a single input track."""

AUDIO_CODEC_GROUPS = frozenset({
    "eac3", "ac3", "aac", "aac_latm", "mp2", "mp3",
    "ac4", "mpegh_3d_audio", "dts", "truehd",
    "opus", "vorbis", "flac", "alac", "pcm", "wma", "other",
})
_ALIASES = {
    "ac-3": "ac3", "ec-3": "eac3", "e-ac-3": "eac3", "e-ac3": "eac3",
    "ac-4": "ac4", "aac-latm": "aac_latm", "mp4a": "aac", "dca": "dts",
    "libmpeghdec": "mpegh_3d_audio", "libopus": "opus", "libvorbis": "vorbis",
}


def _valid_points(value):
    # The bounds also exclude NaN and infinity.
    return type(value) in (float, int) and 0 <= value <= 1


def normalize_scoring_weights(weights, *, strict=False):
    """Preserve unrelated settings. Omit neutral bonuses in stored profiles."""
    if not isinstance(weights, dict):
        if strict and weights is not None:
            raise ValueError("scoring_weights must be an object")
        return None
    if "audio_codecs" not in weights:
        return weights
    raw = weights["audio_codecs"]
    if not isinstance(raw, dict):
        if strict:
            raise ValueError("scoring_weights.audio_codecs must be an object")
        raw = {}
    points = {}
    for key, value in raw.items():
        if key not in AUDIO_CODEC_GROUPS:
            if strict:
                raise ValueError("Unsupported key in scoring_weights.audio_codecs")
            continue
        if not _valid_points(value):
            if strict:
                raise ValueError(f"scoring_weights.audio_codecs.{key} must be a number from 0 to 1")
            continue
        if value:
            points[key] = value
    result = dict(weights)
    if points:
        result["audio_codecs"] = points
    else:
        result.pop("audio_codecs")
    return result


def audio_codec_points(stream, weights):
    """A missing track cannot earn a bonus, even if a stale codec is cached."""
    if stream.get("audio_stream_present") is False:
        return 0
    codec = stream.get("audio_codec")
    name = codec.strip().lower() if isinstance(codec, str) else ""
    if name in ("", "n/a", "unknown", "none", "null") and stream.get("audio_stream_present") is not True:
        return 0
    name = _ALIASES.get(name, name)
    if name.startswith("pcm_"):
        name = "pcm"
    elif name.startswith("wma"):
        name = "wma"
    value = weights.get(name if name in AUDIO_CODEC_GROUPS else "other", 0)
    return value if _valid_points(value) else 0
