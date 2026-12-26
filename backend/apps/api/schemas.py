"""Request schema validation helpers for the Flask API layer."""
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from apps.core.exceptions import ValidationError
from apps.core.regex_selection import rule_key
from apps.stream.audio_codec_scoring import normalize_scoring_weights
from apps.stream.audio_health import DEFAULTS as AUDIO_HEALTH_DEFAULTS
from apps.stream.provider_checks import validate_overrides
from apps.stream.silence_settings import normalize_silence_settings


def _ensure_dict(payload: Any, *, message: str) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValidationError(message)
    return payload


@dataclass(frozen=True)
class M3URefreshResolutionSchema:
    account_id: int
    attempt_id: str
    confirmed_finished: bool

    @classmethod
    def from_payload(cls, payload: Any) -> "M3URefreshResolutionSchema":
        from uuid import UUID

        data = _ensure_dict(payload, message='Resolution data is required')
        account_id = data.get('account_id')
        if type(account_id) is not int or account_id <= 0:
            raise ValidationError('account_id must be a positive integer')
        try:
            attempt_id = str(UUID(data.get('attempt_id', '')))
        except (ValueError, TypeError, AttributeError):
            raise ValidationError('attempt_id must identify the pending refresh start') from None
        if data.get('confirmed_finished') is not True:
            raise ValidationError('Confirm that both live and VOD refresh tasks have finished or stopped in Dispatcharr')
        return cls(account_id=account_id, attempt_id=attempt_id, confirmed_finished=True)


