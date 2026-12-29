"""REST API ViewSets for Visual Event Orchestration Workflows & Execution Audit Logs."""
from __future__ import annotations

from drf_spectacular.utils import extend_schema
from rest_framework import mixins, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.alerts.models import Alert
from apps.incidents.models import Incident
from apps.workspace.mixins import BubuPagination, WorkspaceScopedMixin
from apps.workspace.models import WorkspaceRole
from apps.workspace.permissions import IsWorkspaceAdmin, IsWorkspaceMember

from .engine import (
    WorkflowGraphError,
    analyze_automation_conflicts,
    compile_steps_from_graph,
    execute_workflow,
    reconcile_workflow_execution,
)
from .models import (
    WORKFLOW_ACTION_CATALOG,
    EventWorkflow,
    WorkflowExecutionLog,
    WorkflowExecutionStatus,
    WorkflowTriggerEvent,
    build_execution_plan,
    normalize_explicit_steps,
    validate_steps_for_trigger,
)
from .serializers import (
    EventWorkflowSerializer,
    WorkflowExecutionLogDetailSerializer,
    WorkflowExecutionLogListSerializer,
)


class WorkflowCatalogView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(summary="获取事件编排工作流触发器与可执行动作目录")
    def get(self, request):
        triggers = [{"code": code, "label": label} for code, label in WorkflowTriggerEvent.choices]
        return Response({"triggers": triggers, "actions": WORKFLOW_ACTION_CATALOG})


