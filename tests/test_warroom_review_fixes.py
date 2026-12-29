"""Regression suite for War Room / ChatOps review findings WR-01 through WR-10 (2026-12-20)."""
from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APIClient

from apps.alerts.models import Alert, AlertHandlingStatus, AlertStatus
from apps.incidents.models import (
    Incident,
    IncidentStatus,
    IncidentTimeline,
    IncidentWarRoom,
    RoutingRule,
    RoutingTargetType,
    TimelineEventType,
    WarRoomStatus,
)
from apps.incidents.service import resolve_incident, route_and_group_alert
from apps.incidents.warroom import (
    archive_incident_warroom,
    create_incident_warroom,
    handle_warroom_chatops_command,
    notify_warroom_im,
)
from apps.integrations.models import AdapterType, AuthMode, Integration
from apps.notifications.models import (
    NotificationChannel,
    NotificationChannelType,
    NotificationLog,
    NotificationLogStatus,
    UserNotificationProfile,
)
from apps.notifications.notifiers.base import NotificationResult
from apps.workflows.engine import execute_workflow
from apps.workflows.models import EventWorkflow, WorkflowTriggerEvent
from apps.workspace.models import Team, TeamMember, Workspace, WorkspaceMember, WorkspaceRole

User = get_user_model()


@pytest.fixture
def wr_env(db):
    cache.clear()
    owner = User.objects.create_user(username="wr_owner", password="Password123!", name="WR管理员")
    member = User.objects.create_user(username="wr_member", password="Password123!", name="WR值班员")
    viewer = User.objects.create_user(username="wr_viewer", password="Password123!", name="WR只读")

    ws_a = Workspace.objects.create(name="WR空间A", slug="wr-ws-a")
    ws_b = Workspace.objects.create(name="WR空间B", slug="wr-ws-b")

    WorkspaceMember.objects.create(workspace=ws_a, user=owner, role_code=WorkspaceRole.OWNER)
    WorkspaceMember.objects.create(workspace=ws_a, user=member, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws_a, user=viewer, role_code=WorkspaceRole.VIEWER)
    WorkspaceMember.objects.create(workspace=ws_b, user=owner, role_code=WorkspaceRole.OWNER)

    UserNotificationProfile.objects.create(user=member, wecom_userid="wx_member", feishu_userid="fs_member")
    UserNotificationProfile.objects.create(user=viewer, wecom_userid="wx_viewer", feishu_userid="fs_viewer")
    UserNotificationProfile.objects.create(user=owner, wecom_userid="wx_owner", feishu_userid="fs_owner")

    team = Team.objects.create(workspace=ws_a, name="WR团队")
    TeamMember.objects.create(team=team, user=member, is_leader=True)
    TeamMember.objects.create(team=team, user=owner)

    integ = Integration(
        workspace=ws_a,
        name="Prom-WR",
        adapter_type=AdapterType.PROMETHEUS,
        auth_mode=AuthMode.TOKEN_HEADER,
    )
    integ.rotate_secret(save=False)
    integ.save()

    ch_wecom_a = NotificationChannel.objects.create(
        workspace=ws_a,
        name="企微群A",
        channel_type=NotificationChannelType.WECOM_AIBOT,
        config={"bot_id": "b1", "secret": "s1", "chatid": "shared_chat_100"},
        is_active=True,
    )
    ch_wecom_b = NotificationChannel.objects.create(
        workspace=ws_b,
        name="企微群B",
        channel_type=NotificationChannelType.WECOM_AIBOT,
        config={"bot_id": "b2", "secret": "s2", "chatid": "shared_chat_100"},
        is_active=True,
    )
    ch_feishu_x = NotificationChannel.objects.create(
        workspace=ws_a,
        name="飞书渠道X",
        channel_type=NotificationChannelType.FEISHU_WS,
        config={"app_id": "fx", "app_secret": "sx", "chat_id": "oc_group_x"},
        is_active=True,
    )
    ch_feishu_y = NotificationChannel.objects.create(
        workspace=ws_a,
        name="飞书渠道Y",
        channel_type=NotificationChannelType.FEISHU_WS,
        config={"app_id": "fy", "app_secret": "sy", "chat_id": "oc_group_y"},
        is_active=True,
    )

    client = APIClient()
    client.force_authenticate(user=owner)
    client.credentials(HTTP_X_WORKSPACE_ID=str(ws_a.id))

    return {
        "owner": owner,
        "member": member,
        "viewer": viewer,
        "ws_a": ws_a,
        "ws_b": ws_b,
        "team": team,
        "integ": integ,
        "ch_wecom_a": ch_wecom_a,
        "ch_wecom_b": ch_wecom_b,
        "ch_feishu_x": ch_feishu_x,
        "ch_feishu_y": ch_feishu_y,
        "client": client,
    }


def _make_incident(ws, no: str, title: str, assignee=None, team=None) -> Incident:
    return Incident.objects.create(
        workspace=ws,
        incident_no=no,
        group_key=f"gk-{no}",
        title=title,
        severity="P1",
        status=IncidentStatus.TRIGGERED,
        assignee=assignee,
        team=team,
        triggered_at=timezone.now() - timedelta(minutes=5),
    )


