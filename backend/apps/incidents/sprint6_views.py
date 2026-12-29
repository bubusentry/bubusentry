"""Sprint 6 ViewSets: Change Events (B1), Incident Post-mortems & Action Items (B2)."""
import logging
from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from apps.workspace.mixins import BubuPagination, WorkspaceScopedMixin
from apps.workspace.models import WorkspaceRole
from apps.workspace.permissions import IsWorkspaceMember

logger = logging.getLogger(__name__)

from .insights import generate_postmortem_draft, render_postmortem_markdown
from .postmortem_service import (
    bulk_create_postmortem_action_items,
    dispatch_action_item_reminder,
    generate_ai_postmortem_draft,
    maybe_dispatch_action_item_assigned_reminder,
    publish_postmortem,
    scan_and_remind_action_items,
    suggest_postmortem_actions,
    update_postmortem,
)
from .models import (
    ActionItemStatus,
    ChangeEvent,
    Incident,
    IncidentPostmortem,
    PostmortemActionItem,
    PostmortemStatus,
)
from .serializers import (
    ChangeEventSerializer,
    IncidentPostmortemSerializer,
    PostmortemActionItemSerializer,
    PostmortemGenerateInputSerializer,
)


class ChangeEventViewSet(WorkspaceScopedMixin, viewsets.ModelViewSet):
    """Full CRUD + CI/CD Scoped-AK ingest endpoint for Change Events (Deploy/Config/Infra/DB/Rollback)."""

    queryset = ChangeEvent.objects.select_related("created_by", "workspace").all()
    serializer_class = ChangeEventSerializer
    pagination_class = BubuPagination
    permission_classes = [IsWorkspaceMember]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.MEMBER
    filterset_fields = ("change_type", "status", "service", "env", "source")
    search_fields = ("title", "summary", "service", "env", "version", "commit_sha", "operator", "external_id")
    ordering_fields = ("occurred_at", "created_at", "service", "change_type")

    def get_queryset(self):
        qs = super().get_queryset()
        params = self.request.query_params
        since_hours = params.get("since_hours")
        if since_hours:
            try:
                hrs = max(1, min(int(since_hours), 24 * 365))
                qs = qs.filter(occurred_at__gte=timezone.now() - timedelta(hours=hrs))
            except ValueError:
                logger.debug("Ignoring invalid since_hours filter value=%r", since_hours)
        return qs

    def create(self, request, *args, **kwargs):
        workspace_id = self.get_active_workspace_id()
        if workspace_id is None:
            raise ValidationError({"workspace": "必须指定 X-Workspace-Id 或 workspace_id。"})

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        upsert = bool(data.pop("upsert", False))
        external_id = (data.get("external_id") or "").strip()

        # Default source to openapi when authenticated via Workspace API Key
        if not request.data.get("source") and getattr(request, "api_key", None) is not None:
            data["source"] = "openapi"

        if upsert and external_id:
            existing = ChangeEvent.objects.filter(
                workspace_id=workspace_id, external_id=external_id
            ).first()
            if existing:
                for field, val in data.items():
                    setattr(existing, field, val)
                existing.save()
                return Response(self.get_serializer(existing).data, status=200)

        instance = ChangeEvent.objects.create(
            workspace_id=workspace_id,
            created_by=request.user if request.user.is_authenticated else None,
            **data,
        )
        return Response(self.get_serializer(instance).data, status=201)


