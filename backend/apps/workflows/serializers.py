"""DRF Serializers for EventWorkflow & WorkflowExecutionLog (list/detail split per Rule 10)."""
from __future__ import annotations

from rest_framework import serializers

from apps.enrichments.matchers import MatcherValidationError, validate_matchers

from .engine import WorkflowGraphError, compile_steps_from_graph
from .models import (
    EventWorkflow,
    WorkflowExecutionLog,
    build_execution_plan,
    normalize_explicit_steps,
    validate_steps_for_trigger,
)


class EventWorkflowSerializer(serializers.ModelSerializer):
    created_by_name = serializers.SerializerMethodField()
    updated_by_name = serializers.SerializerMethodField()
    step_count = serializers.SerializerMethodField()
    execution_plan = serializers.SerializerMethodField()

    class Meta:
        model = EventWorkflow
        fields = (
            "id",
            "workspace",
            "name",
            "description",
            "trigger_event",
            "priority",
            "match_all",
            "matchers",
            "nodes_json",
            "edges_json",
            "steps_json",
            "step_count",
            "execution_plan",
            "is_active",
            "created_by",
            "created_by_name",
            "updated_by",
            "updated_by_name",
            "created_at",
            "updated_at",
        )
        read_only_fields = ("id", "workspace", "created_by", "updated_by", "created_at", "updated_at")

    def get_created_by_name(self, obj: EventWorkflow) -> str:
        u = obj.created_by
        return (getattr(u, "name", "") or u.username) if u else ""

    def get_updated_by_name(self, obj: EventWorkflow) -> str:
        u = obj.updated_by
        return (getattr(u, "name", "") or u.username) if u else ""

    def get_step_count(self, obj: EventWorkflow) -> int:
        return len(obj.steps_json or [])

    def get_execution_plan(self, obj: EventWorkflow) -> list[dict]:
        return build_execution_plan(obj.steps_json or [])

    def validate_matchers(self, value):
        if value is None or value == []:
            return []
        try:
            return validate_matchers(value)
        except MatcherValidationError as exc:
            raise serializers.ValidationError(str(exc))

    def validate(self, attrs):
        match_all = attrs.get("match_all", self.instance.match_all if self.instance else False)
        matchers = attrs.get("matchers", self.instance.matchers if self.instance else [])
        if not match_all and not matchers:
            raise serializers.ValidationError(
                {"matchers": "请至少配置 1 条匹配条件，或显式开启「匹配全部对象」(match_all=true)。"}
            )

        nodes = attrs.get("nodes_json")
        edges = attrs.get("edges_json")
        steps = attrs.get("steps_json")

        # S14-02: Explicit `steps_json` order is ALWAYS the single source of truth when provided.
        # UI layout/coordinates MUST NEVER override or reorder `steps_json`.
        if steps is not None:
            normalized_steps, step_errors = normalize_explicit_steps(steps)
            if step_errors:
                raise serializers.ValidationError({"steps_json": "；".join(step_errors)})
            attrs["steps_json"] = normalized_steps
        elif nodes is not None or edges is not None:
            # Backward compatibility only for legacy callers submitting graph-only payloads without steps_json
            eff_nodes = nodes if nodes is not None else (self.instance.nodes_json if self.instance else [])
            eff_edges = edges if edges is not None else (self.instance.edges_json if self.instance else [])
            if eff_nodes:
                try:
                    compiled = compile_steps_from_graph(eff_nodes, eff_edges)
                except WorkflowGraphError as exc:
                    raise serializers.ValidationError({"edges_json": str(exc)})
                normalized_steps, step_errors = normalize_explicit_steps(compiled)
                if step_errors:
                    raise serializers.ValidationError({"steps_json": "；".join(step_errors)})
                attrs["steps_json"] = normalized_steps
            elif self.instance and self.instance.steps_json and not self.instance.nodes_json:
                pass
            else:
                attrs["steps_json"] = []

        # Enforce trigger-event admissibility consistently with Dry-Run and runtime execution (R11)
        eff_trigger = attrs.get("trigger_event", self.instance.trigger_event if self.instance else "")
        eff_steps = (
            attrs["steps_json"]
            if "steps_json" in attrs
            else (self.instance.steps_json if self.instance else [])
        )
        compat_errors = validate_steps_for_trigger(str(eff_trigger or ""), eff_steps or [])
        if compat_errors:
            raise serializers.ValidationError({"steps_json": "；".join(compat_errors)})
        return attrs


class WorkflowExecutionLogListSerializer(serializers.ModelSerializer):
    """Lightweight list serializer stripping verbose `step_results_json` (Rule 10)."""

    triggered_by_name = serializers.SerializerMethodField()
    step_count = serializers.SerializerMethodField()
    failed_step_count = serializers.SerializerMethodField()

    class Meta:
        model = WorkflowExecutionLog
        fields = (
            "id",
            "workspace",
            "workflow",
            "workflow_name",
            "trigger_event",
            "target_type",
            "target_id",
            "target_label",
            "is_dry_run",
            "matched",
            "status",
            "review_version",
            "step_count",
            "failed_step_count",
            "duration_ms",
            "triggered_by",
            "triggered_by_name",
            "created_at",
        )
        read_only_fields = fields

    def get_triggered_by_name(self, obj: WorkflowExecutionLog) -> str:
        u = obj.triggered_by
        return (getattr(u, "name", "") or u.username) if u else "system"

    def get_step_count(self, obj: WorkflowExecutionLog) -> int:
        return len(obj.step_results_json or [])

    def get_failed_step_count(self, obj: WorkflowExecutionLog) -> int:
        return sum(1 for s in (obj.step_results_json or []) if isinstance(s, dict) and s.get("status") == "failed")


class WorkflowExecutionLogDetailSerializer(WorkflowExecutionLogListSerializer):
    class Meta(WorkflowExecutionLogListSerializer.Meta):
        fields = WorkflowExecutionLogListSerializer.Meta.fields + (
            "step_results_json",
            "in_flight_step_json",
            "pending_steps_json",
        )
        read_only_fields = fields