class EventWorkflowViewSet(WorkspaceScopedMixin, viewsets.ModelViewSet):
    queryset = EventWorkflow.objects.select_related("created_by", "updated_by", "workspace").all()
    serializer_class = EventWorkflowSerializer
    pagination_class = BubuPagination
    permission_classes = [IsWorkspaceAdmin]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.ADMIN
    workspace_action_roles = {
        "check_conflicts": WorkspaceRole.VIEWER,
    }
    filterset_fields = ("trigger_event", "is_active")
    search_fields = ("name", "description")
    ordering_fields = ("priority", "updated_at", "created_at", "name")

    def get_create_save_kwargs(self, serializer, workspace_id: int) -> dict:
        return {
            "workspace_id": workspace_id,
            "created_by": self.request.user,
            "updated_by": self.request.user,
        }

    def perform_update(self, serializer):
        serializer.save(updated_by=self.request.user)

    def _resolve_dry_run_target(self, workspace_id: int, data: dict):
        alert = None
        incident = None
        inc_id = data.get("incident_id")
        alt_id = data.get("alert_id")
        if inc_id and str(inc_id).isdigit():
            incident = Incident.objects.filter(pk=int(inc_id), workspace_id=workspace_id).first()
            if not incident:
                return None, None, "所选演练故障单不存在或不属于当前空间。"
        elif alt_id and str(alt_id).isdigit():
            alert = Alert.objects.filter(pk=int(alt_id), workspace_id=workspace_id).first()
            if not alert:
                return None, None, "所选演练告警不存在或不属于当前空间。"
        return alert, incident, ""

    @extend_schema(summary="检查响应自动化配置与空间其他入口（路由/升级/AI策略/出站订阅）的归属与重叠提醒")
    @action(detail=False, methods=["post"], url_path="check-conflicts")
    def check_conflicts(self, request):
        ws_id = self.get_active_workspace_id()
        if ws_id is None:
            return Response({"detail": "必须指定 X-Workspace-Id 或 workspace_id。"}, status=status.HTTP_400_BAD_REQUEST)
        data = request.data if isinstance(request.data, dict) else {}
        trigger_event = str(data.get("trigger_event") or WorkflowTriggerEvent.INCIDENT_CREATED)
        raw_steps = data.get("steps_json")
        if raw_steps is None:
            raw_steps = []
        steps, step_errors = normalize_explicit_steps(raw_steps)
        if step_errors:
            return Response({"detail": "；".join(step_errors)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(
            {
                "trigger_event": trigger_event,
                "execution_plan": build_execution_plan(steps),
                "conflicts": analyze_automation_conflicts(ws_id, trigger_event, steps),
            }
        )

    @extend_schema(summary="对已保存的响应自动化执行在线 Dry-Run 演练（不修改真实业务数据）")
    @action(detail=True, methods=["post"], url_path="dry-run")
    def dry_run(self, request, pk=None):
        wf = self.get_object()
        data = request.data if isinstance(request.data, dict) else {}
        alert, incident, err = self._resolve_dry_run_target(wf.workspace_id, data)
        if err:
            return Response({"detail": err}, status=status.HTTP_400_BAD_REQUEST)
        log = execute_workflow(
            wf,
            workspace_id=wf.workspace_id,
            alert=alert,
            incident=incident,
            sample=data.get("sample") if isinstance(data.get("sample"), dict) else None,
            is_dry_run=True,
            actor=request.user,
            request=request,
        )
        out = WorkflowExecutionLogDetailSerializer(log).data
        out["execution_plan"] = build_execution_plan(wf.steps_json or [])
        return Response(out)

    @extend_schema(summary="对未保存的响应自动化草稿执行在线 Dry-Run 演练（零外部副作用）")
    @action(detail=False, methods=["post"], url_path="dry-run-draft")
    def dry_run_draft(self, request):
        ws_id = self.get_active_workspace_id()
        if ws_id is None:
            return Response({"detail": "必须指定 X-Workspace-Id 或 workspace_id。"}, status=status.HTTP_400_BAD_REQUEST)
        data = request.data if isinstance(request.data, dict) else {}
        alert, incident, err = self._resolve_dry_run_target(ws_id, data)
        if err:
            return Response({"detail": err}, status=status.HTTP_400_BAD_REQUEST)
        if data.get("steps_json") is not None:
            steps, step_errors = normalize_explicit_steps(data.get("steps_json"))
            if step_errors:
                return Response({"detail": "；".join(step_errors)}, status=status.HTTP_400_BAD_REQUEST)
        else:
            nodes = data.get("nodes_json") or []
            edges = data.get("edges_json") or []
            try:
                compiled = compile_steps_from_graph(nodes, edges)
            except WorkflowGraphError as exc:
                return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
            steps, step_errors = normalize_explicit_steps(compiled)
            if step_errors:
                return Response({"detail": "；".join(step_errors)}, status=status.HTTP_400_BAD_REQUEST)
        match_all = bool(data.get("match_all", False))
        matchers = data.get("matchers") if isinstance(data.get("matchers"), list) else []
        if not match_all and not matchers:
            return Response(
                {"detail": "请至少配置 1 条匹配条件，或显式开启「匹配全部对象」(match_all=true)。"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        trigger_event = str(data.get("trigger_event") or WorkflowTriggerEvent.INCIDENT_CREATED)
        compat_errors = validate_steps_for_trigger(trigger_event, steps or [])
        if compat_errors:
            return Response({"detail": "；".join(compat_errors)}, status=status.HTTP_400_BAD_REQUEST)
        log = execute_workflow(
            None,
            workspace_id=ws_id,
            trigger_event=trigger_event,
            match_all=match_all,
            matchers=matchers,
            steps=steps,
            workflow_name=str(data.get("name") or "草稿响应自动化演练"),
            alert=alert,
            incident=incident,
            sample=data.get("sample") if isinstance(data.get("sample"), dict) else None,
            is_dry_run=True,
            actor=request.user,
            request=request,
        )
        out = WorkflowExecutionLogDetailSerializer(log).data
        out["execution_plan"] = build_execution_plan(steps)
        return Response(out)


class WorkflowExecutionLogViewSet(
    WorkspaceScopedMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    queryset = WorkflowExecutionLog.objects.select_related("workflow", "triggered_by", "workspace").all()
    pagination_class = BubuPagination
    permission_classes = [IsWorkspaceMember]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.ADMIN
    filterset_fields = ("workflow", "trigger_event", "status", "is_dry_run")
    search_fields = ("workflow_name", "target_label")
    ordering_fields = ("created_at", "duration_ms")

    def get_serializer_class(self):
        if getattr(self, "action", None) in ("retrieve", "resolve_review"):
            return WorkflowExecutionLogDetailSerializer
        return WorkflowExecutionLogListSerializer

    @extend_schema(summary="人工核对并处置中断待核对的工作流执行记录 (#03, #06)")
    @action(detail=True, methods=["post"], url_path="resolve-review")
    def resolve_review(self, request, pk=None):
        log = self.get_object()
        data = request.data if isinstance(request.data, dict) else {}
        resolution = str(data.get("action") or "").strip()
        if resolution not in ("confirm_succeeded", "skip_step", "retry_step"):
            return Response(
                {"detail": "action 仅支持 confirm_succeeded / skip_step / retry_step。"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        expected_step_key = str(data.get("expected_step_key") or "").strip()
        if not expected_step_key:
            return Response(
                {"detail": "必须提供当前待核对步骤唯一键 (expected_step_key)。"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        raw_review_ver = data.get("expected_review_version")
        if raw_review_ver is None or raw_review_ver == "" or isinstance(raw_review_ver, bool) or not str(raw_review_ver).isdigit():
            return Response(
                {"detail": "必须提供有效的当前核对版本号 (expected_review_version)。"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        expected_review_ver = int(raw_review_ver)
        updated, outcome, meta = reconcile_workflow_execution(
            log.id,
            resolution,
            actor=request.user,
            note=str(data.get("note") or ""),
            expected_step_key=expected_step_key,
            expected_review_version=expected_review_ver,
        )
        if outcome == "missing" or updated is None:
            return Response({"detail": "执行记录不存在。"}, status=status.HTTP_404_NOT_FOUND)
        if outcome == "conflict":
            payload = WorkflowExecutionLogDetailSerializer(updated).data
            payload["detail"] = meta.get("detail") or "该执行记录已被处置，请刷新状态。"
            return Response(payload, status=status.HTTP_409_CONFLICT)
        out = WorkflowExecutionLogDetailSerializer(updated).data
        if "enqueued" in meta:
            out["enqueued"] = meta["enqueued"]
            out["enqueue_error"] = meta.get("enqueue_error", "")
        return Response(out)
