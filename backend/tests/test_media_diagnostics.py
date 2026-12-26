"""Exercise command boundaries and result interpretation without running media tools."""

import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest.mock import Mock

import pytest

from apps.stream import media_diagnostics as media


_PRIVATE = "https://private.invalid/secret-key"
_PROGRESS = "frame=1\nprogress=continue\nframe=40\nprogress=end\n"
_DETECTIONS = "black_start:0\nlavfi.freezedetect.freeze_start: 0\nsilence_start: 0"


def _simulated(command, **kwargs):
    assert kwargs["check"] is True and kwargs["stdin"] == subprocess.DEVNULL
    assert 0 < kwargs["timeout"] <= 5
    if "lavfi" in command:
        # A marker file also verifies cleanup of nonempty test directories.
        Path(command[-1]).touch()
        return subprocess.CompletedProcess(command, 0)
    assert command[command.index("-protocol_whitelist") + 1] == "file"
    clip = Path(command[command.index("-i") + 1])
    assert clip.exists()
    if command[0] == "ffprobe":
        video = {
            "codec_type": "video", "codec_name": clip.stem,
            "width": 320, "height": 192, "avg_frame_rate": "25/1", "bit_rate": "49028",
        }
        track = {"codec_type": "audio", "codec_name": "aac"}
        return subprocess.CompletedProcess(command, 0, json.dumps({"streams": [video, track, track]}))
    markers = _DETECTIONS if clip.stem == "h264" and "0:a:1" in command else ""
    return subprocess.CompletedProcess(command, 0, _PROGRESS, markers + "\n" + _PRIVATE)


@pytest.fixture(autouse=True)
def runner(monkeypatch, tmp_path):
    mock = Mock(side_effect=_simulated)
    monkeypatch.setattr(media.subprocess, "run", mock)
    monkeypatch.setattr(media.shutil, "which", lambda name: name)
    monkeypatch.setattr(media, "TemporaryDirectory", lambda **kw: TemporaryDirectory(dir=tmp_path, **kw))
    monkeypatch.setenv("FFMPEG_EXTRA_ARGS", _PRIVATE)
    return mock


def _results(**config):
    rows = media.run_media_diagnostics({"config": config})
    assert _PRIVATE not in json.dumps(rows)
    assert len({row["id"] for row in rows}) == len(rows)
    return {row["id"]: row["status"] for row in rows}


def test_cpu_only_runs_positive_and_negative_controls_and_cleans_up(runner):
    assert _results(enabled=False) == {
        "media_h264_probe": "ok", "media_h264_cpu": "ok",
        "media_hevc_probe": "ok", "media_hevc_cpu": "ok", "media_gpu": "skipped",
    }
    commands = [call.args[0] for call in runner.call_args_list]
    assert len(commands) == 6
    assert not any(_PRIVATE in str(command) for command in commands)
    assert all(not Path(c[-1]).parent.exists() for c in commands if "lavfi" in c)
    assert all("-hwaccel" not in c or "none" in c for c in commands)
    assert "0:a:1" in commands[2] and "0:a:0" in commands[5]


@pytest.mark.parametrize(("mode", "device", "resolved"), [
    ("auto", "/dev/dri/renderD129", "vaapi"), ("cuda", "0", "cuda"), ("qsv", "0", "qsv"),
])
def test_device_decode_requires_hardware_surfaces(runner, mode, device, resolved):
    assert set(_results(enabled=True, mode=mode, device=device).values()) == {"ok"}
    hardware = [call.args[0] for call in runner.call_args_list if "-hwaccel_output_format" in call.args[0]]
    assert len(hardware) == 2
    for args in hardware:
        assert args[args.index("-hwaccel_output_format") + 1] == resolved
        assert device in args and "hwdownload,format=nv12" in args


@pytest.mark.parametrize(("allow", "expected"), [(True, "warning"), (False, "error")])
def test_failed_gpu_keeps_the_independent_cpu_result(runner, allow, expected):
    def reject_gpu(args, **kw):
        if "-hwaccel_output_format" in args:
            raise subprocess.CalledProcessError(1, args, stderr=_PRIVATE)
        return _simulated(args, **kw)

    runner.side_effect = reject_gpu
    rows = _results(enabled=True, mode="cuda", allow_fallback=allow)
    assert rows["media_h264_gpu"] == rows["media_hevc_gpu"] == expected
    assert rows["media_h264_cpu"] == rows["media_hevc_cpu"] == "ok"


@pytest.mark.parametrize(("last", "expected"), [("cuda", "ok"), ("yuv420p", "warning"), ("", "warning")])
def test_auto_selection_does_not_count_an_attempt_as_success(runner, last, expected):
    def select_format(args, **kw):
        result = _simulated(args, **kw)
        if "auto" in args:
            result.stderr = "Using auto hwaccel type cuda"
            if last:
                result.stderr += f"\nFormat cuda chosen by get_format()\nFormat {last} chosen by get_format()"
        return result

    runner.side_effect = select_format
    rows = _results(enabled=True, mode="auto")
    assert rows["media_hevc_gpu"] == rows["media_h264_gpu"] == expected


def test_bad_metadata_incomplete_decode_and_false_positive_are_not_reported_as_healthy(runner):
    def incomplete(args, **kw):
        result = _simulated(args, **kw)
        if args[0] == "ffprobe":
            result.stdout = '{"streams": null}'
        elif "none" in args:
            if "0:a:1" in args:
                result.stdout = "frame=1\nprogress=end\n"
            else:
                result.stderr = "silence_start: 0"
        return result

    runner.side_effect = incomplete
    rows = _results(enabled=False)
    assert rows["media_h264_probe"] == rows["media_hevc_probe"] == "error"
    assert rows["media_h264_cpu"] == rows["media_hevc_cpu"] == "error"


def test_unavailable_tools_do_not_spawn_processes(monkeypatch, runner):
    monkeypatch.setattr(media.shutil, "which", lambda name: None)
    assert _results() == {"media_ffmpeg": "error", "media_ffprobe": "error"}
    runner.assert_not_called()


def test_timeout_aborts_remaining_steps_and_removes_clips(runner):
    def timeout(args, **kw):
        if args[0] == "ffprobe":
            raise subprocess.TimeoutExpired(args, 5, stderr=_PRIVATE)
        return _simulated(args, **kw)

    runner.side_effect = timeout
    rows = _results(enabled=True)
    assert rows == {"media_timeout": "warning"}
    assert runner.call_count == 2
    assert not Path(runner.call_args_list[0].args[0][-1]).parent.exists()


def test_global_budget_prevents_starting_another_step(monkeypatch, runner):
    monkeypatch.setattr(media, "time", Mock(monotonic=Mock(side_effect=[50, 50, 71])))
    assert _results(enabled=True) == {"media_timeout": "warning"}
    assert runner.call_count == 1
