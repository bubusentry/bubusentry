"""Sprint 5 Module 2.5 tests: configurable Workspace alert_policy, action-log audit editing, and Flashduty-style menu init."""
import pytest
from django.utils import timezone

from apps.alerts.models import Alert, AlertActionLog, AlertActionType, AlertHandlingStatus
from apps.integrations.models import AdapterType, AuthMode, Integration
from apps.workspace.fixtures.initialize import Initialize
from apps.workspace.models import Team, Workspace, WorkspaceMember, WorkspaceRole
from core.system.models import Role


@pytest.fixture
def integration_a(db, workspace_a):
    integ = Integration(
        workspace=workspace_a,
        name="Prom A",
        adapter_type=AdapterType.PROMETHEUS,
        auth_mode=AuthMode.TOKEN_HEADER,
    )
    integ.rotate_secret(save=False)
    integ.save()
    return integ


@pytest.fixture
def sample_alert(db, workspace_a, integration_a):
    now = timezone.now()
    return Alert.objects.create(
        workspace=workspace_a,
        integration=integration_a,
        fingerprint="fp-policy-001",
        title="Redis Memory High",
        severity="P1",
        host="10.0.1.50",
        status="firing",
        handling_status=AlertHandlingStatus.UNHANDLED,
        first_fired_at=now,
        last_fired_at=now,
    )


@pytest.fixture
def member_user(db, make_user, workspace_a):
    u = make_user("oncall_member")
    WorkspaceMember.objects.create(workspace=workspace_a, user=u, role_code=WorkspaceRole.MEMBER)
    return u


