import hashlib
import logging

from django.contrib.auth.hashers import make_password, check_password
from django_restql.fields import DynamicSerializerMethodField
from rest_framework import serializers
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from django.db import connection, transaction
from django.db.models import Q
from application import dispatch
from apps.workspace.org_resolver import expand_dept_ids
from apps.workspace.permissions import IsAuthenticatedHuman, IsPlatformSuperuser, is_effective_superuser
from core.system.models import Users, Role, Dept
from core.system.views.role import RoleSerializer
from core.utils.filters import CoreModelFilterBankend
from core.utils.json_response import ErrorResponse, DetailResponse, SuccessResponse
from core.utils.serializers import CustomModelSerializer
from core.utils.validator import CustomUniqueValidator
from core.utils.viewset import CustomModelViewSet

logger = logging.getLogger(__name__)


def recursion(instance, parent, result):
    new_instance = getattr(instance, parent, None)
    res = []
    data = getattr(instance, result, None)
    if data:
        res.append(data)
    if new_instance:
        array = recursion(new_instance, parent, result)
        res += array
    return res


class UserSerializer(CustomModelSerializer):
    """
    用户管理-序列化器
    """
    dept_name = serializers.CharField(source='dept.name', read_only=True)
    role_info = DynamicSerializerMethodField()
    dept_name_all = serializers.SerializerMethodField()
    im_bindings = serializers.SerializerMethodField()

    class Meta:
        model = Users
        read_only_fields = ["id"]
        exclude = ["password"]
        extra_kwargs = {
            "post": {"required": False},
            "mobile": {"required": False},
        }

    def get_dept_name_all(self, instance):
        dept_id = getattr(instance, "dept_id", None)
        if not dept_id:
            return ""
        parent = getattr(self, "parent", None)
        if isinstance(parent, serializers.ListSerializer):
            dept_map = getattr(parent, "_dept_tree_cache", None)
            if dept_map is None:
                dept_map = {
                    did: (pid, dname)
                    for did, pid, dname in Dept.objects.values_list("id", "parent_id", "name")
                }
                setattr(parent, "_dept_tree_cache", dept_map)
            parts: list[str] = []
            seen: set[int] = set()
            curr = dept_id
            while curr and curr not in seen and curr in dept_map:
                seen.add(curr)
                pid, dname = dept_map[curr]
                if dname:
                    parts.append(dname)
                curr = pid
            parts.reverse()
            return "/".join(parts)
        dept_name_all = recursion(instance.dept, "parent", "name")
        dept_name_all.reverse()
        return "/".join(dept_name_all)

    def get_im_bindings(self, instance):
        data = {
            "wecom_userid": "",
            "feishu_userid": "",
            "dingtalk_userid": "",
            "external_identities": {},
            "sources": [],
        }
        try:
            from apps.notifications.models import LEGACY_IDENTITY_COLUMN_MAP, get_user_external_identities_map

            prefetched_profile = getattr(instance, "notification_profile", None) if hasattr(instance, "_state") else None
            ident_map = get_user_external_identities_map(instance, profile=prefetched_profile)
            data["external_identities"] = ident_map
            for prov, col in LEGACY_IDENTITY_COLUMN_MAP.items():
                data[col] = ident_map.get(prov, "")
        except Exception:
            logger.debug("Failed to serialize external identities for user=%s", getattr(instance, "id", None), exc_info=True)
        try:
            prefetched = getattr(instance, "_prefetched_objects_cache", None) or {}
            if "external_identities" in prefetched:
                mappings = prefetched["external_identities"]
            else:
                from apps.identity.models import ExternalUserMapping

                mappings = ExternalUserMapping.objects.select_related("provider").filter(user_id=instance.id)
            data["sources"] = [
                {
                    "provider_id": m.provider_id,
                    "provider_name": m.provider.name,
                    "plugin_type": m.provider.plugin_type,
                    "external_user_id": m.external_user_id,
                    "is_departed": m.is_departed,
                }
                for m in mappings
            ]
        except Exception:
            logger.debug("Failed to serialize external identity mappings for user=%s", getattr(instance, "id", None), exc_info=True)
        return data

    def get_role_info(self, instance, parsed_query):
        roles = instance.role.all()
        # You can do what ever you want in here
        # `parsed_query` param is passed to BookSerializer to allow further querying
        serializer = RoleSerializer(
            roles,
            many=True,
            parsed_query=parsed_query
        )
        return serializer.data


