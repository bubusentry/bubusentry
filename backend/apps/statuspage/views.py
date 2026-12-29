"""Admin CRUD APIs for Commercial Status Pages.

Modularized into:
  - `commands.py`: single-owner transactional write commands for notices & delivery resolution
  - `serializers.py`: DRF serializers & input validation
  - `public_views.py`: strictly isolated public/password/authenticated status page, subscribe, and RSS endpoints
"""
from __future__ import annotations

from django.db.models import Count, OuterRef, Q, Subquery
from drf_spectacular.utils import extend_schema
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.incidents.models import Incident
from apps.workspace.mixins import BubuPagination, WorkspaceScopedMixin
from apps.workspace.models import WorkspaceRole
from apps.workspace.permissions import IsWorkspaceMember

from .commands import (  # noqa: F401 - NoticeRevisionConflictError re-exported for compatibility
    NoticeRevisionConflictError,
    StatusDeliveryResolutionError,
    add_status_notice_update,
    delete_status_notice,
    resolve_status_delivery,
)
from .models import (
    NoticeStatus,
    StatusComponent,
    StatusNotice,
    StatusNoticeUpdate,
    StatusPage,
    StatusSubscriber,
    StatusSubscriberDelivery,
)
from .public_views import (  # noqa: F401 - re-exported for compatibility
    PublicStatusPageDetailView,
    PublicStatusPageRssView,
    PublicStatusPageSubscribeView,
    PublicStatusPageUnlockView,
    _check_public_page_access,
)
from .serializers import (  # noqa: F401 - re-exported for compatibility
    StatusComponentSerializer,
    StatusNoticeAddUpdateSerializer,
    StatusNoticeListSerializer,
    StatusNoticeSerializer,
    StatusNoticeUpdateSerializer,
    StatusPageSerializer,
    StatusSubscriberSerializer,
)
from .services import (
    polish_incident_for_status_page,
    test_status_subscriber,
)


class StatusPageViewSet(WorkspaceScopedMixin, viewsets.ModelViewSet):
    """Admin CRUD & AI-polished external notice publishing for commercial Status Pages."""

    queryset = StatusPage.objects.select_related("email_channel").annotate(
        component_count_ann=Count("components", distinct=True),
        active_notice_count_ann=Count(
            "notices",
            filter=~Q(notices__status=NoticeStatus.RESOLVED),
            distinct=True,
        ),
        subscriber_count_ann=Count(
            "subscribers",
            filter=Q(subscribers__is_active=True),
            distinct=True,
        ),
    )
    serializer_class = StatusPageSerializer
    permission_classes = [IsWorkspaceMember]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.ADMIN
    workspace_action_roles = {"polish_draft": WorkspaceRole.MEMBER}
    filterset_fields = ("access_mode", "is_active")
    search_fields = ("name", "slug", "title")

    @extend_schema(summary="基于内部故障单执行 AI 一键脱敏润色，生成对外状态页通报草稿")
    @action(detail=False, methods=["post"], url_path="polish-draft")
    def polish_draft(self, request):
        ws_id = self.get_active_workspace_id()
        data = request.data if isinstance(request.data, dict) else {}
        incident_id = data.get("incident_id")
        if not incident_id or not str(incident_id).isdigit():
            return Response({"detail": "请提供有效的 incident_id。"}, status=status.HTTP_400_BAD_REQUEST)
        inc = Incident.objects.filter(workspace_id=ws_id, pk=int(incident_id)).first()
        if not inc:
            return Response({"detail": "故障单不存在或不属于当前空间。"}, status=status.HTTP_404_NOT_FOUND)

        comp_ids = data.get("component_ids") if isinstance(data.get("component_ids"), list) else []
        comp_names = list(
            StatusComponent.objects.filter(workspace_id=ws_id, id__in=comp_ids).values_list("name", flat=True)
        )
        target_status = str(data.get("status") or NoticeStatus.INVESTIGATING).strip()
        if target_status not in NoticeStatus.values:
            target_status = NoticeStatus.INVESTIGATING

        draft = polish_incident_for_status_page(
            inc,
            affected_component_names=comp_names,
            target_status=target_status,
        )
        return Response(draft)