@pytest.mark.django_db
class TestWorkspaceAlertPolicyAndCapabilities:
    def test_my_permissions_includes_role_capabilities(
        self, client_for, alice, member_user, viewer_user, workspace_a
    ):
        # Owner (alice): exempt from comment by default, can batch close & edit logs
        res_owner = client_for(alice).get("/api/v1/workspaces/my-permissions/")
        assert res_owner.status_code == 200
        ws_owner = next(w for w in res_owner.data["workspaces"] if w["workspace_id"] == workspace_a.id)
        caps_owner = ws_owner["capabilities"]
        assert caps_owner["can_handle"] is True
        assert caps_owner["can_batch_close"] is True
        assert caps_owner["can_edit_action_comment"] is True
        assert caps_owner["is_comment_exempt"] is True
        assert caps_owner["required_comment_actions"] == []

        # Member: must comment on process/close by default, cannot batch close or edit others' logs
        res_mem = client_for(member_user).get("/api/v1/workspaces/my-permissions/")
        ws_mem = next(w for w in res_mem.data["workspaces"] if w["workspace_id"] == workspace_a.id)
        caps_mem = ws_mem["capabilities"]
        assert caps_mem["can_handle"] is True
        assert caps_mem["can_batch_close"] is False
        assert caps_mem["can_edit_action_comment"] is False
        assert caps_mem["is_comment_exempt"] is False
        assert set(caps_mem["required_comment_actions"]) == {"process", "close"}

        # Viewer: read-only
        res_viewer = client_for(viewer_user).get("/api/v1/workspaces/my-permissions/")
        ws_viewer = next(w for w in res_viewer.data["workspaces"] if w["workspace_id"] == workspace_a.id)
        caps_viewer = ws_viewer["capabilities"]
        assert caps_viewer["can_view"] is True
        assert caps_viewer["can_handle"] is False
        assert caps_viewer["can_batch_close"] is False

    def test_comment_requirement_and_admin_exemption_are_configurable(
        self, client_for, alice, member_user, workspace_a, sample_alert
    ):
        owner_client = client_for(alice, workspace_a.id)
        member_client = client_for(member_user, workspace_a.id)

        # 1. Default policy: member blocked when handling without comment
        r_mem_empty = member_client.post(
            f"/api/v1/alerts/{sample_alert.id}/handle/",
            {"action": "process", "comment": ""},
            format="json",
        )
        assert r_mem_empty.status_code == 400

        # 2. Default policy: owner (alice) is exempt and succeeds with empty comment
        r_owner_empty = owner_client.post(
            f"/api/v1/alerts/{sample_alert.id}/handle/",
            {"action": "process", "comment": ""},
            format="json",
        )
        assert r_owner_empty.status_code == 200
        assert r_owner_empty.data["handling_status"] == AlertHandlingStatus.PROCESSING

        # 3. Member cannot PATCH workspace alert-policy (403)
        r_forbidden = member_client.patch(
            f"/api/v1/workspaces/{workspace_a.id}/alert-policy/",
            {"policy": {"require_comment_actions": []}},
            format="json",
        )
        assert r_forbidden.status_code == 403

        # 4. Owner updates policy: min_comment_length=6 and removes owner from exempt list
        r_patch = owner_client.patch(
            f"/api/v1/workspaces/{workspace_a.id}/alert-policy/",
            {
                "policy": {
                    "require_comment_actions": ["close"],
                    "min_comment_length": 6,
                    "comment_exempt_roles": [],
                }
            },
            format="json",
        )
        assert r_patch.status_code == 200
        assert r_patch.data["policy"]["min_comment_length"] == 6
        assert r_patch.data["capabilities"]["required_comment_actions"] == ["close"]

        # Now member can `process` without comment, while even owner must give >=6 chars for `close`
        r_mem_ok = member_client.post(
            f"/api/v1/alerts/{sample_alert.id}/handle/",
            {"action": "process", "comment": ""},
            format="json",
        )
        assert r_mem_ok.status_code == 200

        r_owner_short = owner_client.post(
            f"/api/v1/alerts/{sample_alert.id}/handle/",
            {"action": "close", "comment": "短理由"},
            format="json",
        )
        assert r_owner_short.status_code == 400

        r_owner_valid = owner_client.post(
            f"/api/v1/alerts/{sample_alert.id}/handle/",
            {"action": "close", "comment": "已完成扩容与内存清理"},
            format="json",
        )
        assert r_owner_valid.status_code == 200

    def test_rbac_role_exemption_and_batch_close_permission(
        self, client_for, alice, member_user, workspace_a, sample_alert
    ):
        sre_role = Role.objects.create(name="SRE值班主管", key="sre_lead")
        member_user.role.add(sre_role)

        owner_client = client_for(alice, workspace_a.id)
        member_client = client_for(member_user, workspace_a.id)

        # Member initially cannot batch-close (403)
        r_denied = member_client.post(
            "/api/v1/alerts/batch-close/",
            {"alert_ids": [sample_alert.id], "comment": "batch"},
            format="json",
        )
        assert r_denied.status_code == 403

        # Grant batch_close & comment exemption via RBAC role ID
        owner_client.patch(
            f"/api/v1/workspaces/{workspace_a.id}/alert-policy/",
            {
                "policy": {
                    "comment_exempt_rbac_role_ids": [sre_role.id],
                    "batch_close_rbac_role_ids": [sre_role.id],
                }
            },
            format="json",
        )

        # Member with SRE Lead RBAC role can now batch-close even with empty comment
        r_ok = member_client.post(
            "/api/v1/alerts/batch-close/",
            {"alert_ids": [sample_alert.id], "comment": ""},
            format="json",
        )
        assert r_ok.status_code == 200
        assert r_ok.data["closed_count"] == 1

    def test_action_log_edit_preserves_audit_history_and_syncs_closed_reason(
        self, client_for, alice, member_user, workspace_a, sample_alert
    ):
        owner_client = client_for(alice, workspace_a.id)
        member_client = client_for(member_user, workspace_a.id)

        # Member closes alert with initial comment
        r_close = member_client.post(
            f"/api/v1/alerts/{sample_alert.id}/handle/",
            {"action": "close", "comment": "初步误报关闭"},
            format="json",
        )
        assert r_close.status_code == 200
        log = AlertActionLog.objects.filter(alert=sample_alert, action_type=AlertActionType.CLOSE).first()
        assert log is not None

        # Member cannot edit own log when allow_author_edit_own_comment=False
        r_mem_edit_denied = member_client.patch(
            f"/api/v1/alerts/{sample_alert.id}/action-logs/{log.id}/",
            {"comment": "试图篡改"},
            format="json",
        )
        assert r_mem_edit_denied.status_code == 403

        # Owner edits log -> succeeds, records edit_history, syncs Alert.closed_reason
        r_owner_edit = owner_client.patch(
            f"/api/v1/alerts/{sample_alert.id}/action-logs/{log.id}/",
            {"comment": "复盘确认：下游流量毛刺引发，已调大阈值"},
            format="json",
        )
        assert r_owner_edit.status_code == 200
        assert r_owner_edit.data["comment"] == "复盘确认：下游流量毛刺引发，已调大阈值"
        assert r_owner_edit.data["meta"]["edited"] is True
        history = r_owner_edit.data["meta"]["edit_history"]
        assert len(history) == 1
        assert history[0]["old_comment"] == "初步误报关闭"
        assert history[0]["new_comment"] == "复盘确认：下游流量毛刺引发，已调大阈值"

        sample_alert.refresh_from_db()
        assert sample_alert.closed_reason == "复盘确认：下游流量毛刺引发，已调大阈值"

        # Enable allow_author_edit_own_comment -> member can now edit their own log
        owner_client.patch(
            f"/api/v1/workspaces/{workspace_a.id}/alert-policy/",
            {"policy": {"allow_author_edit_own_comment": True}},
            format="json",
        )
        r_mem_edit_ok = member_client.patch(
            f"/api/v1/alerts/{sample_alert.id}/action-logs/{log.id}/",
            {"comment": "补充关联变更单 CHG-2026"},
            format="json",
        )
        assert r_mem_edit_ok.status_code == 200
        assert len(r_mem_edit_ok.data["meta"]["edit_history"]) == 2


