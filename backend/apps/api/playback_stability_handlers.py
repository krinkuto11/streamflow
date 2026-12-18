"""Playback Stability settings and sanitized passive history."""

import logging
from flask import jsonify
from apps.core.api_responses import error_response
from apps.stream.playback_stability_service import HistoryQuery

logger = logging.getLogger(__name__)


def playback_stability_config_response(*, method, payload=None, get_service):
    try:
        service = get_service()
        return jsonify(service.get_config() if method == 'GET' else service.update_config(payload)), 200
    except ValueError as exc:
        logger.warning('Invalid Playback Stability configuration: %s', exc)
        return error_response('Invalid Playback Stability configuration. Check the supplied settings.', status_code=400, code='invalid_playback_stability_config')
    except Exception:
        logger.exception('Playback Stability settings unavailable')
        return error_response('Playback Stability settings unavailable', status_code=500, code='internal_error')


def playback_stability_history_response(*, payload, get_service):
    try:
        history = HistoryQuery.parse(payload)
    except ValueError:
        return error_response('Invalid Playback Stability history query.', status_code=400,
                              code='invalid_playback_stability_query')
    return playback_stability_status_response(get_service=get_service, history=history)


def playback_stability_status_response(*, get_service, history=None):
    try:
        return jsonify(get_service().get_status(history=history)), 200
    except Exception:
        logger.exception('Playback Stability history unavailable')
        return error_response('Playback Stability history unavailable', status_code=500, code='internal_error')
