"""Re-evaluate a detached channel snapshot. No service, worker, tracker or network."""

from apps.stream.provider_checks import provider_options
from apps.stream.silence_settings import SILENCE_DEFAULTS

from .bitrate import CheckerBitrateMixin
from .channel_assignment import plan_assignment
from .channel_selection import removes_dead_streams, retained_check_passed
from .classification import CheckerClassificationMixin
from .inventory import CheckerInventoryMixin
from .reliability import adjust_scores
from .ranking import decision_key, loop_candidates, penalize_loop, select_candidates, sort_candidates, sort_fields


class ReplayChecker(CheckerClassificationMixin, CheckerInventoryMixin):
    """The mixins consult this fixed source map when looking up playlist priority."""
    config = {}
    _bitrate_payload_value = staticmethod(CheckerBitrateMixin._bitrate_payload_value)

    def __init__(self, sources):
        self.streams = {sid: {'id': sid, 'm3u_account_id': pid} for sid, pid in sources}

    def _checker_get_udi_manager(self):
        return self

    def get_stream_by_id(self, sid):
        return self.streams.get(sid)


def _effective(profile, account):
    override = profile['provider_rules'].get(str(account), {})
    return {**profile['stream_checking'], **provider_options(override),
            'mode': override.get('mode', 'standard')}


def _issues(row, options, weights, thresholds, *, changed):
    notes, missing = [], []
    if row.get('cached') or row.get('status') == 'cached':
        notes.append('cached')
    if row.get('provider_limit_skipped'):
        notes.append(row.get('reason_detail') or 'provider_limit')
    if row.get('scoring_bitrate_kbps') and not row.get('bitrate_kbps'):
        notes.append('historical_bitrate')
    if weights.get('use_playback_stability') and row.get('stability') is None:
        notes.append('no_playback_history')
    if weights.get('use_startup_time') and not row.get('startup_time_ms'):
        notes.append('no_startup_sample')
    if row.get('failed_quality_check'):
        return notes, missing
    for metric, absent in (
        ('resolution', not row.get('resolution')),
        ('fps', not row.get('fps') and (weights.get('fps', 0.15) or thresholds.get('min_fps'))),
        ('bitrate', not (row.get('bitrate_kbps') or row.get('scoring_bitrate_kbps'))
         and (weights.get('bitrate', 0.35) or thresholds.get('min_bitrate_kbps'))),
        ('codec', weights.get('codec', 0.1) and row.get('video_codec') in (None, '', 'N/A')),
        ('audio_track', thresholds.get('require_audio_track') and row.get('audio_stream_present') is None),
        ('audio_codec', weights.get('audio_codecs') and not row.get('audio_codec')
         and row.get('audio_stream_present') is not False),
        ('blank', thresholds.get('treat_blank_as_dead') and (
            row.get('blank_probe_ran') is not True or row.get('blank_detected') is None)),
        ('freeze', thresholds.get('treat_freeze_as_dead') and (
            row.get('freeze_probe_ran') is not True or row.get('freeze_detected') is None)),
        ('silence', options.get('silent_audio_check_enabled') and row.get('silent_audio_detected') is None),
    ):
        if absent:
            (missing if changed else notes).append('missing_' + metric)
    return notes, missing


def _reclassify(checker, data, row, options, original, thresholds, missing):
    """Use checker thresholds. A changed silence probe needs new evidence, never a new streak."""
    sid = row['stream_id']
    cached = row.get('cached') or row.get('status') == 'cached'
    verdict = checker._is_stream_dead(row, threshold_config=thresholds)
    checker._apply_quality_classification(row, verdict)
    silent_removal = False
    if options.get('silent_audio_check_enabled'):
        if any(original.get(k) != options.get(k) for k in SILENCE_DEFAULTS):
            missing.append('silence_settings_changed')
        elif row.get('silent_audio_confirmed') and options['silent_audio_action'] != 'report_only':
            silent_removal = options['silent_audio_action'] == 'remove'
            if not verdict[0]:
                row.update(failed_quality_check=True, quality_reason_detail='silent_audio')
    if cached:
        return False, False
    dead = verdict[0] or silent_removal
    if sid in data['was_dead'] and not dead:
        if row.get('exclusion') == 'silent_audio_recovery_pending':
            missing.append('silent_audio_recovery_pending')
        if not options.get('allow_revive', True) and (removes_dead_streams(options) or not retained_check_passed(
                row, assigned_ids=data['assigned'], checked_ids={sid})):
            dead = True
            row.update(failed_quality_check=True, dead_reason='revival_disabled')
    return dead, silent_removal