@pytest.mark.django_db
def test_wr01_chatops_requires_active_channel_tenant_scope_and_member_rbac(wr_env):
    inc_a = _make_incident(wr_env["ws_a"], "INC-WR01-A", "A空间故障", assignee=wr_env["member"])
    inc_b = _make_incident(wr_env["ws_b"], "INC-WR01-B", "B空间故障", assignee=wr_env["owner"])
    alert_a = Alert.objects.create(
        workspace=wr_env["ws_a"],
        integration=wr_env["integ"],
        incident=inc_a,
        fingerprint="fp-wr01-a",
        title="A空间告警",
        severity="P1",
        status=AlertStatus.FIRING,
        first_fired_at=timezone.now(),
        last_fired_at=timezone.now(),
    )

    IncidentWarRoom.objects.create(
        workspace=wr_env["ws_a"],
        incident=inc_a,
        channel=wr_env["ch_wecom_a"],
        platform="wecom",
        chat_id="shared_chat_100",
        chat_name="A作战室",
        status=WarRoomStatus.ACTIVE,
    )
    IncidentWarRoom.objects.create(
        workspace=wr_env["ws_b"],
        incident=inc_b,
        channel=wr_env["ch_wecom_b"],
        platform="wecom",
        chat_id="shared_chat_100",
        chat_name="B作战室",
        status=WarRoomStatus.ACTIVE,
    )

    # 1) Missing channel_id -> rejected
    r_no_ch = handle_warroom_chatops_command(
        chat_id="shared_chat_100", text="/resolve 尝试无渠道关单", external_user_id="wx_member", platform="wecom"
    )
    assert r_no_ch["ok"] is False and r_no_ch["matched"] is False

    # 2) Unbound external_user_id (actor=None) -> rejected, incident & alert untouched
    r_unbound = handle_warroom_chatops_command(
        channel_id=wr_env["ch_wecom_a"].id,
        chat_id="shared_chat_100",
        text="/resolve 陌生人关单",
        external_user_id="wx_stranger_unknown",
        platform="wecom",
    )
    assert r_unbound["ok"] is False
    assert "未绑定" in r_unbound["reply"]
    inc_a.refresh_from_db()
    alert_a.refresh_from_db()
    assert inc_a.status == IncidentStatus.TRIGGERED
    assert alert_a.handling_status != AlertHandlingStatus.CLOSED

    # 3) VIEWER role can run /status, but CANNOT /resolve
    r_viewer_status = handle_warroom_chatops_command(
        channel_id=wr_env["ch_wecom_a"].id,
        chat_id="shared_chat_100",
        text="/status",
        external_user_id="wx_viewer",
        platform="wecom",
    )
    assert r_viewer_status["ok"] is True

    r_viewer_resolve = handle_warroom_chatops_command(
        channel_id=wr_env["ch_wecom_a"].id,
        chat_id="shared_chat_100",
        text="/resolve 只读用户越权",
        external_user_id="wx_viewer",
        platform="wecom",
    )
    assert r_viewer_resolve["ok"] is False
    assert "权限" in r_viewer_resolve["reply"]
    inc_a.refresh_from_db()
    assert inc_a.status == IncidentStatus.TRIGGERED

    # 4) Cross-workspace isolation: ch_wecom_b resolves ONLY inc_b, never inc_a
    r_b = handle_warroom_chatops_command(
        channel_id=wr_env["ch_wecom_b"].id,
        chat_id="shared_chat_100",
        text="/resolve B空间正常恢复",
        external_user_id="wx_owner",
        platform="wecom",
    )
    assert r_b["ok"] is True
    inc_a.refresh_from_db()
    inc_b.refresh_from_db()
    assert inc_b.status == IncidentStatus.RESOLVED
    assert inc_a.status == IncidentStatus.TRIGGERED


@pytest.mark.django_db
def test_wr02_multi_active_incidents_in_shared_chat_require_disambiguation(wr_env):
    inc1 = _make_incident(wr_env["ws_a"], "INC-WR02-001", "数据库抖动", assignee=wr_env["member"])
    inc2 = _make_incident(wr_env["ws_a"], "INC-WR02-002", "网关502", assignee=wr_env["member"])
    for inc in (inc1, inc2):
        IncidentWarRoom.objects.create(
            workspace=wr_env["ws_a"],
            incident=inc,
            channel=wr_env["ch_wecom_a"],
            platform="wecom",
            chat_id="shared_chat_100",
            chat_name=inc.title,
            status=WarRoomStatus.ACTIVE,
        )

    # Ambiguous /resolve without incident_no must be refused with candidate list
    amb = handle_warroom_chatops_command(
        channel_id=wr_env["ch_wecom_a"].id,
        chat_id="shared_chat_100",
        text="/resolve 已恢复",
        external_user_id="wx_member",
        platform="wecom",
    )
    assert amb["ok"] is False
    assert "INC-WR02-001" in amb["reply"] and "INC-WR02-002" in amb["reply"]
    inc1.refresh_from_db()
    inc2.refresh_from_db()
    assert inc1.status == IncidentStatus.TRIGGERED
    assert inc2.status == IncidentStatus.TRIGGERED

    # Explicit target resolves ONLY INC-WR02-001
    targeted = handle_warroom_chatops_command(
        channel_id=wr_env["ch_wecom_a"].id,
        chat_id="shared_chat_100",
        text="/resolve INC-WR02-001 数据库已恢复",
        external_user_id="wx_member",
        platform="wecom",
    )
    assert targeted["ok"] is True
    inc1.refresh_from_db()
    inc2.refresh_from_db()
    assert inc1.status == IncidentStatus.RESOLVED
    assert inc2.status == IncidentStatus.TRIGGERED


