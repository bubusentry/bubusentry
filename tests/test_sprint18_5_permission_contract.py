"""Sprint 18.5 Stage A — Permission Matrix, Bootstrap Baseline & RBAC Grant Contract Tests.

Covers review checklist items A1, A2, A3 from docs/sprint_18_5_review.md:
- A1: Clean-DB double bootstrap idempotency & current baseline verification.
- A2: Identity x Resource x Action contract matrix across 11 identities
      (anon, auth_no_ws, staff_only, org_admin_only, ws_viewer/member/admin/owner,
       platform superuser, and scoped Workspace API Keys).
- A3: Org Role vs WorkspaceRole separation & Workspace.settings['rbac_grants'] contract
      (no standalone WorkspaceRbacGrant model; grants can never confer OWNER).

Items targeting Stage B enforcement (B1/B2/B3/B4) are marked with `xfail(strict=True)`
on the fb46cbe baseline so that every current gap is machine-reproduced now and must
be flipped to hard PASS when Stage B lands.
"""
from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from rest_framework.test import APIClient

from apps.openplatform.models import WorkspaceApiKey, generate_api_key
from apps.workspace.grants import (
    VALID_GRANT_ROLES,
    get_workspace_rbac_grants,
    normalize_rbac_grants,
    resolve_user_workspace_roles_map,
)
from apps.workspace.models import Workspace, WorkspaceMember, WorkspaceRole
from apps.workspace.permissions import is_effective_superuser
from core.system.models import Dept, LoginLog, OperationLog, Role, SystemConfig

User = get_user_model()


def _is_denied(resp, *, rest_path: bool = False) -> bool:
    if resp.status_code in (401, 403):
        return True
    if not rest_path and resp.status_code == 200:
        try:
            body = resp.json()
        except Exception:
            return False
        return isinstance(body, dict) and body.get("code") in (401, 403, 4000, 4001)
    return False


def _is_method_not_allowed(resp, *, rest_path: bool = False) -> bool:
    if resp.status_code == 405:
        return True
    if not rest_path and resp.status_code == 200:
        try:
            body = resp.json()
        except Exception:
            return False
        msg = str(body.get("msg", ""))
        return isinstance(body, dict) and body.get("code") in (405, 4000) and ("不允许" in msg or "不被允许" in msg or "not allowed" in msg.lower())
    return False


def _make_identity_matrix(db):
    """Build all 11 canonical identities + 2 workspaces for the A2 contract matrix."""
    dept_eng = Dept.objects.create(name="Engineering", key="eng-a2", status=True)
    dept_ops = Dept.objects.create(name="Operations", key="ops-a2", parent=dept_eng, status=True)
    role_admin = Role.objects.create(name="Org Admin", key="admin", status=True)
    role_dev = Role.objects.create(name="Developer", key="dev-a2", status=True)

    def _u(username, *, is_superuser=False, is_staff=False, dept=None, roles=()):
        u = User.objects.create(
            username=username,
            name=username,
            email=f"{username}@example.com",
            mobile=f"1390000{User.objects.count():04d}",
            is_superuser=is_superuser,
            is_staff=is_staff,
            is_active=True,
            dept=dept,
        )
        u.set_password("TestPass123!")
        u.save()
        if roles:
            u.role.set(roles)
        return u

    superuser = _u("s185_super", is_superuser=True, is_staff=True, dept=dept_eng, roles=(role_admin,))
    auth_no_ws = _u("s185_nows", dept=dept_eng, roles=(role_dev,))
    staff_only = _u("s185_staff", is_staff=True, dept=dept_eng)
    org_admin_only = _u("s185_orgadmin", dept=dept_eng, roles=(role_admin,))
    ws_viewer = _u("s185_viewer", dept=dept_ops)
    ws_member = _u("s185_member", dept=dept_ops)
    ws_admin = _u("s185_wsadmin", dept=dept_ops)
    ws_owner = _u("s185_wsowner", dept=dept_ops)

    ws_a = Workspace.objects.create(name="S185 Alpha", slug="s185-alpha")
    ws_b = Workspace.objects.create(name="S185 Beta", slug="s185-beta")
    WorkspaceMember.objects.create(workspace=ws_a, user=ws_owner, role_code=WorkspaceRole.OWNER)
    WorkspaceMember.objects.create(workspace=ws_a, user=ws_admin, role_code=WorkspaceRole.ADMIN)
    WorkspaceMember.objects.create(workspace=ws_a, user=ws_member, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws_a, user=ws_viewer, role_code=WorkspaceRole.VIEWER)

    ak_alerts_raw, ak_alerts_prefix, ak_alerts_hash = generate_api_key()
    ak_alerts = WorkspaceApiKey.objects.create(
        workspace=ws_a,
        name="s185-ak-alerts",
        key_prefix=ak_alerts_prefix,
        key_hash=ak_alerts_hash,
        scopes=["alerts:write"],
        workspace_role=WorkspaceRole.ADMIN,
        created_by=superuser,
    )
    ak_incidents_raw, ak_incidents_prefix, ak_incidents_hash = generate_api_key()
    ak_incidents = WorkspaceApiKey.objects.create(
        workspace=ws_a,
        name="s185-ak-incidents",
        key_prefix=ak_incidents_prefix,
        key_hash=ak_incidents_hash,
        scopes=["incidents:write"],
        workspace_role=WorkspaceRole.ADMIN,
        created_by=superuser,
    )

    def client_for_user(user, ws_id=None):
        c = APIClient()
        if user is not None:
            c.force_authenticate(user=user)
        if ws_id is not None:
            c.credentials(HTTP_X_WORKSPACE_ID=str(ws_id))
        return c

    def client_for_ak(raw_key, ws_id=None):
        c = APIClient()
        headers = {"HTTP_X_API_KEY": raw_key}
        if ws_id is not None:
            headers["HTTP_X_WORKSPACE_ID"] = str(ws_id)
        c.credentials(**headers)
        return c

    return {
        "dept_eng": dept_eng,
        "dept_ops": dept_ops,
        "role_admin": role_admin,
        "role_dev": role_dev,
        "ws_a": ws_a,
        "ws_b": ws_b,
        "superuser": superuser,
        "auth_no_ws": auth_no_ws,
        "staff_only": staff_only,
        "org_admin_only": org_admin_only,
        "ws_viewer": ws_viewer,
        "ws_member": ws_member,
        "ws_admin": ws_admin,
        "ws_owner": ws_owner,
        "ak_alerts": ak_alerts,
        "ak_alerts_raw": ak_alerts_raw,
        "ak_incidents": ak_incidents,
        "ak_incidents_raw": ak_incidents_raw,
        "client_for_user": client_for_user,
        "client_for_ak": client_for_ak,
    }


