"""Saved Filter Views CRUD API for Alerts & Incidents workbenches (S20-03)."""
from __future__ import annotations

from datetime import timezone as dt_timezone
from typing import Any

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import permissions, serializers, status, viewsets
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response

from apps.workspace.models import (
    SavedFilterView,
    SavedViewPageType,
    SavedViewScope,
    Workspace,
    WorkspaceRole,
)
from apps.workspace.permissions import WorkspaceRolePermission, has_workspace_role, resolve_workspace_id

VALID_ALERT_SEVERITIES = {"P0", "P1", "P2", "P3", "P4"}
VALID_ALERT_STATUSES = {"firing", "resolved"}
VALID_ALERT_HANDLING = {"unhandled", "processing", "observing", "closed"}
VALID_ALERT_TIME_FIELDS = {"last_fired_at", "first_fired_at"}
VALID_INCIDENT_SCOPES = {"mine", "my_teams", "unclaimed", "all"}
VALID_INCIDENT_STATUSES = {"triggered", "acknowledged", "resolved"}


def _clean_str(val: Any, *, max_len: int = 200) -> str:
    return str(val or "").strip()[:max_len]


def _clean_str_list(val: Any, *, allowed: set[str] | None = None, max_items: int = 30, max_len: int = 128) -> list[str]:
    if not isinstance(val, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in val[:max_items]:
        s = _clean_str(item, max_len=max_len)
        if not s:
            continue
        if allowed is not None and s not in allowed:
            continue
        if s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _clean_pos_int_list(val: Any, *, max_items: int = 50) -> list[int]:
    if not isinstance(val, list):
        return []
    out: list[int] = []
    seen: set[int] = set()
    for item in val[:max_items]:
        if isinstance(item, bool):
            continue
        if isinstance(item, int) and 1 <= item <= 2147483647:
            iv = item
        elif isinstance(item, str) and item.isdigit() and 1 <= int(item) <= 2147483647:
            iv = int(item)
        else:
            continue
        if iv not in seen:
            seen.add(iv)
            out.append(iv)
    return out


def _clean_optional_pos_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool) or val == "":
        return None
    if isinstance(val, int) and 1 <= val <= 2147483647:
        return val
    if isinstance(val, str) and val.isdigit() and 1 <= int(val) <= 2147483647:
        return int(val)
    return None


def _parse_iso_dt_utc(raw_val: str):
    """Parse an ISO-8601 datetime string safely to UTC-aware datetime; return None on invalid calendar/format."""
    try:
        dt = parse_datetime(raw_val)
    except (TypeError, ValueError):
        return None
    if dt is None:
        return None
    if timezone.is_naive(dt):
        return timezone.make_aware(dt, dt_timezone.utc)
    return dt.astimezone(dt_timezone.utc)