@pytest.mark.django_db
def test_wr03_switching_feishu_channel_resets_stale_chat_id(wr_env):
    from apps.notifications.notifiers.base import NotificationResult
    from apps.notifications.plugins import channel_plugin_registry

    inc = _make_incident(wr_env["ws_a"], "INC-WR03-1", "支付回调延迟", assignee=wr_env["member"])
    seen_targets = []

    def _fake_feishu_send(channel, config, context, recipients=None, template_override=""):
        seen_targets.append((channel.id, {"chat_id": config.get("chat_id"), "receive_id_type": config.get("receive_id_type")}))
        return NotificationResult(success=True, recipient=str(config.get("chat_id") or ""), response_body="ok")

    fs_plugin = channel_plugin_registry.get(NotificationChannelType.FEISHU_WS)
    with patch("apps.incidents.warroom._try_create_remote_im_group") as mock_create, patch.object(
        fs_plugin, "send", side_effect=_fake_feishu_send
    ):
        mock_create.side_effect = [
            ("oc_group_x", "", "已绑定X群", True),
            ("oc_group_y", "", "已绑定Y群", True),
        ]
        wr1, created = create_incident_warroom(inc, channel=wr_env["ch_feishu_x"], actor=wr_env["owner"])
        assert created and wr1.chat_id == "oc_group_x"

        # Switch to Feishu channel Y -> chat_id must update to oc_group_y, NEVER send oc_group_x to channel Y!
        wr2, created2 = create_incident_warroom(inc, channel=wr_env["ch_feishu_y"], actor=wr_env["owner"])
        assert not created2 and wr2.chat_id == "oc_group_y"

    assert seen_targets[0] == (wr_env["ch_feishu_x"].id, {"chat_id": "oc_group_x", "receive_id_type": "chat_id"})
    assert seen_targets[1] == (wr_env["ch_feishu_y"].id, {"chat_id": "oc_group_y", "receive_id_type": "chat_id"})


@pytest.mark.django_db
def test_wr04_inactive_wecom_channel_blocked_across_all_three_entries(
    wr_env, django_capture_on_commit_callbacks
):
    ch_dead = NotificationChannel.objects.create(
        workspace=wr_env["ws_a"],
        name="已停用企微应用",
        channel_type=NotificationChannelType.WECOM_APP,
        config={"corp_id": "ww_dead", "corp_secret": "sec_dead", "agent_id": "1001"},
        is_active=False,
    )
    inc = _make_incident(wr_env["ws_a"], "INC-WR04-1", "停用渠道测试", assignee=wr_env["member"], team=wr_env["team"])

    with patch("apps.notifications.notifiers.providers.WeComAppNotifier.fetch_access_token") as mock_tok:
        # 1) Manual API rejects inactive channel with 400
        resp = wr_env["client"].post(
            f"/api/v1/incidents/{inc.id}/warroom/",
            {"channel_id": ch_dead.id},
            format="json",
        )
        assert resp.status_code == 400
        assert mock_tok.call_count == 0

        # 2) Direct domain service rejects inactive channel
        with pytest.raises(ValueError):
            create_incident_warroom(inc, channel=ch_dead, actor=wr_env["owner"])
        assert mock_tok.call_count == 0

        # 3) Workflow launch_warroom step fails cleanly on inactive channel
        wf = EventWorkflow.objects.create(
            workspace=wr_env["ws_a"],
            name="自动拉群工作流",
            trigger_event=WorkflowTriggerEvent.INCIDENT_CREATED,
            match_all=True,
            steps_json=[{"id": "s1", "type": "launch_warroom", "config": {"channel_id": ch_dead.id}}],
            is_active=True,
        )
        wf_log = execute_workflow(wf, incident=inc, actor=wr_env["owner"], is_dry_run=False)
        assert wf_log.step_results_json[0]["status"] == "failed"
        assert "停用" in wf_log.step_results_json[0]["error"]
        assert mock_tok.call_count == 0

        # 4) Routing auto_warroom skips inactive channel
        RoutingRule.objects.create(
            workspace=wr_env["ws_a"],
            name="自动作战室路由",
            priority=5,
            matchers=[{"key": "service", "op": "=", "value": "wr04-svc"}],
            group_by_keys=["service"],
            target_type=RoutingTargetType.TEAM,
            target_team=wr_env["team"],
            auto_warroom_enabled=True,
            auto_warroom_channel=ch_dead,
            is_active=True,
        )
        al = Alert.objects.create(
            workspace=wr_env["ws_a"],
            integration=wr_env["integ"],
            fingerprint="fp-wr04-auto",
            title="WR04 自动路由告警",
            severity="P1",
            status=AlertStatus.FIRING,
            labels_json={"service": "wr04-svc"},
            first_fired_at=timezone.now(),
            last_fired_at=timezone.now(),
        )
        with django_capture_on_commit_callbacks(execute=True):
            auto_inc, created = route_and_group_alert(al)
        assert created and auto_inc is not None
        assert not IncidentWarRoom.objects.filter(incident=auto_inc).exists()
        assert mock_tok.call_count == 0


@pytest.mark.django_db
def test_wr05_exception_credentials_scrubbed_from_meta_timeline_and_api(wr_env):
    ch_app = NotificationChannel.objects.create(
        workspace=wr_env["ws_a"],
        name="企微自建应用",
        channel_type=NotificationChannelType.WECOM_APP,
        config={"corp_id": "ww_1", "corp_secret": "SECRET_CORP_999", "agent_id": "1001"},
        is_active=True,
    )
    inc = _make_incident(wr_env["ws_a"], "INC-WR05-1", "凭证脱敏验证", assignee=wr_env["member"], team=wr_env["team"])

    secret_exc = RuntimeError(
        "HTTPSConnectionPool: GET https://qyapi.weixin.qq.com/cgi-bin/gettoken?corpid=ww_1&corpsecret=SECRET_CORP_999&access_token=TOK_LEAK_888 failed"
    )
    with patch(
        "apps.notifications.notifiers.providers.WeComAppNotifier.fetch_access_token",
        side_effect=secret_exc,
    ), patch("apps.notifications.dispatcher.dispatch_channel_notification") as mock_disp:
        mock_disp.return_value = NotificationLog.objects.create(
            workspace_id=wr_env["ws_a"].id,
            incident=inc,
            channel=ch_app,
            channel_type=ch_app.channel_type,
            status=NotificationLogStatus.FAILED,
            response_body="Authorization: Bearer BEARER_SECRET_777 failed",
        )
        wr, _ = create_incident_warroom(inc, channel=ch_app, actor=wr_env["owner"])

    res = wr_env["client"].get(f"/api/v1/incidents/{inc.id}/warroom/")
    assert res.status_code == 200
    dumped = str(res.data)
    tl_text = " ".join(IncidentTimeline.objects.filter(incident=inc).values_list("content", flat=True))
    for leaked in ("SECRET_CORP_999", "TOK_LEAK_888", "BEARER_SECRET_777"):
        assert leaked not in dumped
        assert leaked not in tl_text