def _hash_password_md5(raw_password: str) -> str:
    md5_password = hashlib.md5(str(raw_password).encode("utf-8")).hexdigest()
    return make_password(md5_password)


def _resolve_hashed_default_password() -> str:
    default_password = dispatch.get_system_config_values("base.default_password")
    if not default_password:
        raise serializers.ValidationError(
            {"password": "请填写初始密码，或先在「系统配置 -> 基础配置」设置默认密码"}
        )
    return _hash_password_md5(str(default_password))


class UserCreateSerializer(CustomModelSerializer):
    """
    用户新增-序列化器
    """

    username = serializers.CharField(
        max_length=50,
        validators=[
            CustomUniqueValidator(queryset=Users.objects.all(), message="账号必须唯一")
        ],
    )
    password = serializers.CharField(
        required=False,
        allow_blank=True,
        write_only=True,
    )

    def validate_password(self, value):
        """
        对密码进行验证（留空时由 validate 使用服务端默认密码）
        """
        raw = str(value or "").strip()
        if not raw:
            return ""
        return _hash_password_md5(raw)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        req_user = getattr(self, "request", None) and getattr(self.request, "user", None)
        if not is_effective_superuser(req_user):
            attrs.pop("is_superuser", None)
            attrs.pop("is_staff", None)
        if not attrs.get("password"):
            attrs["password"] = _resolve_hashed_default_password()
        return attrs

    def save(self, **kwargs):
        data = super().save(**kwargs)
        data.dept_belong_id = data.dept_id
        data.save()
        if "post" in self.initial_data:
            data.post.set(self.initial_data.get("post") or [])
        return data

    class Meta:
        model = Users
        fields = "__all__"
        read_only_fields = ["id"]
        extra_kwargs = {
            "post": {"required": False},
            "mobile": {"required": False},
        }


class UserUpdateSerializer(CustomModelSerializer):
    """
    用户修改-序列化器
    """

    username = serializers.CharField(
        max_length=50,
        validators=[
            CustomUniqueValidator(queryset=Users.objects.all(), message="账号必须唯一")
        ],
    )

    def validate_is_active(self, value):
        """
        更改激活状态
        """
        return value

    def validate(self, attrs):
        attrs = super().validate(attrs)
        req_user = getattr(self, "request", None) and getattr(self.request, "user", None)
        if not is_effective_superuser(req_user):
            attrs.pop("is_superuser", None)
            attrs.pop("is_staff", None)
        if attrs.get("is_active"):
            attrs["login_error_count"] = 0
        # Guard against legacy clients modifying `dept_belong_id` while leaving `dept` unchanged
        raw_belong = self.initial_data.get("dept_belong_id")
        if (
            self.instance is not None
            and raw_belong not in (None, "")
            and str(raw_belong).isdigit()
        ):
            belong_id = int(raw_belong)
            incoming_dept = attrs.get("dept", self.instance.dept)
            incoming_dept_id = incoming_dept.id if incoming_dept else None
            if incoming_dept_id == self.instance.dept_id and belong_id != self.instance.dept_id:
                belong_dept = Dept.objects.filter(pk=belong_id).first()
                if belong_dept is not None:
                    attrs["dept"] = belong_dept
        if self.instance is not None:
            final_su = bool(attrs.get("is_superuser", self.instance.is_superuser))
            final_active = bool(attrs.get("is_active", self.instance.is_active))
            ensure_active_superusers_preserved(
                updates={self.instance.pk: (final_su, final_active)},
                lock=False,
            )
        return attrs

    def save(self, **kwargs):
        data = super().save(**kwargs)
        data.dept_belong_id = data.dept_id
        data.save()
        if "post" in self.initial_data:
            data.post.set(self.initial_data.get("post") or [])
        return data

    class Meta:
        model = Users
        read_only_fields = ["id"]
        exclude = ["password"]
        extra_kwargs = {
            "post": {"required": False, "read_only": True},
            "mobile": {"required": False},
        }


