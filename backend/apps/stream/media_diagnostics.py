"""On-demand diagnostics using disposable, locally generated media only.

The caller owns the idle check and run lock. No provider URLs, checker state,
custom FFmpeg arguments or raw tool output enter the results.
"""

import json
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
import time

from apps.stream.stream_check_utils import _get_ffmpeg_hwaccel_args, _resolve_ffmpeg_hwaccel_config


_TOTAL_SECONDS = 20
_STEP_SECONDS = 5
_TOOLS_ACTION = "Check that the container includes the StreamFlow FFmpeg and FFprobe builds."
_GPU_ACTION = "Check the selected decoder, device mapping and host driver, then repeat the test."
_GPU_FORMATS = {
    "cuda": "cuda", "vaapi": "vaapi", "qsv": "qsv", "vdpau": "vdpau",
    "dxva2": "dxva2_vld", "d3d11va": "d3d11", "videotoolbox": "videotoolbox_vld",
}


def _result(key, title, status, detail, action=None):
    row = {"id": "media_" + key, "title": title, "status": status, "detail": detail}
    if action:
        row["action"] = action
    return row


def _run(command, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise subprocess.TimeoutExpired(command[0], _TOTAL_SECONDS)
    return subprocess.run(
        command, stdin=subprocess.DEVNULL, capture_output=True, check=True,
        encoding="utf-8", errors="replace", timeout=min(_STEP_SECONDS, remaining),
    )


def _make_clip(ffmpeg, path, codec, deadline):
    # A black, still H.264 clip and a moving HEVC control. Each contains the
    # same two tracks so the decoder must actually select the intended one.
    black = codec == "h264"
    source = ("color=c=black:" if black else "testsrc2=") + "size=320x192:rate=25:duration=1.6"
    encoder = ["-c:v", "libx264"] if black else [
        "-c:v", "libx265", "-x265-params", "pools=none:frame-threads=1:log-level=error",
    ]
    _run([
        ffmpeg, "-nostdin", "-v", "error", "-filter_threads", "1",
        "-f", "lavfi", "-i", source,
        "-f", "lavfi", "-i", "sine=frequency=880:sample_rate=48000:duration=1.6",
        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=1.6",
        "-map", "0:v", "-map", "1:a", "-map", "2:a",
        *encoder, "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-threads:v", "1",
        "-c:a", "aac", "-b:a", "64k", "-threads:a", "1", "-t", "1.6", str(path),
    ], deadline)


def _metadata(ffprobe, path, codec, deadline):
    result = _run([
        ffprobe, "-v", "error", "-protocol_whitelist", "file",
        "-show_entries", "stream=codec_name,codec_type,width,height,avg_frame_rate,bit_rate",
        "-of", "json", "-i", str(path),
    ], deadline)
    streams = json.loads(result.stdout)["streams"]
    video, tone, silence = streams
    if (
        video["codec_type"] != "video" or video["codec_name"] != codec
        or (video["width"], video["height"], video["avg_frame_rate"]) != (320, 192, "25/1")
        or any(track["codec_type"] != "audio" or track["codec_name"] != "aac" for track in (tone, silence))
    ):
        raise ValueError("Unexpected test clip metadata")
    bitrate = int(video["bit_rate"])
    if not 0 < bitrate < 100_000_000:
        raise ValueError("Invalid test clip bitrate")
    return f"320 × 192, 25 fps, {bitrate / 1000:.1f} kb/s video and two AAC tracks."


def _decode(ffmpeg, path, deadline, *, input_args, output_args, debug=False):
    result = _run([
        ffmpeg, "-hide_banner", "-nostdin", "-nostats", "-xerror",
        "-abort_on", "empty_output+empty_output_stream",
        "-loglevel", "debug" if debug else "info", "-progress", "pipe:1",
        "-filter_threads", "1", "-threads:v", "1", "-protocol_whitelist", "file",
        *input_args, "-i", str(path), "-map", "0:v:0", *output_args, "-f", "null", "-",
    ], deadline)
    progress = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    if progress.get("progress") != "end" or int(progress.get("frame", 0)) != 40:
        raise ValueError("Incomplete decode")
    return result.stderr


def _cpu(ffmpeg, path, codec, deadline):
    black = codec == "h264"
    output = _decode(ffmpeg, path, deadline, input_args=["-hwaccel", "none"], output_args=[
        "-map", "0:a:1" if black else "0:a:0",
        "-vf", "blackdetect=d=0.4,freezedetect=n=0.002:d=0.4",
        "-af", "silencedetect=n=-50dB:d=0.4",
    ])
    markers = ("black_start:", "freeze_start:", "silence_start:")
    if any((marker in output) != black for marker in markers):
        raise ValueError("Unexpected filter readings")
    if black:
        return "40 frames decoded. Black video, frozen frames and silence on track 2 detected."
    return "40 moving frames decoded with tone on track 1. No false black, freeze or silence alerts."


def _gpu(ffmpeg, path, hardware, deadline):
    mode = hardware["mode"]
    args = _get_ffmpeg_hwaccel_args(hardware)
    if mode in {"cuda", "qsv", "vaapi"}:
        # A software frame cannot pass hwdownload. Explicitly require the
        # configured device's hardware surfaces for the 8-bit test fixture.
        _decode(ffmpeg, path, deadline, input_args=[*args, "-hwaccel_output_format", mode],
                output_args=["-an", "-vf", "hwdownload,format=nv12"])
        return mode
    # With auto selection FFmpeg may silently fall back to software. Inspect
    # the last format actually selected, never the list of available devices.
    log = _decode(ffmpeg, path, deadline, input_args=args, output_args=["-an"], debug=True)
    formats = re.findall(r"Format (\w+) chosen by get_format\(\)", log)
    for backend, pixel_format in _GPU_FORMATS.items():
        if mode in ("auto", backend) and formats and formats[-1] == pixel_format:
            return backend
    return None


_STEP_ERRORS = (OSError, ValueError, TypeError, KeyError, subprocess.CalledProcessError)


def _check_clip(rows, ffmpeg, ffprobe, folder, codec, hardware, deadline):
    title = "H.264" if codec == "h264" else "HEVC"
    path = folder / (codec + ".mp4")
    try:
        _make_clip(ffmpeg, path, codec, deadline)
    except _STEP_ERRORS:
        rows.append(_result(codec, title + " test clip", "error",
                            "FFmpeg could not generate the local clip.", _TOOLS_ACTION))
        return

    if ffprobe:
        try:
            detail = _metadata(ffprobe, path, codec, deadline)
            rows.append(_result(codec + "_probe", title + " · FFprobe", "ok", detail))
        except _STEP_ERRORS:
            rows.append(_result(codec + "_probe", title + " · FFprobe", "error",
                                "Could not verify resolution, frame rate, bitrate or tracks.", _TOOLS_ACTION))

    try:
        detail = _cpu(ffmpeg, path, codec, deadline)
        rows.append(_result(codec + "_cpu", title + " · FFmpeg CPU", "ok", detail))
    except _STEP_ERRORS:
        rows.append(_result(codec + "_cpu", title + " · FFmpeg CPU", "error",
                            "The decode or black, freeze and silence checks failed.", _TOOLS_ACTION))

    if hardware["enabled"]:
        try:
            backend = _gpu(ffmpeg, path, hardware, deadline)
        except _STEP_ERRORS:
            backend = None
        if backend:
            rows.append(_result(codec + "_gpu", title + " · GPU", "ok",
                                f"Verified 40 hardware-decoded frames using {backend.upper()}."))
        else:
            fallback = hardware["allow_fallback"]
            detail = "Hardware decoding was not verified. CPU fallback is " + ("allowed." if fallback else "disabled.")
            rows.append(_result(codec + "_gpu", title + " · GPU", "warning" if fallback else "error",
                                detail, _GPU_ACTION))


def run_media_diagnostics(hardware_status: dict) -> list[dict]:
    """Run only on explicit request while the application is idle."""
    deadline = time.monotonic() + _TOTAL_SECONDS
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    rows = []
    if not ffprobe:
        rows.append(_result("ffprobe", "FFprobe", "error", "FFprobe is unavailable.", _TOOLS_ACTION))
    if not ffmpeg:
        rows.append(_result("ffmpeg", "FFmpeg", "error", "FFmpeg is unavailable.", _TOOLS_ACTION))
        return rows
    config = hardware_status.get("config") if isinstance(hardware_status, dict) else None
    hardware = _resolve_ffmpeg_hwaccel_config(config)
    try:
        with TemporaryDirectory(prefix="streamflow-media-") as directory:
            for codec in ("h264", "hevc"):
                _check_clip(rows, ffmpeg, ffprobe, Path(directory), codec, hardware, deadline)
    except subprocess.TimeoutExpired:
        rows.append(_result("timeout", "Media diagnostics", "warning",
                            "The media test timed out. Remaining tests were skipped.",
                            "Retry when the system has spare capacity."))
    except OSError:
        rows.append(_result("temp", "Temporary storage", "error", "Could not prepare or clean up the test directory.",
                            "Check temporary storage permissions and free space."))
    if not isinstance(config, dict) or "enabled" not in config:
        rows.append(_result("gpu", "GPU", "unknown", "The hardware configuration is unavailable."))
    elif not hardware["enabled"]:
        rows.append(_result("gpu", "GPU", "skipped", "Hardware decoding is disabled."))
    return rows
