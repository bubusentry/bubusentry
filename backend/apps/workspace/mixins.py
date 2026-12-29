"""Reusable DRF pagination & workspace-scoping mixins for BubuSentry domain APIs."""
import logging

from django.shortcuts import get_object_or_404
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import filters
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.pagination import PageNumberPagination

from .models import Workspace, WorkspaceRole
from .permissions import (
    IsWorkspaceAdmin,
    get_accessible_workspace_ids,
    has_workspace_role,
    is_effective_superuser,
    resolve_workspace_id,
)


logger = logging.getLogger(__name__)


class BubuPagination(PageNumberPagination):
    """Standard commercial REST pagination (decoupled from core CustomPagination)."""

    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 200


class WorkspaceScopedMixin:
    """
    Enforces strict Workspace data isolation on all BubuSentry business ViewSets.

    - Bypasses bubusentry CustomDjangoFilterBackend & CustomPagination.
    - Scopes every queryset to either the explicitly requested workspace
      (after verifying membership) or the set of workspaces the user belongs to.
    - Binds `workspace` automatically on creation.
    """

    pagination_class = BubuPagination
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    permission_classes = [IsWorkspaceAdmin]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.ADMIN
    workspace_lookup_field = "workspace_id"

    def get_active_workspace_id(self) -> int | None:
        return resolve_workspace_id(self.request, self)

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        workspace_id = self.get_active_workspace_id()

        if workspace_id is not None:
            if not has_workspace_role(user, workspace_id, self.workspace_read_role):
                return qs.none()
            return qs.filter(**{self.workspace_lookup_field: workspace_id})

        if is_effective_superuser(user):
            return qs

        ws_ids = get_accessible_workspace_ids(user, self.workspace_read_role)
        return qs.filter(**{f"{self.workspace_lookup_field}__in": ws_ids})

    def get_validated_write_workspace_id(self) -> int:
        workspace_id = self.get_active_workspace_id()
        if workspace_id is None:
            raise ValidationError(
                {"workspace": "必须通过 URL、X-Workspace-Id 请求头或请求体指定 workspace_id。"}
            )
        if not Workspace.objects.filter(id=workspace_id).exists():
            raise ValidationError({"workspace": f"协作空间 {workspace_id} 不存在。"})
        if not has_workspace_role(self.request.user, workspace_id, self.workspace_write_role):
            raise PermissionDenied("当前用户在该协作空间没有写入权限。")
        return workspace_id

    def get_create_save_kwargs(self, serializer, workspace_id: int) -> dict:
        """Hook for subclasses to pass extra kwargs (e.g. `created_by`) without bypassing workspace validation."""
        return {"workspace_id": workspace_id}

    def perform_create(self, serializer):
        workspace_id = self.get_validated_write_workspace_id()
        serializer.save(**self.get_create_save_kwargs(serializer, workspace_id))


class NestedWorkspaceScopedMixin:
    """
    Lightweight workspace isolation & write-role enforcement mixin for child ViewSets
    nested under a workspace-owned parent resource (e.g. `EnrichmentSource`, `OnCallSchedule`, `ServiceCalendar`).
    """

    pagination_class = BubuPagination
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    permission_classes = [IsWorkspaceAdmin]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.ADMIN
    parent_model = None
    parent_url_kwarg: str = ""
    parent_field_name: str = ""
    nested_permission_denied_message: str | None = None

    def get_parent(self):
        return get_object_or_404(self.parent_model, pk=self.kwargs[self.parent_url_kwarg])

    def get_nested_base_queryset(self):
        return super().get_queryset()

    def get_queryset(self):
        parent = self.get_parent()
        qs = self.get_nested_base_queryset()
        if not has_workspace_role(self.request.user, parent.workspace_id, self.workspace_read_role):
            return qs.none()
        return qs.filter(**{self.parent_field_name: parent})

    def check_parent_write_permission(self, parent) -> None:
        if not has_workspace_role(self.request.user, parent.workspace_id, self.workspace_write_role):
            if self.nested_permission_denied_message:
                self.permission_denied(self.request, message=self.nested_permission_denied_message)
            self.permission_denied(self.request)

    def get_nested_create_kwargs(self, parent) -> dict:
        return {self.parent_field_name: parent}

    def perform_create(self, serializer):
        parent = self.get_parent()
        self.check_parent_write_permission(parent)
        return serializer.save(**self.get_nested_create_kwargs(parent))

    def perform_update(self, serializer):
        parent = getattr(serializer.instance, self.parent_field_name)
        self.check_parent_write_permission(parent)
        return serializer.save()

    def perform_destroy(self, instance):
        parent = getattr(instance, self.parent_field_name)
        self.check_parent_write_permission(parent)
        instance.delete()


