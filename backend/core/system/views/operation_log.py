# -*- coding: utf-8 -*-
"""Strictly read-only Operation Audit Log ViewSet with recursive secret scrubbing (B4)."""
import ast
import json

from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.filters import OrderingFilter, SearchFilter
from rest_framework.viewsets import ReadOnlyModelViewSet

from apps.common.secrets import sanitize_secret_obj, sanitize_secret_text
from apps.workspace.permissions import IsPlatformSuperuser
from core.system.models import OperationLog
from core.utils.filters import CoreModelFilterBankend
from core.utils.json_response import DetailResponse, SuccessResponse
from core.utils.middleware import ApiLoggingMiddleware
from core.utils.pagination import CustomPagination
from core.utils.serializers import CustomModelSerializer


def _sanitize_stored_log_field(raw_val, *, request_path: str = "", extra_secrets=None):
    """Sanitize both new and legacy stored audit log payloads (JSON strings, Python dict reprs, or objects)."""
    if raw_val in (None, ""):
        return raw_val
    if isinstance(raw_val, (dict, list)):
        return ApiLoggingMiddleware._sanitize_audit_payload(
            raw_val, request_path=request_path, extra_secrets=extra_secrets
        )
    if isinstance(raw_val, str):
        stripped = raw_val.strip()
        if stripped.startswith(("{", "[")):
            parsed = None
            try:
                parsed = json.loads(stripped)
            except Exception:
                try:
                    parsed = ast.literal_eval(stripped)
                except Exception:
                    parsed = None
            if isinstance(parsed, (dict, list)):
                cleaned = ApiLoggingMiddleware._sanitize_audit_payload(
                    parsed, request_path=request_path, extra_secrets=extra_secrets
                )
                return json.dumps(cleaned, ensure_ascii=False)
        return sanitize_secret_text(raw_val, extra_secrets=extra_secrets)
    return sanitize_secret_obj(raw_val, extra_secrets=extra_secrets)


class OperationLogListSerializer(CustomModelSerializer):
    """操作日志轻量化列表序列化器（R7 / AGENTS.md 规范 10：列表剥离大 JSON 正文，仅保留摘要与脱敏消息）"""

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if data.get("request_msg"):
            data["request_msg"] = sanitize_secret_text(data["request_msg"])
        return data

    class Meta:
        model = OperationLog
        exclude = ["request_body", "json_result"]
        read_only_fields = ["id"]


class OperationLogSerializer(CustomModelSerializer):
    """操作日志只读详情序列化器（按需加载并递归脱敏 request_body / json_result / request_msg）"""

    def to_representation(self, instance):
        data = super().to_representation(instance)
        req_path = getattr(instance, "request_path", "") or ""
        if "request_body" in data:
            data["request_body"] = _sanitize_stored_log_field(data.get("request_body"), request_path=req_path)
        if "json_result" in data:
            data["json_result"] = _sanitize_stored_log_field(data.get("json_result"), request_path=req_path)
        if data.get("request_msg"):
            data["request_msg"] = sanitize_secret_text(data["request_msg"])
        return data

    class Meta:
        model = OperationLog
        fields = "__all__"
        read_only_fields = ["id"]


class OperationLogViewSet(ReadOnlyModelViewSet):
    """
    操作日志只读审计接口（B4 / R7）：仅平台超级管理员可查询/查看详情，严禁增删改或批量写入；
    列表轻量化剥离大字段，打开详情按需返回递归脱敏正文。
    """

    http_method_names = ["get", "head", "options"]
    queryset = OperationLog.objects.select_related("creator").order_by("-create_datetime")
    serializer_class = OperationLogSerializer
    list_serializer_class = OperationLogListSerializer
    permission_classes = [IsPlatformSuperuser]
    pagination_class = CustomPagination
    filter_backends = [DjangoFilterBackend, CoreModelFilterBankend, SearchFilter, OrderingFilter]
    filterset_fields = ["request_modular", "request_path", "request_method", "request_ip", "response_code", "status"]
    search_fields = ["request_modular", "request_path", "request_ip", "request_msg"]
    ordering_fields = ["id", "create_datetime"]

    def get_serializer_class(self):
        if self.action == "list":
            return self.list_serializer_class
        return super().get_serializer_class()

    def get_queryset(self):
        qs = super().get_queryset()
        if self.action == "list":
            return qs.defer("request_body", "json_result")
        return qs

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        if page is not None:
            serializer = self.get_serializer(page, many=True, request=request)
            return self.get_paginated_response(serializer.data)
        serializer = self.get_serializer(queryset, many=True, request=request)
        return SuccessResponse(data=serializer.data, msg="获取成功")

    def retrieve(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance, request=request)
        return DetailResponse(data=serializer.data, msg="获取成功")