class PostmortemViewSet(WorkspaceScopedMixin, viewsets.ModelViewSet):
    """Full CRUD + auto-drafting, publish workflow & Markdown export for Incident Post-mortems."""

    queryset = (
        IncidentPostmortem.objects.select_related(
            "incident", "owner", "created_by", "updated_by", "workspace"
        )
        .prefetch_related("action_items")
        .all()
    )
    serializer_class = IncidentPostmortemSerializer
    pagination_class = BubuPagination
    permission_classes = [IsWorkspaceMember]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.MEMBER
    filterset_fields = ("status", "severity", "root_cause_category", "owner", "incident")
    search_fields = ("title", "root_cause_category", "root_cause", "impact_summary", "incident__incident_no")
    ordering_fields = ("updated_at", "created_at", "published_at", "severity")

    def get_create_save_kwargs(self, serializer, workspace_id: int) -> dict:
        return {
            "workspace_id": workspace_id,
            "created_by": self.request.user,
            "updated_by": self.request.user,
        }

    def perform_create(self, serializer):
        workspace_id = self.get_validated_write_workspace_id()
        requested_published = serializer.validated_data.get("status") == PostmortemStatus.PUBLISHED
        with transaction.atomic():
            if requested_published:
                save_kwargs = self.get_create_save_kwargs(serializer, workspace_id)
                save_kwargs["status"] = PostmortemStatus.DRAFT
                pm = serializer.save(**save_kwargs)
                serializer.instance = publish_postmortem(pm, actor=self.request.user)
            else:
                serializer.save(**self.get_create_save_kwargs(serializer, workspace_id))

    def perform_update(self, serializer):
        serializer.instance = update_postmortem(
            serializer.instance,
            validated_data=dict(serializer.validated_data),
            actor=self.request.user,
        )

    @extend_schema(summary="基于故障单时间线与关联变更一键生成或刷新复盘草稿", request=PostmortemGenerateInputSerializer)
    @action(detail=False, methods=["post"], url_path="generate")
    def generate(self, request):
        workspace_id = self.get_active_workspace_id()
        if workspace_id is None:
            raise ValidationError({"workspace": "必须指定 X-Workspace-Id 或 workspace_id。"})
        input_ser = PostmortemGenerateInputSerializer(data=request.data, require_incident=True)
        input_ser.is_valid(raise_exception=True)
        incident_id = input_ser.validated_data["resolved_incident_id"]
        incident = (
            Incident.objects.select_related("team", "assignee", "routing_rule")
            .filter(workspace_id=workspace_id, pk=incident_id)
            .first()
        )
        if not incident:
            return Response({"detail": "故障单不存在或无权访问。"}, status=404)
        pm, created = generate_postmortem_draft(
            incident,
            actor=request.user,
            refresh=input_ser.validated_data["refresh"],
            expected_postmortem_id=input_ser.validated_data["postmortem_id"],
        )
        return Response(self.get_serializer(pm).data, status=201 if created else 200)

    @extend_schema(summary="发布归档故障复盘报告并写入故障审计时间线")
    @action(detail=True, methods=["post"], url_path="publish")
    def publish(self, request, pk=None):
        pm = self.get_object()
        pm = publish_postmortem(pm, actor=request.user)
        return Response(self.get_serializer(pm).data)

    @extend_schema(summary="导出结构化 Markdown 故障复盘报告（?download=1 直接下载 .md 文件）")
    @action(detail=True, methods=["get"], url_path="export-markdown")
    def export_markdown(self, request, pk=None):
        pm = self.get_object()
        md = render_postmortem_markdown(pm)
        filename = f"postmortem-{pm.incident.incident_no}.md"
        if request.query_params.get("download") in ("1", "true", "yes"):
            resp = HttpResponse(md, content_type="text/markdown; charset=utf-8")
            resp["Content-Disposition"] = f'attachment; filename="{filename}"'
            return resp
        return Response({"filename": filename, "markdown": md})

    @extend_schema(summary="统一走多模型 AiProvider 生成 AI 复盘草稿（支持主备降级与脱敏）")
    @action(detail=True, methods=["post"], url_path="ai-draft")
    def ai_draft(self, request, pk=None):
        pm = self.get_object()
        raw_pid = request.data.get("provider_id")
        provider_id = int(raw_pid) if str(raw_pid or "").isdigit() else None
        try:
            res = generate_ai_postmortem_draft(pm, provider_id=provider_id, actor=request.user)
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)
        except Exception as exc:
            return Response({"detail": f"AI 复盘草稿生成失败：{exc}"}, status=502)
        return Response(res)

    @extend_schema(summary="一键提炼结构化建议改进项（多模型 AI 优先，无模型时按根因与待办项兜底提取）")
    @action(detail=True, methods=["post"], url_path="suggest-actions")
    def suggest_actions(self, request, pk=None):
        pm = self.get_object()
        raw_pid = request.data.get("provider_id")
        provider_id = int(raw_pid) if str(raw_pid or "").isdigit() else None
        res = suggest_postmortem_actions(pm, provider_id=provider_id)
        return Response(res)

    @extend_schema(summary="将确认勾选的建议改进项一键批量落库并按策略可选发送指派通知")
    @action(detail=True, methods=["post"], url_path="bulk-create-actions")
    def bulk_create_actions(self, request, pk=None):
        pm = self.get_object()
        items_payload = request.data.get("items")
        if not isinstance(items_payload, list) or not items_payload:
            raise ValidationError({"items": "请至少选择一条改进项。"})

        created_objs = bulk_create_postmortem_action_items(pm, items_payload, actor=request.user)
        return Response(
            {
                "created_count": len(created_objs),
                "results": PostmortemActionItemSerializer(created_objs, many=True).data,
            },
            status=201,
        )