@pytest.mark.django_db
class TestWorkspaceDefaultInitAndRetiredMenus:
    def test_workspace_default_init_is_idempotent_and_retired_menu_apis_404(self, client_for, superuser):
        # Sprint 18.5: Frontend navigation moved to single declarative catalog; DB Menu/RoleMenuPermission retired.
        Initialize().init_default_workspace_and_sample()
        Initialize().init_default_workspace_and_sample()

        ws = Workspace.objects.get(slug="default")
        assert Team.objects.filter(workspace=ws, name="SRE 值班一组").exists()
        assert Workspace.objects.filter(slug="default").count() == 1

        su = client_for(superuser)
        assert su.get("/api/system/menu/").status_code == 404
        assert su.get("/api/system/menu/web_router/").status_code == 404


@pytest.mark.django_db
class TestAlertBatchHandle:
    def test_batch_handle_all_statuses_policy_and_isolation(
        self, client_for, alice, member_user, viewer_user, workspace_a, workspace_b, integration_a
    ):
        now = timezone.now()
        alerts_a = [
            Alert.objects.create(
                workspace=workspace_a,
                integration=integration_a,
                fingerprint=f"fp-batch-a-{i}",
                title=f"Batch Alert {i}",
                severity="P1",
                host=f"10.0.9.{i}",
                status="firing",
                handling_status=AlertHandlingStatus.UNHANDLED,
                first_fired_at=now,
                last_fired_at=now,
            )
            for i in range(1, 4)
        ]
        integ_b = Integration(
            workspace=workspace_b,
            name="Prom B",
            adapter_type=AdapterType.PROMETHEUS,
            auth_mode=AuthMode.TOKEN_HEADER,
        )
        integ_b.rotate_secret(save=False)
        integ_b.save()
        alert_b = Alert.objects.create(
            workspace=workspace_b,
            integration=integ_b,
            fingerprint="fp-batch-b-1",
            title="Other WS Alert",
            severity="P2",
            host="10.0.8.1",
            status="firing",
            handling_status=AlertHandlingStatus.UNHANDLED,
            first_fired_at=now,
            last_fired_at=now,
        )

        ids_a = [a.id for a in alerts_a]
        owner_client = client_for(alice, workspace_a.id)
        member_client = client_for(member_user, workspace_a.id)
        viewer_client = client_for(viewer_user, workspace_a.id)

        # 1. Viewer cannot batch-handle (403)
        r_viewer = viewer_client.post(
            "/api/v1/alerts/batch-handle/",
            {"alert_ids": ids_a, "action": "observe", "comment": "viewer try"},
            format="json",
        )
        assert r_viewer.status_code == 403

        # 2. Member blocked by workspace comment policy on `process` with empty comment
        r_mem_empty = member_client.post(
            "/api/v1/alerts/batch-handle/",
            {"alert_ids": ids_a, "action": "process", "comment": ""},
            format="json",
        )
        assert r_mem_empty.status_code == 400

        # 3. Member succeeds on `process` with comment; cross-workspace alert_b is NOT touched
        r_proc = member_client.post(
            "/api/v1/alerts/batch-handle/",
            {"alert_ids": ids_a + [alert_b.id], "action": "process", "comment": "统一排查中"},
            format="json",
        )
        assert r_proc.status_code == 200
        assert r_proc.data["updated_count"] == 3
        assert set(r_proc.data["alert_ids"]) == set(ids_a)
        assert r_proc.data["handling_status"] == AlertHandlingStatus.PROCESSING
        for a in alerts_a:
            a.refresh_from_db()
            assert a.handling_status == AlertHandlingStatus.PROCESSING
            assert a.handled_by_id == member_user.id
            log = AlertActionLog.objects.filter(alert=a, action_type=AlertActionType.PROCESS).first()
            assert log is not None
            assert log.comment == "统一排查中"
            assert log.meta.get("batch") is True
            assert log.meta.get("batch_size") == 3
        alert_b.refresh_from_db()
        assert alert_b.handling_status == AlertHandlingStatus.UNHANDLED

        # 4. Batch `observe`, `ignore`, `reopen`, `close`
        r_obs = member_client.post(
            "/api/v1/alerts/batch-handle/",
            {"alert_ids": ids_a, "action": "observe", "comment": "批量观察"},
            format="json",
        )
        assert r_obs.status_code == 200
        assert all(
            Alert.objects.get(pk=aid).handling_status == AlertHandlingStatus.OBSERVING for aid in ids_a
        )

        r_ign = member_client.post(
            "/api/v1/alerts/batch-handle/",
            {"alert_ids": ids_a, "action": "ignore", "comment": "批量忽略误报"},
            format="json",
        )
        assert r_ign.status_code == 200
        for aid in ids_a:
            a = Alert.objects.get(pk=aid)
            assert a.handling_status == AlertHandlingStatus.CLOSED
            assert a.closed_reason == "批量忽略误报"
            assert a.closed_at is not None

        r_reopen = owner_client.post(
            "/api/v1/alerts/batch-handle/",
            {"alert_ids": ids_a, "action": "reopen", "comment": "复发重开"},
            format="json",
        )
        assert r_reopen.status_code == 200
        for aid in ids_a:
            a = Alert.objects.get(pk=aid)
            assert a.handling_status == AlertHandlingStatus.UNHANDLED
            assert a.closed_at is None
            assert a.closed_reason == ""

        r_close = owner_client.post(
            "/api/v1/alerts/batch-handle/",
            {"alert_ids": ids_a, "action": "close", "comment": "统一确认恢复关闭"},
            format="json",
        )
        assert r_close.status_code == 200
        for aid in ids_a:
            a = Alert.objects.get(pk=aid)
            assert a.handling_status == AlertHandlingStatus.CLOSED
            assert a.closed_reason == "统一确认恢复关闭"

