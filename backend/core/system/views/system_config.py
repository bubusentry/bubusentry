# -*- coding: utf-8 -*-

"""
@author: 猿小天
@contact: QQ:1638245306
@Created on: 2022/1/21 003 0:30
@Remark: 系统配置
"""
import django_filters
from django.db import IntegrityError, transaction
from django.db.models import Q
from django_filters.rest_framework import BooleanFilter
from rest_framework import serializers
from rest_framework.views import APIView

from application import dispatch
from apps.common.secrets import (
    encrypt_system_config_value,
    mask_system_config_value,
)
from apps.workspace.permissions import IsPlatformSuperuser
from core.system.models import SystemConfig
from core.utils.filters import CoreModelFilterBankend
from core.utils.json_response import DetailResponse, SuccessResponse, ErrorResponse
from core.utils.models import get_all_models_objects
from core.utils.serializers import CustomModelSerializer
from core.utils.validator import CustomValidationError
from core.utils.viewset import CustomModelViewSet


class _StrictBooleanField(serializers.Field):
    """Accepts only native Python bool (or omitted/None -> False); rejects string 'false'/'true'."""

    def to_internal_value(self, data):
        if data is None:
            return False
        if isinstance(data, bool):
            return data
        raise serializers.ValidationError("必须为布尔值 (true/false)")

    def to_representation(self, value):
        return bool(value)


class _SensitiveSystemConfigMixin(serializers.Serializer):
    """
    Shared secret lifecycle guard for all SystemConfig serializers (AGENTS.md Rule 8):
      - Encrypts scalar and structured (array/dict) sensitive config values with `enc::` prefix.
      - Rejects unsupported non-string values for scalar sensitive keys.
      - Preserves existing ciphertext when edits submit blank or masked (`****`) placeholders.
      - Supports explicit clearing via `clear_value=True` / `clear_secret=True` (strict bool).
      - Always masks sensitive values on read (list, grouped children, retrieve, mutation response).
    """

    clear_value = _StrictBooleanField(write_only=True, required=False, default=False)
    clear_secret = _StrictBooleanField(write_only=True, required=False, default=False)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        clear_flag = bool(attrs.pop("clear_value", False) or attrs.pop("clear_secret", False))
        effective_key = attrs.get("key") if "key" in attrs else getattr(self.instance, "key", None)
        effective_parent = attrs.get("parent") if "parent" in attrs else getattr(self.instance, "parent_id", None)
        effective_parent_id = effective_parent.pk if hasattr(effective_parent, "pk") else effective_parent
        effective_form_type = (
            attrs.get("form_item_type")
            if "form_item_type" in attrs
            else getattr(self.instance, "form_item_type", None)
        )
        # Single authoritative root-level key uniqueness check across create, update, PATCH, and move (R4)
        if not self.context.get("defer_root_key_check") and effective_parent_id is None and effective_key:
            qs = SystemConfig.objects.filter(key=effective_key, parent__isnull=True)
            if self.instance is not None and self.instance.pk is not None:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise serializers.ValidationError({"key": "已存在相同变量名"})
        existing_val = getattr(self.instance, "value", None) if self.instance is not None else None

        should_process = clear_flag or ("value" in attrs) or (self.instance is not None and existing_val not in (None, ""))
        if should_process:
            incoming_val = attrs.get("value") if "value" in attrs else existing_val
            try:
                attrs["value"] = encrypt_system_config_value(
                    effective_key,
                    effective_parent,
                    incoming_val,
                    existing_val,
                    form_item_type=effective_form_type,
                    clear=clear_flag,
                )
            except ValueError as exc:
                raise serializers.ValidationError({"value": str(exc)})
        return attrs

    def to_representation(self, instance):
        data = super().to_representation(instance)
        masked_val, is_sensitive, has_value = mask_system_config_value(
            getattr(instance, "key", None),
            getattr(instance, "parent_id", None),
            getattr(instance, "value", None),
            form_item_type=getattr(instance, "form_item_type", None),
        )
        data["value"] = masked_val
        data["is_sensitive"] = is_sensitive
        data["has_value"] = has_value
        return data


