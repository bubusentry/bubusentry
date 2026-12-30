from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import filters, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from .commands import (
    WorkspaceCommandError,
    add_org_subject_members,
    batch_import_workspace_members,
    can_manage_workspace_owner_role,
    get_workspace_im_collab_policy,
    remove_org_subject_member,
    update_workspace_alert_policy,
    update_workspace_im_collab_policy,
    update_workspace_rbac_grants,
)
from .grants import (
    enrich_rbac_grants,
    get_workspace_rbac_grants,
    resolve_user_workspace_roles_map,
    resolve_workspace_effective_user_ids,
)
from .mixins import BubuPagination
from .models import Team, TeamMember, Workspace, WorkspaceMember, WorkspaceRole
from .org_resolver import build_org_directory, serialize_org_subject_members
from .permissions import (
    IsPlatformSuperuser,
    IsWorkspaceAdmin,
    get_accessible_workspace_ids,
    has_workspace_role,
    is_effective_superuser,
    resolve_workspace_id,
)
from .policy import get_workspace_alert_policy, resolve_user_alert_capabilities
from .serializers import (
    TeamMemberSerializer,
    TeamSerializer,
    UserBriefSerializer,
    UserCandidateSerializer,
    WorkspaceMemberSerializer,
    WorkspaceSerializer,
)

User = get_user_model()


