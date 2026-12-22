#!/usr/bin/env python3
"""Tests for optional ffmpeg hardware acceleration settings."""

import os
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from apps.stream import stream_check_utils
from apps.stream.stream_check_utils import (
    analyze_stream,
    collect_hardware_acceleration_diagnostics,
    get_stream_info_and_bitrate,
    normalize_hardware_acceleration_config,
)
from apps.api.stream_checker_handlers import _sanitize_hardware_acceleration_status


def _ffmpeg_output() -> str:
    return """
Input #0, mpegts, from 'http://example.com/stream.m3u8':
  Duration: N/A, start: 0.000000, bitrate: N/A
    Stream #0:0: Video: h264, yuv420p, 1920x1080, 25 fps
    Stream #0:1: Audio: aac, 48000 Hz, stereo
frame=  750 fps=25 q=-1.0 size=12345kB time=00:00:30.00 bitrate=3333.3kbits/s speed=1.0x
"""


class TestHardwareAccelerationConfig(unittest.TestCase):
    def test_default_config_is_cpu_safe(self):
        config = normalize_hardware_acceleration_config(None)

        self.assertFalse(config["enabled"])
        self.assertEqual(config["mode"], "auto")
        self.assertTrue(config["allow_fallback"])

    def test_invalid_mode_is_disabled(self):
        config = normalize_hardware_acceleration_config({
            "enabled": True,
            "mode": "definitely-not-a-real-mode",
        })

        self.assertFalse(config["enabled"])
        self.assertEqual(config["mode"], "auto")

    def test_invalid_device_is_dropped(self):
        config = normalize_hardware_acceleration_config({
            "enabled": True,
            "mode": "vaapi",
            "device": "/dev/dri/renderD128;rm -rf /",
        })

        self.assertTrue(config["enabled"])
        self.assertEqual(config["mode"], "vaapi")
        self.assertEqual(config["device"], "")

    def test_startup_diagnostics_reports_supported_cuda(self):
        calls = []

        def runner(command, timeout):
            calls.append(command)
            if command[0] == "ffmpeg":
                return subprocess.CompletedProcess(
                    command,
                    0,
                    stdout="Hardware acceleration methods:\ncuda\nvaapi\n",
                    stderr="",
                )
            return subprocess.CompletedProcess(command, 0, stdout="NVIDIA Test GPU\n", stderr="")

        diagnostics = collect_hardware_acceleration_diagnostics(
            {"enabled": True, "mode": "cuda", "allow_fallback": True},
            command_runner=runner,
        )

        self.assertTrue(diagnostics["ffmpeg_available"])
        self.assertTrue(diagnostics["mode_supported"])
        self.assertTrue(diagnostics["nvidia_smi_ok"])
        self.assertEqual(diagnostics["nvidia_gpus"], ["NVIDIA Test GPU"])
        self.assertEqual(calls[0][0], "ffmpeg")
        self.assertEqual(calls[1][0], "nvidia-smi")

    def test_auto_dri_diagnostics_do_not_probe_nvidia(self):
        calls = []

        def runner(command, timeout):
            calls.append(command)
            return subprocess.CompletedProcess(
                command,
                0,
                stdout="Hardware acceleration methods:\ncuda\ndrm\nopencl\nqsv\nvaapi\nvdpau\nvulkan\n",
                stderr="",
            )

        with patch.dict(os.environ, {"NVIDIA_VISIBLE_DEVICES": ""}):
            diagnostics = collect_hardware_acceleration_diagnostics(
                {
                    "enabled": True,
                    "mode": "auto",
                    "device": "/dev/dri/",
                    "allow_fallback": False,
                },
                command_runner=runner,
            )

        self.assertTrue(diagnostics["ffmpeg_available"])
        self.assertTrue(diagnostics["mode_supported"])
        self.assertTrue(diagnostics["dri_device_configured"])
        self.assertTrue(diagnostics["dri_available"])
        self.assertEqual(diagnostics["dri_hwaccels"], ["drm", "qsv", "vaapi"])
        self.assertEqual(diagnostics["hardware_backend"], "dri")
        self.assertFalse(diagnostics["nvidia_checked"])
        self.assertEqual(calls, [["ffmpeg", "-hide_banner", "-hwaccels"]])

    def test_startup_diagnostics_checks_ffmpeg_but_not_nvidia_when_disabled(self):
        calls = []

        def runner(command, timeout):
            calls.append(command)
            return subprocess.CompletedProcess(
                command,
                0,
                stdout="Hardware acceleration methods:\ncuda\nvaapi\n",
                stderr="",
            )

        with patch.dict(os.environ, {"NVIDIA_VISIBLE_DEVICES": ""}):
            diagnostics = collect_hardware_acceleration_diagnostics(
                {"enabled": False, "mode": "cuda"},
                command_runner=runner,
            )

        self.assertFalse(diagnostics["config"]["enabled"])
        self.assertTrue(diagnostics["ffmpeg_available"])
        self.assertEqual(diagnostics["ffmpeg_hwaccels"], ["cuda", "vaapi"])
        self.assertFalse(diagnostics["mode_supported"])
        self.assertEqual(calls, [["ffmpeg", "-hide_banner", "-hwaccels"]])

    def test_startup_diagnostics_reports_runtime_gpu_when_config_disabled(self):
        calls = []

        def runner(command, timeout):
            calls.append(command)
            if command[0] == "ffmpeg":
                return subprocess.CompletedProcess(
                    command,
                    0,
                    stdout="Hardware acceleration methods:\ncuda\nvaapi\n",
                    stderr="",
                )
            return subprocess.CompletedProcess(command, 0, stdout="NVIDIA Test GPU\n", stderr="")

        with patch.dict(os.environ, {"NVIDIA_VISIBLE_DEVICES": "GPU-test"}):
            diagnostics = collect_hardware_acceleration_diagnostics(
                {"enabled": False, "mode": "cuda"},
                command_runner=runner,
            )

        self.assertFalse(diagnostics["config"]["enabled"])
        self.assertTrue(diagnostics["ffmpeg_available"])
        self.assertTrue(diagnostics["nvidia_smi_ok"])
        self.assertEqual(diagnostics["nvidia_gpus"], ["NVIDIA Test GPU"])
        self.assertEqual(
            calls,
            [
                ["ffmpeg", "-hide_banner", "-hwaccels"],
                ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
            ],
        )

    def test_api_status_sanitizer_removes_error_details_and_gpu_names(self):
        status = _sanitize_hardware_acceleration_status({
            "config": {"enabled": True, "mode": "cuda", "allow_fallback": True},
            "ffmpeg_available": False,
            "mode_supported": False,
            "ffmpeg_hwaccels": ["cuda"],
            "ffmpeg_error": "Traceback with /host/path and command details",
            "nvidia_checked": True,
            "nvidia_visible_devices_set": True,
            "nvidia_smi_available": True,
            "nvidia_smi_ok": True,
            "nvidia_gpus": ["NVIDIA Test GPU"],
            "nvidia_error": "driver detail",
            "dri_device_configured": True,
            "dri_available": True,
            "dri_hwaccels": ["drm", "qsv", "vaapi"],
            "hardware_backend": "dri",
            "error": "raw exception detail",
        })

        self.assertEqual(status["config"]["mode"], "cuda")
        self.assertEqual(status["ffmpeg_hwaccels"], ["cuda"])
        self.assertEqual(status["nvidia_gpu_count"], 1)
        self.assertEqual(status["dri_hwaccels"], ["drm", "qsv", "vaapi"])
        self.assertEqual(status["hardware_backend"], "dri")
        self.assertTrue(status["dri_available"])
        self.assertTrue(status["dri_device_configured"])
        self.assertFalse(status["diagnostics_available"])
        self.assertFalse(status["ffmpeg_diagnostics_available"])
        self.assertFalse(status["nvidia_diagnostics_available"])
        self.assertNotIn("ffmpeg_error", status)
        self.assertNotIn("nvidia_error", status)
        self.assertNotIn("nvidia_gpus", status)
        self.assertNotIn("error", status)


