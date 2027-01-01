"""DRF thin views & strict input serializers for Read-Only Pipeline Simulator (S20-01)."""
from __future__ import annotations

import logging

from drf_spectacular.utils import extend_schema
from rest_framework import permissions, serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.alerts.models import Alert
from apps.common.secrets import sanitize_secret_text
from apps.integrations.mapping import MappingValidationError, VALID_SEVERITIES, VALID_STATUSES
from apps.integrations.models import Integration
from apps.workspace.models import Workspace, WorkspaceRole
from apps.workspace.permissions import WorkspaceRolePermission, has_workspace_role, resolve_workspace_id

from .simulator import simulate_alert_pipeline

logger = logging.getLogger(__name__)


class NormalizedEventInputSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=512, required=True, allow_blank=False)
    description = serializers.CharField(required=False, allow_blank=True, default="")
    severity = serializers.ChoiceField(choices=sorted(VALID_SEVERITIES), required=False, default="P2")
    status = serializers.ChoiceField(choices=sorted(VALID_STATUSES), required=False, default="firing")
    host = serializers.CharField(max_length=128, required=False, allow_blank=True, default="")
    labels = serializers.DictField(
        child=serializers.CharField(allow_blank=True),
        required=False,
        default=dict,
    )
    dedup_key = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    fingerprint = serializers.CharField(max_length=128, required=False, allow_blank=True, default="")


class PipelineSimulateRequestSerializer(serializers.Serializer):
    mode = serializers.ChoiceField(
        choices=("integration_payload", "alert", "normalized_event"),
        required=True,
    )
    integration_id = serializers.IntegerField(min_value=1, max_value=2147483647, required=False, allow_null=True)
    payload = serializers.JSONField(required=False, allow_null=True)
    headers = serializers.DictField(
        child=serializers.CharField(allow_blank=True),
        required=False,
        default=dict,
    )
    mapping_config_override = serializers.DictField(required=False, allow_null=True)
    alert_id = serializers.IntegerField(min_value=1, max_value=2147483647, required=False, allow_null=True)
    normalized_event = NormalizedEventInputSerializer(required=False, allow_null=True)
    allow_http_enrichment = serializers.BooleanField(required=False, default=False)
    re_run_enrichment = serializers.BooleanField(required=False, default=True)

    def validate(self, attrs):
        mode = attrs["mode"]
        if mode == "integration_payload":
            if not attrs.get("integration_id"):
                raise serializers.ValidationError({"integration_id": "请选择要仿真的接入源。"})
            if attrs.get("payload") is None:
                raise serializers.ValidationError({"payload": "请提供原始告警 JSON Payload。"})
            if not isinstance(attrs.get("payload"), (dict, list)):
                raise serializers.ValidationError({"payload": "原始 Payload 必须是 JSON 对象或数组。"})
        elif mode == "alert":
            if not attrs.get("alert_id"):
                raise serializers.ValidationError({"alert_id": "请选择要仿真的历史告警。"})
        elif mode == "normalized_event":
            if not attrs.get("normalized_event"):
                raise serializers.ValidationError({"normalized_event": "请提供标准告警字段。"})
        return attrs


class PipelineSimulateView(APIView):
    """
    Pure read-only end-to-end alert pipeline simulator (`POST /api/v1/pipeline/simulate/`).
    Accessible to all workspace members (`VIEWER+`) with strict tenant boundary enforcement
    and zero side effects (no DB writes, no outbound notifications, no secret disclosure).
    """

    permission_classes = [permissions.IsAuthenticated, WorkspaceRolePermission]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.VIEWER
    api_key_read_scopes = ("alerts:read",)
    api_key_write_scopes = ("alerts:read",)

    @extend_schema(
        summary="全链路告警仿真器（只读无副作用：标准化→富化→降噪→路由/拓扑→值班/偏好→卡片预览）",
        request=PipelineSimulateRequestSerializer,
    )
    def post(self, request):
        ws_id = resolve_workspace_id(request, self)
        if not ws_id:
            return Response({"detail": "缺少 workspace_id 参数或请求头。"}, status=status.HTTP_400_BAD_REQUEST)
        workspace = Workspace.objects.filter(pk=ws_id).first()
        if workspace is None:
            return Response({"detail": "目标协作空间不存在。"}, status=status.HTTP_404_NOT_FOUND)

        ser = PipelineSimulateRequestSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        vd = ser.validated_data

        allow_http = bool(vd.get("allow_http_enrichment", False))
        if allow_http and not has_workspace_role(request.user, workspace.id, WorkspaceRole.MEMBER):
            return Response(
                {"detail": "触发外部 HTTP 富化试探需要空间成员（MEMBER）及以上权限。"},
                status=status.HTTP_403_FORBIDDEN,
            )

        mode = vd["mode"]
        integration = None
        alert = None

        if mode == "integration_payload":
            integration = Integration.objects.filter(
                pk=vd["integration_id"],
                workspace_id=workspace.id,
            ).first()
            if integration is None:
                return Response(
                    {"integration_id": ["所选接入源不存在或不属于当前协作空间。"]},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        elif mode == "alert":
            alert = (
                Alert.objects.select_related("integration")
                .filter(pk=vd["alert_id"], workspace_id=workspace.id)
                .first()
            )
            if alert is None:
                return Response(
                    {"alert_id": ["所选告警不存在或不属于当前协作空间。"]},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        try:
            result = simulate_alert_pipeline(
                workspace,
                mode=mode,
                integration=integration,
                payload=vd.get("payload"),
                headers=vd.get("headers") or {},
                mapping_config_override=vd.get("mapping_config_override"),
                alert=alert,
                normalized_event=vd.get("normalized_event"),
                allow_http_enrichment=allow_http,
                re_run_enrichment=bool(vd.get("re_run_enrichment", True)),
            )
        except MappingValidationError as exc:
            return Response({"mapping_config_override": exc.errors}, status=status.HTTP_400_BAD_REQUEST)
        except ValueError as exc:
            return Response({"detail": sanitize_secret_text(exc, max_len=240)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as exc:
            safe_err = sanitize_secret_text(exc, max_len=240)
            logger.warning("Pipeline simulation rejected malformed payload/config (ws=%s): %s", workspace.id, safe_err)
            return Response(
                {"detail": f"仿真执行失败，请检查输入报文或规则格式：{safe_err}"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(result, status=status.HTTP_200_OK)
