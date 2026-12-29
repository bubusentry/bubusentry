"""Sprint 18.5 follow-up. Run pytest -q tests/review_sprint18_5_followup.py explicitly."""
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.workspace.grants import resolve_user_workspace_role
from core.system.models import Dept, SystemConfig
from test_sprint18_5_permission_contract import _make_identity_matrix


@pytest.fixture
def identities(db):
    return _make_identity_matrix(db)


@pytest.fixture
def admin(identities):
    return identities["client_for_user"](identities["superuser"])


def reimport_unchanged(admin):
    response = admin.get("/api/system/user/update_template/")
    assert response.status_code == 200
    return admin.post(
        "/api/system/user/import_data/",
        {"file": SimpleUploadedFile("unmodified.xlsx", response.content)},
        format="multipart",
    )


def test_r5_same_name_depts_leave_memberships_unchanged(identities, admin):
    ws = identities["ws_a"]
    left = Dept.objects.create(name="Support", key="ops-left", parent=identities["dept_eng"], sort=10)
    other = Dept.objects.create(name="Services", key="services")
    right = Dept.objects.create(name="Support", key="ops-right", parent=other, sort=20)
    user = identities["auth_no_ws"]
    user.dept = left
    user.save()
    ws.settings = {"rbac_grants": [
        {"subject_type": "dept", "subject_id": right.pk, "role_code": "admin", "include_children": False}
    ]}
    ws.save()
    assert resolve_user_workspace_role(user, ws.pk) is None
    response = reimport_unchanged(admin)
    user.refresh_from_db()
    assert (user.dept_id, resolve_user_workspace_role(user, ws.pk)) == (left.pk, None), (response.status_code, response.data.get("code"))


def test_r5_inactive_org_links_preserved(identities, admin):
    user = identities["auth_no_ws"]
    inactive = identities["role_dev"]
    inactive.status = False
    inactive.save()
    user.role.add(identities["role_admin"])
    dept = identities["dept_eng"]
    dept.status = False
    dept.save()
    before = (user.dept_id, set(user.role.values_list("id", flat=True)))
    response = reimport_unchanged(admin)
    user.refresh_from_db()
    assert (user.dept_id, set(user.role.values_list("id", flat=True))) == before, (response.status_code, response.data.get("code"))


def test_r4_root_group_list_create_is_atomic(admin):
    root = {"key": "roundtriproot", "parent": None, "title": "Root"}
    response = admin.post("/api/system/system_config/", [root, root], format="json")
    count = SystemConfig.objects.filter(parent=None, key=root["key"]).count()
    assert count == 0, (response.status_code, response.data.get("code"))
    assert response.status_code == 400 or response.data["code"] != 2000