@pytest.mark.django_db
def test_wr06_terminal_state_guards_on_resolve_and_warroom_ack(wr_env):
    inc = _make_incident(wr_env["ws_a"], "INC-WR06-1", "终态防重验证", assignee=wr_env["member"])
    IncidentWarRoom.objects.create(
        workspace=wr_env["ws_a"],
        incident=inc,
        channel=wr_env["ch_wecom_a"],
        platform="wecom",
        chat_id="wr06_chat",
        chat_name="WR06",
        status=WarRoomStatus.ACTIVE,
    )

    first = resolve_incident(inc, actor=wr_env["member"], comment="首次解决")
    first_resolved_at = first.resolved_at
    first_mttr = first.mttr_seconds

    # Calling resolve_incident again must be an idempotent no-op (no 2nd timeline, no MTTR recompute!)
    second = resolve_incident(inc, actor=wr_env["owner"], comment="重复解决")
    assert second.resolved_at == first_resolved_at
    assert second.mttr_seconds == first_mttr
    assert IncidentTimeline.objects.filter(incident=inc, event_type=TimelineEventType.RESOLVED).count() == 1

    # ChatOps /ack and /resolve on already-resolved incident must return ok=False (not fake success)
    r_ack = handle_warroom_chatops_command(
        incident_id=inc.id, text="/ack 迟到的认领", actor=wr_env["member"], platform="web_chatops"
    )
    assert r_ack["ok"] is False
    assert "已解决" in r_ack["reply"]

    r_res = handle_warroom_chatops_command(
        incident_id=inc.id, text="/resolve 重复关单", actor=wr_env["member"], platform="web_chatops"
    )
    assert r_res["ok"] is False
    assert "未重复关闭" in r_res["reply"]


@pytest.mark.django_db
def test_wr07_wr08_wr10_delivery_evidence_archive_guard_and_unknown_command_help(wr_env):
    inc = _make_incident(wr_env["ws_a"], "INC-WR07-1", "投递与归档验证", assignee=wr_env["member"])
    al = Alert.objects.create(
        workspace=wr_env["ws_a"],
        integration=wr_env["integ"],
        incident=inc,
        fingerprint="fp-wr10-keep",
        title="关联告警",
        severity="P1",
        status=AlertStatus.FIRING,
        first_fired_at=timezone.now(),
        last_fired_at=timezone.now(),
    )

    # 1) WR-07a: UNKNOWN status on initial announcement must NOT re-send on re-entry
    unk_log = NotificationLog.objects.create(
        workspace_id=wr_env["ws_a"].id,
        incident=inc,
        channel=wr_env["ch_wecom_a"],
        channel_type=wr_env["ch_wecom_a"].channel_type,
        status=NotificationLogStatus.UNKNOWN,
        response_body="Read timed out",
    )
    with patch("apps.notifications.dispatcher.dispatch_channel_notification", return_value=unk_log) as mock_disp:
        wr1, _ = create_incident_warroom(inc, channel=wr_env["ch_wecom_a"], actor=wr_env["owner"])
        assert wr1.meta["im_push_status"] == NotificationLogStatus.UNKNOWN
        wr2, _ = create_incident_warroom(inc, channel=wr_env["ch_wecom_a"], actor=wr_env["owner"])
        assert mock_disp.call_count == 1  # NOT sent a second time on UNKNOWN!

    # 2) WR-07b: Manual notify_warroom_im success stamps welcome_sent_at
    ok_log = NotificationLog.objects.create(
        workspace_id=wr_env["ws_a"].id,
        incident=inc,
        channel=wr_env["ch_wecom_a"],
        channel_type=wr_env["ch_wecom_a"].channel_type,
        status=NotificationLogStatus.SUCCESS,
        response_body="ok",
    )
    with patch("apps.notifications.dispatcher.dispatch_channel_notification", return_value=ok_log) as mock_disp2:
        ok, _ = notify_warroom_im(wr2, actor=wr_env["owner"])
        assert ok is True
        wr2.refresh_from_db()
        assert wr2.meta.get("welcome_sent_at")
        create_incident_warroom(inc, channel=wr_env["ch_wecom_a"], actor=wr_env["owner"])
        assert mock_disp2.call_count == 1

    # 3) WR-10a: Unknown @bot message returns help and does NOT pollute IncidentTimeline
    tl_before = IncidentTimeline.objects.filter(incident=inc).count()
    r_unk = handle_warroom_chatops_command(
        incident_id=inc.id, text="@BubuSentry 大家吃午饭了吗", actor=wr_env["member"], platform="web_chatops"
    )
    assert r_unk["ok"] is False and r_unk["command"] == "help"
    assert IncidentTimeline.objects.filter(incident=inc).count() == tl_before

    # 4) WR-10b: /resolve --keep-alerts preserves linked alert open
    r_keep = handle_warroom_chatops_command(
        incident_id=inc.id,
        text="/resolve 临时缓解 --keep-alerts",
        actor=wr_env["member"],
        platform="web_chatops",
    )
    assert r_keep["ok"] is True
    al.refresh_from_db()
    assert al.handling_status != AlertHandlingStatus.CLOSED

    # 5) WR-07c & WR-08: Archive exposes archive_push_ok & rejects subsequent commands by incident_id
    fail_log = NotificationLog.objects.create(
        workspace_id=wr_env["ws_a"].id,
        incident=inc,
        channel=wr_env["ch_wecom_a"],
        channel_type=wr_env["ch_wecom_a"].channel_type,
        status=NotificationLogStatus.FAILED,
        response_body="bot offline",
    )
    with patch("apps.notifications.dispatcher.dispatch_channel_notification", return_value=fail_log):
        arch_res = wr_env["client"].post(f"/api/v1/incidents/{inc.id}/warroom/archive/")
    assert arch_res.status_code == 200
    assert arch_res.data["archive_push_ok"] is False
    assert "bot offline" in arch_res.data["archive_push_error"]

    tl_after_arch = IncidentTimeline.objects.filter(incident=inc).count()
    r_after = handle_warroom_chatops_command(
        incident_id=inc.id, text="/note 归档后尝试写入", actor=wr_env["member"], platform="web_chatops"
    )
    assert r_after["ok"] is False
    assert "已归档" in r_after["reply"]
    assert IncidentTimeline.objects.filter(incident=inc).count() == tl_after_arch

    # 6) WR-07d: WeCom App appchat/send writes unified NotificationLog & maps read timeout to UNKNOWN
    ch_wecom_app = NotificationChannel.objects.create(
        workspace=wr_env["ws_a"],
        name="企微自建应用作战群",
        channel_type=NotificationChannelType.WECOM_APP,
        config={"corp_id": "ww_app", "corp_secret": "sec_app_999", "agent_id": "1002"},
        is_active=True,
    )
    inc_wecom = _make_incident(wr_env["ws_a"], "INC-WR07-WECOM", "企微群日志测试", assignee=wr_env["member"])
    with (
        patch("apps.notifications.notifiers.providers.WeComAppNotifier.fetch_access_token", return_value="tok_wecom_123"),
        patch(
            "apps.notifications.plugins.wecom_app.requests.post",
            side_effect=Exception("HTTPSConnectionPool: Read timed out. access_token=tok_wecom_123"),
        ),
    ):
        wr_app, _ = create_incident_warroom(
            inc_wecom, channel=ch_wecom_app, custom_chat_id="wecom_chat_app_1", actor=wr_env["owner"]
        )
    assert wr_app.meta["im_push_status"] == NotificationLogStatus.UNKNOWN
    assert "tok_wecom_123" not in wr_app.meta.get("im_push_error", "")
    app_log = NotificationLog.objects.filter(incident=inc_wecom, channel=ch_wecom_app).order_by("-id").first()
    assert app_log is not None
    assert app_log.status == NotificationLogStatus.UNKNOWN
    assert "tok_wecom_123" not in (app_log.response_body or "")