class SystemConfigCreateSerializer(_SensitiveSystemConfigMixin, CustomModelSerializer):
    """
    系统配置-新增/更新统一序列化器（根级唯一键校验收敛于 _SensitiveSystemConfigMixin）
    """
    form_item_type_label = serializers.CharField(source='get_form_item_type_display', read_only=True)

    class Meta:
        model = SystemConfig
        fields = "__all__"
        read_only_fields = ["id", "root_key"]


class SystemConfigSerializer(_SensitiveSystemConfigMixin, CustomModelSerializer):
    """
    系统配置-序列化器
    """
    form_item_type_label = serializers.CharField(source='get_form_item_type_display', read_only=True)

    class Meta:
        model = SystemConfig
        fields = "__all__"
        read_only_fields = ["id", "root_key"]


class SystemConfigChinldernSerializer(_SensitiveSystemConfigMixin, CustomModelSerializer):
    """
    系统配置子级-序列化器
    """
    children = serializers.SerializerMethodField()
    form_item_type_label = serializers.CharField(source='get_form_item_type_display', read_only=True)

    def get_children(self, instance):
        queryset = SystemConfig.objects.filter(parent=instance)
        serializer = SystemConfigSerializer(queryset, many=True)
        return serializer.data

    class Meta:
        model = SystemConfig
        fields = "__all__"
        read_only_fields = ["id", "root_key"]


class SystemConfigListSerializer(CustomModelSerializer):
    """
    系统配置下模块的保存-序列化器
    """

    def update(self, instance, validated_data):
        instance_mapping = {obj.id: obj for obj in instance}
        data_mapping = {item['id']: item for item in validated_data}
        for obj_id, data in data_mapping.items():
            instance_obj = instance_mapping.get(obj_id, None)
            if instance_obj is None:
                return SystemConfig.objects.create(**data)
            else:
                return instance_obj.objects.update(**data)

    class Meta:
        model = SystemConfig
        fields = "__all__"
        read_only_fields = ["id", "root_key"]


class SystemConfigSaveSerializer(serializers.Serializer):
    class Meta:
        read_only_fields = ["id"]
        list_serializer_class = SystemConfigListSerializer


class SystemConfigFilter(django_filters.rest_framework.FilterSet):
    """
    过滤器
    """
    parent__isnull = BooleanFilter(field_name='parent', lookup_expr="isnull")

    class Meta:
        model = SystemConfig
        fields = ['id', 'parent', 'status', 'parent__isnull']