def sanitize_saved_view_filters(page_type: str, raw: Any) -> dict[str, Any]:
    """Whitelist-sanitize `filters_json` per `page_type` so views never persist arbitrary blobs."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValidationError({"filters_json": ["筛选条件必须是 JSON 对象。"]})

    if page_type == SavedViewPageType.ALERTS:
        clean: dict[str, Any] = {}
        search = _clean_str(raw.get("search"), max_len=200)
        if search:
            clean["search"] = search
        host = _clean_str(raw.get("host"), max_len=128)
        if host:
            clean["host"] = host
        sevs = _clean_str_list(raw.get("severities"), allowed=VALID_ALERT_SEVERITIES)
        if sevs:
            clean["severities"] = sevs
        statuses = _clean_str_list(raw.get("statuses"), allowed=VALID_ALERT_STATUSES)
        if statuses:
            clean["statuses"] = statuses
        handling = _clean_str_list(raw.get("handling_statuses"), allowed=VALID_ALERT_HANDLING)
        if handling:
            clean["handling_statuses"] = handling
        integ_ids = _clean_pos_int_list(raw.get("integration_ids"))
        if integ_ids:
            clean["integration_ids"] = integ_ids
        labels = [lb for lb in _clean_str_list(raw.get("labels"), max_items=20, max_len=192) if ":" in lb]
        if labels:
            clean["labels"] = labels
        for bkey in ("show_silenced", "only_flapping", "show_closed", "only_mine"):
            if isinstance(raw.get(bkey), bool) and raw.get(bkey):
                clean[bkey] = True
        tf = _clean_str(raw.get("time_field"), max_len=32)
        if tf in VALID_ALERT_TIME_FIELDS and tf != "last_fired_at":
            clean["time_field"] = tf
        raw_start = _clean_str(raw.get("starts_from"), max_len=64)
        raw_end = _clean_str(raw.get("ends_at"), max_len=64)
        if raw_start or raw_end:
            if not (raw_start and raw_end):
                raise ValidationError({"filters_json": ["时间范围必须同时包含有效的 starts_from 与 ends_at。"]})
            dt_start = _parse_iso_dt_utc(raw_start)
            dt_end = _parse_iso_dt_utc(raw_end)
            if dt_start is None or dt_end is None or dt_start > dt_end:
                raise ValidationError({"filters_json": ["时间范围格式无效或开始时间晚于结束时间。"]})
            clean["starts_from"] = raw_start
            clean["ends_at"] = raw_end
        return clean

    if page_type == SavedViewPageType.INCIDENTS:
        clean = {}
        sc = _clean_str(raw.get("scope"), max_len=24)
        if sc in VALID_INCIDENT_SCOPES:
            clean["scope"] = sc
        search = _clean_str(raw.get("search"), max_len=200)
        if search:
            clean["search"] = search
        if "status" in raw:
            st = _clean_str(raw.get("status"), max_len=32)
            if st == "" or st.lower() == "all":
                clean["status"] = "all"
            else:
                st_parts = [p.strip() for p in st.split(",") if p.strip() in VALID_INCIDENT_STATUSES]
                if st_parts:
                    clean["status"] = ",".join(dict.fromkeys(st_parts))
        sev = _clean_str(raw.get("severity"), max_len=16)
        if sev in VALID_ALERT_SEVERITIES:
            clean["severity"] = sev
        team_id = _clean_optional_pos_int(raw.get("team"))
        if team_id is not None:
            clean["team"] = team_id
        assignee_id = _clean_optional_pos_int(raw.get("assignee"))
        if assignee_id is not None:
            clean["assignee"] = assignee_id
        if isinstance(raw.get("only_warroom"), bool) and raw.get("only_warroom"):
            clean["only_warroom"] = True
        return clean

    raise ValidationError({"page_type": ["不支持的页面类型。"]})


class SavedFilterViewSerializer(serializers.ModelSerializer):
    owner_name = serializers.SerializerMethodField()
    can_edit = serializers.SerializerMethodField()

    class Meta:
        model = SavedFilterView
        fields = (
            "id",
            "workspace",
            "page_type",
            "scope",
            "owner",
            "owner_name",
            "name",
            "filters_json",
            "is_pinned",
            "can_edit",
            "created_at",
            "updated_at",
        )
        read_only_fields = ("id", "workspace", "owner", "owner_name", "can_edit", "created_at", "updated_at")

    def get_owner_name(self, obj: SavedFilterView) -> str:
        if not obj.owner:
            return ""
        return (getattr(obj.owner, "name", "") or "").strip() or obj.owner.username

    def get_can_edit(self, obj: SavedFilterView) -> bool:
        request = self.context.get("request")
        user = getattr(request, "user", None)
        if not user or not getattr(user, "is_authenticated", False):
            return False
        is_api_key = getattr(user, "_bubusentry_api_key", None) is not None
        if obj.scope == SavedViewScope.WORKSPACE:
            admin_cache = self.context.setdefault("_ws_admin_cache", {})
            cache_key = (getattr(user, "id", None), obj.workspace_id, is_api_key)
            if cache_key not in admin_cache:
                admin_cache[cache_key] = has_workspace_role(user, obj.workspace_id, WorkspaceRole.ADMIN)
            return admin_cache[cache_key]
        if is_api_key:
            return False
        return obj.owner_id == getattr(user, "id", None)

    def validate_name(self, value: str) -> str:
        clean = (value or "").strip()
        if not clean:
            raise serializers.ValidationError("视图名称不能为空。")
        return clean

    def validate(self, attrs):
        instance = self.instance
        page_type = attrs.get("page_type", getattr(instance, "page_type", None))
        if instance is not None and "page_type" in attrs and attrs["page_type"] != instance.page_type:
            raise serializers.ValidationError({"page_type": ["不支持修改已保存视图的所属页面类型。"]})
        if "filters_json" in attrs:
            attrs["filters_json"] = sanitize_saved_view_filters(page_type, attrs["filters_json"])
        elif instance is None:
            attrs["filters_json"] = {}
        return attrs


class SavedFilterViewSet(viewsets.ModelViewSet):
    """
    Workspace-scoped Saved Filter Views API (`/api/v1/workspaces/saved-views/`):
      - Personal views (`scope="personal"`): any authenticated workspace member (`VIEWER+`) CRUD own views only.
      - Workspace shared views (`scope="workspace"`): `VIEWER+` read, `ADMIN+` CRUD.
      - Strict `workspace_id` isolation & zero cross-user personal view visibility.
    """

    serializer_class = SavedFilterViewSerializer
    permission_classes = [permissions.IsAuthenticated, WorkspaceRolePermission]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.VIEWER
    api_key_read_scopes = ("config:read",)
    api_key_write_scopes = ("config:write",)
    pagination_class = None

    def _get_workspace(self) -> Workspace:
        ws_id = resolve_workspace_id(self.request, self)
        if not ws_id:
            raise ValidationError({"workspace_id": ["缺少 workspace_id 参数或请求头。"]})
        ws = Workspace.objects.filter(pk=ws_id).first()
        if ws is None:
            raise ValidationError({"workspace_id": ["目标协作空间不存在。"]})
        return ws

    def _is_api_key_caller(self) -> bool:
        return getattr(self.request.user, "_bubusentry_api_key", None) is not None

    def _assert_scope_write_permission(self, ws_id: int, scope: str, *, instance: SavedFilterView | None = None) -> None:
        if scope == SavedViewScope.WORKSPACE:
            if not has_workspace_role(self.request.user, ws_id, WorkspaceRole.ADMIN):
                raise PermissionDenied("创建或管理空间共享视图需要空间管理员（ADMIN）及以上权限。")
            return
        if self._is_api_key_caller():
            raise PermissionDenied("Workspace API Key 不支持创建或修改个人视图，请使用空间共享视图。")
        if instance is not None and instance.scope == SavedViewScope.PERSONAL and instance.owner_id != self.request.user.id:
            raise PermissionDenied("无权修改其他成员的个人视图。")

    def get_queryset(self):
        ws_id = resolve_workspace_id(self.request, self)
        if not ws_id:
            return SavedFilterView.objects.none()
        qs = SavedFilterView.objects.select_related("owner").filter(workspace_id=ws_id)
        if self._is_api_key_caller():
            qs = qs.filter(scope=SavedViewScope.WORKSPACE)
        else:
            qs = qs.filter(
                Q(scope=SavedViewScope.WORKSPACE)
                | Q(scope=SavedViewScope.PERSONAL, owner_id=self.request.user.id)
            )
        raw_page = str(self.request.query_params.get("page_type") or "").strip().lower()
        if raw_page:
            if raw_page not in (SavedViewPageType.ALERTS, SavedViewPageType.INCIDENTS):
                raise ValidationError({"page_type": [f"不支持的页面类型：{raw_page}"]})
            qs = qs.filter(page_type=raw_page)
        return qs.order_by("-is_pinned", "scope", "name", "id")

    @extend_schema(
        summary="列出当前空间可见的已保存筛选视图（空间共享 + 本人私有）",
        parameters=[
            OpenApiParameter(name="page_type", type=str, required=False, description="alerts 或 incidents"),
        ],
    )
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    def perform_create(self, serializer):
        ws = self._get_workspace()
        scope = serializer.validated_data.get("scope", SavedViewScope.PERSONAL)
        self._assert_scope_write_permission(ws.id, scope)
        owner = None if self._is_api_key_caller() else self.request.user
        scope_owner_key = "workspace" if scope == SavedViewScope.WORKSPACE else str(self.request.user.id)
        page_type = serializer.validated_data.get("page_type")
        name = serializer.validated_data.get("name")
        if SavedFilterView.objects.filter(
            workspace=ws,
            page_type=page_type,
            scope=scope,
            scope_owner_key=scope_owner_key,
            name=name,
        ).exists():
            raise ValidationError({"name": ["同可见范围下已存在同名视图，请更换名称。"]})
        try:
            with transaction.atomic():
                serializer.save(
                    workspace=ws,
                    owner=owner,
                    scope_owner_key=scope_owner_key,
                )
        except IntegrityError:
            raise ValidationError({"name": ["同可见范围下已存在同名视图，请更换名称。"]})

    def perform_update(self, serializer):
        instance: SavedFilterView = serializer.instance
        ws_id = instance.workspace_id
        new_scope = serializer.validated_data.get("scope", instance.scope)
        # Check permission on BOTH current scope and target scope (prevents VIEWER/MEMBER modifying or promoting workspace views)
        self._assert_scope_write_permission(ws_id, instance.scope, instance=instance)
        if new_scope != instance.scope:
            self._assert_scope_write_permission(ws_id, new_scope, instance=instance)

        save_kwargs: dict[str, Any] = {}
        if new_scope == SavedViewScope.WORKSPACE:
            target_owner_key = "workspace"
            save_kwargs["scope_owner_key"] = target_owner_key
        else:
            target_owner_key = str(self.request.user.id)
            save_kwargs["owner"] = self.request.user
            save_kwargs["scope_owner_key"] = target_owner_key

        target_name = serializer.validated_data.get("name", instance.name)
        if (
            SavedFilterView.objects.filter(
                workspace_id=ws_id,
                page_type=instance.page_type,
                scope=new_scope,
                scope_owner_key=target_owner_key,
                name=target_name,
            )
            .exclude(pk=instance.pk)
            .exists()
        ):
            raise ValidationError({"name": ["同可见范围下已存在同名视图，请更换名称。"]})

        try:
            with transaction.atomic():
                serializer.save(**save_kwargs)
        except IntegrityError:
            raise ValidationError({"name": ["同可见范围下已存在同名视图，请更换名称。"]})

    def perform_destroy(self, instance: SavedFilterView):
        self._assert_scope_write_permission(instance.workspace_id, instance.scope, instance=instance)
        instance.delete()