def resolve_serializer_workspace_id(serializer) -> int | None:
    """Resolve active workspace_id for a DRF serializer (from instance, explicit context, or request)."""
    inst = getattr(serializer, "instance", None)
    if inst is not None and getattr(inst, "workspace_id", None) is not None:
        return int(inst.workspace_id)
    ctx = getattr(serializer, "context", None) or {}
    if ctx.get("workspace_id") is not None:
        try:
            return int(ctx["workspace_id"])
        except (TypeError, ValueError):
            logger.debug("Ignoring non-integer serializer workspace_id=%r", ctx.get("workspace_id"))
    req = ctx.get("request")
    if req is not None:
        return resolve_workspace_id(req, ctx.get("view"))
    return None


def validate_workspace_fk_fields(serializer, attrs: dict, field_labels: dict[str, str]) -> None:
    """Ensure every workspace-owned FK in `attrs` belongs to the serializer's active workspace (fail-closed)."""
    ws_id = resolve_serializer_workspace_id(serializer)
    if ws_id is None:
        raise ValidationError({"workspace": "缺少协作空间上下文，无法校验关联对象归属。"})
    errors: dict[str, str] = {}
    for field_name, label in field_labels.items():
        obj = attrs.get(field_name)
        if obj is not None:
            obj_ws_id = getattr(obj, "workspace_id", None)
            if obj_ws_id is not None and int(obj_ws_id) != int(ws_id):
                errors[field_name] = f"所选{label}不属于当前协作空间。"
    if errors:
        raise ValidationError(errors)


def validate_workspace_id_list_fields(
    serializer,
    attrs: dict,
    field_specs: dict[str, tuple[type, str]],
) -> None:
    """Ensure every JSONField list of workspace-owned object IDs belongs to the active workspace (AGENTS Rule 7, fail-closed)."""
    ws_id = resolve_serializer_workspace_id(serializer)
    if ws_id is None:
        raise ValidationError({"workspace": "缺少协作空间上下文，无法校验关联对象列表归属。"})
    errors: dict[str, str] = {}
    for field_name, (model_cls, label) in field_specs.items():
        if field_name not in attrs:
            continue
        raw_ids = attrs.get(field_name) or []
        if not isinstance(raw_ids, list):
            errors[field_name] = f"{label}必须是 ID 列表。"
            continue
        parsed_ids: set[int] = set()
        for item in raw_ids:
            try:
                parsed_ids.add(int(item))
            except (TypeError, ValueError):
                errors[field_name] = f"{label}包含无效 ID：{item}。"
                break
        if field_name in errors or not parsed_ids:
            continue
        owned_ids = set(
            model_cls.objects.filter(workspace_id=ws_id, id__in=parsed_ids).values_list("id", flat=True)
        )
        foreign_or_missing = sorted(parsed_ids - owned_ids)
        if foreign_or_missing:
            errors[field_name] = f"所选{label}包含不存在或不属于当前协作空间的项：{foreign_or_missing}。"
    if errors:
        raise ValidationError(errors)
