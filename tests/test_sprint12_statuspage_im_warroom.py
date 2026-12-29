"""Sprint 12 comprehensive end-to-end test suite:
12.1 Commercial Status Page (public / password / authenticated modes, 90-day uptime bars,
     maintenance window linkage, AI redacted polish, RSS & subscriber delivery)
12.2 Feishu WS & DingTalk Stream long-connection plugins, SMS & Voice Call + DTMF callback,
     and per-user notification preferences & quiet-hours DND
12.3 War Room / ChatOps auto-creation on RoutingRule, @bot command bridge & archive
"""
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient

from apps.alerts.models import AlertStatus, SilenceMode, SilenceRule
from apps.incidents.models import Incident, IncidentStatus, IncidentWarRoom, RoutingRule, RoutingTargetType
from apps.incidents.service import route_and_group_alert
from apps.integrations.models import AdapterType, AuthMode, Integration
from apps.notifications.dispatcher import build_incident_notification_context, dispatch_channel_notification
from apps.notifications.models import (
    NotificationChannel,
    NotificationChannelType,
    UserNotificationProfile,
)
from apps.notifications.plugins import channel_plugin_registry
from apps.notifications.preferences import filter_recipients_by_preferences
from apps.pipeline.dedup import upsert_alert_from_event
from apps.statuspage.models import ComponentStatus, NoticeStatus, StatusPageAccessMode
from apps.workspace.models import Workspace, WorkspaceMember, WorkspaceRole

User = get_user_model()


@pytest.fixture
def s12_env(db):
    admin = User.objects.create_user(
        username="s12_admin",
        password="Password123!",
        name="S12Admin",
        mobile="13800138001",
    )
    member = User.objects.create_user(
        username="s12_member",
        password="Password123!",
        name="S12Member",
        mobile="13800138002",
    )
    ws = Workspace.objects.create(name="Sprint12 Space", slug="s12-space")
    WorkspaceMember.objects.create(workspace=ws, user=admin, role_code=WorkspaceRole.OWNER)
    WorkspaceMember.objects.create(workspace=ws, user=member, role_code=WorkspaceRole.MEMBER)

    integ = Integration.objects.create(
        workspace=ws,
        name="Prom-S12",
        adapter_type=AdapterType.PROMETHEUS,
        auth_mode=AuthMode.NONE,
    )

    def _client(user):
        c = APIClient()
        c.force_authenticate(user=user)
        c.credentials(HTTP_X_WORKSPACE_ID=str(ws.id))
        return c

    return {
        "ws": ws,
        "admin": admin,
        "member": member,
        "integration": integ,
        "admin_client": _client(admin),
        "member_client": _client(member),
    }


