"""Tests for retired legacy menu endpoints and Workspace RBAC Role/Dept dynamic auto-grants."""
import pytest
from django.utils import timezone

from apps.alerts.models import Alert, AlertHandlingStatus
from apps.integrations.models import AdapterType, AuthMode, Integration
from apps.workspace.models import WorkspaceMember, WorkspaceRole
from core.system.models import Dept, Role


@pytest.mark.django_db
class TestRetiredMenuEndpointsRemoved:
    def test_legacy_web_router_and_role_menu_endpoints_return_404(self, client_for, superuser, make_user):
        regular = make_user("libin_test")
        assert client_for(regular).get("/api/system/menu/web_router/").status_code == 404
        assert (
            client_for(superuser)
            .put("/api/system/role_menu_button_permission/set_role_menu/", {}, format="json")
            .status_code
            == 404
        )


@pytest.mark.django_db
class TestWorkspaceRbacAutoGrants:
    def _create_alert(self, workspace):
        integ = Integration(
            workspace=workspace,
            name="Prom Grants",
            adapter_type=AdapterType.PROMETHEUS,
            auth_mode=AuthMode.TOKEN_HEADER,
        )
        integ.rotate_secret(save=False)
        integ.save()
        now = timezone.now()
        return Alert.objects.create(
            workspace=workspace,
            integration=integ,
            fingerprint="fp-rbac-grant-1",
            title="DB Connections High",
            severity="P1",
            host="10.0.2.88",
            status="firing",
            handling_status=AlertHandlingStatus.UNHANDLED,
            first_fired_at=now,
            last_fired_at=now,
        )

    def test_rbac_role_auto_grant_grants_readonly_access_without_direct_membership(
        self, client_for, alice, make_user, workspace_a
    ):
        alert = self._create_alert(workspace_a)
        mgr_role = Role.objects.create(name="技术经理", key="read_mgr")
        user = make_user("mgr_user")
        user.role.add(mgr_role)

        # Before grant: user has no access to workspace_a
        assert client_for(user).get("/api/v1/workspaces/my-permissions/").data["workspaces"] == []
        assert client_for(user, workspace_a.id).get("/api/v1/alerts/").status_code == 403

        # Admin (alice) configures RBAC role auto-grant: 技术经理 -> viewer
        res_put = client_for(alice).put(
            f"/api/v1/workspaces/{workspace_a.id}/rbac-grants/",
            {
                "grants": [
                    {
                        "subject_type": "role",
                        "subject_id": mgr_role.id,
                        "role_code": "viewer",
                        "note": "技术经理默认只读",
                    }
                ]
            },
            format="json",
        )
        assert res_put.status_code == 200
        assert len(res_put.data["grants"]) == 1
        assert res_put.data["grants"][0]["subject_name"] == "技术经理"
        assert res_put.data["grants"][0]["user_count"] == 1

        # Now user automatically sees workspace_a in my-permissions & workspace list
        perms = client_for(user).get("/api/v1/workspaces/my-permissions/")
        assert perms.status_code == 200
        assert len(perms.data["workspaces"]) == 1
        ws_entry = perms.data["workspaces"][0]
        assert ws_entry["workspace_id"] == workspace_a.id
        assert ws_entry["role_code"] == WorkspaceRole.VIEWER
        assert ws_entry["grant_source"] == "rbac_role"
        assert ws_entry["capabilities"]["can_view"] is True
        assert ws_entry["capabilities"]["can_handle"] is False
        assert ws_entry["capabilities"]["can_configure"] is False

        # Can read alerts
        alerts_resp = client_for(user, workspace_a.id).get("/api/v1/alerts/")
        assert alerts_resp.status_code == 200
        assert alerts_resp.data["count"] == 1

        # Cannot handle alert (403) or mutate workspace rbac-grants (403) or add members (403)
        assert (
            client_for(user, workspace_a.id)
            .post(f"/api/v1/alerts/{alert.id}/handle/", {"action": "process", "comment": "try"}, format="json")
            .status_code
            == 403
        )
        assert (
            client_for(user)
            .put(f"/api/v1/workspaces/{workspace_a.id}/rbac-grants/", {"grants": []}, format="json")
            .status_code
            == 403
        )
        assert (
            client_for(user)
            .post(
                f"/api/v1/workspaces/{workspace_a.id}/members/",
                {"user_id": alice.id, "role_code": "viewer"},
                format="json",
            )
            .status_code
            == 403
        )

    def test_rbac_dept_recursive_grant_and_highest_role_merge(
        self, client_for, alice, make_user, workspace_a
    ):
        root_dept = Dept.objects.create(name="技术部", key="tech")
        sub_dept = Dept.objects.create(name="运维组", key="ops", parent=root_dept)

        ops_user = make_user("ops_sub_user")
        ops_user.dept = sub_dept
        ops_user.save(update_fields=["dept"])

        # Grant root_dept (include_children=True) -> member
        res = client_for(alice).put(
            f"/api/v1/workspaces/{workspace_a.id}/rbac-grants/",
            {
                "grants": [
                    {
                        "subject_type": "dept",
                        "subject_id": root_dept.id,
                        "role_code": "member",
                        "include_children": True,
                    }
                ]
            },
            format="json",
        )
        assert res.status_code == 200
        assert res.data["grants"][0]["user_count"] == 1

        # Sub-dept user inherits `member`
        perms = client_for(ops_user).get("/api/v1/workspaces/my-permissions/")
        assert perms.data["workspaces"][0]["role_code"] == WorkspaceRole.MEMBER
        assert perms.data["workspaces"][0]["grant_source"] == "rbac_dept"

        # If ops_user also has a direct `viewer` membership, highest privilege (`member`) wins
        WorkspaceMember.objects.create(workspace=workspace_a, user=ops_user, role_code=WorkspaceRole.VIEWER)
        perms2 = client_for(ops_user).get("/api/v1/workspaces/my-permissions/")
        assert perms2.data["workspaces"][0]["role_code"] == WorkspaceRole.MEMBER

        # If ops_user is upgraded to direct `admin`, direct `admin` wins over dept `member`
        WorkspaceMember.objects.filter(workspace=workspace_a, user=ops_user).update(role_code=WorkspaceRole.ADMIN)
        perms3 = client_for(ops_user).get("/api/v1/workspaces/my-permissions/")
        assert perms3.data["workspaces"][0]["role_code"] == WorkspaceRole.ADMIN
        assert perms3.data["workspaces"][0]["grant_source"] == "direct"