# ---------------------------------------------------------------------------
# Re-review Round 2 Regressions (WR-07 P1, WR-02 P1, WR-01 P1, WR-05 P1, WR-06)
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_wr07_p1_retry_and_verify_preserve_wecom_appchat_and_feishu_target_and_pure_internal_archive(wr_env):
    from unittest.mock import MagicMock

    from apps.notifications.notifiers.base import NotificationResult

    ws = wr_env["ws_a"]
    client = wr_env["client"]

    # 1) WeCom App dedicated appchat/send with NO assignee & NO default_touser:
    #    Initial send fails -> both manual /retry/ and /verify/(trigger_retry=True) MUST hit
    #    appchat/send with exact chatid & original markdown content, NEVER message/send or @all!
    ch_app = NotificationChannel.objects.create(
        workspace=ws,
        name="企微自建应用无默认收件人",
        channel_type=NotificationChannelType.WECOM_APP,
        config={"corp_id": "ww_app_r2", "corp_secret": "sec_app_r2", "agent_id": "1009"},
        is_active=True,
    )
    inc_no_owner = _make_incident(ws, "INC-WR07-R2-1", "无负责人企微专属群", assignee=None)

    fail_resp = MagicMock(status_code=200, content=b'{"errcode": 50001, "errmsg": "temp error"}')
    fail_resp.json.return_value = {"errcode": 50001, "errmsg": "temp error"}
    ok_resp = MagicMock(status_code=200, content=b'{"errcode": 0, "errmsg": "ok", "msgid": "msg_r2_ok"}')
    ok_resp.json.return_value = {"errcode": 0, "errmsg": "ok", "msgid": "msg_r2_ok"}

    captured_calls: list[tuple[str, dict]] = []

    def _capture_post(url, *args, **kwargs):
        captured_calls.append((url, dict(kwargs.get("json") or {})))
        return ok_resp if len(captured_calls) > 1 else fail_resp

    with (
        patch("apps.notifications.notifiers.providers.WeComAppNotifier.fetch_access_token", return_value="tok_r2"),
        patch("apps.notifications.plugins.wecom_app.requests.post", side_effect=_capture_post),
        patch("apps.notifications.notifiers.providers.requests.post", side_effect=_capture_post),
    ):
        wr_app, _ = create_incident_warroom(
            inc_no_owner, channel=ch_app, custom_chat_id="wecom_ded_chat_77", actor=wr_env["owner"]
        )
        assert wr_app.meta["im_push_ok"] is False
        orig_log = NotificationLog.objects.filter(incident=inc_no_owner, channel=ch_app).order_by("-id").first()
        assert orig_log is not None and orig_log.status == NotificationLogStatus.FAILED
        orig_md = captured_calls[0][1]["markdown"]["content"]

        # 1a) Manual /retry/
        r_retry = client.post(f"/api/v1/notifications/logs/{orig_log.id}/retry/", {}, format="json")
        assert r_retry.status_code == 200
        assert r_retry.data["status"] == NotificationLogStatus.SUCCESS

        # 1b) /verify/ with outcome=failed & trigger_retry=True
        r_verify = client.post(
            f"/api/v1/notifications/logs/{orig_log.id}/verify/",
            {"outcome": "failed", "note": "人工核对未收到并重发", "trigger_retry": True},
            format="json",
        )
        assert r_verify.status_code == 200
        assert r_verify.data["retried_log"]["status"] == NotificationLogStatus.SUCCESS

    assert len(captured_calls) == 3
    for url, body in captured_calls:
        assert "appchat/send" in url
        assert "message/send" not in url
        assert body.get("chatid") == "wecom_ded_chat_77"
        assert "@all" not in str(body)
        assert "touser" not in body
        assert body["markdown"]["content"] == orig_md

    # 2) Feishu WS dedicated group retry preserves dedicated chat_id AND War Room opening template
    ch_fs = wr_env["ch_feishu_x"]  # default config has chat_id="oc_group_x"
    inc_fs = _make_incident(ws, "INC-WR07-R2-FS", "飞书专属群重试保真", assignee=None)
    fs_plugin_calls: list[tuple[dict, str]] = []

    def _fake_fs_send(channel, config, context, recipients=None, template_override=""):
        fs_plugin_calls.append((dict(config), str(template_override or "")))
        if len(fs_plugin_calls) == 1:
            return NotificationResult(success=False, recipient=config.get("chat_id", ""), error="gateway down")
        return NotificationResult(success=True, recipient=config.get("chat_id", ""), response_body="ok")

    from apps.notifications.plugins import channel_plugin_registry

    fs_plugin = channel_plugin_registry.get(NotificationChannelType.FEISHU_WS)
    with patch.object(fs_plugin, "send", side_effect=_fake_fs_send):
        create_incident_warroom(inc_fs, channel=ch_fs, custom_chat_id="oc_dedicated_fs_99", actor=wr_env["owner"])
        fs_log = NotificationLog.objects.filter(incident=inc_fs, channel=ch_fs).order_by("-id").first()
        assert fs_log is not None and fs_log.status == NotificationLogStatus.FAILED

        r_fs_retry = client.post(f"/api/v1/notifications/logs/{fs_log.id}/retry/", {}, format="json")
        assert r_fs_retry.status_code == 200 and r_fs_retry.data["status"] == NotificationLogStatus.SUCCESS

        r_fs_verify = client.post(
            f"/api/v1/notifications/logs/{fs_log.id}/verify/",
            {"outcome": "failed", "trigger_retry": True},
            format="json",
        )
        assert r_fs_verify.status_code == 200
        assert r_fs_verify.data["retried_log"]["status"] == NotificationLogStatus.SUCCESS

    assert len(fs_plugin_calls) == 3
    for cfg_used, tpl_used in fs_plugin_calls:
        assert cfg_used.get("chat_id") == "oc_dedicated_fs_99"
        assert cfg_used.get("receive_id_type") == "chat_id"
        assert "故障专属作战室已启动" in tpl_used

    # 3) Legacy / incomplete WeCom appchat log lacking _retry_meta -> REFUSED with 400 (0 outbound sends)
    legacy_log = NotificationLog.objects.create(
        workspace_id=ws.id,
        incident=inc_no_owner,
        channel=ch_app,
        channel_type=NotificationChannelType.WECOM_APP,
        recipient="wecom_ded_chat_77",
        status=NotificationLogStatus.FAILED,
        payload={"event_type": "warroom.created", "warroom_id": wr_app.id, "chatid": "wecom_ded_chat_77"},
        response_body="failed",
    )
    with (
        patch("apps.notifications.plugins.wecom_app.requests.post") as mock_disp_post,
        patch("apps.notifications.notifiers.providers.requests.post") as mock_prov_post,
    ):
        r_bad_retry = client.post(f"/api/v1/notifications/logs/{legacy_log.id}/retry/", {}, format="json")
        assert r_bad_retry.status_code == 400
        r_bad_verify = client.post(
            f"/api/v1/notifications/logs/{legacy_log.id}/verify/",
            {"outcome": "failed", "trigger_retry": True},
            format="json",
        )
        assert r_bad_verify.status_code == 400
        assert mock_disp_post.call_count == 0
        assert mock_prov_post.call_count == 0

    # 4) Pure internal War Room (channel=None) archive MUST return archive_push_ok=None (never False)
    inc_internal = _make_incident(ws, "INC-WR07-INT", "纯站内作战室归档", assignee=wr_env["member"])
    create_incident_warroom(inc_internal, channel=None, actor=wr_env["owner"])
    r_int_arch = client.post(f"/api/v1/incidents/{inc_internal.id}/warroom/archive/")
    assert r_int_arch.status_code == 200
    assert r_int_arch.data["archive_push_ok"] is None
    assert r_int_arch.data["archive_push_error"] == ""