@pytest.mark.django_db
class TestSprint12CommercialStatusPage:
    def test_status_page_access_modes_uptime_bars_maintenance_rss_and_polish(self, s12_env):
        admin_client = s12_env["admin_client"]
        pub = APIClient()
        ws = s12_env["ws"]

        # Create Sprint 11.1 maintenance window linked to workspace
        SilenceRule.objects.create(
            workspace=ws,
            name="周日凌晨例行数据库维护",
            mode=SilenceMode.WEEKLY,
            is_maintenance=True,
            timezone_name="Asia/Shanghai",
            recurrence_days=[7],
            window_start_time="02:00",
            window_end_time="04:00",
            matchers=[{"key": "service", "op": "=", "value": "pay-db"}],
            reason="例行存储升级与索引维护",
        )

        # 1. Create Public StatusPage
        p_resp = admin_client.post(
            "/api/v1/status-pages/pages/",
            {
                "name": "对外支付状态页",
                "slug": "pay-public",
                "title": "支付平台服务状态",
                "subtitle": "实时监控核心支付与开放接口健康度",
                "access_mode": StatusPageAccessMode.PUBLIC,
                "auto_show_maintenance": True,
                "rss_enabled": True,
            },
            format="json",
        )
        assert p_resp.status_code == 201, p_resp.data
        page_id = p_resp.data["id"]

        # 2. Add component
        c_resp = admin_client.post(
            "/api/v1/status-pages/components/",
            {
                "status_page": page_id,
                "group_name": "收单业务",
                "name": "统一收单网关",
                "status": ComponentStatus.OPERATIONAL,
            },
            format="json",
        )
        assert c_resp.status_code == 201
        comp_id = c_resp.data["id"]

        # 3. Create internal Incident with sensitive IP, polish redacted draft & publish
        inc = Incident.objects.create(
            workspace=ws,
            incident_no="INC-S12-0001",
            group_key="gk-s12-1",
            title="主库 10.20.30.40:3306 连接数打满导致收单超时",
            severity="P0",
            status=IncidentStatus.TRIGGERED,
            triggered_at=timezone.now(),
        )
        polish = admin_client.post(
            "/api/v1/status-pages/pages/polish-draft/",
            {"incident_id": inc.id, "component_ids": [comp_id], "status": NoticeStatus.INVESTIGATING},
            format="json",
        )
        assert polish.status_code == 200
        assert "10.20.30.40" not in polish.data["title"]
        assert "10.20.30.40" not in polish.data["message"]

        # GA-BUG-012: Workspace MEMBER (can_handle) can polish drafts for StatusNotice,
        # while still forbidden (403) from creating StatusPage; VIEWER remains 403.
        member_polish = s12_env["member_client"].post(
            "/api/v1/status-pages/pages/polish-draft/",
            {"incident_id": inc.id, "component_ids": [comp_id], "status": NoticeStatus.INVESTIGATING},
            format="json",
        )
        assert member_polish.status_code == 200
        member_create_page = s12_env["member_client"].post(
            "/api/v1/status-pages/pages/",
            {"name": "Illegal", "slug": "member-illegal-page", "title": "Illegal"},
            format="json",
        )
        assert member_create_page.status_code == 403

        # GA-BUG-014 & GA-ENH-008: StatusPage reuses workspace Email NotificationChannel (SMTP)
        # + one-click subscriber test-push endpoint.
        non_email_ch = NotificationChannel.objects.create(
            workspace=ws,
            name="WebhookCh",
            channel_type=NotificationChannelType.WEBHOOK,
            config={"webhook_url": "https://example.invalid/wh"},
            is_active=True,
        )
        bad_bind = admin_client.patch(
            f"/api/v1/status-pages/pages/{page_id}/",
            {"email_channel": non_email_ch.id},
            format="json",
        )
        assert bad_bind.status_code == 400

        other_ws = Workspace.objects.create(name="Other WS", slug="other-ws-s12")
        other_smtp = NotificationChannel.objects.create(
            workspace=other_ws,
            name="Other SMTP",
            channel_type=NotificationChannelType.EMAIL,
            config={"smtp_host": "smtp.other.invalid", "smtp_port": 465, "from_addr": "a@other.invalid"},
            is_active=True,
        )
        xws_bind = admin_client.patch(
            f"/api/v1/status-pages/pages/{page_id}/",
            {"email_channel": other_smtp.id},
            format="json",
        )
        assert xws_bind.status_code == 400

        email_sub = admin_client.post(
            "/api/v1/status-pages/subscribers/",
            {"status_page": page_id, "channel_type": "email", "target": "qa-sub@example.com"},
            format="json",
        )
        assert email_sub.status_code == 201
        sub_id = email_sub.data["id"]

        # Without bound email_channel -> explicit actionable error (never localhost:25 Connection refused)
        t_unbound = admin_client.post(f"/api/v1/status-pages/subscribers/{sub_id}/test/")
        assert t_unbound.status_code == 200
        assert t_unbound.data["ok"] is False
        assert "未绑定邮件发信通道" in t_unbound.data["detail"]

        # Bind workspace Email NotificationChannel -> test push reuses shared send_smtp_message!
        smtp_ch = NotificationChannel.objects.create(
            workspace=ws,
            name="企业 163 SMTP",
            channel_type=NotificationChannelType.EMAIL,
            config={"smtp_host": "smtp.163.com", "smtp_port": 465, "from_addr": "alert@163.com"},
            is_active=True,
        )
        ok_bind = admin_client.patch(
            f"/api/v1/status-pages/pages/{page_id}/",
            {"email_channel": smtp_ch.id},
            format="json",
        )
        assert ok_bind.status_code == 200
        assert ok_bind.data["email_channel"] == smtp_ch.id
        assert ok_bind.data["email_channel_name"] == "企业 163 SMTP"

        with patch("apps.notifications.notifiers.providers.send_smtp_message", return_value={"to": ["qa-sub@example.com"]}) as m_smtp:
            t_ok = admin_client.post(f"/api/v1/status-pages/subscribers/{sub_id}/test/")
            assert t_ok.status_code == 200
            assert t_ok.data["ok"] is True
            assert m_smtp.call_count == 1
            assert m_smtp.call_args[0][0]["smtp_host"] == "smtp.163.com"
            assert m_smtp.call_args[0][1] == ["qa-sub@example.com"]

        # Non-admin MEMBER cannot invoke subscriber test
        assert s12_env["member_client"].post(f"/api/v1/status-pages/subscribers/{sub_id}/test/").status_code == 403

        # GA-BUG-015: Channel test-send honors explicit default_recipients on Email channel
        # instead of overwriting with request.user's placeholder email
        smtp_with_default = NotificationChannel.objects.create(
            workspace=ws,
            name="SMTP with Default",
            channel_type=NotificationChannelType.EMAIL,
            config={
                "smtp_host": "smtp.qq.com",
                "smtp_port": 465,
                "from_addr": "sender@qq.com",
                "default_recipients": "real-ops@example.com",
            },
            is_active=True,
        )
        s12_env["admin"].email = "qa_admin@bubusentry.local"
        s12_env["admin"].save(update_fields=["email"])
        with patch("apps.notifications.notifiers.providers.send_smtp_message", return_value={"message_id": "<smtp-1@test>"}) as m_ch_smtp:
            ch_test = admin_client.post(f"/api/v1/notifications/channels/{smtp_with_default.id}/test/")
            assert ch_test.status_code == 200
            assert ch_test.data["status"] == "accepted"
            assert ch_test.data["external_message_id"] == "<smtp-1@test>"
            assert ch_test.data["recipient"] == "real-ops@example.com"
            assert m_ch_smtp.call_args[0][1] == ["real-ops@example.com"]

        # GA-ENH-009: Markdown email renderer turns **bold**, `code`, lists, links into safe HTML (XSS escaped)
        from apps.notifications.notifiers.providers import render_markdown_to_email_html

        rendered = render_markdown_to_email_html(
            "[BubuSentry P2] 测试",
            "**标题**\n- **主机**：`bubusentry-test`\n- [详情](https://example.com/1) <script>alert(1)</script>",
        )
        assert "<strong" in rendered and "标题</strong>" in rendered
        assert "<code" in rendered and "bubusentry-test</code>" in rendered
        assert 'href="https://example.com/1"' in rendered
        assert "<script>" not in rendered and "&lt;script&gt;" in rendered

        n_resp = admin_client.post(
            "/api/v1/status-pages/notices/",
            {
                "status_page": page_id,
                "linked_incident": inc.id,
                "title": polish.data["title"],
                "status": NoticeStatus.INVESTIGATING,
                "impact": "critical",
                "affected_component_ids": [comp_id],
                "initial_message": polish.data["message"],
                "sync_component_status": True,
                "notify_subscribers": False,
            },
            format="json",
        )
        assert n_resp.status_code == 201
        notice_id = n_resp.data["id"]

        # 4. Public GET returns 90-day uptime bars, degraded overall status, maintenance window & ZERO internal leaks
        pub_get = pub.get("/api/v1/public/status/pay-public/")
        assert pub_get.status_code == 200
        assert pub_get.data["overall"]["status"] == ComponentStatus.MAJOR_OUTAGE
        assert len(pub_get.data["components"]) == 1
        assert len(pub_get.data["components"][0]["bars"]) == 90
        assert len(pub_get.data["maintenance_windows"]) == 1
        # Strict internal/external isolation check
        assert "linked_incident" not in pub_get.data["recent_notices"][0]
        assert "INC-S12-0001" not in str(pub_get.data)

        # 5. Add resolved update -> restores component to operational + RSS feed works
        upd = admin_client.post(
            f"/api/v1/status-pages/notices/{notice_id}/add-update/",
            {"status": NoticeStatus.RESOLVED, "message": "服务已全面恢复正常。", "notify_subscribers": False},
            format="json",
        )
        assert upd.status_code == 200
        pub_after = pub.get("/api/v1/public/status/pay-public/")
        assert pub_after.data["overall"]["status"] == ComponentStatus.OPERATIONAL

        rss = pub.get("/api/v1/public/status/pay-public/rss/")
        assert rss.status_code == 200
        assert "application/rss+xml" in rss["Content-Type"]
        assert "<rss version=\"2.0\">" in rss.content.decode("utf-8")

        # 6. Public subscription
        sub_r = pub.post(
            "/api/v1/public/status/pay-public/subscribe/",
            {"channel_type": "email", "target": "customer@example.com"},
            format="json",
        )
        assert sub_r.status_code == 201

        # 7. Password-protected StatusPage enforces 401 -> unlock -> 200
        pw_page = admin_client.post(
            "/api/v1/status-pages/pages/",
            {
                "name": "VIP 客户专属状态页",
                "slug": "vip-secret",
                "title": "VIP 状态中心",
                "access_mode": StatusPageAccessMode.PASSWORD,
                "access_password": "VipPass#2026",
            },
            format="json",
        )
        assert pw_page.status_code == 201
        assert pub.get("/api/v1/public/status/vip-secret/").status_code == 401
        assert pub.post("/api/v1/public/status/vip-secret/unlock/", {"password": "wrong"}, format="json").status_code == 403
        unlock = pub.post("/api/v1/public/status/vip-secret/unlock/", {"password": "VipPass#2026"}, format="json")
        assert unlock.status_code == 200 and unlock.data["token"]
        assert pub.get(
            "/api/v1/public/status/vip-secret/",
            HTTP_X_STATUS_TOKEN=unlock.data["token"],
        ).status_code == 200

        # 8. Authenticated-only StatusPage enforces 401 for anonymous, 200 for logged-in user
        int_page = admin_client.post(
            "/api/v1/status-pages/pages/",
            {
                "name": "内部客服状态页",
                "slug": "internal-cs",
                "title": "内部业务健康度",
                "access_mode": StatusPageAccessMode.AUTHENTICATED,
            },
            format="json",
        )
        assert int_page.status_code == 201
        assert pub.get("/api/v1/public/status/internal-cs/").status_code == 401
        assert s12_env["member_client"].get("/api/v1/public/status/internal-cs/").status_code == 200


