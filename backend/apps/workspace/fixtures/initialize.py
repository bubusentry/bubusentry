"""
BubuSentry workspace initializer (invoked automatically by `python manage.py init`).

Idempotently registers:
  1. Default Workspace (`default`) + SRE Team + superadmin/admin memberships
  2. Sample Prometheus Integration for immediate Dry-Run & Ingest testing

Note: Frontend navigation is driven by a single declarative route catalog
(`web/src/router/appRouteCatalog.ts`); legacy DB Menu/RoleMenuPermission tables
have been retired in Sprint 18.5.
"""
from django.contrib.auth import get_user_model

from apps.integrations.models import AdapterType, AuthMode, Integration
from apps.workspace.models import Team, TeamMember, Workspace, WorkspaceMember, WorkspaceRole

User = get_user_model()


class Initialize:
    def __init__(self, reset: bool = False, app: str = "apps.workspace"):
        self.reset = reset
        self.app = app

    def init_default_workspace_and_sample(self):
        workspace, _ = Workspace.objects.get_or_create(
            slug="default",
            defaults={
                "name": "默认协作空间",
                "description": "BubuSentry 默认业务协作空间，用于快速体验告警接入与联调。",
            },
        )

        team, _ = Team.objects.get_or_create(
            workspace=workspace,
            name="SRE 值班一组",
            defaults={"description": "核心生产环境 7x24 一线响应团队"},
        )

        for username, role_code in (("superadmin", WorkspaceRole.OWNER), ("admin", WorkspaceRole.ADMIN)):
            user = User.objects.filter(username=username).first()
            if user:
                if not user.pwd_change_count:
                    user.pwd_change_count = 1
                    user.save(update_fields=["pwd_change_count"])
                WorkspaceMember.objects.get_or_create(
                    workspace=workspace,
                    user=user,
                    defaults={"role_code": role_code},
                )
                TeamMember.objects.get_or_create(
                    team=team,
                    user=user,
                    defaults={"is_leader": username == "superadmin"},
                )

        if not Integration.objects.filter(workspace=workspace, name="本地演示 Prometheus").exists():
            integration = Integration(
                workspace=workspace,
                name="本地演示 Prometheus",
                description="预置示例接入源，可直接点击「在线调试」体验 Alertmanager 拆包与映射。",
                adapter_type=AdapterType.PROMETHEUS,
                auth_mode=AuthMode.TOKEN_HEADER,
                rate_limit_rpm=600,
            )
            integration.rotate_secret(save=False)
            integration.save()

        print("BubuSentry 默认协作空间、值班团队与示例接入源初始化完成。")

    def run(self):
        self.init_default_workspace_and_sample()
