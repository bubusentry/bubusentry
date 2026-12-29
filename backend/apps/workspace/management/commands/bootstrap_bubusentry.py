"""Idempotent production bootstrap command (`python manage.py bootstrap_bubusentry`)."""
from __future__ import annotations

import json
import os
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand

from application import dispatch
from apps.common.secrets import is_sensitive_key_name
from apps.workspace.models import Workspace, WorkspaceMember, WorkspaceRole
from core.system.models import Role, SystemConfig

User = get_user_model()


def _init_base_system_config_definitions() -> int:
    """
    Idempotently seed base SystemConfig schema definitions without overwriting existing values
    and without pre-populating any universal default password or secret (AGENTS.md Rules 1 & 3).
    """
    fixture_path = Path(__file__).resolve().parents[4] / "core" / "system" / "fixtures" / "init_systemconfig.json"
    if not fixture_path.exists():
        return 0
    raw = json.loads(fixture_path.read_text(encoding="utf-8"))
    created_count = 0
    for group in raw:
        parent_obj, created = SystemConfig.objects.get_or_create(
            key=group["key"],
            parent=None,
            defaults={
                "title": group.get("title", ""),
                "value": group.get("value"),
                "sort": group.get("sort", 0),
                "status": bool(group.get("status", True)),
                "data_options": group.get("data_options"),
                "form_item_type": group.get("form_item_type", 0),
                "rule": group.get("rule"),
                "placeholder": group.get("placeholder"),
                "setting": group.get("setting"),
            },
        )
        if created:
            created_count += 1
        for child in group.get("children") or []:
            child_key = child["key"]
            is_sens = is_sensitive_key_name(child_key)
            _, child_created = SystemConfig.objects.get_or_create(
                key=child_key,
                parent=parent_obj,
                defaults={
                    "title": child.get("title", ""),
                    # Never pre-populate universal default passwords or secrets on clean bootstrap
                    "value": "" if is_sens else child.get("value"),
                    "sort": child.get("sort", 0),
                    "status": False if is_sens else bool(child.get("status", True)),
                    "data_options": child.get("data_options"),
                    "form_item_type": child.get("form_item_type", 0),
                    "rule": child.get("rule"),
                    "placeholder": child.get("placeholder"),
                    "setting": child.get("setting"),
                },
            )
            if child_created:
                created_count += 1
    return created_count


class Command(BaseCommand):
    help = (
        "Idempotently initialize BubuSentry built-in organization roles, base SystemConfig "
        "definitions, default workspace, and optional initial superuser "
        "(via flags or BUBUSENTRY_INIT_SUPERUSER env)."
    )

    def add_arguments(self, parser):
        parser.add_argument("--superuser", default=os.environ.get("BUBUSENTRY_INIT_SUPERUSER", "").strip())
        parser.add_argument("--password", default=os.environ.get("BUBUSENTRY_INIT_SUPERUSER_PASSWORD", "").strip())
        parser.add_argument("--email", default=os.environ.get("BUBUSENTRY_INIT_SUPERUSER_EMAIL", "").strip())
        parser.add_argument(
            "--workspace-slug",
            default=os.environ.get("BUBUSENTRY_DEFAULT_WORKSPACE_SLUG", "default").strip(),
        )
        parser.add_argument(
            "--workspace-name",
            default=os.environ.get("BUBUSENTRY_DEFAULT_WORKSPACE_NAME", "默认协作空间").strip(),
        )
        parser.add_argument(
            "--skip-workspace",
            action="store_true",
            help="Only sync base roles/config definitions; skip default workspace creation.",
        )

    def handle(self, *args, **options):
        # 1. Ensure built-in organization roles (admin + public member) exist
        admin_role, _ = Role.objects.get_or_create(
            key="admin",
            defaults={"name": "管理员", "sort": 1, "status": True},
        )
        Role.objects.get_or_create(
            key="public",
            defaults={"name": "普通成员", "sort": 2, "status": True},
        )

        # 2. Seed base SystemConfig definitions idempotently (no universal default password)
        cfg_created = _init_base_system_config_definitions()
        dispatch.refresh_system_config()
        if cfg_created:
            self.stdout.write(f"已初始化基础系统配置定义（新增 {cfg_created} 项，未预设默认密码）。")

        # 3. Optional initial superuser (strictly from explicit env/flags; never hardcoded password)
        su_username = options["superuser"]
        su_password = options["password"]
        su_email = options["email"]
        if su_username:
            su_user = User.objects.filter(username=su_username).first()
            if su_user is None:
                if not su_password:
                    self.stderr.write(
                        self.style.WARNING(
                            f"跳过创建超管 '{su_username}'：未提供 --password 或 BUBUSENTRY_INIT_SUPERUSER_PASSWORD。"
                        )
                    )
                else:
                    su_user = User.objects.create_superuser(
                        username=su_username,
                        password=su_password,
                        email=su_email or f"{su_username}@bubusentry.local",
                        name="系统管理员",
                        is_active=True,
                        pwd_change_count=1,
                    )
                    su_user.role.add(admin_role)
                    self.stdout.write(self.style.SUCCESS(f"已创建初始超管账号：{su_username}"))
            else:
                self.stdout.write(f"初始超管账号已存在：{su_username}")

        # 4. Ensure default workspace exists
        if not options["skip_workspace"]:
            ws_slug = options["workspace_slug"] or "default"
            ws_name = options["workspace_name"] or "默认协作空间"
            ws, created = Workspace.objects.get_or_create(
                slug=ws_slug,
                defaults={"name": ws_name, "description": "BubuSentry 默认业务协作空间"},
            )
            if created:
                self.stdout.write(self.style.SUCCESS(f"已初始化默认协作空间：{ws.name} ({ws.slug})"))
            for u in User.objects.filter(is_superuser=True, is_active=True):
                WorkspaceMember.objects.get_or_create(
                    workspace=ws,
                    user=u,
                    defaults={"role_code": WorkspaceRole.OWNER},
                )

        self.stdout.write(self.style.SUCCESS("BubuSentry 生产环境幂等初始化完成。"))