@pytest.mark.django_db
class TestSprint12PluginsVoiceDtmfAndUserPrefs:
    def test_plugins_registry_feishu_dingtalk_inbound_voice_dtmf_and_dnd(self, s12_env):
        admin_client = s12_env["admin_client"]
        member_client = s12_env["member_client"]
        ws = s12_env["ws"]
        member = s12_env["member"]

        # 1. Verify all 4 new plugins are registered
        manifests = {m["channel_type"]: m for m in channel_plugin_registry.list_manifests()}
        assert "feishu_ws" in manifests and manifests["feishu_ws"]["mode"] == "long_connection"
        assert "dingtalk_stream" in manifests and manifests["dingtalk_stream"]["mode"] == "long_connection"
        assert "sms" in manifests and "voice_call" in manifests
        long_types = set(channel_plugin_registry.long_connection_types())
        assert {"wecom_aibot", "feishu_ws", "dingtalk_stream"}.issubset(long_types)

        # 2. Feishu WS inbound interactive card action -> ACKs incident
        UserNotificationProfile.objects.update_or_create(
            user=member, defaults={"feishu_userid": "ou_feishu_m1", "dingtalk_userid": "dt_m1"}
        )
        fs_ch = NotificationChannel.objects.create(
            workspace=ws,
            name="飞书长连接",
            channel_type=NotificationChannelType.FEISHU_WS,
            config={"app_id": "cli_1", "app_secret": "sec_1"},
        )
        inc = Incident.objects.create(
            workspace=ws,
            incident_no="INC-S12-IM1",
            group_key="gk-im-1",
            title="订单接口超时",
            severity="P1",
            status=IncidentStatus.TRIGGERED,
            triggered_at=timezone.now(),
        )
        fs_plugin = channel_plugin_registry.get(NotificationChannelType.FEISHU_WS)
        ev_res = fs_plugin.handle_inbound_event(
            fs_ch.id,
            {
                "event": {
                    "operator": {"open_id": "ou_feishu_m1"},
                    "action": {"value": {"action": "ack", "incident_id": inc.id}},
                }
            },
        )
        assert ev_res["handled"] is True
        inc.refresh_from_db()
        assert inc.status == IncidentStatus.ACKNOWLEDGED

        # 3. Voice Call DTMF callback -> token check (403) + correlated call log + press 2 resolves incident
        voice_ch = NotificationChannel.objects.create(
            workspace=ws,
            name="语音外呼",
            channel_type=NotificationChannelType.VOICE_CALL,
            config={"provider": "generic_http", "endpoint": "https://voice.example.com/call", "callback_token": "vt_secret_99"},
        )
        from apps.notifications.models import NotificationLog, NotificationLogStatus

        NotificationLog.objects.create(
            workspace=ws,
            incident=inc,
            channel=voice_ch,
            channel_type=NotificationChannelType.VOICE_CALL,
            recipient="13800138002",
            status=NotificationLogStatus.SUCCESS,
            payload={"called_numbers": ["13800138002"], "incident_id": inc.id},
        )
        pub = APIClient()
        bad_dtmf = pub.post(
            f"/api/v1/callbacks/voice-dtmf/{voice_ch.id}/",
            {"incident_id": inc.id, "dtmf": "2", "called_number": "13800138002"},
            format="json",
        )
        assert bad_dtmf.status_code == 403
        ok_dtmf = pub.post(
            f"/api/v1/callbacks/voice-dtmf/{voice_ch.id}/",
            {"incident_id": inc.id, "dtmf": "2", "called_number": "13800138002"},
            format="json",
            HTTP_X_BUBUSENTRY_TOKEN="vt_secret_99",
        )
        assert ok_dtmf.status_code == 200
        inc.refresh_from_db()
        assert inc.status == IncidentStatus.RESOLVED

        # 4. Personal notification preferences & quiet hours DND via self-service /profiles/me/
        pref_r = member_client.patch(
            "/api/v1/notifications/profiles/me/",
            {
                "preferences_json": {
                    "quiet_hours_enabled": True,
                    "quiet_start_time": "23:00",
                    "quiet_end_time": "08:00",
                    "timezone_name": "Asia/Shanghai",
                    "quiet_bypass_severities": ["P0"],
                    "quiet_skip_when_oncall": False,
                }
            },
            format="json",
        )
        assert pref_r.status_code == 200
        night_time = datetime(2026, 5, 10, 2, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
        allowed_p2, skipped_p2 = filter_recipients_by_preferences(
            [member], channel_type="sms", severity="P2", workspace_id=ws.id, now=night_time
        )
        assert allowed_p2 == [] and len(skipped_p2) == 1

        allowed_p0, skipped_p0 = filter_recipients_by_preferences(
            [member], channel_type="voice_call", severity="P0", workspace_id=ws.id, now=night_time
        )
        assert len(allowed_p0) == 1 and skipped_p0 == []


@pytest.mark.django_db
class TestSprint12WarRoomAndChatOps:
    def test_auto_warroom_creation_chatops_commands_and_archive(
        self, s12_env, django_capture_on_commit_callbacks
    ):
        admin_client = s12_env["admin_client"]
        ws = s12_env["ws"]
        integ = s12_env["integration"]

        ch = NotificationChannel.objects.create(
            workspace=ws,
            name="企微作战群渠道",
            channel_type=NotificationChannelType.WECOM_BOT,
            config={"webhook_url": "https://example.com/hook"},
        )
        RoutingRule.objects.create(
            workspace=ws,
            name="P0/P1 自动作战室路由",
            priority=10,
            is_default=True,
            matchers=[],
            group_by_keys=["service"],
            auto_warroom_enabled=True,
            auto_warroom_severities=["P0", "P1"],
            auto_warroom_channel=ch,
            target_type=RoutingTargetType.USERS,
            target_user_ids=[s12_env["admin"].id],
        )

        # P0 alert -> triggers Incident + auto War Room!
        a0, _ = upsert_alert_from_event(
            integ,
            None,
            {
                "fingerprint": "fp-wr-p0",
                "title": "清结算核心集群不可用",
                "severity": "P0",
                "status": AlertStatus.FIRING,
                "labels": {"service": "clearing-core"},
            },
        )
        with django_capture_on_commit_callbacks(execute=True):
            inc, created = route_and_group_alert(a0)
        assert inc is not None and created is True
        wr = IncidentWarRoom.objects.filter(incident=inc).first()
        assert wr is not None and wr.status == "active"

        # Incident list exposes warroom_status & supports ?has_warroom=active filter
        list_active = admin_client.get("/api/v1/incidents/?has_warroom=active")
        assert list_active.status_code == 200
        active_rows = list_active.data["results"]
        assert len(active_rows) == 1
        assert active_rows[0]["id"] == inc.id
        assert active_rows[0]["warroom_status"] == "active"
        assert active_rows[0]["warroom_chat_name"]

        # ChatOps commands inside War Room
        cmd_ack = admin_client.post(
            f"/api/v1/incidents/{inc.id}/warroom/command/",
            {"text": "@BubuSentry /ack 我来接手主库排查"},
            format="json",
        )
        assert cmd_ack.status_code == 200 and cmd_ack.data["ok"] is True
        assert cmd_ack.data["incident_status"] == IncidentStatus.ACKNOWLEDGED

        cmd_note = admin_client.post(
            f"/api/v1/incidents/{inc.id}/warroom/command/",
            {"text": "/note 已切换只读流量至备库"},
            format="json",
        )
        assert cmd_note.status_code == 200 and cmd_note.data["command"] == "note"
        assert inc.timelines.filter(content__contains="已切换只读流量至备库").exists()

        cmd_res = admin_client.post(
            f"/api/v1/incidents/{inc.id}/warroom/command/",
            {"text": "解决 主备切换完成，交易恢复"},
            format="json",
        )
        assert cmd_res.status_code == 200 and cmd_res.data["incident_status"] == IncidentStatus.RESOLVED

        arch = admin_client.post(f"/api/v1/incidents/{inc.id}/warroom/archive/")
        assert arch.status_code == 200 and arch.data["status"] == "archived"
        assert inc.timelines.filter(event_type="warroom_archived").exists()

        # After archive: ?has_warroom=active returns empty, ?has_warroom=archived returns incident
        assert admin_client.get("/api/v1/incidents/?has_warroom=active").data["count"] == 0
        archived_list = admin_client.get("/api/v1/incidents/?has_warroom=archived").data["results"]
        assert len(archived_list) == 1 and archived_list[0]["warroom_status"] == "archived"


@pytest.mark.django_db
class TestSprint12ApiKeyScopeHardening:
    def test_fail_closed_scopes_for_statuspage_heartbeats_topology_and_identity(self, s12_env):
        from apps.openplatform.models import WorkspaceApiKey, generate_api_key

        ws = s12_env["ws"]
        admin = s12_env["admin"]

        def _make_ak_client(scopes, role=WorkspaceRole.ADMIN):
            raw, prefix, digest = generate_api_key()
            WorkspaceApiKey.objects.create(
                workspace=ws,
                name=f"ak-{','.join(scopes)}",
                key_prefix=prefix,
                key_hash=digest,
                scopes=scopes,
                workspace_role=role,
                created_by=admin,
            )
            c = APIClient()
            c.credentials(HTTP_X_BUBUSENTRY_API_KEY=raw)
            return c

        # 1. Low-privilege alerts:read AK must be denied on status-pages, heartbeats, topology & identity
        ro_ak = _make_ak_client(["alerts:read"])
        assert ro_ak.get("/api/v1/status-pages/pages/").status_code == 403
        assert ro_ak.get("/api/v1/heartbeats/").status_code == 403
        assert ro_ak.get("/api/v1/topology-graphs/").status_code == 403
        assert ro_ak.get("/api/v1/topology-edges/").status_code == 403
        assert ro_ak.get("/api/v1/identity/providers/").status_code == 403

        # 2. Granular statuspage:read allows GET but blocks POST; statuspage:write allows POST
        sp_read_ak = _make_ak_client(["statuspage:read"])
        assert sp_read_ak.get("/api/v1/status-pages/pages/").status_code == 200
        assert (
            sp_read_ak.post(
                "/api/v1/status-pages/pages/",
                {"name": "AK Read Fail", "slug": "ak-read-fail", "title": "Fail"},
                format="json",
            ).status_code
            == 403
        )

        sp_write_ak = _make_ak_client(["statuspage:write"])
        sp_create = sp_write_ak.post(
            "/api/v1/status-pages/pages/",
            {"name": "AK Status Page", "slug": "ak-status-page", "title": "AK Status"},
            format="json",
        )
        assert sp_create.status_code == 201

        # 3. Even config:write AK must be forbidden from global /api/v1/identity/
        cfg_ak = _make_ak_client(["config:write"])
        assert cfg_ak.get("/api/v1/identity/providers/").status_code == 403
        assert cfg_ak.get("/api/v1/heartbeats/").status_code == 200
        assert cfg_ak.get("/api/v1/topology-graphs/").status_code == 200
