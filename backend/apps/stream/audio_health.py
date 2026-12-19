"""Report-only audio diagnostics for the normal Quality Check."""

import re


DEFAULTS = {
    'audio_health_enabled': False,
    'audio_health_stereo_enabled': True,
    'audio_health_levels_enabled': True,
    'audio_health_lufs_enabled': False,
}
MIN_SECONDS = 3


def health_settings(config):
    """Keep disabled, empty or malformed diagnostics out of the probe entirely."""
    if not isinstance(config, dict) or config.get('audio_health_enabled') is not True:
        return {}
    settings = {key: config.get(key, default) for key, default in DEFAULTS.items()}
    if any(type(value) is not bool for value in settings.values()):
        return {}
    return settings if any(v for k, v in settings.items() if k != 'audio_health_enabled') else {}


def stats_filter(settings):
    per_channel = 'Peak_level' if settings.get('audio_health_stereo_enabled') else 'none'
    overall = 'Number_of_samples'
    if settings.get('audio_health_levels_enabled'):
        overall += '+RMS_level+Peak_level'
    filters = f'astats=measure_perchannel={per_channel}:measure_overall={overall}'
    if settings.get('audio_health_lufs_enabled'):
        # Suppress the per-frame log and skip expensive true peak oversampling.
        filters += ',ebur128=peak=none:framelog=verbose'
    return filters


_STATS = re.compile(r'^\[(?:Parsed_)?astats(?:_\d+)? @ ((?:0x)?[0-9a-fA-F]+)\] (.*)$')
_STEREO = re.compile(r'^\s*Stream #[01]:(\d+)[^:\r\n]*: Audio: .+? Hz,\s*stereo(?:,|$)', re.MULTILINE)
_LEVEL = re.compile(r'(Peak|RMS) level dB:\s*(-inf|-?\d{1,3}(?:\.\d+)?)')
_COUNT = re.compile(r'Number of samples:\s*(\d{1,12})(?:\.0+)?')
_LUFS = re.compile(r'^\s*I:\s*(-?\d{1,3}(?:\.\d+)?) LUFS\s*$', re.MULTILINE)


def _read_tracks(stderr, tracks, samples, stereo, levels):
    # FFmpeg interleaves lines from separate filter instances. Addresses are
    # local identifiers only. Their order does not identify a track/language.
    stats = {}
    for line in stderr.splitlines():
        match = _STATS.fullmatch(line.strip())
        if not match:
            continue
        instance, event = match.groups()
        track = stats.setdefault(instance, {'channels': []})
        if len(stats) > tracks or track.get('complete'):
            return None
        if channel := re.fullmatch(r'Channel: (\d{1,3})', event):
            if ('overall' in track or track.get('channel')
                    or int(channel[1]) != len(track['channels']) + 1):
                return None
            track['channel'] = True
        elif event == 'Overall':
            if 'overall' in track or track.get('channel'):
                return None
            track['overall'] = True
        elif level := _LEVEL.fullmatch(event):
            if track.get('channel') and level[1] == 'Peak':
                track['channels'].append(float(level[2]))
                track['channel'] = False
            elif track.get('overall') and level[1] not in track:
                track[level[1]] = float(level[2])
            else:
                return None
        elif count := _COUNT.fullmatch(event):
            if not track.get('overall') or int(count[1]) != samples:
                return None
            if stereo and not track['channels']:
                return None
            if levels:
                if 'RMS' not in track or 'Peak' not in track or track['RMS'] > track['Peak']:
                    return None
                if stereo and max(track['channels']) != track['Peak']:
                    return None
            track['complete'] = True
        else:
            return None
    if len(stats) != tracks or any(not t.get('complete') for t in stats.values()):
        return None
    return list(stats.values())


def _stereo_warnings(stderr, data, report):
    pairs = [row['channels'] for row in data if len(row['channels']) == 2]
    headers, _, outputs = stderr.partition('Output #')
    decoded = outputs.partition('Output #1')[2]
    # Two channels can also be dual mono. Require an explicit stereo layout
    # on both sides of decoding for every pair before assigning left/right.
    if (not pairs or len(set(_STEREO.findall(headers))) != len(pairs)
            or len(set(_STEREO.findall(decoded))) != len(pairs)):
        report['stereo_tracks'] = 0
        return
    report['stereo_tracks'] = len(pairs)
    for side, index in (('left', 0), ('right', 1)):
        if any(pair[index] <= -50 and pair[1 - index] > -40 for pair in pairs):
            report['warnings'].append(side + '_silent')


def measure_health(stderr, settings, tracks, samples):
    """Summarize only complete samples, without attributing values to track IDs."""
    stereo = settings['audio_health_stereo_enabled']
    levels = settings['audio_health_levels_enabled']
    data = _read_tracks(stderr, tracks, samples, stereo, levels)
    if data is None:
        return {'reason': 'incomplete'}
    report = {'reason': 'none', 'tracks': tracks, 'warnings': []}
    if stereo:
        _stereo_warnings(stderr, data, report)
    if levels:
        # A quiet secondary track alone should not flag the whole stream.
        mean = max(row['RMS'] for row in data)
        peak = max(row['Peak'] for row in data)
        report['mean_dbfs'] = round(mean, 2) if mean != float('-inf') else None
        report['peak_dbfs'] = round(peak, 2) if peak != float('-inf') else None
        if mean < -40:
            report['warnings'].append('quiet')
        elif mean > -9:
            report['warnings'].append('loud')
        if peak >= 0:
            report['warnings'].append('full_scale')
    if settings['audio_health_lufs_enabled']:
        values = [float(value) for value in _LUFS.findall(stderr)]
        # EBU R128 emits -70 LUFS when no blocks pass the absolute gate.
        # Some FFmpeg versions also log an empty summary at filter setup.
        audible = [value for value in values if value > -70]
        complete = tracks <= len(values) <= 2 * tracks and len(audible) <= tracks
        report['integrated_lufs'] = max(audible) if complete and audible else None
    return report
