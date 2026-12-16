"""Optional audio measurements from the existing quality-check FFmpeg input."""

import re
from dataclasses import dataclass

from apps.stream.silence_settings import normalize_silence_settings


_RATE = 48000
_AUDIO = re.compile(r'^\s*Stream #([01]):(\d+)[^:\r\n]*: Audio:', re.MULTILINE)
_FILTER = re.compile(
    r'^\[(?:Parsed_)?(silencedetect|astats)(?:_\d+)? @ ((?:0x)?[0-9a-fA-F]+)\] (.*)$'
)
_COUNT = re.compile(r'Number of samples:\s*(\d{1,12})(?:\.0+)?')
_TIME = r'(\d+(?:\.\d+)?(?:e[+-]?\d+)?)'
_START = re.compile(rf'silence_start:\s*{_TIME}')
_END = re.compile(rf'silence_end:\s*{_TIME}\s*\|\s*silence_duration:\s*{_TIME}')
_INCOMPLETE = re.compile(
    r'Packet corrupt|error while decoding|error submitting packet|decoding error|'
    r'Error sending packet|Error during decoding|Error decoding|corrupt decoded frame|'
    r'Invalid data found when processing input|Could not find codec parameters for stream|'
    r'Stream #[^\r\n]*: Unknown:|Reconfiguring filter graph|'
    r'Input/output error|Connection reset by peer|Connection timed out|Error during demuxing|'
    r'Error opening input|Server returned [45]\d\d',
    re.IGNORECASE,
)
_OUTPUT_ERROR = re.compile(
    r'No such filter:|Error (?:initializing|reinitializing) filters?|'
    r'Error (?:opening|initializing) output (?:file|stream) (?:#1:|-\.)|'
    r'Error applying option .* to filter|Error parsing filter|'
    r'Could not open encoder before EOF|Error while opening decoder for input stream|'
    r'Decoder \(codec [^)]+\) not found|Failed to inject frame into filter network',
    re.IGNORECASE,
)


def audio_filter_failed(stderr):
    """Only retry a failed analysis for errors in the extra decoding path."""
    return bool(_OUTPUT_ERROR.search(stderr))


def keep_audio_evidence(line):
    """Keep these lines even if diagnostics overflow the rolling stderr buffer."""
    return ('silencedetect' in line or 'Number of samples:' in line
            or _INCOMPLETE.search(line) is not None or audio_filter_failed(line))


def silence_enabled(config):
    return bool(config and normalize_silence_settings(config)['silent_audio_check_enabled'])


def unknown_silence(reason='incomplete', *, ran=False, tracks=0):
    return {
        'silent_audio_probe_ran': ran,
        'silent_audio_detected': None,
        'silent_audio_duration_secs': None,
        'silent_audio_ratio': None,
        'silent_audio_track_count': tracks,
        'silent_audio_probe_reason': reason,
    }


@dataclass(frozen=True)
class SilenceProbe:
    duration: float
    noise: float
    minimum: float
    threshold: float

    @classmethod
    def from_settings(cls, config, duration):
        if not config:
            return None
        settings = normalize_silence_settings(config)
        minimum = settings['silent_audio_min_duration_seconds']
        if not settings['silent_audio_check_enabled'] or minimum > duration:
            return None
        return cls(duration, settings['silent_audio_noise_db'], minimum,
                   settings['silent_audio_ratio_threshold'])

    def output_args(self):
        # A video-only input still needs a nonempty second output. Copy the
        # first video stream, decode every audio track independently and write
        # nothing. The original MPEG-TS output and its selection stay intact.
        # Count actual samples, independent of source timestamps or gaps, and
        # trim before detection so lookahead beyond -t cannot affect results.
        filters = (
            f'aresample={_RATE},asetpts=N/SR/TB,atrim=duration={self.duration},'
            f'silencedetect=n={self.noise:g}dB:d={self.minimum:g},'
            'astats=measure_perchannel=none:measure_overall=Number_of_samples'
        )
        return [
            '-t', str(self.duration), '-map', '0:v:0?', '-map', '0:a?',
            '-c:v', 'copy', '-af', filters, '-f', 'null', '-',
        ]

    def measure(self, stderr, *, audio_present, incomplete):
        # Input and first output both use #0. Count unique input indices
        # separately from the decoded tracks on the #1 null output.
        headers, _, outputs = stderr.partition('Output #')
        tracks = len({i for group, i in _AUDIO.findall(headers) if group == '0'})
        unknown = unknown_silence(ran=True, tracks=tracks)
        if incomplete or _INCOMPLETE.search(stderr) or audio_filter_failed(stderr):
            return unknown
        if audio_present is False and not tracks:
            return unknown_silence('no_audio_track', ran=True)
        decoded = {i for group, i in _AUDIO.findall(outputs) if group == '1'}
        if audio_present is not True or not tracks or len(decoded) != tracks:
            return unknown
        seconds = self._silent_seconds(stderr, tracks)
        if seconds is None:
            return unknown
        ratio = seconds / self.duration
        return {
            **unknown,
            'silent_audio_detected': ratio >= self.threshold,
            'silent_audio_duration_secs': seconds,
            'silent_audio_ratio': ratio,
            'silent_audio_probe_reason': 'none',
        }

    def _silent_seconds(self, stderr, tracks):
        # Each track has its own FFmpeg filter instance. Messages interleave
        # across threads. Never add silence from different tracks together.
        counters = set()
        starts = {}
        ends = {}
        totals = {}
        for line in stderr.splitlines():
            if ('Number of samples:' not in line and 'silence_start:' not in line
                    and 'silence_end:' not in line and 'silence_duration:' not in line):
                continue
            prefix = _FILTER.fullmatch(line.strip())
            if not prefix:
                return None
            name, instance, event = prefix.groups()
            if name == 'astats':
                count = _COUNT.fullmatch(event)
                if (not count or instance in counters
                        or int(count[1]) != round(self.duration * _RATE)):
                    return None
                counters.add(instance)
            elif start := _START.fullmatch(event):
                position = float(start[1])
                if instance in starts or not ends.get(instance, 0) <= position < self.duration:
                    return None
                starts[instance] = position
            elif end := _END.fullmatch(event):
                position, length = float(end[1]), float(end[2])
                start = starts.pop(instance, None)
                if (start is None or not start < position <= self.duration
                        or length < self.minimum or abs(position - start - length) > 0.001):
                    return None
                ends[instance] = position
                totals[instance] = totals.get(instance, 0) + length
            else:
                return None
        if starts or len(counters) != tracks or len(totals) > tracks:
            return None
        # A fully decoded track without a qualifying interval is audible.
        return min(self.duration, min(totals.values())) if len(totals) == tracks else 0.0