class TestHardwareAccelerationFfmpegCommand(unittest.TestCase):
    @patch.object(stream_check_utils.subprocess, "run")
    def test_default_command_has_no_hwaccel_args(self, mock_run):
        mock_run.return_value = Mock(stderr=_ffmpeg_output(), returncode=0)

        get_stream_info_and_bitrate(
            "http://example.com/test.m3u8",
            duration=30,
            timeout=30,
        )

        command = mock_run.call_args.args[0]
        self.assertNotIn("-hwaccel", command)
        self.assertNotIn("-hwaccel_device", command)
        self.assertNotIn("-vaapi_device", command)

    @patch.object(stream_check_utils.subprocess, "run")
    def test_enabled_auto_mode_only_accelerates_video_decoding(self, mock_run):
        mock_run.return_value = Mock(stderr=_ffmpeg_output(), returncode=0)

        get_stream_info_and_bitrate(
            "http://example.com/test.m3u8",
            duration=30,
            timeout=30,
            blank_check_enabled=True,
            hardware_acceleration={
                "enabled": True,
                "mode": "auto",
                "allow_fallback": True,
            },
        )

        self.assertEqual(mock_run.call_count, 2)
        basis = mock_run.call_args_list[0].args[0]
        self.assertNotIn("-hwaccel", basis)
        self.assertEqual(basis[basis.index("-c") + 1], "copy")
        command = mock_run.call_args.args[0]
        self.assertIn("-vf", command)
        self.assertIn("-hwaccel", command)
        self.assertEqual(command[command.index("-hwaccel") + 1], "auto")
        self.assertLess(command.index("-hwaccel"), command.index("-i"))

    @patch.object(stream_check_utils.os.path, "exists")
    @patch.object(stream_check_utils.subprocess, "run")
    def test_auto_dri_device_resolves_to_vaapi_render_node(self, mock_run, mock_exists):
        mock_run.return_value = Mock(stderr=_ffmpeg_output(), returncode=0)
        mock_exists.side_effect = lambda path: path == "/dev/dri/renderD129"

        with self.assertLogs(stream_check_utils.logger.name, level="INFO") as captured:
            get_stream_info_and_bitrate(
                "http://example.com/test.m3u8",
                duration=30,
                timeout=30,
                blank_check_enabled=True,
                hardware_acceleration={
                    "enabled": True,
                    "mode": "auto",
                    "device": "/dev/dri/",
                    "allow_fallback": False,
                },
            )

        command = mock_run.call_args.args[0]
        self.assertIn("-vaapi_device", command)
        self.assertEqual(command[command.index("-vaapi_device") + 1], "/dev/dri/renderD129")
        self.assertIn("-hwaccel", command)
        self.assertEqual(command[command.index("-hwaccel") + 1], "vaapi")
        self.assertNotIn("-hwaccel_device", command)
        self.assertIn(
            "FFmpeg visual stream analysis hardware acceleration requested: mode=vaapi device=/dev/dri/renderD129 cpu_fallback=False decode_filters=True",
            "\n".join(captured.output),
        )

    @patch.object(stream_check_utils.subprocess, "run")
    def test_cuda_mode_is_not_rewritten_by_dri_resolution(self, mock_run):
        mock_run.return_value = Mock(stderr=_ffmpeg_output(), returncode=0)

        get_stream_info_and_bitrate(
            "http://example.com/test.m3u8",
            duration=30,
            timeout=30,
            blank_check_enabled=True,
            hardware_acceleration={
                "enabled": True,
                "mode": "cuda",
                "device": "0",
                "allow_fallback": True,
            },
        )

        command = mock_run.call_args.args[0]
        self.assertIn("-hwaccel", command)
        self.assertEqual(command[command.index("-hwaccel") + 1], "cuda")
        self.assertIn("-hwaccel_device", command)
        self.assertEqual(command[command.index("-hwaccel_device") + 1], "0")
        self.assertNotIn("-vaapi_device", command)

    @patch.object(stream_check_utils.subprocess, "run")
    def test_explicit_vaapi_render_node_is_preserved_for_dri_gpus(self, mock_run):
        mock_run.return_value = Mock(stderr=_ffmpeg_output(), returncode=0)

        get_stream_info_and_bitrate(
            "http://example.com/test.m3u8",
            duration=30,
            timeout=30,
            blank_check_enabled=True,
            hardware_acceleration={
                "enabled": True,
                "mode": "vaapi",
                "device": "/dev/dri/renderD128",
                "allow_fallback": True,
            },
        )

        command = mock_run.call_args.args[0]
        self.assertIn("-vaapi_device", command)
        self.assertEqual(command[command.index("-vaapi_device") + 1], "/dev/dri/renderD128")
        self.assertIn("-hwaccel", command)
        self.assertEqual(command[command.index("-hwaccel") + 1], "vaapi")
        self.assertNotIn("-hwaccel_device", command)

    @patch.object(stream_check_utils.subprocess, "run")
    def test_vaapi_device_is_placed_before_input(self, mock_run):
        mock_run.return_value = Mock(stderr=_ffmpeg_output(), returncode=0)

        get_stream_info_and_bitrate(
            "http://example.com/test.m3u8",
            duration=30,
            timeout=30,
            blank_check_enabled=True,
            hardware_acceleration={
                "enabled": True,
                "mode": "vaapi",
                "device": "/dev/dri/renderD128",
                "allow_fallback": True,
            },
        )

        command = mock_run.call_args.args[0]
        self.assertIn("-vaapi_device", command)
        self.assertIn("-hwaccel", command)
        self.assertLess(command.index("-vaapi_device"), command.index("-i"))
        self.assertLess(command.index("-hwaccel"), command.index("-i"))

    @patch.object(stream_check_utils.subprocess, "run")
    def test_hwaccel_failure_retries_without_hwaccel(self, mock_run):
        mock_run.side_effect = [
            Mock(stderr=_ffmpeg_output(), stdout="", returncode=0),
            Mock(stderr="Device creation failed: no device available", stdout="", returncode=1),
            Mock(stderr=_ffmpeg_output(), stdout="", returncode=0),
        ]

        result = get_stream_info_and_bitrate(
            "http://example.com/test.m3u8",
            duration=30,
            timeout=30,
            blank_check_enabled=True,
            hardware_acceleration={
                "enabled": True,
                "mode": "auto",
                "allow_fallback": True,
            },
        )

        self.assertEqual(result["status"], "OK")
        self.assertTrue(result["visual_probe_completed"])
        self.assertEqual(mock_run.call_count, 3)
        first_command = mock_run.call_args_list[1].args[0]
        second_command = mock_run.call_args_list[2].args[0]
        self.assertIn("-vf", first_command)
        self.assertIn("-vf", second_command)
        self.assertIn("-hwaccel", first_command)
        self.assertNotIn("-hwaccel", second_command)

    @patch.object(stream_check_utils.subprocess, "run")
    def test_hwaccel_timeout_retries_without_hwaccel(self, mock_run):
        mock_run.side_effect = [
            Mock(stderr=_ffmpeg_output(), stdout="", returncode=0),
            subprocess.TimeoutExpired(cmd="ffmpeg", timeout=90),
            Mock(stderr=_ffmpeg_output(), stdout="", returncode=0),
        ]

        result = get_stream_info_and_bitrate(
            "http://example.com/test.m3u8",
            duration=30,
            timeout=30,
            stream_startup_buffer=10,
            blank_check_enabled=True,
            hardware_acceleration={
                "enabled": True,
                "mode": "auto",
                "allow_fallback": True,
            },
        )

        self.assertEqual(result["status"], "OK")
        self.assertEqual(result["bitrate_kbps"], 3333.3)
        self.assertFalse(result["ffprobe_fallback_ran"])
        self.assertTrue(result["visual_probe_completed"])
        self.assertEqual(mock_run.call_count, 3)
        first_command = mock_run.call_args_list[1].args[0]
        second_command = mock_run.call_args_list[2].args[0]
        self.assertIn("-vf", first_command)
        self.assertIn("-vf", second_command)
        self.assertIn("-hwaccel", first_command)
        self.assertNotIn("-hwaccel", second_command)


    @patch.object(stream_check_utils.subprocess, "run")
    def test_copy_timeout_goes_directly_to_ffprobe_and_keeps_recheck(self, mock_run):
        mock_run.side_effect = [
            subprocess.TimeoutExpired(cmd="ffmpeg", timeout=90, stderr=_ffmpeg_output()),
            Mock(returncode=0, stderr="", stdout=(
                '{"streams":[{"codec_type":"video","codec_name":"h264",'
                '"width":1920,"height":1080,"avg_frame_rate":"25/1"}]}'
            )),
        ]
        result = analyze_stream(
            "http://example.com/stream", 42, retries=1, retry_delay=0,
            defer_missing_bitrate_retry=True,
            hardware_acceleration={"enabled": True, "mode": "auto", "allow_fallback": True},
        )
        self.assertEqual([call.args[0][0] for call in mock_run.call_args_list], ["ffmpeg", "ffprobe"])
        self.assertEqual(mock_run.call_args_list[0].kwargs["timeout"],
                         stream_check_utils._stream_analysis_timeout(30, 30, 10))
        self.assertEqual(result["status"], "OK")
        self.assertTrue(result["ffprobe_fallback_ran"])
        self.assertTrue(result["bitrate_recheck_required"])
        self.assertIsNone(result["bitrate_kbps"])
        self.assertEqual(result["measurement_incomplete_reason"], "missing_bitrate")

    @patch.object(stream_check_utils.subprocess, "run")
    def test_bitrate_only_timeout_uses_one_provider_window(self, mock_run):
        mock_run.side_effect = subprocess.TimeoutExpired(cmd="ffmpeg", timeout=90)
        with patch.dict(os.environ, {"FFMPEG_EXTRA_ARGS": "-analyzeduration 1500000"}):
            bitrate, status, _ = stream_check_utils.get_stream_bitrate(
                "http://example.com/stream",
                hardware_acceleration={"enabled": True, "mode": "cuda", "allow_fallback": True},
            )
        mock_run.assert_called_once()
        command = mock_run.call_args.args[0]
        self.assertNotIn("-hwaccel", command)
        self.assertLess(command.index("-analyzeduration"), command.index("-i"))
        self.assertEqual(command[command.index("-t") + 1], "30")
        self.assertIsNone(bitrate)
        self.assertEqual(status, "Timeout")


class TestHardwareAccelerationAnalysis(unittest.TestCase):
    def test_analyze_stream_passes_hardware_config(self):
        with patch.object(stream_check_utils, "get_stream_info_and_bitrate") as mock_probe:
            mock_probe.return_value = {
                "video_codec": "h264",
                "audio_codec": "aac",
                "resolution": "1920x1080",
                "fps": 25.0,
                "bitrate_kbps": 3333.3,
                "hdr_format": None,
                "pixel_format": None,
                "audio_sample_rate": None,
                "audio_channels": None,
                "channel_layout": None,
                "audio_bitrate": None,
                "status": "OK",
                "elapsed_time": 30.0,
            }

            analyze_stream(
                stream_url="http://example.com/test.m3u8",
                stream_id=42,
                stream_name="Test",
                hardware_acceleration={
                    "enabled": True,
                    "mode": "auto",
                    "allow_fallback": True,
                },
            )

        self.assertEqual(
            mock_probe.call_args.kwargs["hardware_acceleration"],
            {
                "enabled": True,
                "mode": "auto",
                "allow_fallback": True,
            },
        )


if __name__ == "__main__":
    unittest.main()
