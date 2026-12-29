"""End-to-end tests for RBAC (Users / Dept / Role) <-> Team <-> OnCallSchedule <-> Escalation <-> Routing <-> IM linkage."""
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone

from apps.alerts.models import RawEvent
from apps.incidents.models import Incident, RoutingRule, RoutingTargetType
from apps.integrations.models import AdapterType, Integration
from apps.notifications.crypto_config import encrypt_channel_config
from apps.notifications.models import (
    NotificationChannel,
    NotificationChannelType,
    NotificationLog,
    NotificationLogStatus,
)
from apps.oncall.engine import resolve_step_recipients
from apps.oncall.models import EscalationPolicy, EscalationStep, EscalationTargetType, OnCallLayer, OnCallSchedule
from apps.pipeline.tasks import process_raw_event
from apps.workspace.models import Team, WorkspaceMember
from core.system.models import Dept, Role

User = get_user_model()


def _mock_http_ok():
    resp = MagicMock()
    resp.status_code = 200
    resp.content = b'{"errcode": 0}'
    resp.text = '{"errcode": 0}'
    resp.json.return_value = {"errcode": 0}
    return resp


@pytest.mark.django_db
def test_rbac_dept_role_team_org_directory_and_batch_import(workspace_a, alice, bob, client_for):
    # Create RBAC Dept tree (Parent -> Child) & Role
    parent_dept = Dept.objects.create(name="基础设施中心", key="infra_center", status=True)
    child_dept = Dept.objects.create(name="SRE 运维组", key="sre_group", parent=parent_dept, status=True)
    sre_role = Role.objects.create(name="SRE 应急值班长", key="sre_commander", status=True)

    bob.dept = child_dept
    bob.save(update_fields=["dept"])
    bob.role.add(sre_role)

    client = client_for(alice, workspace_a.id)

    # 1. Create Team linked to parent_dept + sre_role -> effective_member_count includes bob recursively!
    team_resp = client.post(
        f"/api/v1/workspaces/{workspace_a.id}/teams/",
        {
            "name": "SRE 值班一组",
            "description": "核心交易保障",
            "linked_dept_ids": [parent_dept.id],
            "linked_role_ids": [sre_role.id],
        },
        format="json",
    )
    assert team_resp.status_code == 201
    assert team_resp.data["effective_member_count"] == 1
    assert team_resp.data["linked_depts_info"][0]["name"] == "基础设施中心"
    assert team_resp.data["linked_roles_info"][0]["name"] == "SRE 应急值班长"

    # 2. Unified org-directory returns depts/roles with reverse `linked_teams` showing "SRE 值班一组"
    dir_resp = client.get(f"/api/v1/workspaces/org-directory/?workspace_id={workspace_a.id}")
    assert dir_resp.status_code == 200
    dept_map = {d["id"]: d for d in dir_resp.data["depts"]}
    role_map = {r["id"]: r for r in dir_resp.data["roles"]}
    assert dept_map[parent_dept.id]["user_count"] == 1
    assert dept_map[parent_dept.id]["linked_teams"][0]["name"] == "SRE 值班一组"
    assert role_map[sre_role.id]["user_count"] == 1
    assert role_map[sre_role.id]["linked_teams"][0]["name"] == "SRE 值班一组"

    # 3. Batch-import workspace members by parent_dept -> bob is automatically added
    assert not WorkspaceMember.objects.filter(workspace=workspace_a, user=bob).exists()
    imp_resp = client.post(
        f"/api/v1/workspaces/{workspace_a.id}/members/batch-import/",
        {"dept_ids": [parent_dept.id], "role_code": "member"},
        format="json",
    )
    assert imp_resp.status_code == 200
    assert imp_resp.data["added"] == 1
    assert WorkspaceMember.objects.filter(workspace=workspace_a, user=bob).exists()


