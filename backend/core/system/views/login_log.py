# -*- coding: utf-8 -*-
"""Strictly read-only Login Audit Log ViewSet (platform superuser only, B4)."""
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.filters import OrderingFilter, SearchFilter
from rest_framework.viewsets import ReadOnlyModelViewSet

from apps.workspace.permissions import IsPlatformSuperuser
from core.system.models import LoginLog
from core.utils.filters import CoreModelFilterBankend
from core.utils.json_response import DetailResponse, SuccessResponse
from core.utils.pagination import CustomPagination
from core.utils.serializers import CustomModelSerializer


class LoginLogSerializer(CustomModelSerializer):
    """登录日志只读序列化器"""

    class Meta:
        model = LoginLog
        fields = "__all__"
        read_only_fields = ["id"]


class LoginLogViewSet(ReadOnlyModelViewSet):
    """
    登录日志只读审计接口（B4）：仅平台超级管理员可查询/查看详情，严禁增删改或批量写入。
    """

    http_method_names = ["get", "head", "options"]
    queryset = LoginLog.objects.order_by("-create_datetime")
    serializer_class = LoginLogSerializer
    permission_classes = [IsPlatformSuperuser]
    pagination_class = CustomPagination
    filter_backends = [DjangoFilterBackend, CoreModelFilterBankend, SearchFilter, OrderingFilter]
    filterset_fields = ["username", "ip", "login_type", "os", "browser"]
    search_fields = ["username", "ip", "agent", "os", "browser"]
    ordering_fields = ["id", "create_datetime"]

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
