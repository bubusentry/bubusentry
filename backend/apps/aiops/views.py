"""REST API Views for AI Ops: Catalog, Multi-Model Providers, Settings, Runbooks & Persistent Diagnosis Runs."""
from __future__ import annotations

from django.db.models import Avg, Count, Q
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, permissions, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.alerts.models import Alert
from apps.incidents.models import Incident
from apps.workspace.mixins import BubuPagination, WorkspaceScopedMixin
from apps.workspace.models import WorkspaceRole
from apps.workspace.permissions import IsWorkspaceAdmin, IsWorkspaceMember, has_workspace_role, resolve_workspace_id

from .agent_harness import BUILTIN_TOOL_CATALOG
from .crypto import decrypt_provider_config
from .mcp_client import discover_source_tools, execute_external_tool
from .engine import (
    DEFAULT_INCIDENT_TITLE_STYLE,
    _publish_run_sse,
    adopt_diagnosis_run,
    alert_to_matcher_dict,
    apply_run_suggested_title,
    create_and_run_diagnosis,
    get_or_build_ai_settings,
    incident_to_matcher_dict,
    match_runbooks_for_event,
)
from .models import (
    AgentToolSource,
    AiDiagnosisRun,
    AiProvider,
    AiScenario,
    AiTargetType,
    Runbook,
    WorkspaceAiSettings,
    default_redaction_rules,
)
from .plugins.registry import ai_provider_registry
from .serializers import (
    AgentToolSourceSerializer,
    AiDiagnosisRunSerializer,
    AiProviderSerializer,
    AiRunApplyTitleSerializer,
    AiRunFeedbackSerializer,
    AiRunTriggerSerializer,
    AiRunUpdateSerializer,
    RunbookSerializer,
    WorkspaceAiSettingsSerializer,
)


class AiOpsCatalogView(APIView):
    """Return registered AI Provider plugins, scenarios, built-in SRE Agent tools & redaction presets."""

    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(summary="获取 AI 模型/Agent 插件目录、研判场景清单、内置 Agent 工具与脱敏规则预设")
    def get(self, request):
        return Response(
            {
                "plugins": ai_provider_registry.list_metadata(),
                "scenarios": [{"code": c, "label": l} for c, l in AiScenario.choices],
                "builtin_agent_tools": BUILTIN_TOOL_CATALOG,
                "default_redaction_rules": default_redaction_rules(),
                "default_incident_title_style": DEFAULT_INCIDENT_TITLE_STYLE,
            }
        )


class AiProviderViewSet(WorkspaceScopedMixin, viewsets.ModelViewSet):
    """Full CRUD + live connectivity test for Workspace AI Model / Agent Providers."""

    queryset = AiProvider.objects.select_related("created_by", "workspace").annotate(
        run_count=Count("diagnosis_runs", distinct=True)
    )
    serializer_class = AiProviderSerializer
    pagination_class = BubuPagination
    permission_classes = [IsWorkspaceAdmin]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.ADMIN
    filterset_fields = ("plugin_type", "is_active", "is_default")
    search_fields = ("name", "description", "plugin_type")
    ordering_fields = ("is_default", "is_active", "created_at", "name")

    def get_create_save_kwargs(self, serializer, workspace_id: int) -> dict:
        return {"workspace_id": workspace_id, "created_by": self.request.user}

    @extend_schema(summary="实时测试该 AI 提供方/Agent 连通性")
    @action(detail=True, methods=["post"], url_path="test")
    def test_provider(self, request, pk=None):
        provider = self.get_object()
        plugin = ai_provider_registry.get(provider.plugin_type)
        if not plugin:
            return Response({"ok": False, "error": f"插件 {provider.plugin_type} 未注册"}, status=400)
        cfg = decrypt_provider_config(provider.config)
        try:
            res = plugin.test_connection(cfg, timeout_seconds=min(provider.timeout_seconds or 15, 30))
            return Response(res, status=200 if res.get("ok") else 400)
        except Exception as exc:
            return Response({"ok": False, "model": "", "latency_ms": None, "reply": "", "error": str(exc)}, status=400)