@pytest.mark.django_db
def test_wr02_p1_web_conflict_rejected_and_im_targets_beyond_10_incidents(wr_env):
    ws = wr_env["ws_a"]
    client = wr_env["client"]

    # 1) Web ChatOps conflict: on INC-A page sending `/resolve INC-B` MUST reject & leave BOTH unchanged
    inc_a = _make_incident(ws, "INC-WEB-A", "故障A", assignee=None)
    inc_b = _make_incident(ws, "INC-WEB-B", "故障B", assignee=None)
    create_incident_warroom(inc_a, channel=None, actor=wr_env["owner"])
    create_incident_warroom(inc_b, channel=None, actor=wr_env["owner"])

    r_conflict = client.post(
        f"/api/v1/incidents/{inc_a.id}/warroom/command/",
        {"text": "/resolve INC-WEB-B 误输入单号"},
        format="json",
    )
    assert r_conflict.status_code == 200
    assert r_conflict.data["ok"] is False
    assert "不一致" in r_conflict.data["reply"]
    inc_a.refresh_from_db()
    inc_b.refresh_from_db()
    assert inc_a.status == IncidentStatus.TRIGGERED
    assert inc_b.status == IncidentStatus.TRIGGERED

    # 2) IM shared chat with 11 active incidents: targeting the oldest (11th) incident MUST succeed
    ch = wr_env["ch_wecom_a"]
    chat_id = "shared_11_incidents_chat"
    for i in range(1, 12):
        inc_i = _make_incident(ws, f"INC-MULTI-{i:02d}", f"共享群第{i}单")
        IncidentWarRoom.objects.create(
            workspace=ws,
            incident=inc_i,
            channel=ch,
            platform="wecom",
            chat_id=chat_id,
            chat_name=f"共享群-{i}",
            status=WarRoomStatus.ACTIVE,
        )

    # Without explicit incident_no -> refuses and states total=11
    r_amb = handle_warroom_chatops_command(
        channel_id=ch.id,
        chat_id=chat_id,
        text="/status",
        external_user_id="wx_member",
        platform="wecom",
    )
    assert r_amb["ok"] is False
    assert "11 个活跃故障单" in r_amb["reply"]

    # Explicitly targeting the oldest 11th incident (INC-MULTI-01) -> succeeds!
    r_11th = handle_warroom_chatops_command(
        channel_id=ch.id,
        chat_id=chat_id,
        text="/status INC-MULTI-01",
        external_user_id="wx_member",
        platform="wecom",
    )
    assert r_11th["ok"] is True
    assert "INC-MULTI-01" in r_11th["reply"]


