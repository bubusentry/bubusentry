import logging

from django.http import HttpResponse
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from application.url_utils import build_web_url
from apps.common.secrets import sanitize_secret_text
from apps.workspace.mixins import WorkspaceScopedMixin
from apps.workspace.models import WorkspaceRole
from apps.workspace.permissions import (
    IsAuthenticatedHuman,
    IsWorkspaceAdmin,
    IsWorkspaceMember,
    has_workspace_role,
)

from .dispatcher import (
    build_incident_notification_context,
    dispatch_channel_notification,
    execute_retry_notification_log,
)
from .models import (
    NotificationChannel,
    NotificationLog,
    NotificationLogStatus,
    NotificationTemplate,
    UserNotificationProfile,
)
from .notifiers import render_template
from .plugins import channel_plugin_registry
from .plugins.inbound import execute_http_callback_intent
from .serializers import (
    NotificationChannelSerializer,
    NotificationLogListSerializer,
    NotificationLogSerializer,
    NotificationTemplateSerializer,
    UserNotificationProfileSerializer,
)

logger = logging.getLogger(__name__)


class NotificationTemplateViewSet(WorkspaceScopedMixin, viewsets.ModelViewSet):
    """CRUD for reusable Jinja2 notification templates + live sandboxed preview."""

    queryset = NotificationTemplate.objects.all()
    serializer_class = NotificationTemplateSerializer
    permission_classes = [IsWorkspaceAdmin]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.ADMIN
    filterset_fields = ("event_type", "channel_type", "is_active")
    search_fields = ("name", "description", "content")
    ordering_fields = ("updated_at", "name")

    @extend_schema(summary="在线实时渲染预览通知模板（支持选真实故障单或内置示例数据）")
    @action(detail=False, methods=["post"], url_path="preview")
    def preview(self, request):
        content = request.data.get("content") or ""
        event_type = str(request.data.get("event_type") or "incident.triggered")
        if event_type == "all":
            event_type = "incident.triggered"
        incident_id = request.data.get("incident_id")
        ws_id = self.get_active_workspace_id()

        ctx = None
        if incident_id and str(incident_id).isdigit() and ws_id:
            from apps.incidents.models import Incident

            inc = (
                Incident.objects.select_related("assignee", "team")
                .filter(pk=int(incident_id), workspace_id=ws_id)
                .first()
            )
            if inc:
                ctx = build_incident_notification_context(
                    inc,
                    event_type=event_type,
                    actor_name=getattr(request.user, "name", "") or request.user.username,
                    action_comment="示例备注：正在紧急排查并执行限流降级",
                )

        if ctx is None:
            ctx = {
                "event_type": event_type,
                "assignee_name": getattr(request.user, "name", "") or request.user.username or "张三",
                "actor_name": getattr(request.user, "name", "") or request.user.username or "张三",
                "action_comment": "已定位为核心交易数据库连接池打满，正在扩容恢复",
                "detail_url": build_web_url("/bubusentry/incidents?incident_id=101", request=request),
                "incident": {
                    "id": 101,
                    "incident_no": "INC-20261130-0101",
                    "title": "[prod] order-gateway HTTP 5xx 错误率 > 5%",
                    "description": "近 3 分钟核心订单网关 5xx 比例达到 12.4%，影响下单接口。",
                    "severity": "P0",
                    "status": "resolved" if event_type == "incident.resolved" else "acknowledged" if event_type == "incident.acknowledged" else "triggered",
                    "host": "prod-order-gw-01",
                    "alert_count": 6,
                    "current_escalation_level": 2 if event_type == "incident.escalated" else 1,
                    "mtta_seconds": 48,
                    "mttr_seconds": 360 if event_type == "incident.resolved" else None,
                    "labels": {"env": "prod", "service": "order-gateway", "cluster": "cn-sh-01"},
                },
            }

        try:
            rendered = render_template(content, ctx)
            return Response({"ok": True, "rendered": rendered, "error": "", "context": ctx})
        except Exception as exc:
            return Response({"ok": False, "rendered": "", "error": str(exc), "context": ctx})