class SystemConfigViewSet(CustomModelViewSet):
    """
    系统配置接口（仅平台超级管理员可读写；B1）
    """
    queryset = SystemConfig.objects.order_by('sort', 'create_datetime')
    serializer_class = SystemConfigChinldernSerializer
    create_serializer_class = SystemConfigCreateSerializer
    update_serializer_class = SystemConfigCreateSerializer
    retrieve_serializer_class = SystemConfigChinldernSerializer
    permission_classes = [IsPlatformSuperuser]
    extra_filter_class = [CoreModelFilterBankend]
    # filter_fields = ['id','parent']
    filter_class = SystemConfigFilter

    @staticmethod
    def _validate_final_root_keys(validated_pairs, *, lock: bool = False) -> str | None:
        """
        Validate final post-batch root-level key uniqueness across all existing root
        configs and every create/update/move in `validated_pairs` (R4).
        """
        qs = SystemConfig.objects.filter(parent__isnull=True)
        if lock:
            qs = qs.select_for_update()
        final_root_keys = {obj_id: key for obj_id, key in qs.values_list("id", "key")}
        new_root_keys: list[str] = []
        for instance_obj, serializer in validated_pairs:
            vdata = serializer.validated_data
            if "parent" in vdata:
                eff_parent = vdata["parent"]
                eff_parent_id = eff_parent.pk if hasattr(eff_parent, "pk") else eff_parent
            else:
                eff_parent_id = instance_obj.parent_id if instance_obj is not None else None
            eff_key = vdata.get("key", instance_obj.key if instance_obj is not None else None)
            if instance_obj is not None and instance_obj.pk is not None:
                if eff_parent_id is None:
                    final_root_keys[instance_obj.pk] = eff_key
                else:
                    final_root_keys.pop(instance_obj.pk, None)
            elif eff_parent_id is None:
                new_root_keys.append(eff_key)
        seen: set[str] = set()
        for k in list(final_root_keys.values()) + new_root_keys:
            if not k:
                continue
            if k in seen:
                return f"保存失败：存在重复的根级配置变量名「{k}」"
            seen.add(k)
        return None

    def create(self, request, *args, **kwargs):
        """
        Unified create for both single object and array payloads (R4):
        Pre-validates every item + final root-key set BEFORE DB writes, then commits
        atomically under root-row lock so duplicates leave DB and cache untouched.
        """
        is_many = isinstance(request.data, list)
        items = request.data if is_many else [request.data]
        validated_pairs = []
        ctx = {**self.get_serializer_context(), "defer_root_key_check": True}
        for item in items:
            if not isinstance(item, dict):
                return ErrorResponse(msg="配置项格式错误", code=400, status=400)
            serializer = SystemConfigCreateSerializer(data=item, request=request, context=ctx)
            serializer.is_valid(raise_exception=True)
            validated_pairs.append((None, serializer))

        dup_err = self._validate_final_root_keys(validated_pairs, lock=False)
        if dup_err:
            return ErrorResponse(msg=dup_err, code=400, status=400)

        try:
            with transaction.atomic():
                locked_err = self._validate_final_root_keys(validated_pairs, lock=True)
                if locked_err:
                    raise serializers.ValidationError({"key": locked_err})
                for _inst, serializer in validated_pairs:
                    self.perform_create(serializer)
        except IntegrityError:
            return ErrorResponse(msg="保存失败：存在重复的配置变量名或唯一键冲突", code=400, status=400)

        out_data = [s.data for _inst, s in validated_pairs] if is_many else validated_pairs[0][1].data
        return DetailResponse(data=out_data, msg="新增成功")

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        instance = self.get_object()
        ctx = {**self.get_serializer_context(), "defer_root_key_check": True}
        serializer = SystemConfigCreateSerializer(
            instance, data=request.data, request=request, partial=partial, context=ctx
        )
        serializer.is_valid(raise_exception=True)
        dup_err = self._validate_final_root_keys([(instance, serializer)], lock=False)
        if dup_err:
            return ErrorResponse(msg=dup_err, code=400, status=400)
        try:
            with transaction.atomic():
                locked_err = self._validate_final_root_keys([(instance, serializer)], lock=True)
                if locked_err:
                    raise serializers.ValidationError({"key": locked_err})
                self.perform_update(serializer)
        except IntegrityError:
            return ErrorResponse(msg="保存失败：存在重复的配置变量名或唯一键冲突", code=400, status=400)
        return DetailResponse(data=serializer.data, msg="更新成功")

    def save_content(self, request):
        body = request.data
        if not isinstance(body, list):
            return ErrorResponse(msg="批量保存参数必须为列表", code=400, status=400)

        # 1. Pre-validate every item BEFORE mutating DB or cache (AGENTS.md Rule 10)
        validated_pairs = []
        for item in body:
            if not isinstance(item, dict):
                return ErrorResponse(msg="配置项格式错误", code=400, status=400)
            obj_id = item.get("id")
            instance_obj = None
            if obj_id not in (None, ""):
                try:
                    instance_obj = SystemConfig.objects.filter(id=int(obj_id)).first()
                except (TypeError, ValueError):
                    return ErrorResponse(msg=f"无效的配置 ID: {obj_id}", code=400, status=400)
            ctx = {"defer_root_key_check": True}
            if instance_obj is None:
                serializer = SystemConfigCreateSerializer(data=item, context=ctx)
            else:
                serializer = SystemConfigCreateSerializer(instance_obj, data=item, partial=True, context=ctx)
            serializer.is_valid(raise_exception=True)
            validated_pairs.append((instance_obj, serializer))

        # 2. Pre-validate final post-batch root key set BEFORE opening write transaction
        dup_err = self._validate_final_root_keys(validated_pairs, lock=False)
        if dup_err:
            return ErrorResponse(msg=dup_err, code=400, status=400)

        # 3. Commit all items atomically with row lock; cache refreshes ONLY after outermost commit
        try:
            with transaction.atomic():
                locked_err = self._validate_final_root_keys(validated_pairs, lock=True)
                if locked_err:
                    raise CustomValidationError(locked_err)
                for _instance_obj, serializer in validated_pairs:
                    serializer.save()
        except IntegrityError:
            return ErrorResponse(msg="保存失败：存在重复的配置变量名或唯一键冲突", code=400, status=400)
        return DetailResponse(msg="保存成功")

    def get_association_table(self, request):
        """
        获取所有的model及字段信息
        """
        res = [ele.get('table') for ele in get_all_models_objects().values()]
        return DetailResponse(msg="获取成功", data=res)

    def get_table_data(self, request, pk):
        """
        动态获取关联表的数据
        """
        instance = SystemConfig.objects.filter(id=pk).first()
        if instance is None:
            return ErrorResponse(msg="查询出错了~")
        setting = instance.setting
        if setting is None:
            return ErrorResponse(msg="查询出错了~")
        table = setting.get('table')  # 获取model名
        model = get_all_models_objects(table).get("object", {})
        # 自己判断一下不存在
        queryset = model.objects.values()
        body = request.query_params
        search_value = body.get('search', None)
        if search_value:
            search_fields = setting.get('searchField')
            filters = Q()
            filters.connector = 'OR'
            for item in search_fields:
                filed = '{0}__icontains'.format(item.get('field'))
                filters.children.append((filed, search_value))
            queryset = model.objects.filter(filters).values()
        page = self.paginate_queryset(queryset)
        if page is not None:
            return self.get_paginated_response(queryset)
        return SuccessResponse(msg="获取成功", data=queryset, total=len(queryset))

    def get_relation_info(self, request):
        """
        查询关联的模板信息
        """
        body = request.query_params
        var_name = body.get('varName', None)
        table = body.get('table', None)
        instance = SystemConfig.objects.filter(key=var_name, setting__table=table).first()
        if instance is None:
            return ErrorResponse(msg="未获取到关联信息")
        relation_id = body.get('relationIds', None)
        relationIds = []
        if relation_id is None:
            return ErrorResponse(msg="未获取到关联信息")
        if instance.form_item_type in [13]:
            relationIds = [relation_id]
        elif instance.form_item_type in [14]:
            relationIds = relation_id.split(',')
        queryset = SystemConfig.objects.filter(value__in=relationIds).first()
        if queryset is None:
            return ErrorResponse(msg="未获取到关联信息")
        serializer = SystemConfigChinldernSerializer(queryset.parent)
        return DetailResponse(msg="查询成功", data=serializer.data)