@pytest.mark.django_db
def test_wr01_p1_strict_binding_active_user_channel_isolation_and_auth_before_candidates(wr_env):
    from apps.notifications.plugins.inbound import handle_incident_card_action
    from apps.workspace.permissions import has_workspace_role

    ws = wr_env["ws_a"]
    ch_1 = wr_env["ch_wecom_a"]
    # Second active WeCom channel in the SAME workspace & SAME platform
    ch_2 = NotificationChannel.objects.create(
        workspace=ws,
        name="空间A-企微第二通道",
        channel_type=NotificationChannelType.WECOM_AIBOT,
        config={"bot_id": "b_a2", "secret": "s_a2", "chatid": "wr_strict_chat"},
        is_active=True,
    )

    inc1 = _make_incident(ws, "INC-SEC-01", "机密支付故障标题Alpha")
    inc2 = _make_incident(ws, "INC-SEC-02", "机密风控故障标题Beta")
    IncidentWarRoom.objects.create(
        workspace=ws,
        incident=inc1,
        channel=ch_1,
        platform="wecom",
        chat_id="wr_strict_chat",
        chat_name="严格鉴权群1",
        status=WarRoomStatus.ACTIVE,
    )
    IncidentWarRoom.objects.create(
        workspace=ws,
        incident=inc2,
        channel=ch_1,
        platform="wecom",
        chat_id="wr_strict_chat",
        chat_name="严格鉴权群2",
        status=WarRoomStatus.ACTIVE,
    )

    # 1) Unbound user whose username matches external_user_id MUST NOT match implicitly
    unbound_u = User.objects.create_user(username="spoof_uname_1", password="Password123!", name="未绑定用户")
    WorkspaceMember.objects.create(workspace=ws, user=unbound_u, role_code=WorkspaceRole.MEMBER)
    r_unbound = handle_warroom_chatops_command(
        channel_id=ch_1.id,
        chat_id="wr_strict_chat",
        text="/status INC-SEC-01",
        external_user_id="spoof_uname_1",
        platform="wecom",
    )
    assert r_unbound["ok"] is False
    assert "INC-SEC-01" not in r_unbound["reply"]
    assert "机密支付故障标题Alpha" not in r_unbound["reply"]

    # 2) Multi-incident candidate list MUST NOT leak titles/severities/nos before auth
    r_leak = handle_warroom_chatops_command(
        channel_id=ch_1.id,
        chat_id="wr_strict_chat",
        text="/status",
        external_user_id="totally_unknown_user",
        platform="wecom",
    )
    assert r_leak["ok"] is False
    assert "INC-SEC-01" not in r_leak["reply"]
    assert "INC-SEC-02" not in r_leak["reply"]
    assert "机密支付故障标题Alpha" not in r_leak["reply"]
    assert "机密风控故障标题Beta" not in r_leak["reply"]

    # 3) Deactivated user (`is_active=False`) with valid binding & MEMBER role MUST be rejected everywhere
    disabled_u = User.objects.create_user(
        username="disabled_wr_u", password="Password123!", name="离职成员", is_active=False
    )
    WorkspaceMember.objects.create(workspace=ws, user=disabled_u, role_code=WorkspaceRole.MEMBER)
    UserNotificationProfile.objects.create(user=disabled_u, wecom_userid="wx_disabled_u")

    assert has_workspace_role(disabled_u, ws.id, WorkspaceRole.VIEWER) is False
    r_disabled = handle_warroom_chatops_command(
        channel_id=ch_1.id,
        chat_id="wr_strict_chat",
        text="/status INC-SEC-01",
        external_user_id="wx_disabled_u",
        platform="wecom",
    )
    assert r_disabled["ok"] is False
    assert "INC-SEC-01" not in r_disabled["reply"]

    ok_card, _ = handle_incident_card_action(
        ch_1.id, action_key=f"ack:{inc1.id}", external_user_id="wx_disabled_u", provider="wecom"
    )
    assert ok_card is False

    # 4) Another channel in the SAME workspace & SAME platform CANNOT query this warroom
    r_other_ch = handle_warroom_chatops_command(
        channel_id=ch_2.id,
        chat_id="wr_strict_chat",
        text="/status INC-SEC-01",
        external_user_id="wx_member",
        platform="wecom",
    )
    assert r_other_ch["ok"] is False
    assert r_other_ch["matched"] is False
    assert "机密支付故障标题Alpha" not in r_other_ch["reply"]


