# -*- coding: utf-8 -*-
"""Organization Role ViewSet (platform superuser only, Sprint 18.5 · Stage E3)."""
from rest_framework import serializers
from rest_framework.decorators import action

from apps.workspace.permissions import IsPlatformSuperuser
from core.system.models import Role, Users
from core.utils.filters import CoreModelFilterBankend
from core.utils.json_response import DetailResponse, ErrorResponse, SuccessResponse
from core.utils.serializers import CustomModelSerializer
from core.utils.validator import CustomUniqueValidator
from core.utils.viewset import CustomModelViewSet


class RoleSerializer(CustomModelSerializer):
    """角色只读/列表序列化器"""

    users = serializers.SerializerMethodField()

    @staticmethod
    def get_users(instance):
        prefetched = getattr(instance, "_prefetched_objects_cache", None) or {}
        if "users_set" in prefetched:
            return [
                {
                    "id": u.id,
                    "name": u.name,
                    "dept__name": u.dept.name if getattr(u, "dept", None) else None,
                }
                for u in prefetched["users_set"]
                if u.id != 1
            ]
        return list(instance.users_set.exclude(id=1).values("id", "name", "dept__name"))

    class Meta:
        model = Role
        fields = "__all__"
        read_only_fields = ["id"]


class RoleCreateUpdateSerializer(CustomModelSerializer):
    """角色创建/更新序列化器"""

    key = serializers.CharField(
        max_length=50,
        validators=[CustomUniqueValidator(queryset=Role.objects.all(), message="权限字符必须唯一")],
    )
    name = serializers.CharField(
        max_length=50,
        validators=[CustomUniqueValidator(queryset=Role.objects.all())],
    )

    class Meta:
        model = Role
        fields = "__all__"


class RoleViewSet(CustomModelViewSet):
    """组织角色管理接口（角色仅用于人员分组、协作空间批量授权及身份源同步）"""

    queryset = Role.objects.all().prefetch_related("users_set__dept")
    serializer_class = RoleSerializer
    create_serializer_class = RoleCreateUpdateSerializer
    update_serializer_class = RoleCreateUpdateSerializer
    permission_classes = [IsPlatformSuperuser]
    extra_filter_class = [CoreModelFilterBankend]
    search_fields = ["name", "key"]

    @action(methods=["PUT"], detail=True, permission_classes=[IsPlatformSuperuser])
    def set_role_users(self, request, pk):
        data = request.data
        direction = data.get("direction")
        moved_keys = data.get("movedKeys") or []
        role = self.get_object()
        if direction == "left":
            role.users_set.remove(*moved_keys)
        else:
            role.users_set.add(*moved_keys)
        serializer = RoleSerializer(role)
        return DetailResponse(data=serializer.data, msg="更新成功")

    @action(methods=["GET"], detail=False, permission_classes=[IsPlatformSuperuser])
    def get_role_users(self, request):
        role_id = request.query_params.get("role_id", None)
        if not role_id:
            return ErrorResponse(msg="请选择角色")

        if request.query_params.get("authorized", "0") == "1":
            queryset = Users.objects.filter(role__id=role_id)
        else:
            queryset = Users.objects.exclude(role__id=role_id)

        if name := request.query_params.get("name", None):
            queryset = queryset.filter(name__icontains=name)

        if dept := request.query_params.get("dept", None):
            queryset = queryset.filter(dept=dept)

        page = self.paginate_queryset(queryset.values("id", "name", "dept__name"))
        if page is not None:
            return self.get_paginated_response(page)

        return SuccessResponse(data=list(queryset.values("id", "name", "dept__name")))

    @action(methods=["DELETE"], detail=True, permission_classes=[IsPlatformSuperuser])
    def remove_role_user(self, request, pk):
        user_id = request.data.get("user_id", None)
        if not user_id:
            return ErrorResponse(msg="请选择用户")
        role = self.get_object()
        role.users_set.remove(*user_id)
        return SuccessResponse(msg="删除成功")

    @action(methods=["POST"], detail=True, permission_classes=[IsPlatformSuperuser])
    def add_role_users(self, request, pk):
        users_id = request.data.get("users_id", None)
        if not users_id:
            return ErrorResponse(msg="请选择用户")
        role = self.get_object()
        role.users_set.add(*users_id)
        return DetailResponse(msg="添加成功")