class InitSettingsViewSet(APIView):
    """
    获取公开初始化配置（严格白名单，严禁返回默认密码、密钥或后端专用配置）
    """
    authentication_classes = []
    permission_classes = []

    PUBLIC_INIT_SETTINGS_ALLOWLIST = frozenset({
        "base.web_title",
        "base.web_favicon",
        "base.captcha_state",
        "login.site_title",
        "login.site_name",
        "login.site_logo",
        "login.login_background",
        "login.copyright",
        "login.keep_record",
        "login.help_url",
        "login.privacy_url",
        "login.clause_url",
    })

    def filter_system_config_values(self, data: dict):
        """
        过滤系统初始化配置
        :param data:
        :return:
        """
        if not self.request.query_params.get('key', ''):
            return data
        new_data = {}
        for key in self.request.query_params.get('key', '').split('|'):
            if key:
                new_data.update(**dict(filter(lambda x: x[0].startswith(key), data.items())))
        return new_data

    def get(self, request):
        data = dispatch.get_system_config()
        if not data:
            dispatch.refresh_system_config()
            data = dispatch.get_system_config()
        # 仅返回显式白名单内且非后端专用（status!=False）的公开展示配置
        backend_config = {
            f"{ele.get('parent__key')}.{ele.get('key')}"
            for ele in SystemConfig.objects.filter(status=False, parent_id__isnull=False).values(
                'parent__key', 'key'
            )
        }
        data = {
            k: v
            for k, v in data.items()
            if k in self.PUBLIC_INIT_SETTINGS_ALLOWLIST and k not in backend_config
        }
        if "base.captcha_state" in data:
            from core.system.views.login import parse_bool_config_value

            data["base.captcha_state"] = parse_bool_config_value(data["base.captcha_state"])
        data = self.filter_system_config_values(data=data)
        return DetailResponse(data=data)
