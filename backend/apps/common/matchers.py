"""Shared Key:Value matcher validation, field resolution, object adapters & evaluation engine.

Canonical home for BubuSentry rule matching across TagRule, SilenceRule, InhibitRule,
DropRule, RoutingRule, Runbook, AiOps auto-triage, Workflow, and OutboundConnector.
"""
from __future__ import annotations

import re
from typing import Any

VALID_MATCHER_OPS = {"=", "!=", "=~", "!~", "in", "contains"}


class MatcherValidationError(ValueError):
    def __init__(self, errors: dict[str, str]):
        self.errors = errors
        super().__init__(str(errors))


def validate_matchers(matchers: Any, allow_empty: bool = False) -> list[dict[str, Any]]:
    if matchers is None:
        if allow_empty:
            return []
        raise MatcherValidationError({"matchers": "matchers 不能为空列表。"})

    if not isinstance(matchers, list):
        raise MatcherValidationError({"matchers": "matchers 必须是匹配条件数组。"})

    if not allow_empty and len(matchers) == 0:
        raise MatcherValidationError({"matchers": "请至少配置一条匹配条件。"})

    errors: dict[str, str] = {}
    for idx, item in enumerate(matchers):
        prefix = f"matchers[{idx}]"
        if not isinstance(item, dict):
            errors[prefix] = "每条匹配条件必须是 JSON 对象。"
            continue
        key = item.get("key")
        op = item.get("op", "=")
        value = item.get("value")
        if not key or not isinstance(key, str):
            errors[f"{prefix}.key"] = "key 必须是非空字符串。"
        if op not in VALID_MATCHER_OPS:
            errors[f"{prefix}.op"] = f"操作符 '{op}' 不合法，仅允许 {sorted(VALID_MATCHER_OPS)}。"
        if value is None:
            errors[f"{prefix}.value"] = "value 不能为空。"
        elif op in ("=~", "!~"):
            try:
                re.compile(str(value))
            except re.error as exc:
                errors[f"{prefix}.value"] = f"无效的正则表达式: {exc}"
        elif op == "in" and not isinstance(value, (list, str)):
            errors[f"{prefix}.value"] = "in 操作符的 value 必须是数组或逗号分隔字符串。"

    if errors:
        raise MatcherValidationError(errors)
    return matchers


_CANONICAL_EVENT_FIELDS = {"severity", "status", "title", "description", "host"}


def resolve_matcher_field(event: dict[str, Any], key: str) -> str:
    """Resolve a field key from a normalized matcher event dict (canonical top-level -> labels -> top-level)."""
    if key in _CANONICAL_EVENT_FIELDS:
        top = event.get(key)
        if top not in (None, ""):
            return str(top)
    labels = event.get("labels") or {}
    if isinstance(labels, dict) and key in labels and labels[key] not in (None, ""):
        return str(labels[key])
    val = event.get(key)
    if val is None:
        return ""
    return str(val)


# Backward-compatible private alias
_resolve_field_value = resolve_matcher_field


def alert_to_matcher_event(alert: Any) -> dict[str, Any]:
    """Convert an Alert ORM instance into the canonical normalized dict for `evaluate_matchers`."""
    integration = None
    if getattr(alert, "integration_id", None):
        integration = getattr(alert, "integration", None)
    return {
        "title": getattr(alert, "title", "") or "",
        "description": getattr(alert, "description", "") or "",
        "severity": getattr(alert, "severity", "") or "",
        "status": getattr(alert, "status", "") or "",
        "host": getattr(alert, "host", "") or "",
        "fingerprint": getattr(alert, "fingerprint", "") or "",
        "source": getattr(integration, "name", "") if integration else "",
        "adapter_type": getattr(integration, "adapter_type", "") if integration else "",
        "labels": dict(getattr(alert, "labels_json", None) or {}),
    }


def incident_to_matcher_event(incident: Any) -> dict[str, Any]:
    """Convert an Incident ORM instance into the canonical normalized dict for `evaluate_matchers`."""
    labels = dict(getattr(incident, "labels_json", None) or {})
    incident_no = getattr(incident, "incident_no", "") or ""
    if incident_no:
        labels.setdefault("incident_no", incident_no)
    return {
        "title": getattr(incident, "title", "") or "",
        "description": getattr(incident, "description", "") or "",
        "severity": getattr(incident, "severity", "") or "",
        "status": getattr(incident, "status", "") or "",
        "host": str(labels.get("host") or ""),
        "incident_no": incident_no,
        "labels": labels,
    }


def evaluate_matcher(matcher: dict[str, Any], event: dict[str, Any]) -> bool:
    key = str(matcher.get("key", ""))
    op = matcher.get("op", "=")
    expected = matcher.get("value")
    actual = resolve_matcher_field(event, key)

    if op == "=":
        return actual == str(expected)
    if op == "!=":
        return actual != str(expected)
    if op == "=~":
        try:
            return bool(re.search(str(expected), actual))
        except re.error:
            return False
    if op == "!~":
        try:
            return not bool(re.search(str(expected), actual))
        except re.error:
            return False
    if op == "contains":
        return str(expected).lower() in actual.lower()
    if op == "in":
        if isinstance(expected, list):
            candidates = {str(v).strip() for v in expected}
        else:
            candidates = {v.strip() for v in str(expected).split(",") if v.strip()}
        return actual in candidates
    return False


def evaluate_matchers(matchers: list[dict[str, Any]] | None, event: dict[str, Any]) -> bool:
    """Return True if ALL matchers match the event (empty matchers -> False)."""
    if not matchers:
        return False
    return all(evaluate_matcher(m, event) for m in matchers)
