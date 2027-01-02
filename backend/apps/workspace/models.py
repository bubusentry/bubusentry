from django.conf import settings
from django.db import models


class WorkspaceStatus(models.TextChoices):
    ACTIVE = "active", "启用"
    DISABLED = "disabled", "停用"


class WorkspaceRole(models.TextChoices):
    OWNER = "owner", "空间所有者"
    ADMIN = "admin", "空间管理员"
    MEMBER = "member", "空间成员"
    VIEWER = "viewer", "只读成员"


WORKSPACE_ROLE_RANK = {
    WorkspaceRole.VIEWER: 10,
    WorkspaceRole.MEMBER: 20,
    WorkspaceRole.ADMIN: 30,
    WorkspaceRole.OWNER: 40,
}


class Workspace(models.Model):
    """Top-level multi-tenant / business isolation unit."""

    name = models.CharField(max_length=128, verbose_name="空间名称")
    slug = models.SlugField(max_length=64, unique=True, verbose_name="空间标识")
    description = models.TextField(blank=True, default="", verbose_name="描述")
    status = models.CharField(
        max_length=16,
        choices=WorkspaceStatus.choices,
        default=WorkspaceStatus.ACTIVE,
        db_index=True,
        verbose_name="状态",
    )
    settings = models.JSONField(default=dict, blank=True, verbose_name="空间扩展配置")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "workspaces"
        verbose_name = "协作空间"
        verbose_name_plural = verbose_name
        ordering = ("-created_at",)

    def __str__(self) -> str:
        return f"{self.name} ({self.slug})"


class WorkspaceMember(models.Model):
    """User membership and role within a Workspace."""

    workspace = models.ForeignKey(
        Workspace,
        on_delete=models.CASCADE,
        related_name="members",
        verbose_name="协作空间",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="workspace_memberships",
        verbose_name="用户",
    )
    role_code = models.CharField(
        max_length=16,
        choices=WorkspaceRole.choices,
        default=WorkspaceRole.MEMBER,
        verbose_name="空间角色",
    )
    joined_at = models.DateTimeField(auto_now_add=True, verbose_name="加入时间")

    class Meta:
        db_table = "workspace_members"
        verbose_name = "空间成员"
        verbose_name_plural = verbose_name
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "user"],
                name="uq_workspace_member",
            )
        ]
        indexes = [
            models.Index(fields=["user", "role_code"], name="idx_wm_user_role"),
        ]

    def __str__(self) -> str:
        return f"{self.workspace_id}:{self.user_id}:{self.role_code}"


class Team(models.Model):
    """On-call and incident response team scoped to a Workspace."""

    workspace = models.ForeignKey(
        Workspace,
        on_delete=models.CASCADE,
        related_name="teams",
        verbose_name="所属空间",
    )
    name = models.CharField(max_length=128, verbose_name="团队名称")
    description = models.TextField(blank=True, default="", verbose_name="团队描述")
    linked_dept_ids = models.JSONField(
        default=list,
        blank=True,
        verbose_name="关联 RBAC 部门 ID 列表",
        help_text="绑定系统部门后，该部门及子部门成员自动聚合为值班团队有效成员",
    )
    linked_role_ids = models.JSONField(
        default=list,
        blank=True,
        verbose_name="关联 RBAC 角色 ID 列表",
        help_text="绑定系统角色后，拥有该角色的成员自动聚合为值班团队有效成员",
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "teams"
        verbose_name = "值班团队"
        verbose_name_plural = verbose_name
        ordering = ("name",)
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "name"],
                name="uq_workspace_team_name",
            )
        ]

    def __str__(self) -> str:
        return f"{self.workspace_id}:{self.name}"


class TeamMember(models.Model):
    """User membership within a Team."""

    team = models.ForeignKey(
        Team,
        on_delete=models.CASCADE,
        related_name="members",
        verbose_name="所属团队",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="team_memberships",
        verbose_name="用户",
    )
    is_leader = models.BooleanField(default=False, verbose_name="是否负责人")
    joined_at = models.DateTimeField(auto_now_add=True, verbose_name="加入时间")

    class Meta:
        db_table = "team_members"
        verbose_name = "团队成员"
        verbose_name_plural = verbose_name
        constraints = [
            models.UniqueConstraint(
                fields=["team", "user"],
                name="uq_team_member",
            )
        ]
        indexes = [
            models.Index(fields=["user", "team"], name="idx_tm_user_team"),
        ]

    def __str__(self) -> str:
        return f"{self.team_id}:{self.user_id}"


class SavedViewPageType(models.TextChoices):
    ALERTS = "alerts", "实时告警台"
    INCIDENTS = "incidents", "故障响应台"


class SavedViewScope(models.TextChoices):
    PERSONAL = "personal", "个人视图"
    WORKSPACE = "workspace", "空间共享视图"


class SavedFilterView(models.Model):
    """
    Workspace-scoped saved filter view for Alerts or Incidents workbench (S20-03).
    Supports personal (`VIEWER+`, owner-private) and workspace-shared (`ADMIN+` write, `VIEWER+` read) views.
    Uses non-null `scope_owner_key` so UniqueConstraint behaves identically across PostgreSQL 15, MySQL 8, and SQLite.
    """

    workspace = models.ForeignKey(
        Workspace,
        on_delete=models.CASCADE,
        related_name="saved_filter_views",
        verbose_name="所属空间",
    )
    page_type = models.CharField(
        max_length=16,
        choices=SavedViewPageType.choices,
        db_index=True,
        verbose_name="所属页面",
    )
    scope = models.CharField(
        max_length=16,
        choices=SavedViewScope.choices,
        default=SavedViewScope.PERSONAL,
        db_index=True,
        verbose_name="可见范围",
    )
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="saved_filter_views",
        verbose_name="创建/归属人",
    )
    scope_owner_key = models.CharField(
        max_length=32,
        default="workspace",
        verbose_name="作用域归属唯一键",
    )
    name = models.CharField(max_length=64, verbose_name="视图名称")
    filters_json = models.JSONField(default=dict, blank=True, verbose_name="筛选条件配置")
    is_pinned = models.BooleanField(default=False, db_index=True, verbose_name="是否置顶")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "saved_filter_views"
        verbose_name = "已保存筛选视图"
        verbose_name_plural = verbose_name
        ordering = ("-is_pinned", "scope", "name", "id")
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "page_type", "scope", "scope_owner_key", "name"],
                name="uq_saved_view_ws_page_scope_name",
            ),
        ]
        indexes = [
            models.Index(fields=["workspace", "page_type", "scope"], name="idx_sv_ws_page_scope"),
            models.Index(fields=["workspace", "owner", "page_type"], name="idx_sv_ws_owner_page"),
        ]

    def __str__(self) -> str:
        return f"SavedView({self.workspace_id}/{self.page_type}/{self.scope}:{self.name})"
