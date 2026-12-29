"""Independent Sprint 18.5 checks. Run explicitly with pytest -q tests/review_sprint18_5.py."""
import io

import openpyxl
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.workspace.grants import resolve_user_workspace_role
from apps.workspace.models import WorkspaceMember, WorkspaceRole
from apps.workspace.org_resolver import resolve_users_by_role_ids
from apps.workspace.policy import resolve_user_alert_capabilities
from core.system.models import Dept, Role, SystemConfig, Users
from test_sprint18_5_permission_contract import _make_identity_matrix
from test_sprint5_policy_and_menus import integration_a, member_user, sample_alert  # noqa: F401

pytestmark = pytest.mark.django_db


@pytest.fixture
def matrix(db):
    return _make_identity_matrix(db)


@pytest.fixture
def platform(matrix):
    return matrix["client_for_user"](matrix["superuser"])


def test_last_active_admin_survives_import(matrix, platform):
    user = matrix["superuser"]
    workbook = openpyxl.Workbook()
    workbook.active.append([
        "序号", "更新主键(勿改)", "登录账号", "用户名称", "用户邮箱", "手机号码",
        "用户性别", "帐号状态", "部门", "角色",
    ])
    workbook.active.append([1, user.id, user.username, user.name, None, None, "女", "禁用", None, None])
    buffer = io.BytesIO()
    workbook.save(buffer)
    response = platform.post(
        "/api/system/user/import_data/",
        {"file": SimpleUploadedFile("users.xlsx", buffer.getvalue())},
        format="multipart",
    )
    assert Users.objects.filter(is_superuser=True, is_active=True).exists()
    assert response.status_code == 400 or response.data["code"] != 2000


def test_disabled_role_cannot_close_alert(client_for, workspace_a, member_user, sample_alert):
    role = Role.objects.create(name="Lead", key="lead", status=True)
    member_user.role.add(role)
    workspace_a.settings = {"alert_policy": {
        key: [role.id] for key in (
            "batch_close_rbac_role_ids", "comment_exempt_rbac_role_ids", "edit_comment_rbac_role_ids"
        )
    }}
    workspace_a.save()
    assert resolve_user_alert_capabilities(member_user, workspace_a)["can_batch_close"]
    role.status = False
    role.save()
    before = sample_alert.handling_status
    response = client_for(member_user, workspace_a.id).post(
        "/api/v1/alerts/batch-close/", {"alert_ids": [sample_alert.id], "comment": ""}, format="json"
    )
    sample_alert.refresh_from_db()
    assert (response.status_code, sample_alert.handling_status) == (403, before)
    caps = resolve_user_alert_capabilities(member_user, workspace_a)
    assert not any(caps[key] for key in ("can_batch_close", "can_edit_action_comment", "is_comment_exempt"))


@pytest.fixture
def mixed_roles(matrix):
    user, role = matrix["auth_no_ws"], matrix["role_dev"]
    user.role.add(matrix["role_admin"])
    role.status = False
    role.save()
    return user, role


def test_unrelated_active_role_does_not_reactivate_target(mixed_roles):
    user, role = mixed_roles
    assert user not in resolve_users_by_role_ids([role.id])


def test_directory_matches_actual_grants(matrix, mixed_roles):
    user, role = mixed_roles
    ws = matrix["ws_a"]
    ws.settings = {"rbac_grants": [{"subject_type": "role", "subject_id": role.id, "role_code": "admin"}]}
    ws.save()
    assert resolve_user_workspace_role(user, ws.id) is None
    viewer = matrix["client_for_user"](matrix["ws_viewer"], ws.id)
    response = viewer.get("/api/v1/workspaces/org-directory/")
    assert response.status_code == 200
    assert user.id not in [row["id"] for row in response.data["users"]]


def test_batch_invite_ignores_disabled_role(matrix, mixed_roles):
    user, role = mixed_roles
    ws = matrix["ws_a"]
    owner = matrix["client_for_user"](matrix["ws_owner"], ws.id)
    owner.post(
        f"/api/v1/workspaces/{ws.id}/members/batch-import/",
        {"role_ids": [role.id], "role_code": "admin"}, format="json",
    )
    assert not WorkspaceMember.objects.filter(workspace=ws, user=user).exists()


def test_top_level_department_stays_independent(matrix, platform):
    ws = matrix["ws_a"]
    ws.settings = {"rbac_grants": [{
        "subject_type": "dept", "subject_id": matrix["dept_eng"].id,
        "role_code": WorkspaceRole.ADMIN, "include_children": True,
    }]}
    ws.save()
    platform.post(
        "/api/system/dept/",
        {"name": "Separate", "key": "separate", "parent": None, "sort": 37, "status": True},
        format="json",
    )
    new = Dept.objects.get(key="separate")
    user = matrix["auth_no_ws"]
    user.dept = new
    user.save()
    assert (new.parent_id, new.sort, resolve_user_workspace_role(user, ws.id)) == (None, 37, None)


def test_bulk_root_key_collision_rolls_back(platform):
    group = {"title": "Group", "parent": None, "key": "reviewgroup"}
    platform.put("/api/system/system_config/save_content/", [group, group], format="json")
    assert not SystemConfig.objects.filter(key="reviewgroup", parent=None).exists()


def test_root_rename_collision_rejected(platform):
    first = SystemConfig.objects.create(title="First", key="first")
    second = SystemConfig.objects.create(title="Second", key="second")
    platform.patch(f"/api/system/system_config/{second.id}/", {"key": first.key}, format="json")
    second.refresh_from_db()
    assert second.key == "second"


def test_update_template_preserves_selection_fields(matrix, platform):
    user = matrix["superuser"]
    user.gender = 2
    user.save()
    response = platform.get("/api/system/user/update_template/")
    rows = openpyxl.load_workbook(io.BytesIO(response.content)).active.values
    row = next(row for row in rows if row[1] == user.id)
    assert row[6:10] == ("女", "启用", matrix["dept_eng"].name, matrix["role_admin"].name)


def test_regular_export_control(platform):
    response = platform.get("/api/system/user/export_data/")
    assert response.status_code == 200
    rows = list(openpyxl.load_workbook(io.BytesIO(response.content)).active.values)
    assert len(rows) == Users.objects.count() + 1