@pytest.mark.django_db
def test_wr05_p1_structured_and_url_credentials_scrubbed_in_warroom_and_notification_logs(wr_env):
    from unittest.mock import MagicMock

    from apps.notifications.dispatcher import dispatch_channel_notification
    from apps.notifications.notifiers.base import NotificationResult
    from apps.notifications.plugins import channel_plugin_registry

    ws = wr_env["ws_a"]
    client = wr_env["client"]
    struct_marker = "FAKE_STRUCT_TOKEN_777"
    url_marker = "FAKE_URL_TOKEN_888"

    ch_app = NotificationChannel.objects.create(
        workspace=ws,
        name="企微结构化脱敏测试",
        channel_type=NotificationChannelType.WECOM_APP,
        config={"corp_id": "ww_sec", "corp_secret": "real_sec", "agent_id": "1008"},
        is_active=True,
    )
    inc = _make_incident(ws, "INC-WR05-R2", "结构化凭证脱敏验证", assignee=wr_env["member"])

    bad_resp = MagicMock(status_code=200, content=b'{"errcode": 40014}')
    bad_resp.json.return_value = {
        "errcode": 40014,
        "access_token": struct_marker,
        "errmsg": f"invalid token on https://qyapi.weixin.qq.com/cgi-bin/appchat/send?access_token={url_marker}",
    }

    with (
        patch("apps.notifications.notifiers.providers.WeComAppNotifier.fetch_access_token", return_value="tok_s"),
        patch("apps.notifications.plugins.wecom_app.requests.post", return_value=bad_resp),
    ):
        wr, _ = create_incident_warroom(inc, channel=ch_app, custom_chat_id="chat_sec_r2", actor=wr_env["owner"])

    # 1) Warroom meta, timeline, detail API, AND appchat NotificationLog must contain ZERO markers
    wr.refresh_from_db()
    wr_api = client.get(f"/api/v1/incidents/{inc.id}/warroom/")
    assert wr_api.status_code == 200
    all_tl = list(IncidentTimeline.objects.filter(incident=inc).values_list("content", "meta"))
    app_log = NotificationLog.objects.filter(incident=inc, channel=ch_app).order_by("-id").first()
    assert app_log is not None
    log_api = client.get(f"/api/v1/notifications/logs/{app_log.id}/")
    assert log_api.status_code == 200

    for blob in (str(wr.meta), str(all_tl), str(wr_api.data), str(app_log.response_body), str(log_api.data)):
        assert struct_marker not in blob
        assert url_marker not in blob

    # 2) Common dispatch_channel_notification layer ALSO scrubs NotificationLog before DB save
    ch_wh = NotificationChannel.objects.create(
        workspace=ws,
        name="通用脱敏渠道",
        channel_type=NotificationChannelType.WEBHOOK,
        config={"webhook_url": "https://example.invalid/hook"},
        is_active=True,
    )
    wh_plugin = channel_plugin_registry.get(NotificationChannelType.WEBHOOK)
    with patch.object(
        wh_plugin,
        "send",
        return_value=NotificationResult(
            success=False,
            recipient="hook",
            payload={"access_token": struct_marker},
            response_body=f'{{"access_token": "{struct_marker}", "url": "https://x.invalid?access_token={url_marker}"}}',
        ),
    ):
        nlog = dispatch_channel_notification(
            channel=ch_wh,
            context={"event_type": "incident.triggered", "incident": {"id": inc.id}},
            recipients=[],
            incident=inc,
            schedule_retry=False,
        )
    nlog_api = client.get(f"/api/v1/notifications/logs/{nlog.id}/")
    assert nlog_api.status_code == 200
    for blob in (str(nlog.response_body), str(nlog.payload), str(nlog_api.data)):
        assert struct_marker not in blob
        assert url_marker not in blob


@pytest.mark.django_db
def test_wr06_repeated_same_user_ack_is_idempotent_without_duplicate_timeline(wr_env):
    from apps.incidents.service import ack_incident

    ws = wr_env["ws_a"]
    inc = _make_incident(ws, "INC-WR06-ACK-IDEM", "同人连续认领幂等", assignee=None)
    create_incident_warroom(inc, channel=None, actor=wr_env["owner"])

    ack_incident(inc, actor=wr_env["member"], comment="首次认领")
    ack_incident(inc, actor=wr_env["member"], comment="重复认领")
    assert IncidentTimeline.objects.filter(incident=inc, event_type=TimelineEventType.ACKED).count() == 1

    # Warroom /ack by same user also stays idempotent (still 1 ACKED timeline)
    r_dup = handle_warroom_chatops_command(
        incident_id=inc.id, text="/ack", actor=wr_env["member"], platform="web_chatops"
    )
    assert r_dup["ok"] is True
    assert "无需重复" in r_dup["reply"]
    assert IncidentTimeline.objects.filter(incident=inc, event_type=TimelineEventType.ACKED).count() == 1

    # Different user taking over ownership still writes a new ACKED timeline
    ack_incident(inc, actor=wr_env["owner"], comment="交接接手")
    assert IncidentTimeline.objects.filter(incident=inc, event_type=TimelineEventType.ACKED).count() == 2