class StatusComponentViewSet(WorkspaceScopedMixin, viewsets.ModelViewSet):
    queryset = StatusComponent.objects.select_related("status_page").all()
    serializer_class = StatusComponentSerializer
    permission_classes = [IsWorkspaceMember]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.MEMBER
    filterset_fields = ("status_page", "status", "is_active")
    search_fields = ("name", "group_name", "description")


class StatusNoticeViewSet(WorkspaceScopedMixin, viewsets.ModelViewSet):
    queryset = (
        StatusNotice.objects.select_related("status_page", "linked_incident", "created_by")
        .prefetch_related("affected_components", "updates__created_by")
        .all()
    )
    serializer_class = StatusNoticeSerializer
    permission_classes = [IsWorkspaceMember]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.MEMBER
    filterset_fields = ("status_page", "status", "impact", "is_published", "linked_incident")
    search_fields = ("title",)

    def get_serializer_class(self):
        if self.action == "list":
            return StatusNoticeListSerializer
        return StatusNoticeSerializer

    def get_queryset(self):
        qs = super().get_queryset()
        if self.action == "list":
            latest_msg_subq = (
                StatusNoticeUpdate.objects.filter(notice_id=OuterRef("pk"))
                .order_by("-created_at", "-id")
                .values("message")[:1]
            )
            return (
                StatusNotice.objects.filter(workspace_id=self.get_active_workspace_id())
                .select_related("status_page", "linked_incident")
                .prefetch_related("affected_components")
                .annotate(
                    update_count_ann=Count("updates", distinct=True),
                    latest_update_msg_ann=Subquery(latest_msg_subq),
                )
                .order_by("-started_at", "-id")
            )
        return qs

    def _build_batched_delivery_summaries(self, notices: list[StatusNotice]) -> dict[tuple[int, int], dict[str, int]]:
        pairs = {(n.id, int(n.publish_version or 0)) for n in notices if int(n.publish_version or 0) > 0}
        if not pairs:
            return {}
        summaries: dict[tuple[int, int], dict[str, int]] = {
            (nid, ver): {
                "publish_version": ver,
                "pending": 0,
                "sending": 0,
                "success": 0,
                "failed": 0,
                "skipped": 0,
                "unknown": 0,
            }
            for nid, ver in pairs
        }
        notice_ids = [nid for nid, _ in pairs]
        rows = (
            StatusSubscriberDelivery.objects.filter(notice_id__in=notice_ids)
            .values("notice_id", "publish_version", "status")
            .annotate(c=Count("id"))
        )
        for r in rows:
            key = (int(r["notice_id"]), int(r["publish_version"]))
            if key in summaries and r["status"] in summaries[key]:
                summaries[key][r["status"]] = int(r["c"])
        return summaries

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        items = list(page) if page is not None else list(queryset)
        ctx = self.get_serializer_context()
        ctx["delivery_summaries"] = self._build_batched_delivery_summaries(items)
        serializer = self.get_serializer(items, many=True, context=ctx)
        if page is not None:
            return self.get_paginated_response(serializer.data)
        return Response(serializer.data)

    @extend_schema(summary="追加状态页通报进展，自动联动受影响组件状态并推送订阅者")
    @action(detail=True, methods=["post"], url_path="add-update")
    def add_update(self, request, pk=None):
        notice = self.get_object()
        in_ser = StatusNoticeAddUpdateSerializer(data=request.data)
        in_ser.is_valid(raise_exception=True)
        vdata = in_ser.validated_data
        actor = request.user if request.user.is_authenticated else None

        _, notify_stats = add_status_notice_update(
            notice,
            requested_status=vdata.get("status"),
            message=vdata["message"],
            sync_comp=vdata["sync_component_status"],
            do_notify=vdata["notify_subscribers"],
            expected_revision=vdata.get("expected_revision"),
            actor=actor,
        )
        refreshed = self.get_queryset().get(pk=notice.pk)
        out = self.get_serializer(refreshed).data
        out["subscriber_delivery"] = notify_stats
        return Response(out)

    @extend_schema(summary="分页查询通报的订阅者投递明细（含待人工核对的 unknown 记录，#10）")
    @action(detail=True, methods=["get"], url_path="deliveries")
    def deliveries(self, request, pk=None):
        notice = self.get_queryset().filter(pk=pk).first()
        if not notice:
            return Response({"detail": "通报不存在或不属于当前空间。"}, status=status.HTTP_404_NOT_FOUND)
        qs = (
            StatusSubscriberDelivery.objects.select_related("subscriber")
            .filter(notice=notice, workspace_id=notice.workspace_id)
            .order_by("-publish_version", "id")
        )
        ver_param = request.query_params.get("publish_version")
        if ver_param and str(ver_param).isdigit():
            qs = qs.filter(publish_version=int(ver_param))
        st_param = (request.query_params.get("delivery_status") or request.query_params.get("status") or "").strip()
        if st_param:
            qs = qs.filter(status=st_param)

        paginator = BubuPagination()
        page_items = paginator.paginate_queryset(qs, request, view=self)
        items = page_items if page_items is not None else list(qs)
        rows = [
            {
                "id": d.id,
                "publish_version": d.publish_version,
                "revision": int(d.revision or 1),
                "auto_retry_disabled": bool(d.auto_retry_disabled),
                "subscriber_id": d.subscriber_id,
                "subscriber_type": d.subscriber.channel_type,
                "subscriber_target": d.subscriber.target,
                "status": d.status,
                "status_label": d.get_status_display(),
                "attempt_count": d.attempt_count,
                "error_msg": d.error_msg,
                "lease_expires_at": d.lease_expires_at,
                "attempted_at": d.attempted_at,
                "created_at": d.created_at,
            }
            for d in items
        ]
        if page_items is not None:
            return paginator.get_paginated_response(rows)
        return Response({"count": len(rows), "next": None, "previous": None, "results": rows})

    @extend_schema(summary="人工核对并处置结果未知或失败的状态页投递记录 (R5 #04/#11, R6 #04)")
    @action(detail=True, methods=["post"], url_path="resolve-delivery")
    def resolve_delivery(self, request, pk=None):
        notice = self.get_queryset().filter(pk=pk).first()
        if not notice:
            return Response({"detail": "通报不存在或不属于当前空间。"}, status=status.HTTP_404_NOT_FOUND)
        data = request.data if isinstance(request.data, dict) else {}
        delivery_id = data.get("delivery_id")
        resolution = str(data.get("action") or "").strip()
        if not delivery_id or isinstance(delivery_id, bool) or not str(delivery_id).isdigit():
            return Response({"detail": "请提供有效的 delivery_id。"}, status=status.HTTP_400_BAD_REQUEST)
        raw_exp_rev = data.get("expected_revision")
        expected_revision = None
        if raw_exp_rev is not None and raw_exp_rev != "":
            if isinstance(raw_exp_rev, bool) or not str(raw_exp_rev).isdigit() or int(raw_exp_rev) < 1:
                return Response({"detail": "expected_revision 必须为正整数。"}, status=status.HTTP_400_BAD_REQUEST)
            expected_revision = int(raw_exp_rev)

        try:
            result = resolve_status_delivery(
                notice,
                delivery_id=int(delivery_id),
                resolution=resolution,
                expected_revision=expected_revision,
                reason=str(data.get("reason") or ""),
            )
        except StatusDeliveryResolutionError as exc:
            return Response(exc.payload, status=exc.status_code)
        return Response(result)

    def perform_destroy(self, instance):
        delete_status_notice(instance)


class StatusSubscriberViewSet(WorkspaceScopedMixin, viewsets.ModelViewSet):
    queryset = StatusSubscriber.objects.select_related("status_page__email_channel").all()
    serializer_class = StatusSubscriberSerializer
    permission_classes = [IsWorkspaceMember]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.ADMIN
    filterset_fields = ("status_page", "channel_type", "is_active")
    search_fields = ("target",)

    @extend_schema(summary="向单个状态页订阅者发送一次性测试推送（复用状态页统一投递与 SMTP 引擎）")
    @action(detail=True, methods=["post"], url_path="test")
    def test(self, request, pk=None):
        subscriber = self.get_object()
        result = test_status_subscriber(subscriber)
        return Response(result, status=status.HTTP_200_OK)
