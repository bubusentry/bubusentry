"""Backward-compatible re-export of canonical matcher engine from `apps.common.matchers`."""
from apps.common.matchers import (  # noqa: F401
    VALID_MATCHER_OPS,
    MatcherValidationError,
    _CANONICAL_EVENT_FIELDS,
    _resolve_field_value,
    alert_to_matcher_event,
    evaluate_matcher,
    evaluate_matchers,
    incident_to_matcher_event,
    resolve_matcher_field,
    validate_matchers,
)