class PostmortemActionItemViewSet(WorkspaceScopedMixin, viewsets.ModelViewSet):
    """Full CRUD + overdue / my-assigned tracking for Post-mortem Follow-up Action Items."""

    queryset = PostmortemActionItem.objects.select_related(
        "postmortem",
        "postmortem__incident",
        "assignee",
        "assignee_team",
        "assignee_dept",
        "created_by",
        "workspace",
    ).all()
    serializer_class = PostmortemActionItemSerializer
    pagination_class = BubuPagination
    permission_classes = [IsWorkspaceMember]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.MEMBER
    filterset_fields = ("postmortem", "status", "priority", "category")
    search_fields = ("title", "description", "category", "postmortem__title", "postmortem__incident__incident_no")
    ordering_fields = ("due_date", "priority", "status", "created_at")

    def get_queryset(self):
        qs = super().get_queryset()
        params = self.request.query_params
        assignee = params.get("assignee")
        if assignee == "me":
            qs = qs.filter(assignee=self.request.user)
        elif assignee and assignee.isdigit():
            qs = qs.filter(assignee_id=int(assignee))
        if params.get("overdue") in ("1", "true", "yes"):
            qs = qs.filter(
                due_date__lt=timezone.localdate(),
                status__in=[ActionItemStatus.OPEN, ActionItemStatus.IN_PROGRESS],
            )
        return qs

    def perform_create(self, serializer):
        workspace_id = self.get_validated_write_workspace_id()
        status_val = serializer.validated_data.get("status", ActionItemStatus.OPEN)
        completed_at = timezone.now() if status_val == ActionItemStatus.DONE else None
        actor = self.request.user
        with transaction.atomic():
            obj = serializer.save(
                workspace_id=workspace_id,
                created_by=actor,
                completed_at=completed_at,
            )
            transaction.on_commit(
                lambda _obj=obj, _actor=actor: maybe_dispatch_action_item_assigned_reminder(_obj, actor=_actor)
            )

    @extend_schema(summary="手动立即催办某条复盘改进项（支持指定升级层级 L1/L2/L3 与催办附言）")
    @action(detail=True, methods=["post"], url_path="remind-now")
    def remind_now(self, request, pk=None):
        item = self.get_object()
        raw_level = request.data.get("escalation_level")
        if str(raw_level or "").isdigit():
            level = max(1, min(3, int(raw_level)))
        else:
            # Auto pick next appropriate level
            is_overdue = bool(
                item.due_date
                and item.due_date < timezone.localdate()
                and item.status in (ActionItemStatus.OPEN, ActionItemStatus.IN_PROGRESS)
            )
            level = min(3, max(1, (item.current_escalation_level or 0) + 1)) if is_overdue else 1
        note = str(request.data.get("note") or "").strip()[:500]
        try:
            res = dispatch_action_item_reminder(
                item,
                event_kind="manual_remind",
                escalation_level=level,
                extra_note=note,
                actor=request.user,
            )
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)
        return Response({"item": self.get_serializer(item).data, "dispatch": res})

    @extend_schema(summary="手动执行一次当前空间的复盘改进项到期/逾期巡检催办")
    @action(detail=False, methods=["post"], url_path="run-reminders")
    def run_reminders(self, request):
        workspace_id = self.get_active_workspace_id()
        if workspace_id is None:
            raise ValidationError({"workspace": "必须指定 X-Workspace-Id 或 workspace_id。"})
        res = scan_and_remind_action_items(workspace_id=workspace_id)
        return Response(res)

    @extend_schema(summary="获取当前空间复盘改进项的统计概览")
    @action(detail=False, methods=["get"], url_path="summary")
    def summary(self, request):
        base = WorkspaceScopedMixin.get_queryset(self)
        today = timezone.localdate()
        active_q = Q(status__in=[ActionItemStatus.OPEN, ActionItemStatus.IN_PROGRESS])
        return Response(
            {
                "total": base.count(),
                "open": base.filter(status=ActionItemStatus.OPEN).count(),
                "in_progress": base.filter(status=ActionItemStatus.IN_PROGRESS).count(),
                "done": base.filter(status=ActionItemStatus.DONE).count(),
                "overdue": base.filter(active_q, due_date__lt=today).count(),
                "mine_open": base.filter(active_q, assignee=request.user).count(),
            }
        )