class UserInfoUpdateSerializer(CustomModelSerializer):
    """
    用户修改-序列化器
    """
    mobile = serializers.CharField(
        max_length=50,
        validators=[
            CustomUniqueValidator(queryset=Users.objects.all(), message="手机号必须唯一")
        ],
        required=False,
        allow_blank=True,
        allow_null=True,
    )

    def update(self, instance, validated_data):
        return super().update(instance, validated_data)

    class Meta:
        model = Users
        fields = ['email', 'mobile', 'avatar', 'name', 'gender']
        extra_kwargs = {
            "post": {"required": False, "read_only": True},
            "mobile": {"required": False},
        }


class ExportUserProfileSerializer(CustomModelSerializer):
    """
    用户导出 序列化器
    """

    last_login = serializers.DateTimeField(
        format="%Y-%m-%d %H:%M:%S", required=False, read_only=True
    )
    is_active = serializers.SerializerMethodField(read_only=True)
    dept_name = serializers.CharField(source="dept.name", default="")
    dept_owner = serializers.CharField(source="dept.owner", default="")
    gender = serializers.CharField(source="get_gender_display", read_only=True)

    def get_is_active(self, instance):
        return "启用" if instance.is_active else "停用"

    class Meta:
        model = Users
        fields = (
            "username",
            "name",
            "email",
            "mobile",
            "gender",
            "is_active",
            "last_login",
            "dept_name",
            "dept_owner",
        )


class UserProfileImportSerializer(CustomModelSerializer):
    password = serializers.CharField(write_only=True, required=False, allow_blank=True)

    def validate_password(self, value):
        raw = str(value or "").strip()
        if not raw:
            return ""
        return _hash_password_md5(raw)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        is_update = self.instance is not None and self.instance.pk is not None
        if not attrs.get("password"):
            if is_update:
                # Updating an existing user without an explicit password MUST preserve their existing password
                attrs.pop("password", None)
            else:
                # Creating a new user without an explicit password uses server-controlled default_password policy
                attrs["password"] = _resolve_hashed_default_password()
        return attrs

    class Meta:
        model = Users
        exclude = (
            "post",
            "user_permissions",
            "groups",
            "is_superuser",
            "date_joined",
        )


LAST_ACTIVE_SUPERUSER_MSG = "系统至少需要保留一名启用中的超级管理员"


def ensure_active_superusers_preserved(
    *,
    updates: dict[int, tuple[bool, bool]] | None = None,
    delete_pks: list[int] | set[int] | None = None,
    new_active_superusers: int = 0,
    lock: bool = True,
) -> None:
    """
    Single authoritative invariant for platform superuser survival (B1 / R1):
    Computes the post-mutation active superuser set across single update, delete,
    batch delete, and Excel batch import. Uses `select_for_update()` inside an active
    transaction when `lock=True` to prevent concurrent last-superuser deactivation.
    """
    qs = Users.objects.filter(is_superuser=True, is_active=True)
    if lock and connection.in_atomic_block:
        qs = qs.select_for_update()
    active_su_ids = set(qs.values_list("pk", flat=True))
    if not active_su_ids:
        # Preserve legacy behavior if DB has not created any superuser yet
        return
    remaining = set(active_su_ids)
    for pk in delete_pks or ():
        remaining.discard(int(pk))
    for pk, (final_su, final_active) in (updates or {}).items():
        if final_su and final_active:
            remaining.add(int(pk))
        else:
            remaining.discard(int(pk))
    if len(remaining) + max(0, int(new_active_superusers)) < 1:
        raise serializers.ValidationError(LAST_ACTIVE_SUPERUSER_MSG)