@pytest.mark.django_db
class TestSprint185StageABaselineAndContracts:
    # ------------------------------------------------------------------
    # A1: Clean-DB double bootstrap idempotency
    # ------------------------------------------------------------------
    def test_a1_bootstrap_bubusentry_idempotent_twice(self):
        call_command(
            "bootstrap_bubusentry",
            superuser="boot_root",
            password="BootRootPass!2026",
            email="boot_root@example.com",
        )
        ws_count_1 = Workspace.objects.count()
        cfg_count_1 = SystemConfig.objects.count()
        root = User.objects.get(username="boot_root")
        assert root.is_superuser is True
        assert is_effective_superuser(root) is True

        # Second run must be completely idempotent
        call_command(
            "bootstrap_bubusentry",
            superuser="boot_root",
            password="BootRootPass!2026",
            email="boot_root@example.com",
        )
        assert Workspace.objects.count() == ws_count_1
        assert SystemConfig.objects.count() == cfg_count_1
        assert User.objects.filter(username="boot_root").count() == 1
        # Stage E3: retired legacy RBAC/Menu/Dictionary/FileList models are completely removed
        from core.system import models as sys_models

        for retired in (
            "Menu",
            "MenuButton",
            "MenuField",
            "FieldPermission",
            "RoleMenuPermission",
            "RoleMenuButtonPermission",
            "ApiWhiteList",
            "Dictionary",
            "FileList",
        ):
            assert not hasattr(sys_models, retired), f"Retired model {retired} must be removed"

    # ------------------------------------------------------------------
    # A2: Currently enforced baseline contracts (PASS on fb46cbe)
    # ------------------------------------------------------------------
    def test_a2_effective_superuser_excludes_staff_org_admin_and_api_key(self, db):
        m = _make_identity_matrix(db)
        assert is_effective_superuser(m["superuser"]) is True
        assert is_effective_superuser(m["staff_only"]) is False
        assert is_effective_superuser(m["org_admin_only"]) is False
        assert is_effective_superuser(m["auth_no_ws"]) is False
        assert is_effective_superuser(m["ws_owner"]) is False

        # Simulated AK-attached superuser must still return False
        ak_user = m["superuser"]
        setattr(ak_user, "_bubusentry_api_key", m["ak_alerts"])
        try:
            assert is_effective_superuser(ak_user) is False
        finally:
            delattr(ak_user, "_bubusentry_api_key")

    def test_a2_anonymous_blocked_on_protected_endpoints_and_init_config_scrubbed(self, db):
        m = _make_identity_matrix(db)
        anon = APIClient()
        for path in [
            "/api/system/user/",
            "/api/system/dept/",
            "/api/system/role/",
            "/api/system/system_config/",
            "/api/system/login_log/",
            "/api/system/operation_log/",
            "/api/v1/identity/providers/",
            "/api/v1/workspaces/",
        ]:
            resp = anon.get(path)
            assert _is_denied(resp, rest_path=path.startswith("/api/v1/")), (
                f"Anonymous GET {path} must be denied, got status={resp.status_code} body={resp.content[:200]}"
            )

        # Public init config must never return default_password or sensitive keys
        base_group = SystemConfig.objects.create(title="Base", key="base", status=True)
        SystemConfig.objects.create(
            parent=base_group,
            title="Default Password",
            key="default_password",
            value="TopSecretMarker-A2!",
            status=False,
        )
        init_resp = anon.get("/api/init/settings/")
        assert init_resp.status_code == 200
        assert "TopSecretMarker-A2!" not in str(init_resp.content)
        assert "base.default_password" not in (init_resp.json().get("data") or {})

    def test_a2_superuser_can_operate_platform_resources_and_self_profile_isolated(self, db):
        m = _make_identity_matrix(db)
        sup_c = m["client_for_user"](m["superuser"])
        for path in [
            "/api/system/user/",
            "/api/system/dept/",
            "/api/system/role/",
            "/api/system/system_config/",
            "/api/system/login_log/",
            "/api/system/operation_log/",
            "/api/v1/identity/providers/",
            "/api/v1/workspaces/",
        ]:
            resp = sup_c.get(path)
            assert resp.status_code == 200, f"Superuser GET {path} expected 200, got {resp.status_code}"

        # Regular user can read/update own profile, cannot escalate is_superuser
        user_c = m["client_for_user"](m["auth_no_ws"])
        me_resp = user_c.get("/api/system/user/user_info/")
        assert me_resp.status_code == 200
        assert me_resp.json()["data"]["is_superuser"] is False

        upd_resp = user_c.put(
            "/api/system/user/update_user_info/",
            {
                "name": "Updated Self",
                "mobile": m["auth_no_ws"].mobile,
                "email": m["auth_no_ws"].email,
                "is_superuser": True,
                "is_staff": True,
            },
            format="json",
        )
        assert upd_resp.status_code == 200
        assert upd_resp.json().get("code") == 2000
        m["auth_no_ws"].refresh_from_db()
        assert m["auth_no_ws"].name == "Updated Self"
        assert m["auth_no_ws"].is_superuser is False
        assert m["auth_no_ws"].is_staff is False

    def test_a2_workspace_api_key_blocked_from_platform_admin_endpoints(self, db):
        m = _make_identity_matrix(db)
        ak_c = m["client_for_ak"](m["ak_alerts_raw"], ws_id=m["ws_a"].id)
        for method, path, payload in [
            ("post", "/api/v1/workspaces/", {"name": "AK Hijack", "slug": "ak-hijack"}),
            ("get", "/api/v1/identity/providers/", None),
            ("post", "/api/v1/identity/providers/", {"name": "AK Prov", "plugin_type": "generic_http_directory"}),
        ]:
            fn = getattr(ak_c, method)
            resp = fn(path, payload, format="json") if payload is not None else fn(path)
            assert resp.status_code in (401, 403), f"AK {method.upper()} {path} expected 401/403, got {resp.status_code}"

    # ------------------------------------------------------------------
    # A3: Org Role vs WorkspaceRole & Workspace.settings['rbac_grants']
    # ------------------------------------------------------------------
    def test_a3_rbac_grants_live_in_workspace_settings_and_never_confer_owner(self, db):
        m = _make_identity_matrix(db)
        assert WorkspaceRole.OWNER not in VALID_GRANT_ROLES

        normalized = normalize_rbac_grants(
            [
                {"subject_type": "role", "subject_id": m["role_admin"].id, "role_code": WorkspaceRole.OWNER},
                {"subject_type": "role", "subject_id": m["role_dev"].id, "role_code": WorkspaceRole.MEMBER},
                {
                    "subject_type": "dept",
                    "subject_id": m["dept_eng"].id,
                    "role_code": WorkspaceRole.ADMIN,
                    "include_children": True,
                },
            ]
        )
        assert all(g["role_code"] != WorkspaceRole.OWNER for g in normalized)
        assert len(normalized) == 2

        ws = m["ws_b"]
        ws.settings = {**(ws.settings or {}), "rbac_grants": normalized}
        ws.save(update_fields=["settings"])

        stored = get_workspace_rbac_grants(ws)
        assert len(stored) == 2

        # auth_no_ws is in dept_eng (ADMIN via dept grant) and role_dev (MEMBER via role grant) -> highest rank ADMIN
        roles_map = resolve_user_workspace_roles_map(m["auth_no_ws"])
        assert ws.id in roles_map
        assert roles_map[ws.id]["role_code"] == WorkspaceRole.ADMIN
        assert roles_map[ws.id]["role_code"] != WorkspaceRole.OWNER

        # Org role 'admin' by itself without a workspace grant confers ZERO workspace permissions
        org_admin_only = User.objects.create(username="s185_pure_org_admin", name="PureOrgAdmin", is_active=True)
        org_admin_only.role.set([m["role_admin"]])
        assert resolve_user_workspace_roles_map(org_admin_only) == {}

    # ------------------------------------------------------------------
    # Stage B enforcement contracts (hard PASS in Stage B)
    # ------------------------------------------------------------------
    def test_b1_staff_and_org_admin_denied_on_platform_endpoints(self, db):
        m = _make_identity_matrix(db)
        for key in ("staff_only", "org_admin_only", "auth_no_ws", "ws_owner", "ws_admin"):
            c = m["client_for_user"](m[key])
            r_id = c.get("/api/v1/identity/providers/")
            assert _is_denied(r_id, rest_path=True), f"{key} must be denied on /api/v1/identity/providers/ (got {r_id.status_code})"
            r_im = c.post(
                f"/api/system/user/{m['ws_viewer'].id}/im-binding/",
                {"external_identities": {"feishu": f"uid-{key}"}},
                format="json",
            )
            assert _is_denied(r_im), f"{key} must be denied on user im-binding (got {r_im.status_code})"
            r_dept = c.post("/api/system/dept/move_up/", {"dept_id": m["dept_ops"].id}, format="json")
            assert _is_denied(r_dept), f"{key} must be denied on dept move_up (got {r_dept.status_code})"
            r_dept_info = c.get(f"/api/system/dept/dept_info/?dept_id={m['dept_eng'].id}")
            assert _is_denied(r_dept_info), f"{key} must be denied on dept_info (got {r_dept_info.status_code})"
            r_role = c.put(
                f"/api/system/role/{m['role_dev'].id}/set_role_users/",
                {"direction": "right", "movedKeys": [m["ws_viewer"].id]},
                format="json",
            )
            assert _is_denied(r_role), f"{key} must be denied on role set_role_users (got {r_role.status_code})"
            r_cfg = c.get("/api/system/system_config/")
            assert _is_denied(r_cfg), f"{key} must be denied on system_config (got {r_cfg.status_code})"
            r_ws = c.post("/api/v1/workspaces/", {"name": f"Ws {key}", "slug": f"ws-{key}"}, format="json")
            assert _is_denied(r_ws, rest_path=True), f"{key} must be denied creating platform workspace (got {r_ws.status_code})"

        # Anonymous dept_info must also be denied
        r_anon_dept = APIClient().get(f"/api/system/dept/dept_info/?dept_id={m['dept_eng'].id}")
        assert _is_denied(r_anon_dept), f"Anonymous dept_info must be denied, got {r_anon_dept.status_code}"

    def test_b1_last_active_superuser_protected_and_reset_password_preserves_inactive_state(self, db):
        User.objects.filter(is_superuser=True).delete()
        only_root = User.objects.create(
            username="sole_root",
            name="SoleRoot",
            email="sole@example.com",
            is_superuser=True,
            is_staff=True,
            is_active=True,
        )
        inactive_member = User.objects.create(
            username="offboarded_u",
            name="Offboarded",
            email="offboarded@example.com",
            is_superuser=False,
            is_active=False,
            login_error_count=5,
        )
        base_grp = SystemConfig.objects.create(title="Base", key="base", status=True)
        SystemConfig.objects.create(
            parent=base_grp,
            title="Default Password",
            key="default_password",
            value="ResetPolicyPass!2026",
            status=False,
        )
        c = APIClient()
        c.force_authenticate(user=only_root)

        # Cannot delete, deactivate, demote, or batch-delete the sole active superuser
        assert _is_denied(c.delete(f"/api/system/user/{only_root.id}/")) or c.delete(f"/api/system/user/{only_root.id}/").status_code == 400
        assert c.patch(f"/api/system/user/{only_root.id}/", {"is_active": False}, format="json").status_code == 400
        assert c.patch(f"/api/system/user/{only_root.id}/", {"is_superuser": False}, format="json").status_code == 400
        assert c.delete("/api/system/user/multiple_delete/", {"keys": [only_root.id]}, format="json").status_code == 400
        only_root.refresh_from_db()
        assert only_root.is_superuser is True and only_root.is_active is True

        # Resetting default password clears login_error_count but MUST NOT silently re-enable an inactive account
        r_reset = c.put(f"/api/system/user/{inactive_member.id}/reset_to_default_password/", {}, format="json")
        assert r_reset.status_code == 200
        assert r_reset.json().get("code") == 2000
        inactive_member.refresh_from_db()
        assert inactive_member.login_error_count == 0
        assert inactive_member.is_active is False

    def test_b2_directory_visibility_scoped_by_authorization(self, db):
        m = _make_identity_matrix(db)
        # 1) auth_no_ws gets 403 on available-users, org-directory, and org-directory/members
        c_no_ws = m["client_for_user"](m["auth_no_ws"])
        assert c_no_ws.get("/api/v1/workspaces/available-users/").status_code == 403
        assert c_no_ws.get("/api/v1/workspaces/org-directory/").status_code == 403
        assert c_no_ws.get(f"/api/v1/workspaces/org-directory/members/?subject_type=dept&subject_id={m['dept_eng'].id}").status_code == 403

        # 2) Workspace ADMIN with missing or unauthorized ws_b gets 403 (never widens scope!)
        c_admin = m["client_for_user"](m["ws_admin"])
        assert c_admin.get("/api/v1/workspaces/available-users/").status_code == 403
        assert c_admin.get(f"/api/v1/workspaces/available-users/?workspace_id={m['ws_b'].id}").status_code == 403
        assert c_admin.get(f"/api/v1/workspaces/org-directory/?workspace_id={m['ws_b'].id}").status_code == 403

        # 3) Workspace ADMIN with authorized ws_a can search invite candidates WITHOUT email/mobile contact exposure
        r_admin_avail = c_admin.get(f"/api/v1/workspaces/available-users/?workspace_id={m['ws_a'].id}")
        assert r_admin_avail.status_code == 200
        rows = r_admin_avail.data["results"]
        assert any(u["id"] == m["auth_no_ws"].id for u in rows)
        assert all("email" not in u and "mobile" not in u for u in rows)

        r_admin_dir = c_admin.get(f"/api/v1/workspaces/org-directory/?workspace_id={m['ws_a'].id}")
        assert r_admin_dir.status_code == 200
        assert all("email" not in u and "mobile" not in u for u in r_admin_dir.data["users"])

        # 4) Workspace MEMBER / VIEWER with authorized ws_a only sees ws_a members (never non-member auth_no_ws) and no contacts
        c_member = m["client_for_user"](m["ws_member"])
        r_mem_avail = c_member.get(f"/api/v1/workspaces/available-users/?workspace_id={m['ws_a'].id}")
        assert r_mem_avail.status_code == 200
        mem_ids = {u["id"] for u in r_mem_avail.data["results"]}
        assert m["ws_owner"].id in mem_ids
        assert m["auth_no_ws"].id not in mem_ids
        assert all("email" not in u and "mobile" not in u for u in r_mem_avail.data["results"])

        # VIEWER/MEMBER cannot view arbitrary org-directory/members
        assert (
            c_member.get(
                f"/api/v1/workspaces/org-directory/members/?subject_type=dept&subject_id={m['dept_eng'].id}&workspace_id={m['ws_a'].id}"
            ).status_code
            == 403
        )

        # 5) Platform superuser sees full directory including contacts
        c_sup = m["client_for_user"](m["superuser"])
        r_sup_avail = c_sup.get("/api/v1/workspaces/available-users/")
        assert r_sup_avail.status_code == 200
        assert all("email" in u and "mobile" in u for u in r_sup_avail.data["results"])

    def test_b3_disabled_role_or_dept_revokes_grant_while_preserving_direct_membership(self, db):
        m = _make_identity_matrix(db)
        ws = m["ws_b"]
        ws.settings = {
            "rbac_grants": normalize_rbac_grants(
                [
                    {"subject_type": "role", "subject_id": m["role_dev"].id, "role_code": WorkspaceRole.MEMBER},
                    {
                        "subject_type": "dept",
                        "subject_id": m["dept_eng"].id,
                        "role_code": WorkspaceRole.VIEWER,
                        "include_children": True,
                    },
                ]
            )
        }
        ws.save(update_fields=["settings"])

        # Active role (MEMBER) + active dept (VIEWER) -> MEMBER wins
        roles_1 = resolve_user_workspace_roles_map(m["auth_no_ws"])
        assert roles_1[ws.id]["role_code"] == WorkspaceRole.MEMBER

        # Disable role -> falls back cleanly to active dept grant (VIEWER)
        m["role_dev"].status = False
        m["role_dev"].save(update_fields=["status"])
        roles_2 = resolve_user_workspace_roles_map(m["auth_no_ws"])
        assert roles_2[ws.id]["role_code"] == WorkspaceRole.VIEWER

        # Disable parent dept -> child dept member (ws_viewer in dept_ops) & parent dept member (auth_no_ws) both lose dept grant
        m["dept_eng"].status = False
        m["dept_eng"].save(update_fields=["status"])
        assert ws.id not in resolve_user_workspace_roles_map(m["auth_no_ws"])
        assert ws.id not in resolve_user_workspace_roles_map(m["ws_viewer"])

        # Direct WorkspaceMember on ws_a remains intact regardless of org dept/role status!
        assert m["ws_a"].id in resolve_user_workspace_roles_map(m["ws_viewer"])

    def test_b4_audit_logs_strictly_read_only_even_for_superuser(self, db):
        m = _make_identity_matrix(db)
        sup_c = m["client_for_user"](m["superuser"])
        ll = LoginLog.objects.create(username="s185_super", ip="127.0.0.1")
        ol = OperationLog.objects.create(
            request_modular="system",
            request_path="/api/system/user/",
            request_method="GET",
            request_body='{"password": "SecretValue123!"}',
        )

        # Read works & scrubs secrets
        assert sup_c.get("/api/system/login_log/").status_code == 200
        r_ol = sup_c.get(f"/api/system/operation_log/{ol.id}/")
        assert r_ol.status_code == 200
        assert "SecretValue123!" not in str(r_ol.content)

        # All mutating verbs strictly rejected (405) even for platform superuser
        for resp in [
            sup_c.post("/api/system/login_log/", {"username": "forged"}, format="json"),
            sup_c.put(f"/api/system/login_log/{ll.id}/", {"username": "forged"}, format="json"),
            sup_c.patch(f"/api/system/login_log/{ll.id}/", {"username": "forged"}, format="json"),
            sup_c.delete(f"/api/system/login_log/{ll.id}/"),
            sup_c.post("/api/system/operation_log/", {"request_path": "/forged"}, format="json"),
            sup_c.put(f"/api/system/operation_log/{ol.id}/", {"request_path": "/forged"}, format="json"),
            sup_c.patch(f"/api/system/operation_log/{ol.id}/", {"request_path": "/forged"}, format="json"),
            sup_c.delete(f"/api/system/operation_log/{ol.id}/"),
        ]:
            assert _is_method_not_allowed(resp), f"Expected 405 Method Not Allowed, got {resp.status_code} {resp.content[:150]}"
        assert LoginLog.objects.filter(id=ll.id).exists()
        assert OperationLog.objects.filter(id=ol.id).exists()

    def test_e2_scoped_self_avatar_upload_and_direct_multipart_excel_import(self, db, tmp_path, settings):
        import io
        import openpyxl
        from django.core.files.uploadedfile import SimpleUploadedFile

        settings.MEDIA_ROOT = str(tmp_path)
        m = _make_identity_matrix(db)
        anon_c = APIClient()
        regular_u = m["auth_no_ws"]
        regular_c = m["client_for_user"](regular_u)
        sup_c = m["client_for_user"](m["superuser"])
        ak_c = m["client_for_ak"](m["ak_alerts"])

        png_bytes = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
            b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
        )

        # 1. Scoped self-avatar upload: anonymous 401, AK 403, non-image rejected, human succeeds and updates ONLY own avatar
        assert _is_denied(anon_c.post("/api/system/user/upload_avatar/", {}, format="multipart"))
        assert _is_denied(ak_c.post("/api/system/user/upload_avatar/", {}, format="multipart"))

        bad_file = SimpleUploadedFile("evil.txt", b"not-an-image", content_type="text/plain")
        r_bad = regular_c.post("/api/system/user/upload_avatar/", {"file": bad_file}, format="multipart")
        assert r_bad.status_code == 400 or (r_bad.status_code == 200 and r_bad.json().get("code") in (400, 4000))

        good_file = SimpleUploadedFile("bubu.png", png_bytes, content_type="image/png")
        r_ok = regular_c.post("/api/system/user/upload_avatar/", {"file": good_file}, format="multipart")
        assert r_ok.status_code == 200
        avatar_url = r_ok.data["data"]["url"]
        assert avatar_url.startswith(f"media/avatars/u{regular_u.pk}_")
        regular_u.refresh_from_db()
        assert regular_u.avatar == avatar_url

        # 2. Direct multipart Excel import (no FileList / /api/system/file/ dependency!)
        base_parent, _ = SystemConfig.objects.update_or_create(
            key="base", parent=None, defaults={"title": "基础配置", "status": True}
        )
        SystemConfig.objects.update_or_create(
            key="default_password",
            parent=base_parent,
            defaults={"title": "默认密码", "value": "DirectImportPwd#2026", "status": False, "form_item_type": 0},
        )
        from application import dispatch

        dispatch.refresh_system_config()

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["序号", "登录账号", "用户名称", "用户邮箱", "手机号码", "用户性别", "帐号状态", "部门", "角色"])
        ws.append([1, "e2_direct_xl", "Direct XL User", "e2@example.com", "", "女", "启用", "", ""])
        buf = io.BytesIO()
        wb.save(buf)
        xlsx_bytes = buf.getvalue()

        # Non-superuser forbidden
        f_non_su = SimpleUploadedFile(
            "users.xlsx",
            xlsx_bytes,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        assert _is_denied(regular_c.post("/api/system/user/import_data/", {"file": f_non_su}, format="multipart"))

        # Superuser imports directly via multipart
        f_su = SimpleUploadedFile(
            "users.xlsx",
            xlsx_bytes,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        r_imp = sup_c.post("/api/system/user/import_data/", {"file": f_su}, format="multipart")
        assert r_imp.status_code == 200, r_imp.content
        imported = User.objects.get(username="e2_direct_xl")
        assert imported.gender == 2
        assert imported.is_active is True

    def test_e3_retired_endpoints_return_404(self, db):
        m = _make_identity_matrix(db)
        sup_c = m["client_for_user"](m["superuser"])
        for retired_url in (
            "/api/system/menu/",
            "/api/system/menu/web_router/",
            "/api/system/menu_button/",
            "/api/system/menu_button/menu_button_all_permission/",
            "/api/system/role_menu_permission/",
            "/api/system/role_menu_button_permission/",
            "/api/system/column/",
            "/api/system/api_white_list/",
            "/api/system/dictionary/",
            "/api/system/file/",
            "/api/init/dictionary/",
        ):
            resp = sup_c.get(retired_url)
            assert resp.status_code == 404, f"Retired endpoint {retired_url} must return 404, got {resp.status_code}"

    # ------------------------------------------------------------------
    # Codex Re-Audit Regressions: R1, R2, R3, R4, R5, R7
    # ------------------------------------------------------------------

    def test_r1_excel_import_preserves_last_active_superuser_single_and_multi_row(self, db):
        import io
        import openpyxl
        from django.core.files.uploadedfile import SimpleUploadedFile

        m = _make_identity_matrix(db)
        sup1 = m["superuser"]
        sup_c = m["client_for_user"](sup1)
        normal = m["auth_no_ws"]
        orig_normal_pwd = normal.password

        def _post_xlsx(rows):
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.append([
                "序号", "更新主键(勿改)", "登录账号", "用户名称", "用户邮箱", "手机号码",
                "用户性别", "帐号状态", "部门", "角色",
            ])
            for r in rows:
                ws.append(r)
            buf = io.BytesIO()
            wb.save(buf)
            return sup_c.post(
                "/api/system/user/import_data/",
                {"file": SimpleUploadedFile("users.xlsx", buf.getvalue())},
                format="multipart",
            )

        # 1) Single-row deactivation of sole active superuser -> rejected, DB untouched
        resp1 = _post_xlsx([
            [1, sup1.id, sup1.username, sup1.name, None, None, "女", "禁用", None, None],
        ])
        assert resp1.status_code == 400 or resp1.json().get("code") != 2000
        sup1.refresh_from_db()
        assert sup1.is_active is True

        # 2) Multi-row batch simultaneously disabling last TWO active superusers + editing normal user -> atomic rollback
        sup2 = User.objects.create(
            username="s185_super2", name="Super2", email="s2@example.com",
            is_superuser=True, is_staff=True, is_active=True,
        )
        sup2.set_password("SuperTwo#2026")
        sup2.save()
        resp2 = _post_xlsx([
            [1, normal.id, normal.username, "ShouldRollbackName", None, None, "男", "启用", None, None],
            [2, sup1.id, sup1.username, sup1.name, None, None, "男", "禁用", None, None],
            [3, sup2.id, sup2.username, sup2.name, None, None, "男", "禁用", None, None],
        ])
        assert resp2.status_code == 400 or resp2.json().get("code") != 2000
        sup1.refresh_from_db()
        sup2.refresh_from_db()
        normal.refresh_from_db()
        assert sup1.is_active is True
        assert sup2.is_active is True
        assert normal.name == "s185_nows"  # whole batch rolled back

        # 3) Disabling sup2 while sup1 remains active + updating normal user without password -> succeeds & preserves password
        resp3 = _post_xlsx([
            [1, normal.id, normal.username, "UpdatedNormal", None, None, "女", "启用", None, None],
            [2, sup2.id, sup2.username, sup2.name, None, None, "男", "禁用", None, None],
        ])
        assert resp3.status_code == 200 and resp3.json().get("code") == 2000
        sup1.refresh_from_db()
        sup2.refresh_from_db()
        normal.refresh_from_db()
        assert sup1.is_active is True
        assert sup2.is_active is False
        import hashlib
        assert normal.name == "UpdatedNormal"
        assert normal.gender == 2
        assert normal.password == orig_normal_pwd
        assert normal.check_password(hashlib.md5(b"TestPass123!").hexdigest())

    def test_r2_unified_active_role_semantics_across_policy_resolver_directory_batch_invite_routing_oncall(self, db):
        from apps.alerts.models import Alert
        from apps.incidents.models import RoutingRule
        from apps.incidents.service import resolve_routing_rule_targets
        from apps.integrations.models import Integration
        from apps.oncall.engine import resolve_step_recipients
        from apps.oncall.models import EscalationPolicy, EscalationStep
        from apps.workspace.grants import resolve_user_workspace_role
        from apps.workspace.models import Team
        from apps.workspace.org_resolver import resolve_team_effective_users, resolve_users_by_role_ids
        from apps.workspace.policy import resolve_user_alert_capabilities

        m = _make_identity_matrix(db)
        ws = m["ws_a"]
        member = m["ws_member"]

        # Part A: Disabled role loses batch_close / edit_comment / comment_exempt; direct MEMBER stays intact
        lead_role = Role.objects.create(name="Lead R2", key="lead-r2", status=True)
        member.role.add(lead_role)
        ws.settings = {
            "alert_policy": {
                "batch_close_rbac_role_ids": [lead_role.id],
                "comment_exempt_rbac_role_ids": [lead_role.id],
                "edit_comment_rbac_role_ids": [lead_role.id],
            }
        }
        ws.save()
        assert resolve_user_alert_capabilities(member, ws)["can_batch_close"] is True
        lead_role.status = False
        lead_role.save()

        caps = resolve_user_alert_capabilities(member, ws)
        assert caps["role_code"] == WorkspaceRole.MEMBER
        assert caps["can_handle"] is True
        assert caps["can_batch_close"] is False
        assert caps["can_edit_action_comment"] is False
        assert caps["is_comment_exempt"] is False

        from django.utils import timezone

        now = timezone.now()
        integ = Integration.objects.create(workspace=ws, name="R2 Source", adapter_type="prometheus")
        alert = Alert.objects.create(
            workspace=ws,
            integration=integ,
            fingerprint="r2-fp-1",
            title="R2 Alert",
            severity="P1",
            first_fired_at=now,
            last_fired_at=now,
        )
        member_c = m["client_for_user"](member, ws.id)
        r_close = member_c.post("/api/v1/alerts/batch-close/", {"alert_ids": [alert.id], "comment": ""}, format="json")
        alert.refresh_from_db()
        assert r_close.status_code == 403
        assert alert.handling_status == "unhandled"

        # Part B: User with disabled target role + unrelated active role MUST NOT match any consumer
        mixed_u = m["auth_no_ws"]
        disabled_role = m["role_dev"]
        mixed_u.role.add(m["role_admin"])  # active unrelated role
        disabled_role.status = False
        disabled_role.save()

        assert mixed_u not in resolve_users_by_role_ids([disabled_role.id])

        # Team effective users
        team = Team.objects.create(workspace=ws, name="R2 Team", linked_role_ids=[disabled_role.id])
        assert mixed_u not in resolve_team_effective_users(team)

        # Workspace grants + org-directory visibility
        ws.settings = {"rbac_grants": [{"subject_type": "role", "subject_id": disabled_role.id, "role_code": "admin"}]}
        ws.save()
        assert resolve_user_workspace_role(mixed_u, ws.id) is None
        viewer_c = m["client_for_user"](m["ws_viewer"], ws.id)
        r_dir = viewer_c.get("/api/v1/workspaces/org-directory/")
        assert r_dir.status_code == 200
        assert mixed_u.id not in [row["id"] for row in r_dir.data["users"]]

        # Batch invite ignores disabled role
        owner_c = m["client_for_user"](m["ws_owner"], ws.id)
        owner_c.post(
            f"/api/v1/workspaces/{ws.id}/members/batch-import/",
            {"role_ids": [disabled_role.id], "role_code": "admin"},
            format="json",
        )
        assert not WorkspaceMember.objects.filter(workspace=ws, user=mixed_u).exists()

        # Routing & On-Call escalation role targets exclude disabled role
        rule = RoutingRule.objects.create(
            workspace=ws, name="R2 Rule", target_type="role", target_role_ids=[disabled_role.id]
        )
        primary, _team, recipients, _channels = resolve_routing_rule_targets(rule)
        assert primary is None and recipients == []
        ep = EscalationPolicy.objects.create(workspace=ws, name="R2 EP")
        step = EscalationStep.objects.create(
            policy=ep, step_order=1, target_type="role", target_role_ids=[disabled_role.id]
        )
        assert resolve_step_recipients(step) == []

    def test_r3_root_dept_stays_independent_and_ancestor_disable_preserves_child_direct_grant(self, db):
        from apps.workspace.grants import resolve_user_workspace_role, resolve_workspace_effective_user_ids

        m = _make_identity_matrix(db)
        sup_c = m["client_for_user"](m["superuser"])
        ws = m["ws_a"]

        # 1) Superuser in dept_eng (which has include_children ADMIN grant) creates root dept with sort=37
        ws.settings = {
            "rbac_grants": [
                {
                    "subject_type": "dept",
                    "subject_id": m["dept_eng"].id,
                    "role_code": WorkspaceRole.ADMIN,
                    "include_children": True,
                }
            ]
        }
        ws.save()
        r_root = sup_c.post(
            "/api/system/dept/",
            {"name": "Independent Root", "key": "indep-root", "parent": None, "sort": 37, "status": True},
            format="json",
        )
        assert r_root.status_code == 200
        root_dept = Dept.objects.get(key="indep-root")
        assert root_dept.parent_id is None
        assert root_dept.sort == 37

        u = m["auth_no_ws"]
        u.dept = root_dept
        u.save()
        assert resolve_user_workspace_role(u, ws.id) is None

        # 2) Child dept with omitted sort auto-increments under THAT parent (not superuser's dept)
        r_child = sup_c.post(
            "/api/system/dept/",
            {"name": "Root Child", "key": "indep-child", "parent": root_dept.id, "status": True},
            format="json",
        )
        assert r_child.status_code == 200
        child_dept = Dept.objects.get(key="indep-child")
        assert child_dept.parent_id == root_dept.id
        assert child_dept.sort == 1

        # 3) Circular parent update rejected
        r_cycle = sup_c.patch(f"/api/system/dept/{root_dept.id}/", {"parent": child_dept.id}, format="json")
        assert r_cycle.status_code == 400 or r_cycle.json().get("code") != 2000

        # 4) Disabling ancestor dept_eng revokes inherited ADMIN from dept_eng, while independent grant on active dept_ops stays effective
        u_ops = User.objects.create(username="r3_ops_u", name="Ops U", is_active=True, dept=m["dept_ops"])
        ws.settings = {
            "rbac_grants": [
                {
                    "subject_type": "dept",
                    "subject_id": m["dept_eng"].id,
                    "role_code": WorkspaceRole.ADMIN,
                    "include_children": True,
                },
                {
                    "subject_type": "dept",
                    "subject_id": m["dept_ops"].id,
                    "role_code": WorkspaceRole.MEMBER,
                    "include_children": False,
                },
            ]
        }
        ws.save()
        assert resolve_user_workspace_role(u_ops, ws.id) == WorkspaceRole.ADMIN
        m["dept_eng"].status = False
        m["dept_eng"].save()
        # Inherited ADMIN revoked; independent active child MEMBER preserved & forward/reverse resolvers agree
        assert resolve_user_workspace_role(u_ops, ws.id) == WorkspaceRole.MEMBER
        assert u_ops.id in resolve_workspace_effective_user_ids(ws.id)

    def test_r4_system_config_root_key_uniqueness_across_patch_move_and_batch(self, db):
        from unittest.mock import patch

        m = _make_identity_matrix(db)
        sup_c = m["client_for_user"](m["superuser"])

        # 1) Same-batch duplicate root keys rejected atomically with zero DB write and zero cache refresh
        group = {"title": "Dup Group", "parent": None, "key": "r4_dup_root"}
        with patch("application.dispatch.refresh_system_config") as mock_refresh:
            r_dup = sup_c.put("/api/system/system_config/save_content/", [group, group], format="json")
        assert r_dup.status_code == 400 or r_dup.json().get("code") != 2000
        assert not SystemConfig.objects.filter(key="r4_dup_root", parent=None).exists()
        assert mock_refresh.call_count == 0

        # 2) PATCH rename collision on root config rejected
        first = SystemConfig.objects.create(title="First R4", key="r4_first")
        second = SystemConfig.objects.create(title="Second R4", key="r4_second")
        r_patch = sup_c.patch(f"/api/system/system_config/{second.id}/", {"key": first.key}, format="json")
        assert r_patch.status_code == 400 or r_patch.json().get("code") != 2000
        second.refresh_from_db()
        assert second.key == "r4_second"

        # 3) Moving child config to root with colliding key rejected
        child = SystemConfig.objects.create(title="Child R4", key="r4_first", parent=second)
        r_move = sup_c.patch(f"/api/system/system_config/{child.id}/", {"parent": None}, format="json")
        assert r_move.status_code == 400 or r_move.json().get("code") != 2000
        child.refresh_from_db()
        assert child.parent_id == second.id

        # 4) Standard collection POST with array of duplicate root keys rejected atomically with zero DB write and zero cache refresh
        arr_root = {"key": "r4_post_array_root", "parent": None, "title": "Array Root"}
        with patch("application.dispatch.refresh_system_config") as mock_refresh_post:
            r_arr = sup_c.post("/api/system/system_config/", [arr_root, arr_root], format="json")
        assert r_arr.status_code == 400 or r_arr.json().get("code") != 2000
        assert SystemConfig.objects.filter(key="r4_post_array_root", parent=None).count() == 0
        assert mock_refresh_post.call_count == 0

    def test_r5_update_template_exports_selection_fields_and_roundtrips_without_data_loss(self, db):
        import io
        import warnings
        import openpyxl
        from django.core.files.uploadedfile import SimpleUploadedFile

        m = _make_identity_matrix(db)
        sup = m["superuser"]
        sup.gender = 2
        sup.role.set([m["role_admin"], m["role_dev"]])
        sup.save()
        orig_sup_pwd = sup.password

        inactive_u = User.objects.create(
            username="r5_inactive", name="Inactive User", gender=1, is_active=False, dept=m["dept_ops"]
        )
        inactive_u.set_password("InactiveKeep#123")
        inactive_u.save()
        orig_inactive_pwd = inactive_u.password

        sup_c = m["client_for_user"](sup)
        r_tpl = sup_c.get("/api/system/user/update_template/")
        assert r_tpl.status_code == 200

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            wb = openpyxl.load_workbook(io.BytesIO(r_tpl.content))
            rows = list(wb.active.values)
        openpyxl_table_warns = [w for w in caught if "Table" in str(w.message) or "column" in str(w.message).lower()]
        assert not openpyxl_table_warns, [str(w.message) for w in openpyxl_table_warns]

        sup_row = next(r for r in rows if r[1] == sup.id)
        assert sup_row[6:9] == ("女", "启用", m["dept_eng"].name)
        assert set(str(sup_row[9]).split(",")) == {m["role_admin"].name, m["role_dev"].name}

        inact_row = next(r for r in rows if r[1] == inactive_u.id)
        assert inact_row[6:9] == ("男", "禁用", m["dept_ops"].name)

        # Round-trip untouched update template back into import_data: preserves multi-roles (incl. space in "Org Admin"), inactive state, and passwords
        r_reimp = sup_c.post(
            "/api/system/user/import_data/",
            {"file": SimpleUploadedFile("roundtrip.xlsx", r_tpl.content)},
            format="multipart",
        )
        assert r_reimp.status_code == 200 and r_reimp.json().get("code") == 2000
        sup.refresh_from_db()
        inactive_u.refresh_from_db()
        assert sup.password == orig_sup_pwd
        assert set(sup.role.values_list("id", flat=True)) == {m["role_admin"].id, m["role_dev"].id}
        assert inactive_u.is_active is False
        assert inactive_u.password == orig_inactive_pwd

    def test_r5_same_name_depts_inactive_org_links_ambiguity_rejection_and_explicit_rebind(self, db):
        import io
        import openpyxl
        from django.core.files.uploadedfile import SimpleUploadedFile
        from apps.workspace.grants import resolve_user_workspace_role

        m = _make_identity_matrix(db)
        sup_c = m["client_for_user"](m["superuser"])
        ws = m["ws_a"]

        # 1) Two same-name "Support" depts under different parents; only right is mapped to ADMIN
        left = Dept.objects.create(name="Support", key="r5-sup-left", parent=m["dept_eng"], sort=10, status=True)
        services = Dept.objects.create(name="Services", key="r5-services", status=True)
        right = Dept.objects.create(name="Support", key="r5-sup-right", parent=services, sort=20, status=True)

        u = m["auth_no_ws"]
        u.dept = left
        u.save()
        ws.settings = {
            "rbac_grants": [
                {"subject_type": "dept", "subject_id": right.pk, "role_code": WorkspaceRole.ADMIN, "include_children": False}
            ]
        }
        ws.save()
        assert resolve_user_workspace_role(u, ws.pk) is None

        # Unmodified update_template round-trip MUST preserve dept=left and workspace role=None
        tpl_resp = sup_c.get("/api/system/user/update_template/")
        assert tpl_resp.status_code == 200
        r_same = sup_c.post(
            "/api/system/user/import_data/",
            {"file": SimpleUploadedFile("unmodified.xlsx", tpl_resp.content)},
            format="multipart",
        )
        assert r_same.status_code == 200 and r_same.json().get("code") == 2000
        u.refresh_from_db()
        assert u.dept_id == left.pk
        assert resolve_user_workspace_role(u, ws.pk) is None

        # 2) Inactive dept + mixed active/inactive roles MUST be preserved on unmodified round-trip
        u2 = m["ws_viewer"]
        u2.role.set([m["role_admin"], m["role_dev"]])
        m["role_dev"].status = False
        m["role_dev"].save()
        m["dept_ops"].status = False
        m["dept_ops"].save()
        before_u2 = (u2.dept_id, set(u2.role.values_list("id", flat=True)), u2.password)

        tpl_resp2 = sup_c.get("/api/system/user/update_template/")
        r_inact = sup_c.post(
            "/api/system/user/import_data/",
            {"file": SimpleUploadedFile("unmodified2.xlsx", tpl_resp2.content)},
            format="multipart",
        )
        assert r_inact.status_code == 200 and r_inact.json().get("code") == 2000
        u2.refresh_from_db()
        assert (u2.dept_id, set(u2.role.values_list("id", flat=True)), u2.password) == before_u2

        # 3) Ambiguous same-name dept without snapshot MUST be rejected (zero silent reassignment!)
        wb_ambig = openpyxl.Workbook()
        wb_ambig.active.append([
            "序号", "更新主键(勿改)", "登录账号", "用户名称", "用户邮箱", "手机号码",
            "用户性别", "帐号状态", "部门", "角色",
        ])
        wb_ambig.active.append([1, u.pk, u.username, u.name, None, None, "未知", "启用", "Support", None])
        buf_a = io.BytesIO()
        wb_ambig.save(buf_a)
        r_ambig = sup_c.post(
            "/api/system/user/import_data/",
            {"file": SimpleUploadedFile("ambig.xlsx", buf_a.getvalue())},
            format="multipart",
        )
        assert r_ambig.status_code == 400 or r_ambig.json().get("code") != 2000
        u.refresh_from_db()
        assert u.dept_id == left.pk

        # 4) Partial invalid role token in multi-role edit MUST be rejected atomically
        wb_bad_role = openpyxl.Workbook()
        wb_bad_role.active.append([
            "序号", "更新主键(勿改)", "登录账号", "用户名称", "用户邮箱", "手机号码",
            "用户性别", "帐号状态", "部门", "角色",
        ])
        wb_bad_role.active.append([1, u.pk, u.username, "ShouldNotCommit", None, None, "未知", "启用", None, f"{m['role_admin'].name},GhostRole"])
        buf_br = io.BytesIO()
        wb_bad_role.save(buf_br)
        r_br = sup_c.post(
            "/api/system/user/import_data/",
            {"file": SimpleUploadedFile("badrole.xlsx", buf_br.getvalue())},
            format="multipart",
        )
        assert r_br.status_code == 400 or r_br.json().get("code") != 2000
        u.refresh_from_db()
        assert u.name != "ShouldNotCommit"

        # 5) Explicit unambiguous rebind via full hierarchical path ("Services/Support") succeeds
        wb_rebind = openpyxl.Workbook()
        wb_rebind.active.append([
            "序号", "更新主键(勿改)", "登录账号", "用户名称", "用户邮箱", "手机号码",
            "用户性别", "帐号状态", "部门", "角色",
        ])
        wb_rebind.active.append([1, u.pk, u.username, u.name, None, None, "未知", "启用", "Services/Support", None])
        buf_rb = io.BytesIO()
        wb_rebind.save(buf_rb)
        r_rb = sup_c.post(
            "/api/system/user/import_data/",
            {"file": SimpleUploadedFile("rebind.xlsx", buf_rb.getvalue())},
            format="multipart",
        )
        assert r_rb.status_code == 200 and r_rb.json().get("code") == 2000
        u.refresh_from_db()
        assert u.dept_id == right.pk
        assert resolve_user_workspace_role(u, ws.pk) == WorkspaceRole.ADMIN

    def test_r7_operation_log_list_omits_heavy_payloads_and_detail_returns_scrubbed_body(self, db):
        m = _make_identity_matrix(db)
        sup_c = m["client_for_user"](m["superuser"])
        ol = OperationLog.objects.create(
            request_modular="system",
            request_path="/api/system/user/",
            request_method="POST",
            request_msg="updated token=TopSecretMsg123",
            request_body='{"password": "TopSecretBody456", "username": "alice"}',
            json_result='{"api_key": "TopSecretRes789", "code": 2000}',
        )

        # List endpoint must omit heavy request_body and json_result fields and still scrub request_msg
        r_list = sup_c.get("/api/system/operation_log/")
        assert r_list.status_code == 200
        list_row = next(item for item in r_list.json()["data"] if item["id"] == ol.id)
        assert "request_body" not in list_row
        assert "json_result" not in list_row
        assert "TopSecretMsg123" not in str(list_row)
        assert "TopSecretBody456" not in str(list_row)
        assert "TopSecretRes789" not in str(list_row)

        # Detail endpoint returns full scrubbed payloads
        r_det = sup_c.get(f"/api/system/operation_log/{ol.id}/")
        assert r_det.status_code == 200
        det = r_det.json()["data"]
        assert "request_body" in det and "alice" in str(det["request_body"])
        assert "json_result" in det
        assert "TopSecretBody456" not in str(det["request_body"])
        assert "TopSecretRes789" not in str(det["json_result"])

    # ------------------------------------------------------------------
    # Codex R3 Re-Audit Regressions: R10 (P1), R9, R4 DB-Constraint, Alert Comment Policy
    # ------------------------------------------------------------------

    def test_r10_login_lockout_preserves_last_active_superuser_and_locks_regular_user(self, db):
        import hashlib
        from application import dispatch

        m = _make_identity_matrix(db)
        base_parent, _ = SystemConfig.objects.update_or_create(
            key="base", parent=None, defaults={"title": "基础配置", "status": True}
        )
        SystemConfig.objects.update_or_create(
            key="captcha_state",
            parent=base_parent,
            defaults={"title": "开启验证码", "value": False, "status": True, "form_item_type": 9},
        )
        dispatch.refresh_system_config()

        sup = m["superuser"]
        regular = m["auth_no_ws"]
        anon = APIClient()
        wrong_md5 = hashlib.md5(b"WrongPwd#999").hexdigest()
        right_md5 = hashlib.md5(b"TestPass123!").hexdigest()

        # 1) Sole active superuser fails login 5 times -> MUST remain active & still able to sign in
        for _ in range(5):
            r_fail = anon.post("/api/login/", {"username": sup.username, "password": wrong_md5}, format="json")
            assert r_fail.status_code == 400 or r_fail.json().get("code") != 2000
        sup.refresh_from_db()
        assert sup.is_active is True
        assert User.objects.filter(is_superuser=True, is_active=True).count() == 1

        r_ok = anon.post("/api/login/", {"username": sup.username, "password": right_md5}, format="json")
        assert r_ok.status_code == 200 and r_ok.json().get("code") == 2000

        # 2) Regular user still locks on 5th failed login
        for _ in range(5):
            anon.post("/api/login/", {"username": regular.username, "password": wrong_md5}, format="json")
        regular.refresh_from_db()
        assert regular.is_active is False

        # 3) When a second active superuser exists, locking one superuser is allowed because 1 remains active
        sup2 = User.objects.create(
            username="r10_super2", name="Super2", is_superuser=True, is_staff=True, is_active=True
        )
        sup2.set_password("TestPass123!")
        sup2.save()
        for _ in range(5):
            anon.post("/api/login/", {"username": sup2.username, "password": wrong_md5}, format="json")
        sup2.refresh_from_db()
        sup.refresh_from_db()
        assert sup2.is_active is False
        assert sup.is_active is True

    def test_r9_role_import_resolver_never_freezes_queryset_cache(self, db):
        import io
        import openpyxl
        from django.core.files.uploadedfile import SimpleUploadedFile

        m = _make_identity_matrix(db)
        sup_c = m["client_for_user"](m["superuser"])
        target_u = m["ws_viewer"]

        # Step 1: Prime import_data once with unmodified update_template
        tpl1 = sup_c.get("/api/system/user/update_template/")
        assert tpl1.status_code == 200
        r_prime = sup_c.post(
            "/api/system/user/import_data/",
            {"file": SimpleUploadedFile("prime.xlsx", tpl1.content)},
            format="multipart",
        )
        assert r_prime.status_code == 200 and r_prime.json().get("code") == 2000

        # Step 2: Create a brand-new active role AFTER first import -> MUST be importable immediately
        fresh_role = Role.objects.create(name="Fresh R9 Role", key="fresh-r9-role", status=True)
        wb_new = openpyxl.Workbook()
        wb_new.active.append([
            "序号", "更新主键(勿改)", "登录账号", "用户名称", "用户邮箱", "手机号码",
            "用户性别", "帐号状态", "部门", "角色",
        ])
        wb_new.active.append([1, target_u.pk, target_u.username, target_u.name, None, None, "未知", "启用", None, fresh_role.name])
        buf_new = io.BytesIO()
        wb_new.save(buf_new)
        r_new = sup_c.post(
            "/api/system/user/import_data/",
            {"file": SimpleUploadedFile("fresh_role.xlsx", buf_new.getvalue())},
            format="multipart",
        )
        assert r_new.status_code == 200 and r_new.json().get("code") == 2000, r_new.content
        target_u.refresh_from_db()
        assert fresh_role.pk in set(target_u.role.values_list("id", flat=True))

        # Step 3: Disable an existing role AFTER first import -> MUST be rejected on explicit assignment
        m["role_dev"].status = False
        m["role_dev"].save()
        wb_dis = openpyxl.Workbook()
        wb_dis.active.append([
            "序号", "更新主键(勿改)", "登录账号", "用户名称", "用户邮箱", "手机号码",
            "用户性别", "帐号状态", "部门", "角色",
        ])
        wb_dis.active.append([1, target_u.pk, target_u.username, target_u.name, None, None, "未知", "启用", None, m["role_dev"].name])
        buf_dis = io.BytesIO()
        wb_dis.save(buf_dis)
        r_dis = sup_c.post(
            "/api/system/user/import_data/",
            {"file": SimpleUploadedFile("disabled_role.xlsx", buf_dis.getvalue())},
            format="multipart",
        )
        assert r_dis.status_code == 400 or r_dis.json().get("code") != 2000
        target_u.refresh_from_db()
        assert m["role_dev"].pk not in set(target_u.role.values_list("id", flat=True))

    def test_r4_db_level_root_key_unique_constraint_blocks_duplicate_roots_and_allows_child_reuse(self, db):
        from django.db import IntegrityError, transaction

        g1 = SystemConfig.objects.create(title="Root One", key="r4_db_key", parent=None)
        g2 = SystemConfig.objects.create(title="Root Two", key="r4_db_key_2", parent=None)
        assert g1.root_key == "r4_db_key"

        # DB-level unique constraint enforces root_key uniqueness even under direct ORM / concurrent READ COMMITTED inserts
        with pytest.raises(IntegrityError):
            with transaction.atomic():
                SystemConfig.objects.create(title="Root Dup", key="r4_db_key", parent=None)

        # Child configs under different parents reuse the same key cleanly (root_key=None)
        c1 = SystemConfig.objects.create(title="Child 1", key="shared_child_key", parent=g1)
        c2 = SystemConfig.objects.create(title="Child 2", key="shared_child_key", parent=g2)
        assert c1.root_key is None and c2.root_key is None

        # Moving a child to root sets root_key and collides at DB level if duplicate
        c1.key = "r4_db_key"
        c1.parent = None
        with pytest.raises(IntegrityError):
            with transaction.atomic():
                c1.save()

    def test_alert_comment_policy_unified_across_handle_batch_handle_and_batch_close(self, db):
        from django.utils import timezone
        from apps.alerts.models import Alert
        from apps.integrations.models import Integration

        m = _make_identity_matrix(db)
        ws = m["ws_a"]
        ws.settings = {
            "alert_policy": {
                "require_comment_actions": ["process", "close", "batch_close"],
                "min_comment_length": 5,
                "comment_exempt_roles": [],
                "batch_close_roles": ["owner", "admin", "member"],
            }
        }
        ws.save()
        now = timezone.now()
        integ = Integration.objects.create(workspace=ws, name="Comment Policy Src", adapter_type="prometheus")
        alert = Alert.objects.create(
            workspace=ws,
            integration=integ,
            fingerprint="cp-fp-1",
            title="CP Alert",
            severity="P1",
            first_fired_at=now,
            last_fired_at=now,
        )
        member_c = m["client_for_user"](m["ws_member"], ws.id)

        # Short comment rejected consistently across all 3 endpoints
        assert member_c.post(f"/api/v1/alerts/{alert.id}/handle/", {"action": "process", "comment": "abc"}, format="json").status_code == 400
        assert member_c.post("/api/v1/alerts/batch-handle/", {"alert_ids": [alert.id], "action": "process", "comment": "abc"}, format="json").status_code == 400
        assert member_c.post("/api/v1/alerts/batch-close/", {"alert_ids": [alert.id], "comment": "批量关闭"}, format="json").status_code == 400
        assert member_c.post("/api/v1/alerts/batch-close/", {"alert_ids": [alert.id], "comment": "abc"}, format="json").status_code == 400

        # Valid >= 5-char comment succeeds
        r_ok = member_c.post("/api/v1/alerts/batch-close/", {"alert_ids": [alert.id], "comment": "已确认扩容恢复正常"}, format="json")
        assert r_ok.status_code == 200
        alert.refresh_from_db()
        assert alert.handling_status == "closed"

    def test_dept_info_parent_with_sub_depts_returns_recursive_counts(self, db):
        m = _make_identity_matrix(db)
        sup_c = m["client_for_user"](m["superuser"])
        parent = Dept.objects.create(name="Parent Org", key="parent-org-info", status=True)
        child = Dept.objects.create(name="Child Org", key="child-org-info", parent=parent, status=True)
        grandchild = Dept.objects.create(name="Grandchild Org", key="grandchild-org-info", parent=child, status=True)
        User.objects.create(username="dept_info_u1", name="U1", is_active=True, dept=parent)
        User.objects.create(username="dept_info_u2", name="U2", is_active=True, dept=child)
        User.objects.create(username="dept_info_u3", name="U3", is_active=True, dept=grandchild)

        r_direct = sup_c.get(f"/api/system/dept/dept_info/?dept_id={parent.id}&show_all=0")
        assert r_direct.status_code == 200
        d0 = r_direct.json()["data"]
        assert d0["dept_user"] == 1
        assert d0["sub_dept_map"] == [{"name": "Child Org", "count": 2}]

        r_all = sup_c.get(f"/api/system/dept/dept_info/?dept_id={parent.id}&show_all=1")
        assert r_all.status_code == 200
        d1 = r_all.json()["data"]
        assert d1["dept_user"] == 3
        assert d1["sub_dept_map"] == [{"name": "Child Org", "count": 2}]

    def test_login_captcha_default_off_and_parity_across_status_string_and_stale_cache(self, db):
        import hashlib
        import json
        from pathlib import Path
        from django.conf import settings as django_settings
        from captcha.models import CaptchaStore
        from application import dispatch

        # 1. Fixture default MUST be disabled (value=False) with no required rule blocking switch=False
        fixture_path = Path(django_settings.BASE_DIR) / "core" / "system" / "fixtures" / "init_systemconfig.json"
        fixture_groups = json.loads(fixture_path.read_text(encoding="utf-8"))
        base_group = next(g for g in fixture_groups if g.get("key") == "base")
        captcha_fixture = next(c for c in base_group.get("children", []) if c.get("key") == "captcha_state")
        assert captcha_fixture["value"] is False
        assert captcha_fixture.get("rule") == []

        m = _make_identity_matrix(db)
        sup = m["superuser"]
        right_md5 = hashlib.md5(b"TestPass123!").hexdigest()
        anon = APIClient()

        base_parent, _ = SystemConfig.objects.update_or_create(
            key="base", parent=None, defaults={"title": "基础配置", "status": True}
        )

        # 2. Unconfigured captcha_state -> defaults to disabled, login succeeds without captcha
        SystemConfig.objects.filter(parent=base_parent, key="captcha_state").delete()
        r_cap0 = anon.get("/api/captcha/")
        assert r_cap0.status_code == 200 and r_cap0.json()["data"] == {}
        r_login0 = anon.post("/api/login/", {"username": sup.username, "password": right_md5}, format="json")
        assert r_login0.status_code == 200 and r_login0.json().get("code") == 2000

        # 3. Frontend-hidden (status=False) even when value=True -> init settings omits it AND login does NOT require captcha
        cfg, _ = SystemConfig.objects.update_or_create(
            key="captcha_state",
            parent=base_parent,
            defaults={"title": "开启验证码", "value": True, "status": False, "form_item_type": 9},
        )
        r_init1 = anon.get("/api/init/settings/")
        assert r_init1.status_code == 200 and "base.captcha_state" not in r_init1.json()["data"]
        r_cap1 = anon.get("/api/captcha/")
        assert r_cap1.status_code == 200 and r_cap1.json()["data"] == {}
        r_login1 = anon.post("/api/login/", {"username": sup.username, "password": right_md5}, format="json")
        assert r_login1.status_code == 200 and r_login1.json().get("code") == 2000

        # 4. String "false" value & stale in-memory SYSTEM_CONFIG (simulating multi-worker drift) -> disabled & fresh
        SystemConfig.objects.filter(pk=cfg.pk).update(status=True, value="false")
        django_settings.SYSTEM_CONFIG = {"base.captcha_state": True}
        dispatch._SYSTEM_CONFIG_STAMP_BY_SCHEMA["__default__"] = (-1, "stale")
        r_init2 = anon.get("/api/init/settings/")
        assert r_init2.status_code == 200 and r_init2.json()["data"]["base.captcha_state"] is False
        r_login2 = anon.post("/api/login/", {"username": sup.username, "password": right_md5}, format="json")
        assert r_login2.status_code == 200 and r_login2.json().get("code") == 2000

        # 5. Explicitly enabled (status=True, value=True) -> enforces captcha cleanly (400 without KeyError) & accepts valid code
        cfg.status = True
        cfg.value = True
        cfg.save()
        r_init3 = anon.get("/api/init/settings/")
        assert r_init3.status_code == 200 and r_init3.json()["data"]["base.captcha_state"] is True
        r_cap3 = anon.get("/api/captcha/")
        assert r_cap3.status_code == 200 and r_cap3.json()["data"].get("key")
        # Missing captcha / missing captchaKey returns clean ErrorResponse (code 4000, never 500 KeyError)
        r_missing = anon.post("/api/login/", {"username": sup.username, "password": right_md5}, format="json")
        assert r_missing.status_code == 200 and r_missing.json().get("code") == 4000
        assert "验证码" in str(r_missing.json().get("msg", ""))
        r_nokey = anon.post(
            "/api/login/",
            {"username": sup.username, "password": right_md5, "captcha": "abcd"},
            format="json",
        )
        assert r_nokey.status_code == 200 and r_nokey.json().get("code") == 4000
        assert "验证码" in str(r_nokey.json().get("msg", ""))
        cap_obj = CaptchaStore.objects.get(pk=r_cap3.json()["data"]["key"])
        r_ok = anon.post(
            "/api/login/",
            {
                "username": sup.username,
                "password": right_md5,
                "captcha": cap_obj.response,
                "captchaKey": cap_obj.id,
            },
            format="json",
        )
        assert r_ok.status_code == 200 and r_ok.json().get("code") == 2000
