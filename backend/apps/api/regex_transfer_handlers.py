"""Guarded channel regex import/export. No Dispatcharr mutations."""

from flask import jsonify

from apps.automation.regex_inventory import InventoryUnavailable, live_inventory
from apps.automation.regex_transfer import (
    InvalidImport, export_identity, prepare_import, read_json, validate_document,
)
from apps.core.api_responses import error_response
from apps.core.dispatcharr_gate import gate
from apps.core.logging_config import setup_logging
from apps.core.regex_selection import StaleRegexSelection
from apps.database.manager import get_db_manager

logger = setup_logging(__name__)


def _inventory_error():
    return error_response("Could not verify the full Dispatcharr channel and M3U account lists. "
                          "Check the connection and try again.", status_code=503, code="inventory_unavailable")


def _stale():
    return error_response("The file, settings or Dispatcharr inventory changed. Review a new preview.",
                          status_code=409, code="stale_preview")


def _review_request(payload, operation):
    if operation == "legacy":
        # The original endpoint accepts the file contents directly.
        if isinstance(payload, bytes):
            try:
                payload = read_json(payload.decode("utf-8-sig"))
            except UnicodeError:
                raise InvalidImport("Select a UTF-8 JSON file.") from None
        return validate_document(payload), "replace"

    allowed = {"document", "mode"}
    if operation == "apply":
        allowed.update({"token", "confirmations", "confirm_replace"})
    if not isinstance(payload, dict) or not payload.keys() <= allowed or payload.get("mode") not in ("merge", "replace"):
        raise InvalidImport("Provide the original document and choose merge or replace.")
    return validate_document(read_json(payload.get("document"))), payload["mode"]


def _check_confirmations(payload, review, legacy):
    conflicts = review["conflicts"]
    if legacy:
        # Legacy callers explicitly select IDs when no identity metadata is
        # available. An actual contradiction still requires interactive review.
        conflicts = [item for item in conflicts if item["reason"] != "unnamed"]
        if not conflicts:
            return
    else:
        if payload.get("token") != review["token"]:
            return _stale()
        confirmations = payload.get("confirmations", [])
        if not isinstance(confirmations, list) or not all(isinstance(item, str) for item in confirmations):
            raise InvalidImport("Invalid identity confirmations.")
        if not any(item["reason"] == "unknown" for item in conflicts) and set(confirmations) == {
            item["key"] for item in conflicts
        }:
            count = payload.get("confirm_replace")
            if review["mode"] == "replace" and (
                type(count) is not int or count != review["counts"].get("deleted", 0)
            ):
                raise InvalidImport("Confirm full replacement with the exact channel deletion count.")
            return
    return error_response("Resolve channel and provider identities before importing.",
                          status_code=409, code="identity_conflict", details={"conflicts": conflicts})


def import_regex_patterns_response(*, payload, get_regex_matcher, operation="legacy"):
    try:
        document, mode = _review_request(payload, operation)
        inventory = live_inventory()
        current = get_db_manager().regex_snapshot()
        review, updated = prepare_import(document, mode, current, inventory)
        if operation == "preview":
            response = jsonify(review)
            response.headers["Cache-Control"] = "no-store"
            return response
        problem = _check_confirmations(payload, review, operation == "legacy")
        if problem:
            return problem
        matcher = get_regex_matcher()
        if inventory["generation"] != gate.generation:
            return _stale()
        matcher.commit_regex_import(current, updated)
        count = len(document["patterns"])
        return jsonify(message=f"Successfully imported {count} patterns", pattern_count=count)
    except InvalidImport as exc:
        return error_response(str(exc), code="invalid_import")
    except InventoryUnavailable:
        return _inventory_error()
    except StaleRegexSelection:
        return _stale()
    except Exception as exc:
        logger.error("Regex import failed (%s)", type(exc).__name__)
        return error_response("Could not complete the import. Check the server logs and preview again.",
                              status_code=500, code="import_failed")


def export_regex_patterns_response(*, with_inventory=False):
    try:
        db = get_db_manager()
        if with_inventory:
            inventory = live_inventory()
            export = db.regex_snapshot()
            export["identity"] = export_identity(export["patterns"], inventory)
        else:
            export = db.export_channel_regex_configs_as_json()
        response = jsonify(export)
        response.headers["Cache-Control"] = "no-store"
        return response
    except InventoryUnavailable:
        return _inventory_error()
    except Exception as exc:
        logger.error("Regex export failed (%s)", type(exc).__name__)
        return error_response("Could not export regex settings.", status_code=500, code="export_failed")
