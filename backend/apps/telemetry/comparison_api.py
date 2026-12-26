"""Server-side filters and pagination for the read-only Changelog comparison."""
from collections import Counter
from datetime import date, datetime, timedelta, timezone

from flask import jsonify
from sqlalchemy import or_

from apps.database import connection
from apps.database.models import Run
from .check_results import CATEGORIES, PAGE_SIZE, PROBES, RUN_TYPES, matches_category
from .run_comparison import RunView, _timestamp, baseline_view, compare_views


CHANGES = ('new', 'ongoing', 'recovered', 'unchanged', 'profile_changed', 'missing', 'no_baseline')
FLAGS = ('top_changed', 'last_working_lost')
CATEGORIES_ALLOWED = (*CATEGORIES, 'problem', *('unchecked_' + probe for probe in PROBES))
FIELDS = ('channel', 'provider', 'profile')


class InvalidComparison(ValueError):
    """Malformed filter or scope."""


class InvalidWindow(InvalidComparison):
    """The supplied UTC calendar interval cannot be queried."""


class MissingCheck(InvalidComparison):
    """A pinned report is unavailable."""


class InvalidBaseline(InvalidComparison):
    """The selected reference cannot be compared to this check."""


def _positive(args, name, default=None, maximum=2**63 - 1):
    raw = args.get(name)
    if raw is None:
        return default
    text = str(raw)
    if not text.isascii() or not text.isdecimal() or len(text) > 19 or not 1 <= int(text) <= maximum:
        raise InvalidComparison()
    return int(text)


def _window(args):
    days = _positive(args, 'days', 7, maximum=31)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    try:
        until = (datetime.combine(date.fromisoformat(args['to']), datetime.min.time()) + timedelta(days=1)
                 if args.get('to') else now + timedelta(seconds=1))
        start = (datetime.combine(date.fromisoformat(args['from']), datetime.min.time())
                 if args.get('from') else until - timedelta(days=days))
    except (ValueError, TypeError, OverflowError):
        raise InvalidWindow() from None
    if not start < until or until - start > timedelta(days=31):
        raise InvalidWindow()
    return start, until


def _metadata(run):
    if run is None:
        return None
    outcome = run.job_outcome if run.job_outcome in ('completed', 'completed_degraded', 'failed', 'aborted', 'skipped') else None
    return dict(id=run.id, timestamp=_timestamp(run.timestamp), type=run.run_type, outcome=outcome)


def _references(db, args):
    run_id = _positive(args, 'run_id')
    baseline_id = _positive(args, 'baseline_id')
    scope = args.get('scope', 'run')
    if scope not in ('run', 'range') or (scope == 'range' and (run_id or baseline_id)):
        raise InvalidComparison()
    start, until = _window(args)
    query = db.query(Run).filter(Run.run_type.in_(RUN_TYPES), Run.timestamp >= start, Run.timestamp < until)
    query = query.order_by(Run.timestamp.desc(), Run.id.desc())
    suggestions = query.with_entities(Run.id, Run.run_type, Run.timestamp, Run.job_outcome).limit(100)
    recent = [_metadata(row) for row in suggestions]
    if scope == 'range':
        return recent, query.filter(Run.run_type == 'automation_run').yield_per(1), None

    if run_id:
        run = db.get(Run, run_id)
        if run is None or run.run_type not in RUN_TYPES:
            raise MissingCheck()
        current = RunView(run)
    else:
        completed = query.filter(Run.run_type == 'automation_run',
                                 or_(Run.job_outcome.in_(('', 'completed')), Run.job_outcome.is_(None)))
        current = next((view for view in map(RunView, completed.yield_per(1)) if view.eligible()), None)
    baseline = None
    if baseline_id:
        baseline = db.get(Run, baseline_id)
        if (not current or not baseline
                or (baseline.timestamp, baseline.id) >= (current.run.timestamp, current.run.id)):
            raise InvalidBaseline()
    return recent, [current] if current else [], baseline


def _comparison(db, current, chosen):
    if chosen:
        baseline = RunView(chosen)
        if not current.comparable(baseline):
            raise InvalidBaseline()
    else:
        baseline = baseline_view(db, current)
    return baseline


def _filters(args):
    category, change = args.get('category'), args.get('change')
    if category and category not in CATEGORIES_ALLOWED:
        raise InvalidComparison()
    if change and change not in (*CHANGES, *FLAGS):
        raise InvalidComparison()
    ids = {}
    for field in FIELDS:
        key = field + '_id'
        if key in args:
            ids[key] = None if args[key] == 'unknown' else _positive(args, key)
    return ids, category, change


def _matches(row, ids, category):
    source = row['current'] or row['previous']
    if any(source[key] != value for key, value in ids.items()):
        return False
    if not category:
        return True
    if row['current'] is None:
        return False
    if category == 'problem':
        return source['problem']
    return matches_category(category, source['outcomes'], source['unverified'])


def _results(db, args):
    ids, category, change = _filters(args)
    page = _positive(args, 'page', 1, maximum=1000000)
    recent, runs, chosen = _references(db, args)
    start = (page - 1) * PAGE_SIZE
    counts, matches, items = Counter(), 0, []
    options = {field: {} for field in FIELDS}
    current = baseline = None
    run_count = compared = total = 0

    single = args.get('scope') != 'range'
    for selected in runs:
        # The previous baseline often becomes the next current report in date
        # order. Reuse its parsed rows only on an exact ID match.
        if single:
            current = selected
        else:
            current = baseline if baseline and baseline.run.id == selected.id else RunView(selected)
        baseline = _comparison(db, current, chosen)
        run_count += 1
        compared += int(baseline is not None)
        for row in compare_views(current, baseline):
            total += int(row['current'] is not None)
            source = row['current'] or row['previous']
            for field in FIELDS:
                key = source[field + '_id']
                options[field].setdefault(key, source[field])
            if not _matches(row, ids, category):
                continue
            counts[row['change']] += 1
            for flag in FLAGS:
                counts[flag] += int(row[flag])
            if change and not (row[change] if change in FLAGS else row['change'] == change):
                continue
            matches += 1
            if start < matches <= start + PAGE_SIZE:
                items.append(dict(row, run_id=current.run.id, baseline_id=baseline.run.id if baseline else None))

    return dict(
        run=_metadata(current.run) if single and current else None,
        baseline=_metadata(baseline.run) if single and baseline else None, recent=recent,
        run_count=run_count, compared=compared, total=total,
        counts={key: counts[key] for key in (*CHANGES, *FLAGS)},
        options={field: [{'id': key, 'name': name} for key, name in values.items()]
                 for field, values in options.items()},
        page=page, page_size=PAGE_SIZE, matches=matches, items=items,
    )


def comparison_response(*, request_args):
    try:
        with connection.get_session() as db:
            response = jsonify(_results(db, request_args))
            response.headers['Cache-Control'] = 'no-store'
            return response
    except MissingCheck:
        return jsonify(error='This check is not available in retained history.'), 404
    except InvalidBaseline:
        return jsonify(error='Choose an earlier completed Full Check with a comparable scope.'), 409
    except InvalidWindow:
        return jsonify(error='Select valid calendar dates up to 31 days apart.'), 400
    except InvalidComparison:
        return jsonify(error='Check the selected filters and choose a single check or a date range.'), 400
    except (ValueError, TypeError, AttributeError, OverflowError):
        return jsonify(error='Saved measurements could not be read.'), 422