class WorkspaceAiSettingsView(APIView):
    """GET (Viewer+) / PUT & PATCH (Workspace Admin) for WorkspaceAiSettings."""

    permission_classes = [permissions.IsAuthenticated]

    def _resolve_ws(self, request) -> int:
        ws_id = resolve_workspace_id(request, self)
        if ws_id is None:
            raise ValidationError({"workspace": "必须指定 X-Workspace-Id 或 workspace_id。"})
        return ws_id

    @extend_schema(summary="查看空间 AI 场景路由、上下文开关、脱敏规则与自动研判策略")
    def get(self, request):
        ws_id = self._resolve_ws(request)
        if not has_workspace_role(request.user, ws_id, WorkspaceRole.VIEWER):
            return Response({"detail": "无权访问该协作空间配置。"}, status=403)
        cfg = get_or_build_ai_settings(ws_id)
        return Response(WorkspaceAiSettingsSerializer(cfg).data)

    @extend_schema(summary="更新空间 AI 场景路由、上下文开关、脱敏规则与自动研判策略")
    def patch(self, request):
        return self._save(request, partial=True)

    def put(self, request):
        return self._save(request, partial=False)

    def _save(self, request, *, partial: bool):
        ws_id = self._resolve_ws(request)
        if not has_workspace_role(request.user, ws_id, WorkspaceRole.ADMIN):
            return Response({"detail": "仅协作空间管理员可修改 AI 研判策略配置。"}, status=403)
        existing = WorkspaceAiSettings.objects.filter(workspace_id=ws_id).first()
        if existing:
            ser = WorkspaceAiSettingsSerializer(
                existing, data=request.data, partial=partial, context={"workspace_id": ws_id}
            )
            ser.is_valid(raise_exception=True)
            obj = ser.save(updated_by=request.user)
        else:
            ser = WorkspaceAiSettingsSerializer(
                data=request.data, partial=partial, context={"workspace_id": ws_id}
            )
            ser.is_valid(raise_exception=True)
            obj = ser.save(workspace_id=ws_id, updated_by=request.user)
        return Response(WorkspaceAiSettingsSerializer(obj).data)


class RunbookViewSet(WorkspaceScopedMixin, viewsets.ModelViewSet):
    """Full CRUD + target matching lookup for SRE Runbooks / SOP knowledge cards."""

    queryset = Runbook.objects.select_related("created_by", "updated_by", "workspace").all()
    serializer_class = RunbookSerializer
    pagination_class = BubuPagination
    permission_classes = [IsWorkspaceMember]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.MEMBER
    filterset_fields = ("category", "is_active")
    search_fields = ("title", "description", "category", "content_markdown")
    ordering_fields = ("priority", "updated_at", "created_at", "title")

    def get_create_save_kwargs(self, serializer, workspace_id: int) -> dict:
        return {
            "workspace_id": workspace_id,
            "created_by": self.request.user,
            "updated_by": self.request.user,
        }

    def perform_update(self, serializer):
        serializer.save(updated_by=self.request.user)

    @extend_schema(summary="查询某条实时告警或故障单命中的排查手册（Runbook）列表")
    @action(detail=False, methods=["get"], url_path="for-target")
    def for_target(self, request):
        workspace_id = self.get_active_workspace_id()
        if workspace_id is None:
            raise ValidationError({"workspace": "必须指定 X-Workspace-Id 或 workspace_id。"})
        target_type = (request.query_params.get("target_type") or "").strip()
        target_id = request.query_params.get("target_id")
        if target_type == AiTargetType.ALERT and target_id and str(target_id).isdigit():
            alert = Alert.objects.select_related("integration").filter(
                workspace_id=workspace_id, pk=int(target_id)
            ).first()
            if not alert:
                return Response({"detail": "告警不存在或无权访问。"}, status=404)
            rbs = match_runbooks_for_event(workspace_id, alert_to_matcher_dict(alert), limit=5)
            return Response({"results": RunbookSerializer(rbs, many=True).data})

        if target_type == AiTargetType.INCIDENT and target_id and str(target_id).isdigit():
            inc = Incident.objects.filter(workspace_id=workspace_id, pk=int(target_id)).first()
            if not inc:
                return Response({"detail": "故障单不存在或无权访问。"}, status=404)
            rbs = match_runbooks_for_event(workspace_id, incident_to_matcher_dict(inc), limit=5)
            return Response({"results": RunbookSerializer(rbs, many=True).data})

        raise ValidationError({"detail": "必须提供合法的 target_type (alert/incident) 与 target_id。"})