def _candidate(checker, data, sample, profile, weights, *, changed, local):
    row, trace, missing = dict(sample), {}, []
    sid = row['stream_id']
    account = checker.streams[sid]['m3u_account_id']
    options = _effective(profile, account)
    original = _effective(data['profile'], account)
    thresholds = checker._build_threshold_config_from_profile(options)
    classification_fields = (*SILENCE_DEFAULTS, 'allow_revive', 'remove_dead_streams', 'min_fps',
                             'min_bitrate', 'min_resolution', 'minimum_probe_completion_percent',
                             'blank_check_enabled', 'freeze_check_enabled', 'require_audio_track')
    if local or any(original.get(key) != options.get(key) for key in classification_fields):
        dead, silent = _reclassify(checker, data, row, options, original, thresholds, missing)
        removed = dead and (removes_dead_streams(options) or silent)
    else:
        dead, removed = sid in data['dead'], sid in data['removed']
    notes, unknown = _issues(row, options, weights, thresholds, changed=changed)
    missing.extend(unknown)
    if options.get('silent_audio_check_enabled') and row.get('silent_audio_detected') and (
            local or profile['id'] != data['profile']['id']):
        missing.append('unverified_silence_history')
    mode, priority = options['m3u_priority_mode'], options['m3u_priority']
    score = checker._calculate_stream_score(row, priority, mode, weights, trace=trace)
    row['score'] = score
    trace['rounded'] = score
    reason = row.get('dead_reason') if row.get('dead_reason') == 'revival_disabled' else (
        row.get('quality_reason_detail') or row.get('exclusion'))
    row['decision'] = {
        'stream_id': sid, 'failed': bool(row.get('failed_quality_check')), 'provider_mode': options['mode'],
        'thresholds': thresholds, 'trace': trace, 'notes': notes, 'missing': missing,
        'silence_action': options['silent_audio_action'] if options['silent_audio_check_enabled'] else None,
        'confirmations': options['silent_audio_confirmations'],
        'reason': reason if reason != 'none' else None, 'removed': removed, 'dead': dead,
    }
    return row


def _apply_loops(rows, checking, weights, changed):
    if not checking.get('loop_check_enabled'):
        return
    penalty = weights.get('loop_penalty', 0)
    candidates = {row['stream_id'] for row in loop_candidates(rows)}
    for row in rows:
        if row['stream_id'] not in candidates:
            row['decision']['notes'].append('loop_not_eligible')
        elif row.get('loop_detected') is None:
            row['decision']['missing' if changed and penalty else 'notes'].append('missing_loop')
        elif row.get('loop_detected') and penalty < 0:
            row['score'] = penalize_loop(row['score'], penalty)
            row['decision']['trace']['loop_deduction'] = round(row['decision']['trace']['rounded'] - row['score'], 2)


def _compare(rows, positions, mode, order, local):
    """Compare adjacent selected candidates, using the first differing checker key."""
    labels = ('silent_audio', 'quality_check', *sort_fields(mode), 'previous_order')
    ordered = [rows[sid] for sid in order if sid in rows]
    for index, row in enumerate(ordered):
        if len(ordered) == 1:
            other = next((candidate for candidate in rows.values()
                          if candidate is not row and not candidate['decision']['removed']), None)
            if other is None:
                row['decision']['decided_by'] = 'only_selected'
                continue
        else:
            other = ordered[index - 1 if index else 1]
        own, higher = decision_key(row, positions), decision_key(other, positions)
        field = next((i for i, pair in enumerate(zip(own, higher)) if pair[0] != pair[1]), None)
        if field is None:
            row['decision']['missing'].append('unknown_tie_order')
            continue
        row['decision'].update(decided_by=labels[field], compared_to=other['stream_id'])
        if labels[field] == 'score':
            row['decision']['score_gap'] = round(abs(row['score'] - other['score']), 2)
        if local and labels[field] == 'previous_order':
            row['decision']['missing'].append('unknown_tie_order')


