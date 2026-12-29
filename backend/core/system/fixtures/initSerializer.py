# -*- coding: utf-8 -*-
import os

from rest_framework import serializers

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "application.settings")
import django

django.setup()

from core.system.models import Dept, Role, SystemConfig, Users
from core.utils.serializers import CustomModelSerializer


class UsersInitSerializer(CustomModelSerializer):
    role_key = serializers.SerializerMethodField()
    dept_key = serializers.SerializerMethodField()

    def get_dept_key(self, obj):
        return obj.dept.key if obj.dept else None

    def get_role_key(self, obj):
        return [role.key for role in obj.role.all()] if obj.role.all() else []

    def save(self, **kwargs):
        instance = super().save(**kwargs)
        role_key = self.initial_data.get("role_key", [])
        role_ids = Role.objects.filter(key__in=role_key).values_list("id", flat=True)
        instance.role.set(role_ids)
        dept_key = self.initial_data.get("dept_key", None)
        dept_obj = Dept.objects.filter(key=dept_key).first()
        instance.dept = dept_obj
        instance.save()
        return instance

    class Meta:
        model = Users
        fields = [
            "username",
            "email",
            "mobile",
            "avatar",
            "name",
            "gender",
            "user_type",
            "dept",
            "first_name",
            "last_name",
            "is_staff",
            "is_active",
            "creator",
            "dept_belong_id",
            "password",
            "last_login",
            "is_superuser",
            "role_key",
            "dept_key",
        ]
        read_only_fields = ["id"]
        extra_kwargs = {
            "creator": {"write_only": True},
            "dept_belong_id": {"write_only": True},
        }


class RoleInitSerializer(CustomModelSerializer):
    class Meta:
        model = Role
        fields = ["name", "key", "sort", "status", "creator", "dept_belong_id"]
        read_only_fields = ["id"]
        extra_kwargs = {
            "creator": {"write_only": True},
            "dept_belong_id": {"write_only": True},
        }


class DeptInitSerializer(CustomModelSerializer):
    children = serializers.SerializerMethodField()

    def get_children(self, obj: Dept):
        instance = Dept.objects.filter(parent_id=obj.id)
        if instance:
            return DeptInitSerializer(instance=instance, many=True).data
        return []

    def save(self, **kwargs):
        instance = super().save(**kwargs)
        children = self.initial_data.get("children")
        if children:
            for dept_data in children:
                dept_data["parent"] = instance.id
                filter_data = {
                    "name": dept_data["name"],
                    "parent": dept_data["parent"],
                    "key": dept_data["key"],
                }
                instance_obj = Dept.objects.filter(**filter_data).first()
                if instance_obj and not self.initial_data.get("reset"):
                    continue
                serializer = DeptInitSerializer(instance_obj, data=dept_data, request=self.request)
                serializer.is_valid(raise_exception=True)
                serializer.save()
        return instance

    class Meta:
        model = Dept
        fields = [
            "name",
            "sort",
            "owner",
            "phone",
            "email",
            "status",
            "parent",
            "creator",
            "dept_belong_id",
            "children",
            "key",
        ]
        extra_kwargs = {
            "creator": {"write_only": True},
            "dept_belong_id": {"write_only": True},
        }
        read_only_fields = ["id", "children"]


class SystemConfigInitSerializer(CustomModelSerializer):
    children = serializers.SerializerMethodField()

    def get_children(self, obj: SystemConfig):
        instance = SystemConfig.objects.filter(parent_id=obj.id)
        if instance:
            return SystemConfigInitSerializer(instance=instance, many=True).data
        return []

    def save(self, **kwargs):
        instance = super().save(**kwargs)
        children = self.initial_data.get("children")
        if children:
            for data in children:
                data["parent"] = instance.id
                filter_data = {"key": data["key"], "parent": data["parent"]}
                instance_obj = SystemConfig.objects.filter(**filter_data).first()
                if instance_obj and not self.initial_data.get("reset"):
                    continue
                serializer = SystemConfigInitSerializer(instance_obj, data=data, request=self.request)
                serializer.is_valid(raise_exception=True)
                serializer.save()
        return instance

    class Meta:
        model = SystemConfig
        fields = [
            "parent",
            "title",
            "key",
            "value",
            "sort",
            "status",
            "data_options",
            "form_item_type",
            "rule",
            "placeholder",
            "setting",
            "creator",
            "dept_belong_id",
            "children",
        ]
        read_only_fields = ["id"]
        extra_kwargs = {
            "creator": {"write_only": True},
            "dept_belong_id": {"write_only": True},
        }