class AiDiagnosisRunViewSet(
    WorkspaceScopedMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    """Persistent AI Diagnosis Runs: shared cross-linked history, global adopted library, trigger, feedback & adopt."""

    queryset = AiDiagnosisRun.objects.select_related(
        "provider", "alert", "alert__incident", "incident", "created_by", "edited_by", "workspace"
    ).all()
    serializer_class = AiDiagnosisRunSerializer
    pagination_class = BubuPagination
    permission_classes = [IsWorkspaceMember]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.MEMBER
    filterset_fields = ("target_type", "scenario", "status", "trigger_mode", "provider", "feedback")
    search_fields = ("provider_name", "model_name", "output_markdown", "alert__title", "incident__incident_no", "incident__title")
    ordering_fields = ("created_at", "latency_ms", "status", "adopted_at")

    def get_queryset(self):
        qs = super().get_queryset()
        params = self.request.query_params
        workspace_id = self.get_active_workspace_id()

        include_linked = (params.get("include_linked") or "").strip().lower() in ("1", "true", "yes")
        alert_param = (params.get("alert") or "").strip()
        incident_param = (params.get("incident") or "").strip()

        if alert_param.isdigit():
            aid = int(alert_param)
            if include_linked:
                al = Alert.objects.filter(pk=aid).only("id", "incident_id", "workspace_id").first()
                if al and al.incident_id and (workspace_id is None or al.workspace_id == workspace_id):
                    qs = qs.filter(Q(alert_id=aid) | Q(incident_id=al.incident_id))
                else:
                    qs = qs.filter(alert_id=aid)
            else:
                qs = qs.filter(alert_id=aid)
        elif incident_param.isdigit():
            iid = int(incident_param)
            if include_linked:
                qs = qs.filter(Q(incident_id=iid) | Q(alert__incident_id=iid))
            else:
                qs = qs.filter(incident_id=iid)

        adopted_param = (params.get("adopted") or "").strip().lower()
        if adopted_param in ("1", "true", "yes"):
            qs = qs.filter(adopted_at__isnull=False)
        elif adopted_param in ("0", "false", "no"):
            qs = qs.filter(adopted_at__isnull=True)

        return qs

    @extend_schema(summary="获取当前空间 AI 就绪度与只读降级状态（无模型/配额耗尽不阻塞核心链路）")
    @action(detail=False, methods=["get"], url_path="readiness")
    def readiness(self, request):
        from .evidence import get_workspace_ai_readiness

        ws_id = self.get_active_workspace_id()
        if ws_id is None:
            raise ValidationError({"workspace": "必须指定 X-Workspace-Id 或 workspace_id。"})
        return Response(get_workspace_ai_readiness(ws_id))

    @extend_schema(summary="获取当前空间 AI 研判与采纳库统计概览")
    @action(detail=False, methods=["get"], url_path="summary")
    def summary(self, request):
        from django.utils import timezone
        from .engine import AUTO_TRIGGER_MODES, get_or_build_ai_settings

        base = WorkspaceScopedMixin.get_queryset(self)
        ws_id = self.get_active_workspace_id()
        today_start = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
        today_auto_used = (
            base.filter(trigger_mode__in=AUTO_TRIGGER_MODES, created_at__gte=today_start)
            .exclude(status="skipped")
            .count()
        )
        auto_daily_quota = None
        if ws_id is not None:
            cfg = get_or_build_ai_settings(ws_id)
            auto_daily_quota = 100 if cfg.auto_daily_quota is None else int(cfg.auto_daily_quota)
        return Response(
            {
                "total": base.exclude(status="skipped").count(),
                "all_total": base.count(),
                "succeeded": base.filter(status="succeeded").count(),
                "failed": base.filter(status="failed").count(),
                "skipped": base.filter(status="skipped").count(),
                "adopted": base.filter(adopted_at__isnull=False).count(),
                "feedback_up": base.filter(feedback="up").count(),
                "feedback_down": base.filter(feedback="down").count(),
                "by_trigger_mode": {
                    "manual": base.filter(trigger_mode="manual").count(),
                    "auto_policy": base.filter(trigger_mode="auto_policy").exclude(status="skipped").count(),
                    "automation": base.filter(trigger_mode="automation").exclude(status="skipped").count(),
                },
                "today_auto_used": today_auto_used,
                "auto_daily_quota": auto_daily_quota,
            }
        )

    @extend_schema(summary="对指定实时告警或故障单发起一次持久化 AI 研判", request=AiRunTriggerSerializer)
    @action(detail=False, methods=["post"], url_path="run")
    def run_diagnosis(self, request):
        workspace_id = self.get_active_workspace_id()
        if workspace_id is None:
            raise ValidationError({"workspace": "必须指定 X-Workspace-Id 或 workspace_id。"})

        ser = AiRunTriggerSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data

        alert = None
        incident = None
        if data["target_type"] == AiTargetType.ALERT:
            alert = Alert.objects.select_related("integration", "incident").filter(
                workspace_id=workspace_id, pk=data["target_id"]
            ).first()
            if not alert:
                return Response({"detail": "实时告警不存在或无权访问。"}, status=404)
        else:
            incident = Incident.objects.select_related("team", "assignee", "routing_rule").filter(
                workspace_id=workspace_id, pk=data["target_id"]
            ).first()
            if not incident:
                return Response({"detail": "故障单不存在或无权访问。"}, status=404)

        try:
            run = create_and_run_diagnosis(
                workspace_id=workspace_id,
                target_type=data["target_type"],
                alert=alert,
                incident=incident,
                scenario=data.get("scenario"),
                provider_id=data.get("provider_id"),
                actor=request.user,
                async_mode=bool(data.get("async_mode", False)),
                agent_mode=data.get("agent_mode"),
            )
            return Response(AiDiagnosisRunSerializer(run).data, status=201)
        except ValueError as exc:
            return Response({"detail": str(exc), "ai_configured": False}, status=400)

    @extend_schema(summary="对 AI 研判结果提交有帮助/不准确反馈与纠偏说明", request=AiRunFeedbackSerializer)
    @action(detail=True, methods=["post"], url_path="feedback")
    def feedback(self, request, pk=None):
        run = self.get_object()
        ser = AiRunFeedbackSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        run.feedback = ser.validated_data["feedback"]
        run.feedback_note = ser.validated_data["feedback_note"]
        run.save(update_fields=["feedback", "feedback_note"])
        return Response(AiDiagnosisRunSerializer(run).data)

    @extend_schema(summary="手动修订 AI 研判内容或建议工单标题（保留修订人与时间）", request=AiRunUpdateSerializer)
    def partial_update(self, request, pk=None):
        from django.utils import timezone

        run = self.get_object()
        ser = AiRunUpdateSerializer(data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data
        update_fields: list[str] = []
        if "output_markdown" in data:
            from .evidence import build_run_degradation_info, parse_and_verify_evidence_report

            cleaned_md, ev_rep = parse_and_verify_evidence_report(
                data["output_markdown"],
                workspace_id=run.workspace_id,
                tool_trace=run.tool_trace_json if isinstance(run.tool_trace_json, list) else [],
                context_stats=run.context_stats if isinstance(run.context_stats, dict) else {},
            )
            run.output_markdown = cleaned_md
            snap = dict(run.context_snapshot) if isinstance(run.context_snapshot, dict) else {}
            snap["evidence_report"] = ev_rep
            snap["degradation_info"] = build_run_degradation_info(run, evidence_report=ev_rep)
            run.context_snapshot = snap
            update_fields.extend(["output_markdown", "context_snapshot"])
        if "suggested_title" in data:
            run.suggested_title = data["suggested_title"]
            update_fields.append("suggested_title")
        if update_fields:
            run.edited_by = request.user
            run.edited_at = timezone.now()
            update_fields.extend(["edited_by", "edited_at"])
            run.save(update_fields=update_fields)
            _publish_run_sse(run)
        return Response(AiDiagnosisRunSerializer(run).data)

    @extend_schema(summary="一键应用 AI 建议工单标题（或微调后的标题）到关联故障单", request=AiRunApplyTitleSerializer)
    @action(detail=True, methods=["post"], url_path="apply-title")
    def apply_title(self, request, pk=None):
        run = self.get_object()
        ser = AiRunApplyTitleSerializer(data=request.data or {})
        ser.is_valid(raise_exception=True)
        custom_title = ser.validated_data.get("title")
        try:
            inc, updated_run = apply_run_suggested_title(
                run, actor=request.user, custom_title=custom_title if custom_title else None
            )
            return Response(
                {
                    "applied": True,
                    "incident_id": inc.id,
                    "incident_no": inc.incident_no,
                    "incident_title": inc.title,
                    "run": AiDiagnosisRunSerializer(updated_run).data,
                }
            )
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)

    @extend_schema(summary="一键采纳 AI 研判结论并写入告警操作记录或故障审计时间线")
    @action(detail=True, methods=["post"], url_path="adopt")
    def adopt(self, request, pk=None):
        run = self.get_object()
        try:
            res = adopt_diagnosis_run(run, actor=request.user)
            return Response({"adopted": True, "run": AiDiagnosisRunSerializer(run).data, **res})
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)

    @extend_schema(summary="获取 AI 研判评测看板指标（采纳率、好评率、平均耗时、工具步数、Token 消耗及按模型/场景对比）")
    @action(detail=False, methods=["get"], url_path="eval-stats")
    def eval_stats(self, request):
        from .eval_selectors import build_ai_eval_stats

        base = WorkspaceScopedMixin.get_queryset(self)
        days_param = (request.query_params.get("days") or "").strip()
        days = int(days_param) if days_param.isdigit() and int(days_param) > 0 else None
        return Response(build_ai_eval_stats(base, days=days))