@pytest.mark.django_db(transaction=True)
@patch("apps.notifications.notifiers.providers.requests.post")
def test_routing_schedule_im_inheritance_and_rbac_dept_role_targets(mock_post, workspace_a, alice, bob):
    mock_post.return_value = _mock_http_ok()

    dept = Dept.objects.create(name="支付研发部", key="pay_dev", status=True)
    role = Role.objects.create(name="P0 管理员", key="p0_admin", status=True)
    bob.dept = dept
    bob.save(update_fields=["dept"])
    bob.role.add(role)

    integration = Integration.objects.create(
        workspace=workspace_a, name="Prom", adapter_type=AdapterType.PROMETHEUS
    )
    im_channel = NotificationChannel.objects.create(
        workspace=workspace_a,
        name="SRE 企微通知群",
        channel_type=NotificationChannelType.WECOM_BOT,
        config=encrypt_channel_config({"webhook_url": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=k1"}),
    )

    # 1. OnCallSchedule binds default IM channel directly
    sched = OnCallSchedule.objects.create(
        workspace=workspace_a,
        name="核心一线排班",
        notify_channel_ids=[im_channel.id],
    )
    OnCallLayer.objects.create(
        schedule=sched,
        name="主值班",
        rotation_type="daily",
        rotation_interval=1,
        handoff_hour=0,
        start_time=timezone.now() - timedelta(days=1),
        user_ids=[bob.id],
    )

    # 2. RoutingRule targets `schedule` directly WITHOUT duplicating notify_channel_ids -> inherits from schedule!
    RoutingRule.objects.create(
        workspace=workspace_a,
        name="直连排班表路由",
        priority=10,
        matchers=[{"key": "service", "op": "=", "value": "checkout"}],
        group_by_keys=["service"],
        group_wait_seconds=0,
        target_type=RoutingTargetType.SCHEDULE,
        target_schedule=sched,
        notify_channel_ids=[],
        notify_on_ack=True,
        notify_on_resolve=True,
    )

    raw = RawEvent.objects.create(
        workspace=workspace_a,
        integration=integration,
        payload={
            "status": "firing",
            "alerts": [
                {
                    "status": "firing",
                    "labels": {"alertname": "CheckoutDown", "severity": "critical", "service": "checkout"},
                    "annotations": {"summary": "Checkout error"},
                }
            ],
        },
    )
    process_raw_event(raw.id)
    inc = Incident.objects.get(workspace=workspace_a)
    assert inc.assignee_id == bob.id
    assert NotificationLog.objects.filter(
        incident=inc, channel=im_channel, status=NotificationLogStatus.SUCCESS
    ).count() == 1

    # 2b. Ack & resolve sync notifications back to the same IM channel when enabled on RoutingRule
    from apps.incidents.service import ack_incident, resolve_incident

    ack_incident(inc, actor=bob, comment="正在紧急排查")
    assert NotificationLog.objects.filter(
        incident=inc, channel=im_channel, status=NotificationLogStatus.SUCCESS
    ).count() == 2

    resolve_incident(inc, actor=bob, comment="已回滚恢复")
    assert NotificationLog.objects.filter(
        incident=inc, channel=im_channel, status=NotificationLogStatus.SUCCESS
    ).count() == 3

    # 3. EscalationStep resolving RBAC Dept & Role directly
    policy = EscalationPolicy.objects.create(workspace=workspace_a, name="RBAC 部门角色升级")
    dept_step = EscalationStep.objects.create(
        policy=policy,
        step_order=1,
        delay_minutes=0,
        target_type=EscalationTargetType.DEPT,
        target_dept_ids=[dept.id],
        notify_channel_ids=[im_channel.id],
    )
    role_step = EscalationStep.objects.create(
        policy=policy,
        step_order=2,
        delay_minutes=10,
        target_type=EscalationTargetType.ROLE,
        target_role_ids=[role.id],
        notify_channel_ids=[im_channel.id],
    )
    assert [u.id for u in resolve_step_recipients(dept_step)] == [bob.id]
    assert [u.id for u in resolve_step_recipients(role_step)] == [bob.id]


@pytest.mark.django_db
def test_rbac_user_list_includes_superusers_and_guards_deletion():
    """Superusers created via createsuperuser must be visible in UserViewSet for superusers,
    while non-superusers cannot see them and self-deletion is blocked."""
    from rest_framework.test import APIClient, APIRequestFactory
    from core.system.views.user import UserViewSet

    Role.objects.get_or_create(name="管理员", defaults={"key": "admin"})
    su1 = User.objects.create_superuser(username="cli_su1", email="su1@example.com", password="Password123!")
    su2 = User.objects.create_superuser(username="cli_su2", email="su2@example.com", password="Password123!")
    normal = User.objects.create_user(username="normal_u1", password="Password123!", name="普通用户")

    client = APIClient()
    client.force_authenticate(user=su1)
    resp = client.get("/api/system/user/")
    assert resp.status_code == 200
    usernames = {item["username"] for item in resp.json()["data"]}
    assert {"cli_su1", "cli_su2", "normal_u1"}.issubset(usernames)

    # Self-delete should be rejected
    del_self = client.delete(f"/api/system/user/{su1.id}/")
    assert del_self.json().get("code") == 400
    assert User.objects.filter(pk=su1.pk).exists()

    # Non-superuser cannot see superusers in queryset
    req = APIRequestFactory().get("/api/system/user/")
    req.user = normal
    view = UserViewSet()
    view.request = req
    qs_usernames = set(view.get_queryset().values_list("username", flat=True))
    assert "normal_u1" in qs_usernames
    assert "cli_su1" not in qs_usernames
    assert "cli_su2" not in qs_usernames
