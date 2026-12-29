"""Alert Drop / Exclusion Rule evaluator (drops matching noise before Alert/Incident creation)."""
from typing import Any

from apps.enrichments.matchers import evaluate_matchers

from .models import DropRule


def match_drop_rule(workspace_id: int, normalized_event: dict[str, Any]) -> DropRule | None:
    """Return the highest-priority active DropRule matching `normalized_event`, or None."""
    rules = list(
        DropRule.objects.filter(workspace_id=workspace_id, is_active=True).order_by("priority", "id")
    )
    for rule in rules:
        if rule.matchers and evaluate_matchers(rule.matchers, normalized_event):
            return rule
    return None