class WorkspaceViewSet(viewsets.ModelViewSet):
    """CRUD for Workspaces + current user's effective permissions."""

    serializer_class = WorkspaceSerializer
    pagination_class = BubuPagination
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ("status",)
    search_fields = ("name", "slug", "description")
    ordering_fields = ("created_at", "name")

    def get_permissions(self):
        if self.action == "create":
            return [IsPlatformSuperuser()]
        if self.action in (
            "list",
            "my_permissions",
            "available_users",
            "org_directory",
            "org_directory_members",
            "alert_policy",
            "im_collab_policy",
            "rbac_grants",
        ):
            return [permissions.IsAuthenticated()]
        return [IsWorkspaceAdmin()]

    def get_queryset(self):
        qs = Workspace.objects.annotate(
            member_count=Count("members", distinct=True),
            team_count=Count("teams", distinct=True),
        ).order_by("id")
        user = self.request.user
        ak = getattr(user, "_bubusentry_api_key", None)
        if ak is not None:
            return qs.filter(id=ak.workspace_id)
        if is_effective_superuser(user):
            return qs
        ws_ids = get_accessible_workspace_ids(user, WorkspaceRole.VIEWER)
        return qs.filter(id__in=ws_ids)

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        user = self.request.user
        if user.is_authenticated and not is_effective_superuser(user):
            roles_map = resolve_user_workspace_roles_map(user)
            ctx["user_role_map"] = {ws_id: info["role_code"] for ws_id, info in roles_map.items()}
        return ctx

    @transaction.atomic
    def perform_create(self, serializer):
        if getattr(self.request.user, "_bubusentry_api_key", None) is not None:
            self.permission_denied(self.request, message="协作空间 API Key 不支持创建新的协作空间。")
        workspace = serializer.save()
        WorkspaceMember.objects.get_or_create(
            workspace=workspace,
            user=self.request.user,
            defaults={"role_code": WorkspaceRole.OWNER},
        )

    @action(detail=False, methods=["get"], url_path="my-permissions")
    def my_permissions(self, request):
        """Return all workspaces (direct + RBAC auto-grants), roles, capabilities, and teams."""
        user = request.user
        roles_map = resolve_user_workspace_roles_map(user)
        if is_effective_superuser(user):
            ws_qs = Workspace.objects.all().order_by("id")
        else:
            ws_qs = Workspace.objects.filter(id__in=roles_map.keys()).order_by("id")

        workspaces_data = []
        for ws in ws_qs:
            info = roles_map.get(ws.id) or {"role_code": WorkspaceRole.OWNER, "source": "superuser"}
            role_code = info["role_code"]
            workspaces_data.append(
                {
                    "workspace_id": ws.id,
                    "name": ws.name,
                    "slug": ws.slug,
                    "status": ws.status,
                    "role_code": role_code,
                    "grant_source": info.get("source", "direct"),
                    "capabilities": resolve_user_alert_capabilities(user, ws, role_code),
                }
            )

        team_memberships = TeamMember.objects.select_related("team").filter(user=user)
        teams_data = [
            {
                "team_id": tm.team_id,
                "workspace_id": tm.team.workspace_id,
                "name": tm.team.name,
                "is_leader": tm.is_leader,
            }
            for tm in team_memberships
        ]

        return Response(
            {
                "user": {
                    "id": user.id,
                    "username": user.username,
                    "name": getattr(user, "name", user.username),
                    "is_superuser": is_effective_superuser(user),
                },
                "workspaces": workspaces_data,
                "teams": teams_data,
            }
        )

    @staticmethod
    def _workspace_effective_member_user_ids(workspace_id: int) -> set[int]:
        """Delegate to single authoritative reverse grant resolver in `grants.py`."""
        return resolve_workspace_effective_user_ids(workspace_id)

    @action(detail=False, methods=["get"], url_path="available-users")
    def available_users(self, request):
        """
        Scoped user candidate selector (B2):
          - Platform superuser: full active user directory with contacts.
          - Workspace ADMIN/OWNER (explicit authorized workspace_id): org invite candidates with minimal non-sensitive fields.
          - Workspace MEMBER/VIEWER (explicit authorized workspace_id): only members of that workspace with minimal fields.
          - Missing/unauthorized workspace_id or API Key: 403 Forbidden (never widens visibility).
        """
        if getattr(request.user, "_bubusentry_api_key", None) is not None:
            return Response({"detail": "协作空间 API Key 不支持查询全局用户目录。"}, status=status.HTTP_403_FORBIDDEN)

        is_super = is_effective_superuser(request.user)
        ws_id = resolve_workspace_id(request, self)
        search = (request.query_params.get("search") or "").strip()

        qs = User.objects.select_related("dept").prefetch_related("role").filter(is_active=True).order_by("id")
        if is_super:
            serializer_cls = UserBriefSerializer
        else:
            if not ws_id or not has_workspace_role(request.user, ws_id, WorkspaceRole.VIEWER):
                return Response(
                    {"detail": "仅平台超级管理员或具备目标协作空间权限的成员可查询候选人员。"},
                    status=status.HTTP_403_FORBIDDEN,
                )
            serializer_cls = UserCandidateSerializer
            if not has_workspace_role(request.user, ws_id, WorkspaceRole.ADMIN):
                allowed_ids = self._workspace_effective_member_user_ids(ws_id)
                qs = qs.filter(id__in=allowed_ids)

        if search:
            if is_super:
                qs = qs.filter(
                    Q(username__icontains=search) | Q(name__icontains=search) | Q(email__icontains=search)
                )
            else:
                qs = qs.filter(Q(username__icontains=search) | Q(name__icontains=search))
        return Response({"results": serializer_cls(qs[:100], many=True).data})

    @action(detail=False, methods=["get"], url_path="org-directory")
    def org_directory(self, request):
        """
        Scoped RBAC + Workspace organization directory (B2):
          - Platform superuser: full directory (optionally filtered to workspace_id) with contacts.
          - Workspace ADMIN/OWNER (explicit authorized workspace_id): active depts/roles/teams & invite users without contacts.
          - Workspace MEMBER/VIEWER (explicit authorized workspace_id): active depts/roles/teams & ONLY that workspace's members without contacts.
          - Missing/unauthorized workspace_id or API Key: 403 Forbidden.
        """
        if getattr(request.user, "_bubusentry_api_key", None) is not None:
            return Response({"detail": "协作空间 API Key 不支持访问组织目录。"}, status=status.HTTP_403_FORBIDDEN)

        is_super = is_effective_superuser(request.user)
        ws_id = resolve_workspace_id(request, self)
        if is_super:
            return Response(build_org_directory(workspace_id=ws_id, include_contacts=True))

        if not ws_id or not has_workspace_role(request.user, ws_id, WorkspaceRole.VIEWER):
            return Response(
                {"detail": "仅平台超级管理员或具备目标协作空间权限的成员可查看组织目录。"},
                status=status.HTTP_403_FORBIDDEN,
            )

        if has_workspace_role(request.user, ws_id, WorkspaceRole.ADMIN):
            return Response(build_org_directory(workspace_id=ws_id, include_contacts=False))

        allowed_ids = self._workspace_effective_member_user_ids(ws_id)
        return Response(
            build_org_directory(workspace_id=ws_id, include_contacts=False, allowed_user_ids=allowed_ids)
        )

    @action(detail=False, methods=["get", "post", "delete"], url_path="org-directory/members")
    def org_directory_members(self, request):
        """
        View (platform superuser or authorized workspace ADMIN+) or modify (platform superuser only)
        members of a Dept or Role (B1/B2).
        """
        if getattr(request.user, "_bubusentry_api_key", None) is not None:
            return Response({"detail": "协作空间 API Key 不支持访问组织成员目录。"}, status=status.HTTP_403_FORBIDDEN)

        data = request.data if isinstance(request.data, dict) else {}
        subject_type = str(
            request.query_params.get("subject_type") or data.get("subject_type") or ""
        ).strip().lower()
        raw_sid = request.query_params.get("subject_id") or data.get("subject_id")
        if subject_type not in ("dept", "role") or not raw_sid or not str(raw_sid).isdigit():
            return Response(
                {"detail": "必须指定合法的 subject_type (dept/role) 与 subject_id。"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        subject_id = int(raw_sid)
        is_caller_super = is_effective_superuser(request.user)

        if request.method.lower() == "get":
            if not is_caller_super:
                ws_id = resolve_workspace_id(request, self)
                if not ws_id or not has_workspace_role(request.user, ws_id, WorkspaceRole.ADMIN):
                    return Response(
                        {"detail": "仅平台超级管理员或目标协作空间管理员可查看组织成员明细。"},
                        status=status.HTTP_403_FORBIDDEN,
                    )
            subject_name, rows = serialize_org_subject_members(
                subject_type, subject_id, include_contacts=is_caller_super
            )
            return Response(
                {
                    "subject_type": subject_type,
                    "subject_id": subject_id,
                    "subject_name": subject_name,
                    "can_manage": is_caller_super,
                    "members": rows,
                }
            )

        try:
            if request.method.lower() == "post":
                raw_uids = data.get("user_ids")
                if raw_uids is None and data.get("user_id") is not None:
                    raw_uids = [data.get("user_id")]
                result = add_org_subject_members(
                    subject_type=subject_type,
                    subject_id=subject_id,
                    raw_user_ids=raw_uids,
                    actor=request.user,
                )
                return Response(result)

            raw_uid = request.query_params.get("user_id") or data.get("user_id")
            if not raw_uid or not str(raw_uid).isdigit():
                return Response({"user_id": "必须指定要移除的成员 user_id。"}, status=status.HTTP_400_BAD_REQUEST)
            result = remove_org_subject_member(
                subject_type=subject_type,
                subject_id=subject_id,
                user_id=int(raw_uid),
                actor=request.user,
            )
            return Response(result)
        except WorkspaceCommandError as exc:
            return Response(exc.payload, status=exc.status_code)

    @action(detail=True, methods=["get", "patch"], url_path="alert-policy")
    def alert_policy(self, request, pk=None):
        """Get or update configurable alert handling & permission policy for a workspace."""
        workspace = get_object_or_404(Workspace, pk=pk)
        if request.method.lower() == "get":
            if not has_workspace_role(request.user, workspace.id, WorkspaceRole.VIEWER):
                return Response({"detail": "无权查看该空间策略。"}, status=status.HTTP_403_FORBIDDEN)
            return Response(
                {
                    "workspace_id": workspace.id,
                    "policy": get_workspace_alert_policy(workspace),
                    "capabilities": resolve_user_alert_capabilities(request.user, workspace),
                }
            )

        incoming = request.data.get("policy") if isinstance(request.data.get("policy"), dict) else request.data
        try:
            locked_ws, normalized = update_workspace_alert_policy(workspace, incoming, actor=request.user)
        except WorkspaceCommandError as exc:
            return Response(exc.payload, status=exc.status_code)

        return Response(
            {
                "workspace_id": locked_ws.id,
                "policy": normalized,
                "capabilities": resolve_user_alert_capabilities(request.user, locked_ws),
            }
        )

    @action(detail=True, methods=["get", "patch"], url_path="im-collab-policy")
    def im_collab_policy(self, request, pk=None):
        """Get or update configurable IM interactive card & War Room linkage policies (S19-07)."""
        from apps.incidents.warroom_linkage import DEFAULT_WARROOM_POLICY
        from apps.notifications.card_spec import ALLOWED_CARD_ACTIONS, DEFAULT_CARD_POLICY

        workspace = get_object_or_404(Workspace, pk=pk)
        can_configure = has_workspace_role(request.user, workspace.id, WorkspaceRole.ADMIN)
        defaults_payload = {
            "im_card_policy": dict(DEFAULT_CARD_POLICY),
            "warroom_policy": dict(DEFAULT_WARROOM_POLICY),
        }
        if request.method.lower() == "get":
            if not has_workspace_role(request.user, workspace.id, WorkspaceRole.VIEWER):
                return Response({"detail": "无权查看该空间策略。"}, status=status.HTTP_403_FORBIDDEN)
            data = get_workspace_im_collab_policy(workspace)
            return Response(
                {
                    "workspace_id": workspace.id,
                    **data,
                    "defaults": defaults_payload,
                    "allowed_card_actions": list(ALLOWED_CARD_ACTIONS),
                    "capabilities": {"can_configure": can_configure},
                }
            )

        try:
            locked_ws, updated = update_workspace_im_collab_policy(workspace, request.data, actor=request.user)
        except WorkspaceCommandError as exc:
            return Response(exc.payload, status=exc.status_code)

        return Response(
            {
                "workspace_id": locked_ws.id,
                **updated,
                "defaults": defaults_payload,
                "allowed_card_actions": list(ALLOWED_CARD_ACTIONS),
                "capabilities": {"can_configure": True},
            }
        )

    @action(detail=True, methods=["get", "put", "patch"], url_path="rbac-grants")
    def rbac_grants(self, request, pk=None):
        """Get or update dynamic RBAC Role / Dept auto-grants for a workspace."""
        workspace = get_object_or_404(Workspace, pk=pk)
        if request.method.lower() == "get":
            if not has_workspace_role(request.user, workspace.id, WorkspaceRole.VIEWER):
                return Response({"detail": "无权查看该空间授权规则。"}, status=status.HTTP_403_FORBIDDEN)
            grants = get_workspace_rbac_grants(workspace)
            return Response(
                {
                    "workspace_id": workspace.id,
                    "grants": enrich_rbac_grants(grants),
                    "can_configure": has_workspace_role(request.user, workspace.id, WorkspaceRole.ADMIN),
                }
            )

        raw_grants = request.data.get("grants") if isinstance(request.data, dict) else request.data
        try:
            locked_ws, normalized = update_workspace_rbac_grants(workspace, raw_grants, actor=request.user)
        except WorkspaceCommandError as exc:
            return Response(exc.payload, status=exc.status_code)

        return Response(
            {
                "workspace_id": locked_ws.id,
                "grants": enrich_rbac_grants(normalized),
                "can_configure": True,
            }
        )


class WorkspaceMemberViewSet(viewsets.ModelViewSet):
    """Manage members & roles within a Workspace."""

    serializer_class = WorkspaceMemberSerializer
    pagination_class = BubuPagination
    permission_classes = [IsWorkspaceAdmin]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ("role_code",)
    search_fields = ("user__username", "user__name", "user__email")
    ordering_fields = ("joined_at", "role_code")

    def get_workspace(self) -> Workspace:
        return get_object_or_404(Workspace, pk=self.kwargs["workspace_id"])

    def get_queryset(self):
        workspace_id = int(self.kwargs["workspace_id"])
        if not has_workspace_role(self.request.user, workspace_id, WorkspaceRole.VIEWER):
            return WorkspaceMember.objects.none()
        return (
            WorkspaceMember.objects.select_related("user", "user__dept", "workspace")
            .prefetch_related("user__role")
            .filter(workspace_id=workspace_id)
            .order_by("id")
        )

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        ctx["workspace_id"] = int(self.kwargs["workspace_id"])
        return ctx

    def perform_create(self, serializer):
        workspace = self.get_workspace()
        role_code = serializer.validated_data.get("role_code")
        if role_code == WorkspaceRole.OWNER and not can_manage_workspace_owner_role(self.request.user, workspace.id):
            self.permission_denied(self.request, message="仅空间所有者或超级管理员可授予空间所有者角色。")
        serializer.save(workspace=workspace)

    def perform_update(self, serializer):
        instance = serializer.instance
        new_role = serializer.validated_data.get("role_code", instance.role_code)
        if (
            instance.role_code == WorkspaceRole.OWNER or new_role == WorkspaceRole.OWNER
        ) and not can_manage_workspace_owner_role(self.request.user, instance.workspace_id):
            self.permission_denied(self.request, message="仅空间所有者或超级管理员可调整空间所有者角色。")
        serializer.save(user=instance.user)

    def perform_destroy(self, instance):
        if instance.role_code == WorkspaceRole.OWNER and not can_manage_workspace_owner_role(
            self.request.user, instance.workspace_id
        ):
            self.permission_denied(self.request, message="仅空间所有者或超级管理员可移除空间所有者。")
        instance.delete()

    @action(detail=False, methods=["post"], url_path="batch-import")
    def batch_import(self, request, workspace_id=None):
        """Batch-import users into a Workspace from RBAC Dept IDs, Role IDs, or explicit User IDs."""
        workspace = self.get_workspace()
        try:
            result = batch_import_workspace_members(
                workspace,
                dept_ids=request.data.get("dept_ids") or [],
                role_ids=request.data.get("role_ids") or [],
                user_ids=request.data.get("user_ids") or [],
                role_code=request.data.get("role_code") or WorkspaceRole.MEMBER,
                actor=request.user,
            )
        except WorkspaceCommandError as exc:
            return Response(exc.payload, status=exc.status_code)
        return Response(result)


class TeamViewSet(viewsets.ModelViewSet):
    """Manage Teams inside a Workspace."""

    serializer_class = TeamSerializer
    pagination_class = BubuPagination
    permission_classes = [IsWorkspaceAdmin]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    search_fields = ("name", "description")
    ordering_fields = ("name", "created_at")

    def get_workspace(self) -> Workspace:
        return get_object_or_404(Workspace, pk=self.kwargs["workspace_id"])

    def get_queryset(self):
        workspace_id = int(self.kwargs["workspace_id"])
        if not has_workspace_role(self.request.user, workspace_id, WorkspaceRole.VIEWER):
            return Team.objects.none()
        return (
            Team.objects.filter(workspace_id=workspace_id)
            .annotate(member_count=Count("members", distinct=True))
            .order_by("name")
        )

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        ctx["workspace_id"] = int(self.kwargs["workspace_id"])
        return ctx

    def perform_create(self, serializer):
        workspace = self.get_workspace()
        serializer.save(workspace=workspace)


class TeamMemberViewSet(viewsets.ModelViewSet):
    """Manage members inside a Team."""

    serializer_class = TeamMemberSerializer
    pagination_class = BubuPagination
    permission_classes = [IsWorkspaceAdmin]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter]
    filterset_fields = ("is_leader",)
    search_fields = ("user__username", "user__name")

    def get_team(self) -> Team:
        return get_object_or_404(
            Team,
            pk=self.kwargs["team_id"],
            workspace_id=self.kwargs["workspace_id"],
        )

    def get_queryset(self):
        workspace_id = int(self.kwargs["workspace_id"])
        if not has_workspace_role(self.request.user, workspace_id, WorkspaceRole.VIEWER):
            return TeamMember.objects.none()
        return (
            TeamMember.objects.select_related("user", "team")
            .filter(team_id=self.kwargs["team_id"], team__workspace_id=workspace_id)
            .order_by("-is_leader", "id")
        )

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        if "team_id" in self.kwargs and "workspace_id" in self.kwargs:
            ctx["team"] = self.get_team()
        return ctx

    def perform_create(self, serializer):
        team = self.get_team()
        serializer.save(team=team)