def _parse_bool(value: Any, *, field_name: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes", "on"}:
            return True
        if lowered in {"false", "0", "no", "off"}:
            return False
    raise ValidationError(f"{field_name} must be a boolean")


_VALID_SESSION_TYPES = {"ffmpeg", "openstream"}


def _parse_session_type(value: Any) -> str:
    """Validate the monitoring backend; defaults to 'ffmpeg' when omitted."""
    if value in (None, ""):
        return "ffmpeg"
    if isinstance(value, str) and value.strip().lower() in _VALID_SESSION_TYPES:
        return value.strip().lower()
    raise ValidationError("session_type must be one of: ffmpeg, openstream")


def _parse_session_interval(data: Dict[str, Any], name: str, minimum: int, maximum: int) -> int:
    """Accept a bounded millisecond interval from a monitoring form or API client."""
    value = data.get(name, 1000)
    if isinstance(value, bool):
        raise ValidationError(f"{name} must be an integer between {minimum} and {maximum}")
    try:
        interval = int(value)
    except (TypeError, ValueError):
        raise ValidationError(f"{name} must be an integer between {minimum} and {maximum}") from None
    if not minimum <= interval <= maximum:
        raise ValidationError(f"{name} must be an integer between {minimum} and {maximum}")
    return interval


def _ensure_non_empty_list(value: Any, *, field_name: str) -> List[Any]:
    if not isinstance(value, list) or len(value) == 0:
        raise ValidationError(f"{field_name} must be a non-empty list")
    return value


def _normalize_profile_payload(data: Dict[str, Any]) -> Dict[str, Any]:
    if "run_actions" in data:
        from apps.automation.run_actions.plan import validate_actions, InvalidAction
        try:
            data = {**data, "run_actions": validate_actions(data["run_actions"])}
        except InvalidAction as exc:
            raise ValidationError(str(exc)) from None
    if "scoring_weights" in data:
        try:
            weights = normalize_scoring_weights(data["scoring_weights"], strict=True)
        except ValueError as exc:
            raise ValidationError(str(exc)) from None
        data = {**data, "scoring_weights": weights}

    stream_checking = data.get("stream_checking")
    if stream_checking is None:
        return data

    if not isinstance(stream_checking, dict):
        raise ValidationError("stream_checking must be an object")

    normalized = dict(data)
    normalized_stream_checking = dict(stream_checking)

    if "adaptive_intervals" in stream_checking:
        from apps.automation.adaptive_intervals import validate_adaptive_intervals
        try:
            normalized_stream_checking["adaptive_intervals"] = validate_adaptive_intervals(
                stream_checking["adaptive_intervals"]
            )
        except ValueError:
            raise ValidationError(
                "Choose a stable interval of 3–72 hours and a full interval of 6–168 hours "
                "at least as long as the stable interval."
            ) from None
    if any(field in stream_checking for field in ("reliability_enabled", "reliability_weight", "reliability_min_checks")):
        from apps.stream.checker.reliability_config import reliability_options
        try:
            reliability_options(stream_checking, strict=True)
        except ValueError:
            raise ValidationError(
                "Reliability requires a boolean switch, a weight from 0 to 0.25 and 5–30 observations."
            ) from None

    for bool_field in (
        "remove_dead_streams",
        "blank_check_enabled",
        "treat_blank_as_dead",
        "freeze_check_enabled",
        "treat_freeze_as_dead",
        "require_audio_track",
        "silent_audio_check_enabled",
        *AUDIO_HEALTH_DEFAULTS,
    ):
        if bool_field not in normalized_stream_checking:
            continue
        normalized_stream_checking[bool_field] = _parse_bool(
            normalized_stream_checking[bool_field],
            field_name=f"stream_checking.{bool_field}",
        )

    try:
        validate_overrides(normalized_stream_checking.get("provider_overrides", {}))
        silence = normalize_silence_settings(normalized_stream_checking, strict=True)
    except ValueError as exc:
        raise ValidationError(f"stream_checking.{exc}") from None
    # Preserve omitted keys in legacy profiles and partial updates.
    for key in silence.keys() & normalized_stream_checking.keys():
        normalized_stream_checking[key] = silence[key]

    if "max_loop_duration" in normalized_stream_checking:
        raw_value = normalized_stream_checking["max_loop_duration"]
        if isinstance(raw_value, bool):
            raise ValidationError("stream_checking.max_loop_duration must be an integer")
        try:
            max_loop_duration = int(raw_value)
        except (TypeError, ValueError):
            raise ValidationError("stream_checking.max_loop_duration must be an integer") from None
        normalized_stream_checking["max_loop_duration"] = max(10, min(240, max_loop_duration))

    normalized["stream_checking"] = normalized_stream_checking
    return normalized


@dataclass(frozen=True)
class RegexPatternCreateSchema:
    channel_id: str
    name: str
    regex: Any
    enabled: bool
    m3u_accounts: Optional[List[int]]

    @classmethod
    def from_payload(cls, payload: Any) -> "RegexPatternCreateSchema":
        data = _ensure_dict(payload, message="No pattern data provided")

        required_fields = ("channel_id", "name", "regex")
        missing = [field for field in required_fields if field not in data]
        if missing:
            raise ValidationError(
                "Missing required fields",
                details={"missing_fields": missing},
            )

        channel_id = str(data["channel_id"]).strip()
        name = str(data["name"]).strip()
        regex = data["regex"]

        if not channel_id:
            raise ValidationError("channel_id cannot be empty")
        if not name:
            raise ValidationError("name cannot be empty")
        if not isinstance(regex, (str, list)):
            raise ValidationError("regex must be a string or list")

        enabled = data.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ValidationError("enabled must be a boolean")

        m3u_accounts = data.get("m3u_accounts")
        if m3u_accounts is not None:
            if not isinstance(m3u_accounts, list):
                raise ValidationError("m3u_accounts must be a list of integer IDs")
            normalized_accounts: List[int] = []
            for account_id in m3u_accounts:
                try:
                    normalized_accounts.append(int(account_id))
                except (TypeError, ValueError):
                    raise ValidationError("m3u_accounts must be a list of integer IDs") from None
            m3u_accounts = normalized_accounts

        return cls(
            channel_id=channel_id,
            name=name,
            regex=regex,
            enabled=enabled,
            m3u_accounts=m3u_accounts,
        )


@dataclass(frozen=True)
class ChannelMatchSettingsSchema:
    match_by_tvg_id: Optional[bool]

    @classmethod
    def from_payload(cls, payload: Any) -> "ChannelMatchSettingsSchema":
        data = _ensure_dict(payload, message="No settings provided")

        match_by_tvg_id = None
        if "match_by_tvg_id" in data:
            match_by_tvg_id = _parse_bool(data["match_by_tvg_id"], field_name="match_by_tvg_id")

        if match_by_tvg_id is None:
            raise ValidationError("No supported settings provided")

        return cls(match_by_tvg_id=match_by_tvg_id)


@dataclass(frozen=True)
class GroupRegexConfigSchema:
    regex_patterns: List[Any]
    enabled: bool
    match_by_tvg_id: bool
    name: str
    m3u_accounts: Optional[List[int]]

    @classmethod
    def from_payload(cls, payload: Any) -> "GroupRegexConfigSchema":
        data = _ensure_dict(payload, message="No data provided")

        regex_patterns = data.get("regex_patterns")
        if regex_patterns is None:
            regex_patterns = data.get("regex", [])

        if not isinstance(regex_patterns, list):
            raise ValidationError("regex_patterns must be a list")

        enabled_raw = data.get("enabled", True)
        match_by_tvg_id_raw = data.get("match_by_tvg_id", False)
        enabled = _parse_bool(enabled_raw, field_name="enabled")
        match_by_tvg_id = _parse_bool(match_by_tvg_id_raw, field_name="match_by_tvg_id")

        name = str(data.get("name", "")).strip()

        m3u_accounts = data.get("m3u_accounts")
        if m3u_accounts is not None:
            if not isinstance(m3u_accounts, list):
                raise ValidationError("m3u_accounts must be a list of integer IDs")
            normalized_accounts: List[int] = []
            for account_id in m3u_accounts:
                try:
                    normalized_accounts.append(int(account_id))
                except (TypeError, ValueError):
                    raise ValidationError("m3u_accounts must be a list of integer IDs") from None
            m3u_accounts = normalized_accounts

        return cls(
            regex_patterns=regex_patterns,
            enabled=enabled,
            match_by_tvg_id=match_by_tvg_id,
            name=name,
            m3u_accounts=m3u_accounts,
        )


@dataclass(frozen=True)
class BulkRegexPatternsSchema:
    channel_ids: List[int]
    regex_patterns: List[Any]
    m3u_accounts: Optional[List[int]]

    @classmethod
    def from_payload(cls, payload: Any) -> "BulkRegexPatternsSchema":
        data = _ensure_dict(payload, message="No data provided")

        channel_ids_raw = _ensure_non_empty_list(data.get("channel_ids"), field_name="channel_ids")
        try:
            channel_ids = [int(cid) for cid in channel_ids_raw]
        except (TypeError, ValueError):
            raise ValidationError("channel_ids must be a list of integers") from None

        regex_patterns = _ensure_non_empty_list(
            data.get("regex_patterns"), field_name="regex_patterns"
        )

        m3u_accounts = data.get("m3u_accounts")
        if m3u_accounts is not None:
            if not isinstance(m3u_accounts, list):
                raise ValidationError("m3u_accounts must be a list of integer IDs")
            normalized_accounts: List[int] = []
            for account_id in m3u_accounts:
                try:
                    normalized_accounts.append(int(account_id))
                except (TypeError, ValueError):
                    raise ValidationError("m3u_accounts must be a list of integer IDs") from None
            m3u_accounts = normalized_accounts

        return cls(channel_ids=channel_ids, regex_patterns=regex_patterns, m3u_accounts=m3u_accounts)


def _selection_ids(data):
    values = _ensure_non_empty_list(data.get("channel_ids"), field_name="channel_ids")
    if len(values) > 10000 or any(
        type(value) not in (int, str) or not str(value).isascii() or not str(value).isdigit()
        or len(str(value)) > 20 or int(value) <= 0 for value in values
    ):
        raise ValidationError("channel_ids must contain at most 10000 positive integer IDs")
    return list(dict.fromkeys(int(value) for value in values))


def _selection_scope(value):
    if value is not None and (
        not isinstance(value, list) or any(type(i) is not int or i <= 0 for i in value)
    ):
        raise ValidationError("m3u_accounts must be null or a list of positive integer IDs")
    return value


@dataclass(frozen=True)
class RegexSelectionSchema:
    by_channel: Dict[int, set]

    @classmethod
    def from_payload(cls, payload):
        data = _ensure_dict(payload, message="No selection provided")
        by_channel = {cid: set() for cid in _selection_ids(data)}
        rows = _ensure_non_empty_list(data.get("selected_patterns"), field_name="selected_patterns")
        for item in rows:
            row = _ensure_dict(item, message="Invalid selection")
            text = row.get("pattern")
            if not isinstance(text, str) or not text or "m3u_accounts" not in row:
                raise ValidationError("Each selected pattern requires its text and playlist scope")
            key = rule_key(text, _selection_scope(row["m3u_accounts"]))
            for cid in _selection_ids(row):
                if cid not in by_channel:
                    raise ValidationError("Pattern references an unselected channel")
                by_channel[cid].add(key)
        return cls(by_channel)


@dataclass(frozen=True)
class RegexMassEditSchema:
    channel_ids: List[int]
    find_pattern: str
    replace_pattern: str
    use_regex: bool
    selection: Optional[RegexSelectionSchema] = None

    @classmethod
    def from_payload(cls, payload: Any) -> "RegexMassEditSchema":
        data = _ensure_dict(payload, message="No data provided")
        raw_ids = _ensure_non_empty_list(data.get("channel_ids"), field_name="channel_ids")
        if len(raw_ids) > 10000 or any(isinstance(value, bool) or not isinstance(value, (int, str)) for value in raw_ids):
            raise ValidationError("channel_ids must contain at most 10000 integer IDs")
        try:
            channel_ids = [int(value) for value in raw_ids]
        except (ValueError, TypeError):
            raise ValidationError("channel_ids must be a list of integers") from None
        for field in ('find_pattern', 'replace_pattern'):
            if not isinstance(data.get(field), str) or len(data[field]) > 16384:
                raise ValidationError(f"{field} must be a string of at most 16384 characters")
        selection = RegexSelectionSchema.from_payload(data) if "selected_patterns" in data else None
        if selection:
            channel_ids = list(selection.by_channel)
            _selection_scope(data.get("new_m3u_accounts"))
        return cls(channel_ids, data['find_pattern'], data['replace_pattern'],
                   _parse_bool(data.get('use_regex', False), field_name='use_regex'), selection)


@dataclass(frozen=True)
class AutomationProfileCreateSchema:
    profile_data: Dict[str, Any]

    @classmethod
    def from_payload(cls, payload: Any) -> "AutomationProfileCreateSchema":
        data = _ensure_dict(payload, message="No data provided")
        name = str(data.get("name", "")).strip()
        if not name:
            raise ValidationError("Profile name is required")
        return cls(profile_data=_normalize_profile_payload(data))


@dataclass(frozen=True)
class AutomationProfileUpdateSchema:
    profile_data: Dict[str, Any]

    @classmethod
    def from_payload(cls, payload: Any) -> "AutomationProfileUpdateSchema":
        data = _ensure_dict(payload, message="No data provided")
        if not data:
            raise ValidationError("No data provided")
        return cls(profile_data=_normalize_profile_payload(data))


@dataclass(frozen=True)
class ProfileIdsBulkDeleteSchema:
    profile_ids: List[Any]

    @classmethod
    def from_payload(cls, payload: Any) -> "ProfileIdsBulkDeleteSchema":
        data = _ensure_dict(payload, message="No data provided")
        profile_ids = _ensure_non_empty_list(data.get("profile_ids"), field_name="profile_ids")
        return cls(profile_ids=profile_ids)


@dataclass(frozen=True)
class SingleEntityProfileAssignmentSchema:
    entity_id: Any
    profile_id: Optional[Any]

    @classmethod
    def from_payload(cls, payload: Any, *, entity_field: str) -> "SingleEntityProfileAssignmentSchema":
        data = _ensure_dict(payload, message="No data provided")
        entity_id = data.get(entity_field)
        if entity_id is None:
            raise ValidationError(f"{entity_field} is required")
        return cls(entity_id=entity_id, profile_id=data.get("profile_id"))


@dataclass(frozen=True)
class MultiEntityProfileAssignmentSchema:
    entity_ids: List[Any]
    profile_id: Optional[Any]

    @classmethod
    def from_payload(cls, payload: Any, *, entity_field: str) -> "MultiEntityProfileAssignmentSchema":
        data = _ensure_dict(payload, message="No data provided")
        entity_ids = _ensure_non_empty_list(data.get(entity_field), field_name=entity_field)
        return cls(entity_ids=entity_ids, profile_id=data.get("profile_id"))


@dataclass(frozen=True)
class AutomationPeriodCreateSchema:
    period_data: Dict[str, Any]

    @classmethod
    def from_payload(cls, payload: Any) -> "AutomationPeriodCreateSchema":
        data = _ensure_dict(payload, message="No data provided")

        name = str(data.get("name", "")).strip()
        if not name:
            raise ValidationError("Period name is required")

        schedule = data.get("schedule")
        if not isinstance(schedule, dict):
            raise ValidationError("Schedule is required")

        schedule_type = str(schedule.get("type", "")).strip()
        schedule_value = schedule.get("value")
        if not schedule_type or schedule_value in (None, ""):
            raise ValidationError("schedule.type and schedule.value are required")

        return cls(period_data=data)


@dataclass(frozen=True)
class AutomationPeriodUpdateSchema:
    period_data: Dict[str, Any]

    @classmethod
    def from_payload(cls, payload: Any) -> "AutomationPeriodUpdateSchema":
        data = _ensure_dict(payload, message="No data provided")
        if not data:
            raise ValidationError("No data provided")

        if "schedule" in data:
            schedule = data.get("schedule")
            if not isinstance(schedule, dict):
                raise ValidationError("schedule must be an object")
            if "type" in schedule and schedule.get("value") in (None, ""):
                raise ValidationError("schedule.value is required when schedule.type is provided")

        return cls(period_data=data)


@dataclass(frozen=True)
class PeriodAssignmentSchema:
    entity_ids: List[Any]
    profile_id: Any
    replace: bool

    @classmethod
    def from_payload(cls, payload: Any, *, entity_field: str) -> "PeriodAssignmentSchema":
        data = _ensure_dict(payload, message="No data provided")
        entity_ids = _ensure_non_empty_list(data.get(entity_field), field_name=entity_field)

        profile_id = data.get("profile_id")
        if profile_id in (None, ""):
            raise ValidationError("profile_id is required")

        replace = _parse_bool(data.get("replace", False), field_name="replace")
        return cls(entity_ids=entity_ids, profile_id=profile_id, replace=replace)


@dataclass(frozen=True)
class PeriodRemovalSchema:
    entity_ids: List[Any]

    @classmethod
    def from_payload(cls, payload: Any, *, entity_field: str) -> "PeriodRemovalSchema":
        data = _ensure_dict(payload, message="No data provided")
        entity_ids = _ensure_non_empty_list(data.get(entity_field), field_name=entity_field)
        return cls(entity_ids=entity_ids)


@dataclass(frozen=True)
class BatchPeriodAssignmentsSchema:
    entity_ids: List[Any]
    period_assignments: List[Dict[str, Any]]
    replace: bool

    @classmethod
    def from_payload(cls, payload: Any, *, entity_field: str) -> "BatchPeriodAssignmentsSchema":
        data = _ensure_dict(payload, message="No data provided")

        entity_ids = _ensure_non_empty_list(data.get(entity_field), field_name=entity_field)
        period_assignments_raw = _ensure_non_empty_list(
            data.get("period_assignments"), field_name="period_assignments"
        )

        period_assignments: List[Dict[str, Any]] = []
        for assignment in period_assignments_raw:
            if not isinstance(assignment, dict):
                raise ValidationError("Each period assignment must be an object")
            if assignment.get("period_id") in (None, "") or assignment.get("profile_id") in (None, ""):
                raise ValidationError("Each period assignment must have period_id and profile_id")
            period_assignments.append(assignment)

        replace = _parse_bool(data.get("replace", False), field_name="replace")
        return cls(entity_ids=entity_ids, period_assignments=period_assignments, replace=replace)


@dataclass(frozen=True)
class BatchPeriodUsageSchema:
    channel_ids: List[Any]

    @classmethod
    def from_payload(cls, payload: Any) -> "BatchPeriodUsageSchema":
        data = _ensure_dict(payload, message="No data provided")
        channel_ids = _ensure_non_empty_list(data.get("channel_ids"), field_name="channel_ids")
        return cls(channel_ids=channel_ids)


@dataclass(frozen=True)
class StreamSessionCreateSchema:
    channel_id: str
    regex_filter: Optional[str]
    pre_event_minutes: int
    stagger_ms: int
    timeout_ms: int
    evaluation_interval_ms: int
    enforce_sync_interval_ms: int
    epg_event: Optional[Dict[str, Any]]
    auto_created: bool
    auto_create_rule_id: Optional[str]
    enable_looping_detection: bool
    enable_logo_detection: bool
    session_type: str

    @classmethod
    def from_payload(cls, payload: Any) -> "StreamSessionCreateSchema":
        data = _ensure_dict(payload, message="No session data provided")

        channel_id = str(data.get("channel_id", "")).strip()
        if not channel_id:
            raise ValidationError("channel_id is required")

        try:
            pre_event_minutes = int(data.get("pre_event_minutes", 30))
            stagger_ms = int(data.get("stagger_ms", 200))
            timeout_ms = int(data.get("timeout_ms", 30000))
        except (TypeError, ValueError):
            raise ValidationError("pre_event_minutes, stagger_ms, and timeout_ms must be integers") from None

        regex_filter_raw = data.get("regex_filter")
        regex_filter = None if regex_filter_raw in (None, "") else str(regex_filter_raw)

        epg_event = data.get("epg_event")
        if epg_event is not None and not isinstance(epg_event, dict):
            raise ValidationError("epg_event must be an object")

        auto_created = _parse_bool(data.get("auto_created", False), field_name="auto_created")
        enable_looping_detection = _parse_bool(
            data.get("enable_looping_detection", True), field_name="enable_looping_detection"
        )
        enable_logo_detection = _parse_bool(
            data.get("enable_logo_detection", True), field_name="enable_logo_detection"
        )

        auto_create_rule_id_raw = data.get("auto_create_rule_id")
        auto_create_rule_id = None if auto_create_rule_id_raw in (None, "") else str(auto_create_rule_id_raw)

        session_type = _parse_session_type(data.get("session_type"))

        return cls(
            channel_id=channel_id,
            regex_filter=regex_filter,
            pre_event_minutes=pre_event_minutes,
            stagger_ms=stagger_ms,
            timeout_ms=timeout_ms,
            evaluation_interval_ms=_parse_session_interval(data, "evaluation_interval_ms", 100, 60000),
            enforce_sync_interval_ms=_parse_session_interval(data, "enforce_sync_interval_ms", 500, 10000),
            epg_event=epg_event,
            auto_created=auto_created,
            auto_create_rule_id=auto_create_rule_id,
            enable_looping_detection=enable_looping_detection,
            enable_logo_detection=enable_logo_detection,
            session_type=session_type,
        )


@dataclass(frozen=True)
class GroupStreamSessionsCreateSchema:
    group_id: int
    regex_filter: Optional[str]
    pre_event_minutes: int
    stagger_ms: int
    timeout_ms: int
    evaluation_interval_ms: int
    enforce_sync_interval_ms: int
    enable_looping_detection: bool
    enable_logo_detection: bool
    session_type: str

    @classmethod
    def from_payload(cls, payload: Any) -> "GroupStreamSessionsCreateSchema":
        data = _ensure_dict(payload, message="No group session data provided")

        group_id_raw = data.get("group_id")
        if group_id_raw in (None, ""):
            raise ValidationError("group_id is required")
        try:
            group_id = int(group_id_raw)
        except (TypeError, ValueError):
            raise ValidationError("group_id must be an integer") from None

        try:
            pre_event_minutes = int(data.get("pre_event_minutes", 30))
            stagger_ms = int(data.get("stagger_ms", 200))
            timeout_ms = int(data.get("timeout_ms", 30000))
        except (TypeError, ValueError):
            raise ValidationError("pre_event_minutes, stagger_ms, and timeout_ms must be integers") from None

        regex_filter_raw = data.get("regex_filter")
        regex_filter = None if regex_filter_raw in (None, "") else str(regex_filter_raw)

        return cls(
            group_id=group_id,
            regex_filter=regex_filter,
            pre_event_minutes=pre_event_minutes,
            stagger_ms=stagger_ms,
            timeout_ms=timeout_ms,
            evaluation_interval_ms=_parse_session_interval(data, "evaluation_interval_ms", 100, 60000),
            enforce_sync_interval_ms=_parse_session_interval(data, "enforce_sync_interval_ms", 500, 10000),
            enable_looping_detection=_parse_bool(
                data.get("enable_looping_detection", True), field_name="enable_looping_detection"
            ),
            enable_logo_detection=_parse_bool(
                data.get("enable_logo_detection", True), field_name="enable_logo_detection"
            ),
            session_type=_parse_session_type(data.get("session_type")),
        )


@dataclass(frozen=True)
class SessionIdsPayloadSchema:
    session_ids: List[str]

    @classmethod
    def from_payload(cls, payload: Any) -> "SessionIdsPayloadSchema":
        data = _ensure_dict(payload, message="No session data provided")
        session_ids = data.get("session_ids")

        if not isinstance(session_ids, list) or not session_ids:
            raise ValidationError("session_ids must be a non-empty list")

        normalized_ids = [str(session_id).strip() for session_id in session_ids if str(session_id).strip()]
        if not normalized_ids:
            raise ValidationError("session_ids must contain at least one valid id")

        return cls(session_ids=normalized_ids)


@dataclass(frozen=True)
class SessionSettingsUpdateSchema:
    review_duration: Optional[float]
    loop_review_duration: Optional[float]

    @classmethod
    def from_payload(cls, payload: Any) -> "SessionSettingsUpdateSchema":
        data = _ensure_dict(payload, message="No settings provided")

        review_duration = None
        loop_review_duration = None

        if "review_duration" in data:
            try:
                review_duration = float(data.get("review_duration"))
            except (TypeError, ValueError):
                raise ValidationError("review_duration must be a number") from None
            if review_duration < 0:
                raise ValidationError("review_duration must be greater than or equal to 0")

        if "loop_review_duration" in data:
            try:
                loop_review_duration = float(data.get("loop_review_duration"))
            except (TypeError, ValueError):
                raise ValidationError("loop_review_duration must be a number") from None
            if loop_review_duration < 0:
                raise ValidationError("loop_review_duration must be greater than or equal to 0")

        if review_duration is None and loop_review_duration is None:
            raise ValidationError("No settings provided")

        return cls(review_duration=review_duration, loop_review_duration=loop_review_duration)


@dataclass(frozen=True)
class SchedulingConfigUpdateSchema:
    config: Dict[str, Any]

    @classmethod
    def from_payload(cls, payload: Any) -> "SchedulingConfigUpdateSchema":
        data = _ensure_dict(payload, message="No configuration provided")
        if not data:
            raise ValidationError("No configuration provided")
        return cls(config=data)


@dataclass(frozen=True)
class ScheduledEventCreateSchema:
    event_data: Dict[str, Any]

    @classmethod
    def from_payload(cls, payload: Any) -> "ScheduledEventCreateSchema":
        data = _ensure_dict(payload, message="No event data provided")
        required_fields = ["channel_id", "program_start_time", "program_end_time", "program_title"]
        missing = [field for field in required_fields if field not in data]
        if missing:
            raise ValidationError("Missing required fields", details={"missing_fields": missing})
        return cls(event_data=data)


@dataclass(frozen=True)
class AutoCreateRuleCreateSchema:
    rule_data: Dict[str, Any]

    @classmethod
    def from_payload(cls, payload: Any) -> "AutoCreateRuleCreateSchema":
        data = _ensure_dict(payload, message="No rule data provided")

        required_fields = ["name", "regex_pattern"]
        missing = [field for field in required_fields if field not in data]
        if missing:
            raise ValidationError("Missing required fields", details={"missing_fields": missing})

        if "channel_id" not in data and "channel_ids" not in data and "channel_group_ids" not in data:
            raise ValidationError("Missing required field: channel_id, channel_ids, or channel_group_ids")

        return cls(rule_data=data)


@dataclass(frozen=True)
class AutoCreateRuleUpdateSchema:
    rule_data: Dict[str, Any]

    @classmethod
    def from_payload(cls, payload: Any) -> "AutoCreateRuleUpdateSchema":
        data = _ensure_dict(payload, message="No rule data provided")
        if not data:
            raise ValidationError("No rule data provided")
        return cls(rule_data=data)


@dataclass(frozen=True)
class AutoCreateRuleTestSchema:
    channel_id: Any
    channel_ids: List[Any]
    channel_group_ids: List[Any]
    regex_pattern: str
    minutes_before: int
    max_events_per_run: Optional[int]

    @classmethod
    def from_payload(cls, payload: Any) -> "AutoCreateRuleTestSchema":
        data = _ensure_dict(payload, message="No test data provided")
        required_fields = ["regex_pattern"]
        missing = [field for field in required_fields if field not in data]
        if missing:
            raise ValidationError("Missing required fields", details={"missing_fields": missing})

        channel_ids: List[Any] = []
        channel_group_ids: List[Any] = []

        channel_id = data.get("channel_id")
        if "channel_id" in data:
            channel_ids.append(channel_id)

        if "channel_ids" in data:
            raw_channel_ids = data.get("channel_ids")
            if not isinstance(raw_channel_ids, list):
                raise ValidationError("channel_ids must be a list")
            channel_ids.extend(raw_channel_ids)

        if "channel_group_ids" in data:
            raw_group_ids = data.get("channel_group_ids")
            if not isinstance(raw_group_ids, list):
                raise ValidationError("channel_group_ids must be a list")
            channel_group_ids.extend(raw_group_ids)

        if not channel_ids and not channel_group_ids:
            raise ValidationError("Missing required field: channel_id, channel_ids, or channel_group_ids")

        try:
            minutes_before = int(data.get("minutes_before", 0))
        except (TypeError, ValueError):
            raise ValidationError("minutes_before must be an integer") from None
        if minutes_before < 0:
            raise ValidationError("minutes_before must be 0 or greater")

        max_events_per_run = None
        if "max_events_per_run" in data:
            try:
                max_events_per_run = int(data.get("max_events_per_run"))
            except (TypeError, ValueError):
                raise ValidationError("max_events_per_run must be an integer") from None
            if max_events_per_run < 1:
                raise ValidationError("max_events_per_run must be 1 or greater")

        return cls(
            channel_id=channel_id,
            channel_ids=channel_ids,
            channel_group_ids=channel_group_ids,
            regex_pattern=str(data["regex_pattern"]),
            minutes_before=minutes_before,
            max_events_per_run=max_events_per_run,
        )


@dataclass(frozen=True)
class AutoCreateRulesImportSchema:
    rules_data: List[Dict[str, Any]]

    @classmethod
    def from_payload(cls, payload: Any) -> "AutoCreateRulesImportSchema":
        if not isinstance(payload, list):
            raise ValidationError("Rules data must be an array")
        return cls(rules_data=payload)