class NotificationChannelViewSet(WorkspaceScopedMixin, viewsets.ModelViewSet):
    """CRUD for outbound notification channels + plugin manifests + one-click test send."""

    queryset = NotificationChannel.objects.select_related("gateway_state", "template").all()
    serializer_class = NotificationChannelSerializer
    permission_classes = [IsWorkspaceAdmin]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.ADMIN
    filterset_fields = ("channel_type", "is_active")
    search_fields = ("name", "description")
    ordering_fields = ("created_at", "name")

    def get_queryset(self):
        qs = super().get_queryset()
        cap = str(self.request.query_params.get("capability") or "").strip()
        if cap:
            matching_types = [
                p.manifest.channel_type
                for p in channel_plugin_registry.plugins_with_capability(cap)
            ]
            qs = qs.filter(channel_type__in=matching_types)
        return qs

    @extend_schema(summary="获取已注册的通知渠道插件清单与动态配置 Schema")
    @action(detail=False, methods=["get"], url_path="plugins")
    def plugins(self, request):
        return Response(
            {
                "results": channel_plugin_registry.list_manifests(),
                "identity_providers": channel_plugin_registry.list_identity_providers(),
            }
        )

    @extend_schema(summary="回显通知渠道明文配置与最新网关会话（仅空间管理员可调用，用于编辑表单完整回显）")
    @action(detail=True, methods=["get"], url_path="reveal-config")
    def reveal_config(self, request, pk=None):
        channel = self.get_object()
        if not has_workspace_role(request.user, channel.workspace_id, WorkspaceRole.ADMIN):
            return Response({"detail": "仅空间管理员可查看渠道完整配置。"}, status=status.HTTP_403_FORBIDDEN)
        serialized = self.get_serializer(channel).data
        serialized["config"] = channel.get_decrypted_config()
        return Response(serialized)

    @extend_schema(summary="一键发送测试通知（验证渠道配置与模板）")
    @action(detail=True, methods=["post"], url_path="test")
    def test_send(self, request, pk=None):
        channel = self.get_object()
        test_context = {
            "event_type": "channel.test",
            "assignee_name": getattr(request.user, "name", "") or request.user.username,
            "detail_url": build_web_url("/bubusentry/notifications", request=request),
            "incident": {
                "id": 0,
                "incident_no": "INC-TEST-0001",
                "title": f"BubuSentry 通知渠道连通性测试 ({channel.name})",
                "description": "这是一条由 BubuSentry 发送的测试消息，收到即表示渠道配置正确。",
                "severity": "P2",
                "status": "triggered",
                "host": "bubusentry-test",
                "alert_count": 1,
                "current_escalation_level": 1,
                "labels": {"env": "test"},
            },
        }
        # Delegate connectivity-test target selection to the registered channel plugin (AGENTS.md Rule 11)
        dec_cfg = channel.get_decrypted_config() or {}
        plugin = channel_plugin_registry.get(channel.channel_type)
        has_channel_default_target = plugin.uses_channel_default_target_for_test(dec_cfg)
        test_recipients = [] if has_channel_default_target else [request.user]

        try:
            log = dispatch_channel_notification(
                channel=channel,
                context=test_context,
                recipients=test_recipients,
                incident=None,
                schedule_retry=False,
            )
        except Exception as exc:
            return Response(
                {"detail": f"测试发送失败：{sanitize_secret_text(exc)}"},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        return Response(NotificationLogSerializer(log).data)


class NotificationLogViewSet(
    WorkspaceScopedMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    """Audit log of outbound notifications + safe manual retry (preserves original context & recipients)."""

    queryset = NotificationLog.objects.select_related(
        "channel", "incident", "incident__assignee", "verified_by"
    ).all()
    serializer_class = NotificationLogSerializer
    permission_classes = [IsWorkspaceMember]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.MEMBER
    filterset_fields = ("status", "channel_type", "channel", "incident")
    search_fields = ("recipient", "incident__incident_no", "channel__name", "response_body")
    ordering_fields = ("created_at",)

    def get_queryset(self):
        from django.db.models import Q

        qs = super().get_queryset()
        aid = str(self.request.query_params.get("action_item_id") or "").strip()
        if aid.isdigit():
            qs = qs.filter(
                Q(payload__incident__labels__action_item_id=aid)
                | Q(payload___retry_meta__context__incident__labels__action_item_id=aid)
            )
        return qs

    def get_serializer_class(self):
        if self.action == "list":
            return NotificationLogListSerializer
        return NotificationLogSerializer

    @extend_schema(summary="手动重试失败的通知发送记录（保留原消息内容、事件类型与收件人）")
    @action(detail=True, methods=["post"], url_path="retry")
    def retry(self, request, pk=None):
        log = self.get_object()
        if not log.channel or not log.channel.is_active:
            return Response({"detail": "关联通知渠道不存在或已停用。"}, status=status.HTTP_400_BAD_REQUEST)

        force = str(request.data.get("force", "")).lower() in ("1", "true", "yes")
        if log.status == NotificationLogStatus.SUCCESS and not force:
            return Response(
                {"detail": "该通知已确认送达；如需强行重发请传 force=true。"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if log.status == NotificationLogStatus.ACCEPTED and not force:
            return Response(
                {
                    "detail": "该通知已由外部受理（accepted），请先人工核对确认未送达后再重试，或传 force=true 强制重发。"
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        if log.status == NotificationLogStatus.UNKNOWN and not force:
            return Response(
                {
                    "detail": "该通知结果未知（可能已由外部接收），请先人工核对确认未送达后再重试，或传 force=true 强制重发。"
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            new_log = execute_retry_notification_log(
                log,
                request=request,
                fallback_user=request.user,
                schedule_retry=False,
            )
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as exc:
            from apps.common.secrets import sanitize_secret_text

            return Response(
                {"detail": f"重试发送失败：{sanitize_secret_text(exc)}"},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        return Response(NotificationLogSerializer(new_log).data)

    @extend_schema(summary="人工核对通知投递结果（确认送达或确认失败并可选安全重试，S17-02）")
    @action(detail=True, methods=["post"], url_path="verify")
    def verify(self, request, pk=None):
        from .dispatcher import verify_notification_log

        log = self.get_object()
        data = request.data if isinstance(request.data, dict) else {}
        outcome = str(data.get("outcome") or "").strip().lower()
        note = str(data.get("note") or "").strip()
        trigger_retry = str(data.get("trigger_retry", "")).lower() in ("1", "true", "yes")

        if outcome not in ("delivered", "success", "failed"):
            return Response(
                {"outcome": ["核对结论必须为 delivered（确认送达）或 failed（确认失败）。"]},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            updated_log, retried_log = verify_notification_log(
                log,
                actor=request.user,
                outcome=outcome,
                note=note,
                trigger_retry=trigger_retry,
                request=request,
            )
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as exc:
            return Response({"detail": f"核对处理失败：{exc}"}, status=status.HTTP_502_BAD_GATEWAY)

        return Response(
            {
                "log": NotificationLogSerializer(updated_log).data,
                "retried_log": NotificationLogSerializer(retried_log).data if retried_log else None,
            }
        )


class UserNotificationProfileViewSet(viewsets.ModelViewSet):
    """Manage user external IM IDs via authoritative `UserExternalIdentity` service (WR-01)."""

    queryset = (
        UserNotificationProfile.objects.select_related("user", "user__dept")
        .prefetch_related("user__external_identity_bindings", "user__role")
        .all()
        .order_by("id")
    )
    serializer_class = UserNotificationProfileSerializer
    permission_classes = [IsAuthenticatedHuman]

    def perform_destroy(self, instance):
        instance.delete()

    def _is_real_superuser(self) -> bool:
        from apps.workspace.permissions import is_effective_superuser

        return is_effective_superuser(self.request.user)

    def get_queryset(self):
        qs = super().get_queryset()
        if self._is_real_superuser():
            return qs
        return qs.filter(user=self.request.user)

    def perform_create(self, serializer):
        target_user = serializer.validated_data.get("user") if self._is_real_superuser() else self.request.user
        target_user = target_user or self.request.user
        serializer.save(user=target_user)

    @extend_schema(summary="获取已注册插件声明的外部身份提供方元数据（动态表单渲染）")
    @action(detail=False, methods=["get"], url_path="identity-providers")
    def identity_providers(self, request):
        return Response({"results": channel_plugin_registry.list_identity_providers()})

    @extend_schema(summary="读取或更新当前登录用户的个人通知偏好与免打扰策略")
    @action(detail=False, methods=["get", "patch"], url_path="me")
    def me(self, request):
        profile, _ = UserNotificationProfile.objects.get_or_create(user=request.user)
        if request.method == "GET":
            return Response(self.get_serializer(profile).data)
        ser = self.get_serializer(profile, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        ser.save(user=request.user)
        return Response(ser.data)

    def perform_update(self, serializer):
        if not self._is_real_superuser():
            requested_user = serializer.validated_data.get("user")
            if requested_user is not None and requested_user.id != serializer.instance.user_id:
                self.permission_denied(self.request, message="无权修改其他用户的企业 IM 身份绑定。")
            serializer.save(user=serializer.instance.user)
            return
        serializer.save()


class PluginCallbackView(APIView):
    """
    Unified, vendor-agnostic HTTP callback dispatcher for ALL registered plugins declaring
    `http_callback` / `callback_slug` (`GET|POST /api/v1/callbacks/<callback_slug>/<channel_id>/`)
    (AGENTS.md Rule 11).
      - Plugin owns signature/token verification, payload decryption/parsing, and vendor HTTP receipt formatting.
      - Platform domain layer enforces channel active state, workspace isolation, external identity binding & RBAC.
    """

    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def _render_result(self, status_code: int, body, content_type: str):
        if content_type == "application/json" or isinstance(body, (dict, list)):
            return Response(body, status=status_code)
        return HttpResponse(str(body if body is not None else ""), status=status_code, content_type=content_type)

    def _dispatch_callback(self, request, callback_slug: str, channel_id: int):
        plugin = channel_plugin_registry.get_by_callback_slug(callback_slug)
        if plugin is None:
            return Response(
                {"ok": False, "detail": f"未注册的回调插件入口: {callback_slug}"},
                status=status.HTTP_404_NOT_FOUND,
            )

        channel = NotificationChannel.objects.filter(
            pk=channel_id,
            channel_type=plugin.manifest.channel_type,
            is_active=True,
        ).first()
        if not channel:
            return Response(
                {"ok": False, "detail": "通知渠道不存在或已停用。"},
                status=status.HTTP_404_NOT_FOUND,
            )

        cfg = channel.get_decrypted_config()
        query_params = {k: v for k, v in request.GET.items()}
        headers = request.headers
        raw_body = request.body or b""
        parsed_data = None
        if request.method.upper() != "GET":
            try:
                parsed_data = request.data
            except Exception:
                parsed_data = None

        try:
            intent = plugin.parse_http_callback(
                channel,
                cfg,
                method=request.method.upper(),
                query_params=query_params,
                headers=headers,
                raw_body=raw_body,
                data=parsed_data,
            )
        except Exception as exc:
            logger.warning(
                "Plugin callback parse failed (slug=%s, channel=%s): %s",
                callback_slug,
                channel_id,
                sanitize_secret_text(exc),
            )
            return Response(
                {"ok": False, "detail": "回调请求解析失败。"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if intent.kind in ("challenge", "noop") or intent.response_status >= 400:
            return self._render_result(
                intent.response_status,
                intent.response_body,
                intent.response_content_type,
            )

        outcome = execute_http_callback_intent(channel, plugin, intent)
        try:
            resp_status, resp_body, resp_ctype = plugin.format_http_callback_response(
                channel, cfg, intent=intent, outcome=outcome
            )
        except Exception as exc:
            logger.warning(
                "Plugin callback response formatting failed (slug=%s, channel=%s): %s",
                callback_slug,
                channel_id,
                sanitize_secret_text(exc),
            )
            return Response({"ok": False, "detail": "回调响应构造失败。"}, status=status.HTTP_502_BAD_GATEWAY)

        return self._render_result(resp_status, resp_body, resp_ctype)

    def get(self, request, callback_slug: str, channel_id: int):
        return self._dispatch_callback(request, callback_slug, channel_id)

    def post(self, request, callback_slug: str, channel_id: int):
        return self._dispatch_callback(request, callback_slug, channel_id)