class UserViewSet(CustomModelViewSet):
    """
    用户接口
    list:查询
    create:新增
    update:修改
    retrieve:单例
    destroy:删除
    """

    queryset = Users.objects.all()
    serializer_class = UserSerializer
    create_serializer_class = UserCreateSerializer
    update_serializer_class = UserUpdateSerializer
    permission_classes = [IsPlatformSuperuser]
    extra_filter_class = [CoreModelFilterBankend]
    filter_fields = ["name", "username", "gender", "is_active", "dept", "user_type", "is_superuser"]
    search_fields = ["username", "name", "dept__name", "role__name"]

    def get_queryset(self):
        queryset = (
            super()
            .get_queryset()
            .select_related("dept", "notification_profile", "creator")
            .prefetch_related(
                "role",
                "role__creator",
                "post",
                "groups",
                "user_permissions",
                "external_identity_bindings",
                "external_identities__provider",
            )
        )
        user = getattr(self.request, "user", None)
        if is_effective_superuser(user):
            return queryset
        return queryset.exclude(is_superuser=True)

    @staticmethod
    def _would_remove_last_active_superuser(target_pks: list[int]) -> bool:
        try:
            ensure_active_superusers_preserved(delete_pks=target_pks, lock=False)
            return False
        except serializers.ValidationError:
            return True

    def validate_import_batch(self, validated_items, request=None):
        """
        Pre-save atomic batch guard for Excel import (R1):
        Evaluates net final superuser status across ALL rows in the workbook
        before any row is persisted, rolling back on conflict.
        """
        updates: dict[int, tuple[bool, bool]] = {}
        for instance, serializer in validated_items:
            if instance is None or instance.pk is None:
                continue
            vdata = serializer.validated_data
            final_su = bool(vdata.get("is_superuser", instance.is_superuser))
            final_active = bool(vdata.get("is_active", instance.is_active))
            updates[instance.pk] = (final_su, final_active)
        if updates:
            ensure_active_superusers_preserved(updates=updates, lock=True)

    def update(self, request, *args, **kwargs):
        with transaction.atomic():
            instance = self.get_object()
            data = request.data if isinstance(request.data, dict) else {}
            final_su = bool(data.get("is_superuser", instance.is_superuser))
            final_active = bool(data.get("is_active", instance.is_active))
            try:
                ensure_active_superusers_preserved(
                    updates={instance.pk: (final_su, final_active)},
                    lock=True,
                )
            except serializers.ValidationError:
                return ErrorResponse(msg=LAST_ACTIVE_SUPERUSER_MSG, code=400, status=400)
            return super().update(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        with transaction.atomic():
            instance = self.get_object()
            if instance.pk == request.user.pk:
                return ErrorResponse(msg="不能删除当前登录账号", code=400, status=400)
            try:
                ensure_active_superusers_preserved(delete_pks=[instance.pk], lock=True)
            except serializers.ValidationError:
                return ErrorResponse(msg=LAST_ACTIVE_SUPERUSER_MSG, code=400, status=400)
            return super().destroy(request, *args, **kwargs)

    @action(methods=["DELETE"], detail=False, permission_classes=[IsPlatformSuperuser])
    def multiple_delete(self, request, *args, **kwargs):
        with transaction.atomic():
            keys = request.data.get("keys") if isinstance(request.data, dict) else None
            if isinstance(keys, list):
                clean_ids = [int(k) for k in keys if str(k).isdigit()]
                if request.user.pk in clean_ids:
                    return ErrorResponse(msg="不能删除当前登录账号", code=400, status=400)
                try:
                    ensure_active_superusers_preserved(delete_pks=clean_ids, lock=True)
                except serializers.ValidationError:
                    return ErrorResponse(msg=LAST_ACTIVE_SUPERUSER_MSG, code=400, status=400)
            return super().multiple_delete(request, *args, **kwargs)
    # 导出
    export_field_label = {
        "username": "用户账号",
        "name": "用户名称",
        "email": "用户邮箱",
        "mobile": "手机号码",
        "gender": "用户性别",
        "is_active": "帐号状态",
        "last_login": "最后登录时间",
        "dept_name": "部门名称",
        "dept_owner": "部门负责人",
    }
    export_serializer_class = ExportUserProfileSerializer
    # 导入
    import_serializer_class = UserProfileImportSerializer
    import_field_dict = {
        "username": "登录账号",
        "name": "用户名称",
        "email": "用户邮箱",
        "mobile": "手机号码",
        "gender": {
            "title": "用户性别",
            "choices": {
                "data": {"未知": 0, "男": 1, "女": 2},
            }
        },
        "is_active": {
            "title": "帐号状态",
            "choices": {
                "data": {"启用": True, "禁用": False},
            }
        },
        "dept": {"title": "部门", "choices": {"queryset": Dept.objects.filter(status=True), "values_name": "name"}},
        "role": {"title": "角色", "choices": {"queryset": Role.objects.filter(status=True), "values_name": "name"}},
    }

    @action(methods=["GET"], detail=False, permission_classes=[IsAuthenticatedHuman])
    def user_info(self, request):
        """获取当前用户信息"""
        user = request.user
        result = {
            "id": user.id,
            "username": user.username,
            "name": user.name,
            "mobile": user.mobile,
            "user_type": user.user_type,
            "gender": user.gender,
            "email": user.email,
            "avatar": user.avatar,
            "dept": user.dept_id,
            "is_superuser": is_effective_superuser(user),
            "role": user.role.values_list('id', flat=True),
            "pwd_change_count":user.pwd_change_count
        }
        if hasattr(connection, 'tenant'):
            result['tenant_id'] = connection.tenant and connection.tenant.id
            result['tenant_name'] = connection.tenant and connection.tenant.name
        dept = getattr(user, 'dept', None)
        if dept:
            result['dept_info'] = {
                'dept_id': dept.id,
                'dept_name': dept.name
            }
        else:
            result['dept_info'] = {
                'dept_id': None,
                'dept_name': "暂无部门"
            }
        role = getattr(user, 'role', None)
        if role:
            result['role_info'] = role.values('id', 'name', 'key')
        return DetailResponse(data=result, msg="获取成功")

    @action(methods=["PUT"], detail=False, permission_classes=[IsAuthenticatedHuman])
    def update_user_info(self, request):
        """修改当前用户信息"""
        serializer = UserInfoUpdateSerializer(request.user, data=request.data, request=request)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return DetailResponse(data=None, msg="修改成功")

    @action(methods=["POST"], detail=False, permission_classes=[IsAuthenticatedHuman])
    def upload_avatar(self, request):
        """受限的本人头像上传（E2：仅限登录人类用户更新本人头像，严格校验类型与大小，不依赖通用 FileList）"""
        import os
        import uuid
        from django.conf import settings as dj_settings

        uploaded = request.FILES.get("file") if hasattr(request, "FILES") else None
        if not uploaded:
            return ErrorResponse(msg="请上传头像图片文件", code=400, status=400)
        max_bytes = 2 * 1024 * 1024
        if getattr(uploaded, "size", 0) > max_bytes:
            return ErrorResponse(msg="头像图片大小不能超过 2MB", code=400, status=400)
        ext = os.path.splitext(str(getattr(uploaded, "name", "") or ""))[1].lower()
        allowed_exts = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
        content_type = str(getattr(uploaded, "content_type", "") or "").lower()
        if ext not in allowed_exts or (content_type and not content_type.startswith("image/")):
            return ErrorResponse(msg="仅支持 PNG/JPG/JPEG/WEBP/GIF 图片格式", code=400, status=400)

        avatar_dir = os.path.join(dj_settings.MEDIA_ROOT, "avatars")
        os.makedirs(avatar_dir, exist_ok=True)
        filename = f"u{request.user.pk}_{uuid.uuid4().hex[:12]}{ext}"
        dest_path = os.path.join(avatar_dir, filename)
        with open(dest_path, "wb") as fp:
            for chunk in uploaded.chunks():
                fp.write(chunk)

        rel_url = f"media/avatars/{filename}"
        request.user.avatar = rel_url
        request.user.save(update_fields=["avatar"])
        return DetailResponse(data={"url": rel_url}, msg="头像上传成功")

    @action(methods=["PUT"], detail=False, permission_classes=[IsAuthenticatedHuman])
    def change_password(self, request, *args, **kwargs):
        """密码修改"""
        data = request.data
        old_pwd = data.get("oldPassword")
        new_pwd = data.get("newPassword")
        new_pwd2 = data.get("newPassword2")
        if old_pwd is None or new_pwd is None or new_pwd2 is None:
            return ErrorResponse(msg="参数不能为空")
        if new_pwd != new_pwd2:
            return ErrorResponse(msg="两次密码不匹配")
        verify_password = check_password(old_pwd, request.user.password)
        if not verify_password:
            old_pwd_md5 = hashlib.md5(old_pwd.encode(encoding='UTF-8')).hexdigest()
            verify_password = check_password(str(old_pwd_md5), request.user.password)
            # 创建用户时、自定义密码无法修改问题
            if not verify_password:
                old_pwd_md5 = hashlib.md5(old_pwd_md5.encode(encoding='UTF-8')).hexdigest()
                verify_password = check_password(str(old_pwd_md5), request.user.password)
        if verify_password:
            # request.user.password = make_password(hashlib.md5(new_pwd.encode(encoding='UTF-8')).hexdigest())
            request.user.password = make_password(hashlib.md5(new_pwd.encode(encoding='UTF-8')).hexdigest())
            request.user.pwd_change_count += 1
            request.user.save()
            return DetailResponse(data=None, msg="修改成功")
        else:
            return ErrorResponse(msg="旧密码不正确")

    @action(methods=["post"], detail=False, permission_classes=[IsAuthenticatedHuman])
    def login_change_password(self, request, *args, **kwargs):
        """初次登录进行密码修改"""
        data = request.data
        new_pwd = data.get("password")
        new_pwd2 = data.get("password_regain")
        if new_pwd != new_pwd2:
            return ErrorResponse(msg="两次密码不匹配")
        else:
            request.user.password = make_password(new_pwd)
            request.user.pwd_change_count += 1
            request.user.save()
            return DetailResponse(data=None, msg="修改成功")

    @action(methods=["PUT"], detail=True, permission_classes=[IsPlatformSuperuser])
    def reset_to_default_password(self, request, pk):
        """恢复默认密码（仅重置密码与错误计数，不擅自重新启用已停用账号；D1/B1）"""
        if not is_effective_superuser(self.request.user):
            return ErrorResponse(msg="只允许平台超级管理员对其进行密码重置", code=403, status=403)
        instance = Users.objects.filter(id=pk).first()
        if instance:
            default_password = dispatch.get_system_config_values("base.default_password")
            if not default_password:
                return ErrorResponse(msg="系统尚未配置默认密码（base.default_password），请先前往「系统配置 -> 基础配置」设置")
            instance.password = _hash_password_md5(str(default_password))
            instance.login_error_count = 0
            instance.save(update_fields=['password', 'login_error_count'])
            return DetailResponse(data=None, msg="密码已重置为系统默认密码（登录错误计数已清零，账号启停状态保持不变）")
        else:
            return ErrorResponse(msg="未获取到用户", code=404, status=404)

    @action(methods=["PUT"], detail=True, permission_classes=[IsPlatformSuperuser])
    def reset_password(self, request, pk):
        """密码重置（仅重置密码与错误计数，不擅自重新启用已停用账号）"""
        if not is_effective_superuser(self.request.user):
            return ErrorResponse(msg="只允许平台超级管理员对其进行密码重置", code=403, status=403)
        instance = Users.objects.filter(id=pk).first()
        data = request.data
        new_pwd = data.get("newPassword")
        new_pwd2 = data.get("newPassword2")
        if instance:
            if new_pwd != new_pwd2:
                return ErrorResponse(msg="两次密码不匹配")
            else:
                instance.password = make_password(new_pwd)
                instance.login_error_count = 0
                instance.save(update_fields=['password', 'login_error_count'])
                return DetailResponse(data=None, msg="密码修改成功（登录错误计数已清零，账号启停状态保持不变）")
        else:
            return ErrorResponse(msg="未获取到用户", code=404, status=404)

    @action(methods=["POST"], detail=True, url_path="im-binding", permission_classes=[IsPlatformSuperuser])
    def im_binding(self, request, pk=None):
        """Platform superuser-only override for user's IM notification identities (B1)."""
        if not is_effective_superuser(request.user):
            return ErrorResponse(msg="仅平台超级管理员可覆盖用户 IM 身份映射", code=403, status=403)
        instance = Users.objects.filter(id=pk).first()
        if not instance:
            return ErrorResponse(msg="未获取到用户", code=404, status=404)

        from apps.notifications.models import (
            ExternalIdentityConflictError,
            LEGACY_COLUMN_TO_PROVIDER,
            normalize_identity_provider,
            sync_user_external_identities,
        )

        payload = request.data if isinstance(request.data, dict) else {}
        updates: dict[str, str] = {}
        raw_ext = payload.get("external_identities")
        if raw_ext is not None:
            if not isinstance(raw_ext, dict):
                return ErrorResponse(msg="external_identities 必须是键值对字典", code=400, status=400)
            for raw_k, raw_v in raw_ext.items():
                prov = normalize_identity_provider(str(raw_k or ""))
                if prov:
                    updates[prov] = str(raw_v or "").strip()[:128]

        for col, prov in LEGACY_COLUMN_TO_PROVIDER.items():
            if col in payload:
                clean_val = str(payload.get(col) or "").strip()[:128]
                if prov in updates and updates[prov] and clean_val and updates[prov] != clean_val:
                    return ErrorResponse(
                        msg=f"字段 {col} 与 external_identities.{prov} 的值不一致",
                        code=400,
                        status=400,
                    )
                updates[prov] = clean_val

        try:
            profile = sync_user_external_identities(instance, updates=updates)
        except ExternalIdentityConflictError as exc:
            return ErrorResponse(msg=str(exc), data=exc.errors, code=400, status=400)

        return DetailResponse(
            data={
                "wecom_userid": profile.wecom_userid,
                "feishu_userid": profile.feishu_userid,
                "dingtalk_userid": profile.dingtalk_userid,
                "external_identities": dict(profile.external_identities or {}),
            },
            msg="用户 IM 身份映射已更新",
        )

    def list(self, request, *args, **kwargs):
        dept_id = request.query_params.get('dept')
        show_all = request.query_params.get('show_all')
        if not dept_id:
            dept_id = ''
        if not show_all:
            show_all = 0
        if int(show_all) and dept_id != '':
            all_did = expand_dept_ids([dept_id], include_children=True, active_only=False)
            searchs = [
                Q(**{f+'__icontains':i})
                for f in self.search_fields
            ] if (i:=request.query_params.get('search')) else []
            q_obj = []
            if searchs:
                q = searchs[0]
                for i in searchs[1:]:
                    q |= i
                q_obj.append(Q(q))
            queryset = self.get_queryset().filter(*q_obj, dept_id__in=all_did)
        else:
            queryset = self.filter_queryset(self.get_queryset())
        # print(queryset.values('id','name','dept__id'))
        page = self.paginate_queryset(queryset)
        if page is not None:
            serializer = self.get_serializer(page, many=True, request=request)
            # print(serializer.data)
            return self.get_paginated_response(serializer.data)
        serializer = self.get_serializer(queryset, many=True, request=request)

        return SuccessResponse(data=serializer.data, msg="获取成功")