class AgentToolSourceViewSet(WorkspaceScopedMixin, viewsets.ModelViewSet):
    """Full CRUD + MCP tools/list discovery + single-tool Dry-Run for external read-only Agent Tools."""

    queryset = AgentToolSource.objects.select_related("created_by", "workspace").all()
    serializer_class = AgentToolSourceSerializer
    pagination_class = BubuPagination
    permission_classes = [IsWorkspaceAdmin]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.ADMIN
    filterset_fields = ("source_type", "is_active")
    search_fields = ("name", "description", "endpoint_url")
    ordering_fields = ("is_active", "created_at", "name")

    def get_create_save_kwargs(self, serializer, workspace_id: int) -> dict:
        return {"workspace_id": workspace_id, "created_by": self.request.user}

    @extend_schema(summary="发现 MCP Server 工具列表或校验自定义只读 HTTP 工具定义")
    @action(detail=True, methods=["post"], url_path="discover-tools")
    def discover_tools(self, request, pk=None):
        source = self.get_object()
        try:
            tools, detail = discover_source_tools(source)
            source.discovered_tools = tools
            source.last_discovered_at = timezone.now()
            source.save(update_fields=["discovered_tools", "last_discovered_at", "updated_at"])
            return Response(
                {
                    "ok": True,
                    "detail": detail,
                    "tools": tools,
                    "source": AgentToolSourceSerializer(source).data,
                }
            )
        except Exception as exc:
            return Response({"ok": False, "detail": str(exc)}, status=400)

    @extend_schema(summary="单工具在线 Dry-Run 试跑（管理员验证只读查询响应与耗时）")
    @action(detail=True, methods=["post"], url_path="test-tool")
    def test_tool(self, request, pk=None):
        source = self.get_object()
        tool_name = str(request.data.get("tool_name") or "").strip()
        if not tool_name:
            tool_name = str((source.config or {}).get("tool_name") or f"http_tool_{source.id}")
        arguments = request.data.get("arguments")
        if not isinstance(arguments, dict):
            arguments = {}
        ok, result, duration_ms, error = execute_external_tool(
            source, tool_name, arguments, enforce_whitelist=False
        )
        return Response(
            {
                "ok": ok,
                "tool_name": tool_name,
                "duration_ms": duration_ms,
                "result": result,
                "error": error,
            },
            status=200 if ok else 400,
        )