def replay(data, profile, *, reliability_evidence=None):
    """Compute quality and assignment separately so protected slots are never called winners."""
    checking = profile['stream_checking']
    if not checking.get('enabled'):
        return {'status': 'disabled', 'order': None, 'rows': []}
    checker = ReplayChecker(data['sources'])
    local = data.get('inventory') is True
    changed = local or profile != data['profile']
    positions = {sid: index for index, sid in enumerate(data['assigned'])}
    protected = set(data['protected'])
    rows = data['samples']
    reference = {row['stream_id']: row for row in rows}
    if not set(reference).issubset(checker.streams) or len(rows) != len(reference):
        raise ValueError('Invalid source references')
    weights = dict(profile['scoring_weights'] or {})
    weights['_playback_stability'] = {sid: row['stability'] for sid, row in reference.items() if 'stability' in row}
    rows = [_candidate(checker, data, sample, profile, weights, changed=changed, local=local)
            for sample in rows]
    _apply_loops(rows, checking, weights, changed)
    adjust_scores(rows, checking, weights, reliability_evidence)
    mode = checking['m3u_priority_mode']
    sort_candidates(checker, rows, checking['m3u_priority'], mode, positions)
    sources = list(checker.streams.values())
    current = list(checker.streams)
    limit, cap = checking.get('stream_limit', 0), checking.get('provider_stream_limit', 0)
    removed = {row['stream_id'] for row in rows if row['decision']['removed']}
    dead = {row['stream_id'] for row in rows if row['decision']['dead']}
    selected, _ = select_candidates(
        checker, rows, sources, current, protected, limit, cap, removed,
        silence_policy=checking['silent_audio_action'] != 'report_only' and any(
            _effective(profile, pid)['silent_audio_check_enabled'] for _, pid in data['sources']),
    )
    order, _ = plan_assignment(
        checker, channel_name='Offline preview', streams=sources, analyzed_streams=selected, results=[],
        targeted=data['targeted'], current_stream_ids=current, assigned_stream_ids=data['assigned'],
        custom_stream_ids=data['custom'], protected_active_stream_ids=protected, stream_limit=limit,
        provider_stream_limit=cap, dead_stream_removal_enabled=removes_dead_streams(checking), dead_stream_ids=dead,
    )
    by_id = {row['stream_id']: row for row in rows}
    unresolved = set(current) - protected - set(reference)
    unresolved.update(set(data['assigned']) - set(current) - set(data['custom']))
    mismatch = not changed and reliability_evidence is None and (order != data['order'] or any(
        row['score'] != reference[row['stream_id']].get('score') for row in rows))
    if not mismatch:
        _compare(by_id, positions, mode, order, local)
    if local and any(decision_key(a, positions)[:-1] == decision_key(b, positions)[:-1]
                     for a, b in zip(rows, rows[1:])):
        # A tie at a profile limit can change membership as well as order.
        unresolved.update(reference)
    uncertain = not rows or unresolved or any(row['decision']['missing'] for row in rows)
    status = 'mismatch' if mismatch else 'incomplete' if uncertain else 'ok'
    if mismatch or uncertain:
        order = None
    decisions = []
    for row in rows:
        decision = row['decision']
        sid = row['stream_id']
        decision['score'] = row['score'] if not decision['missing'] and not mismatch else None
        if order is None:
            decision.pop('decided_by', None)
            decision.pop('compared_to', None)
        elif sid not in order:
            decision['decided_by'] = 'removed' if sid in removed else 'profile_limit'
        decisions.append(decision)
    return {
        'status': status, 'order': order, 'rows': decisions, 'mode': mode, 'priority': checking['m3u_priority'],
        'limit': limit, 'provider_limit': cap, 'profile_id': profile['id'],
        'remove_dead': removes_dead_streams(checking), 'silence_action': checking['silent_audio_action'],
        'weights': {key: value for key, value in weights.items() if not key.startswith('_')},
    }
