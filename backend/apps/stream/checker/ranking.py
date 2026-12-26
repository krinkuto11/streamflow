"""Ordering and selection shared by live checks and offline score replays."""


SORT_FIELDS = {
    'absolute': ('playlist', 'resolution', 'score'),
    'same_resolution': ('resolution', 'playlist', 'score'),
    'playlist_score': ('playlist', 'score'),
    'score_playlist': ('score', 'playlist'),
    'equal': ('resolution', 'score'),
    'quality': ('score',),
}


def sort_fields(mode):
    return SORT_FIELDS.get(mode, SORT_FIELDS['absolute'])


def sort_candidates(checker, rows, priority, mode, positions):
    for row in rows:
        row['sort_key'] = checker._generate_stream_sort_key(row, priority, mode)
    # Never let probe completion order break exact profile ties.
    rows.sort(key=lambda row: decision_key(row, positions))


def decision_key(row, positions):
    return (
        row.get('quality_reason_detail') == 'silent_audio',
        bool(row.get('failed_quality_check')),
        *row['sort_key'],
        positions.get(row.get('stream_id'), len(positions)),
    )


def select_candidates(checker, rows, streams, current_ids, protected, limit, provider_limit,
                      removed, *, silence_policy):
    """Keep the original reporting set even when a silent source is removed."""
    fallback = {row.get('stream_id') for row in rows if row.get('failed_quality_check')}
    silence_outcomes = {}
    if silence_policy:
        # A removed source must not take the last place ahead of a playable fallback.
        silence_outcomes = {
            row['stream_id']: row for row in rows
            if row.get('quality_reason_detail') == 'silent_audio' or row['stream_id'] in removed
        }
        if removed:
            rows = [row for row in rows if row['stream_id'] not in removed]
    chosen = checker._select_profile_streams(
        rows, streams, current_ids, protected, limit, provider_limit, removed,
        fallback_stream_ids=fallback,
    )
    report = list(chosen)
    if silence_outcomes:
        for row in chosen:
            silence_outcomes.pop(row['stream_id'], None)
        report.extend(silence_outcomes.values())
    return [row for row in chosen if row.get('stream_id') not in removed], report


def loop_candidates(rows):
    """Preserve pre-sort input order for equal scores at the top-quartile cutoff."""
    eligible = [
        row for row in rows
        if row.get('score', 0) >= 0.5 and row.get('status') != 'cached'
        and not row.get('cached') and not row.get('provider_limit_skipped')
    ]
    eligible.sort(key=lambda row: row['score'], reverse=True)
    return eligible[:max(1, len(eligible) // 4)]


def penalize_loop(score, penalty):
    return round(max(0.0, score + penalty), 2)
