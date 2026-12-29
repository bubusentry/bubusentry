"""Regression tests for NotificationLogViewSet refactor, zero-hardcoded-URLs, and full-project security audit fixes."""
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from application.url_utils import build_web_url
from apps.alerts.models import Alert, AlertHandlingStatus, AlertStatus, RawEvent
from apps.enrichments.models import EnrichmentSource, EnrichmentSourceType
from apps.identity.crypto import decrypt_identity_config, encrypt_identity_config, mask_identity_config
from apps.identity.models import IdentityProvider, SystemLoginPolicy
from apps.incidents.models import Incident, IncidentStatus
from apps.integrations.models import Integration
from apps.notifications.crypto_config import (
    decrypt_channel_config,
    encrypt_channel_config,
    mask_channel_config,
)
from apps.notifications.dispatcher import dispatch_channel_notification
from apps.notifications.models import (
    NotificationChannel,
    NotificationChannelType,
    NotificationLog,
    NotificationLogStatus,
    NotificationTemplate,
    UserNotificationProfile,
)
from apps.notifications.notifiers.base import NotificationResult
from apps.pipeline.tasks import retry_notification_log
from apps.workspace.models import Team, Workspace, WorkspaceMember, WorkspaceRole

User = get_user_model()


def _make_user(username: str, *, is_superuser: bool = False, email: str = "", mobile: str = ""):
    u = User.objects.create_user(
        username=username,
        password="Password123!",
        name=username,
        email=email or f"{username}@example.com",
        mobile=mobile,
        is_superuser=is_superuser,
        is_staff=is_superuser,
        is_active=True,
    )
    return u


def _auth_client(user, workspace_id: int | None = None) -> APIClient:
    c = APIClient()
    c.force_authenticate(user=user)
    if workspace_id is not None:
        c.credentials(HTTP_X_WORKSPACE_ID=str(workspace_id))
    return c


@pytest.mark.django_db
class TestSecurityAuditAndNotificationRefactor:
    def test_url_utils_zero_hardcoded_localhost(self):
        with override_settings(BUBUSENTRY_WEB_BASE_URL="https://alerts.corp.example.com/"):
            assert build_web_url("/bubusentry/incidents/42") == "https://alerts.corp.example.com/#/bubusentry/incidents/42"

        with override_settings(BUBUSENTRY_WEB_BASE_URL=""):
            rel = build_web_url("/bubusentry/incidents/42")
            assert rel == "#/bubusentry/incidents/42"
            assert "localhost" not in rel

    def test_notification_log_viewset_and_celery_retry_preserve_context(self):
        ws = Workspace.objects.create(name="Notify WS", slug="notify-ws-audit")
        owner = _make_user("notify_owner")
        member = _make_user("notify_member")
        viewer = _make_user("notify_viewer")
        WorkspaceMember.objects.create(workspace=ws, user=owner, role_code=WorkspaceRole.OWNER)
        WorkspaceMember.objects.create(workspace=ws, user=member, role_code=WorkspaceRole.MEMBER)
        WorkspaceMember.objects.create(workspace=ws, user=viewer, role_code=WorkspaceRole.VIEWER)

        ch = NotificationChannel.objects.create(
            workspace=ws,
            name="Audit Webhook",
            channel_type=NotificationChannelType.WEBHOOK,
            config={"url": "https://hook.example.com/notify"},
            is_active=True,
        )
        inc = Incident.objects.create(
            workspace=ws,
            incident_no="INC-AUDIT-001",
            title="Database Pool Exhausted",
            severity="P1",
            status=IncidentStatus.TRIGGERED,
            assignee=owner,
            triggered_at=timezone.now(),
        )

        captured_contexts = []
        captured_recipients = []

        from apps.notifications.plugins.registry import channel_plugin_registry

        webhook_plugin = channel_plugin_registry.get(NotificationChannelType.WEBHOOK)

        def fake_send_fail(*, channel, config, context, recipients=None, template_override=""):
            return NotificationResult(success=False, recipient="owner", payload={"msg": "fail"}, error="timeout")

        def fake_send_ok(*, channel, config, context, recipients=None, template_override=""):
            captured_contexts.append(context)
            captured_recipients.append([u.id for u in (recipients or [])])
            return NotificationResult(success=True, recipient="owner", payload={"msg": "ok"}, response_body="ok")

        with override_settings(BUBUSENTRY_WEB_BASE_URL="https://ops.example.com"):
            with patch.object(webhook_plugin, "send", side_effect=fake_send_fail):
                failed_log = dispatch_channel_notification(
                    channel=ch,
                    context={
                        "event_type": "incident.escalated",
                        "assignee_name": owner.name,
                        "actor_name": "system",
                        "action_comment": "L2 升级",
                        "detail_url": build_web_url(f"/bubusentry/incidents/{inc.id}"),
                        "incident": {"id": inc.id, "incident_no": inc.incident_no, "title": inc.title},
                    },
                    recipients=[owner, member],
                    incident=inc,
                    schedule_retry=False,
                )

        assert failed_log.status == NotificationLogStatus.FAILED
        assert "_retry_meta" in failed_log.payload

        # 1. List serializer omits heavy `payload`
        member_client = _auth_client(member, ws.id)
        list_resp = member_client.get("/api/v1/notifications/logs/")
        assert list_resp.status_code == 200
        first_row = list_resp.data["results"][0]
        assert "payload" not in first_row

        # 2. VIEWER cannot retry (403)
        viewer_client = _auth_client(viewer, ws.id)
        assert viewer_client.post(f"/api/v1/notifications/logs/{failed_log.id}/retry/").status_code == 403

        # 3. MEMBER can retry failed log, preserving event_type + recipients + external domain
        with override_settings(BUBUSENTRY_WEB_BASE_URL="https://ops.example.com"):
            with patch.object(webhook_plugin, "send", side_effect=fake_send_ok):
                r_retry = member_client.post(f"/api/v1/notifications/logs/{failed_log.id}/retry/")
        assert r_retry.status_code == 200
        assert r_retry.data["status"] == NotificationLogStatus.SUCCESS
        assert captured_contexts[-1]["event_type"] == "incident.escalated"
        assert "localhost:8080" not in captured_contexts[-1]["detail_url"]
        assert sorted(captured_recipients[-1]) == sorted([owner.id, member.id])

        # 4. Retrying a succeeded log is rejected unless force=true
        ok_log_id = r_retry.data["id"]
        assert member_client.post(f"/api/v1/notifications/logs/{ok_log_id}/retry/").status_code == 400
        with patch.object(webhook_plugin, "send", side_effect=fake_send_ok):
            r_force = member_client.post(f"/api/v1/notifications/logs/{ok_log_id}/retry/", {"force": True}, format="json")
        assert r_force.status_code == 200

        # 5. Celery retry_notification_log also restores _retry_meta recipients & event_type
        with patch.object(webhook_plugin, "send", side_effect=fake_send_ok):
            celery_res = retry_notification_log(failed_log.id)
        assert celery_res["status"] == NotificationLogStatus.SUCCESS
        assert captured_contexts[-1]["event_type"] == "incident.escalated"
        assert sorted(captured_recipients[-1]) == sorted([owner.id, member.id])

    def test_p0_user_notification_profile_blocks_account_takeover(self):
        attacker = _make_user("attacker_u")
        victim = _make_user("victim_admin", is_superuser=True)
        attacker_prof = UserNotificationProfile.objects.create(user=attacker, wecom_userid="attacker_im")

        c = _auth_client(attacker)
        resp = c.patch(
            f"/api/v1/notifications/profiles/{attacker_prof.id}/",
            {"user_id": victim.id, "wecom_userid": "hijacked_im"},
            format="json",
        )
        assert resp.status_code == 403
        attacker_prof.refresh_from_db()
        assert attacker_prof.user_id == attacker.id
        assert not UserNotificationProfile.objects.filter(user=victim).exists()

    def test_p0_analytics_cleanup_strictly_workspace_scoped(self):
        ws_a = Workspace.objects.create(name="WS A", slug="cleanup-ws-a")
        ws_b = Workspace.objects.create(name="WS B", slug="cleanup-ws-b")
        admin_a = _make_user("admin_a")
        WorkspaceMember.objects.create(workspace=ws_a, user=admin_a, role_code=WorkspaceRole.ADMIN)

        old_ts = timezone.now() - timedelta(days=200)
        integ_a = Integration.objects.create(workspace=ws_a, name="IA", adapter_type="prometheus")
        integ_b = Integration.objects.create(workspace=ws_b, name="IB", adapter_type="prometheus")
        raw_a = RawEvent.objects.create(workspace=ws_a, integration=integ_a, payload={})
        raw_b = RawEvent.objects.create(workspace=ws_b, integration=integ_b, payload={})
        RawEvent.objects.filter(pk__in=[raw_a.id, raw_b.id]).update(received_at=old_ts)

        alert_a = Alert.objects.create(
            workspace=ws_a,
            integration=integ_a,
            fingerprint="fp-a",
            title="Old A",
            status=AlertStatus.RESOLVED,
            handling_status=AlertHandlingStatus.CLOSED,
            first_fired_at=old_ts,
            last_fired_at=old_ts,
            closed_at=old_ts,
        )
        alert_b = Alert.objects.create(
            workspace=ws_b,
            integration=integ_b,
            fingerprint="fp-b",
            title="Old B",
            status=AlertStatus.RESOLVED,
            handling_status=AlertHandlingStatus.CLOSED,
            first_fired_at=old_ts,
            last_fired_at=old_ts,
            closed_at=old_ts,
        )

        c = _auth_client(admin_a, ws_a.id)
        # Invalid integer -> 400 (no 500)
        assert c.post("/api/v1/analytics/cleanup/", {"raw_event_days": "not-an-int"}, format="json").status_code == 400

        resp = c.post(
            "/api/v1/analytics/cleanup/",
            {"raw_event_days": 1, "notification_log_days": 1, "closed_alert_days": 1},
            format="json",
        )
        assert resp.status_code == 200
        assert resp.data["workspace_id"] == ws_a.id
        assert not RawEvent.objects.filter(pk=raw_a.id).exists()
        assert not Alert.objects.filter(pk=alert_a.id).exists()
        # Workspace B's data MUST be completely untouched!
        assert RawEvent.objects.filter(pk=raw_b.id).exists()
        assert Alert.objects.filter(pk=alert_b.id).exists()

    def test_p1_workspace_admin_cannot_escalate_to_owner(self):
        ws = Workspace.objects.create(name="RBAC WS", slug="rbac-owner-guard")
        owner = _make_user("ws_owner_1")
        admin = _make_user("ws_admin_1")
        target = _make_user("ws_target_1")
        owner_mem = WorkspaceMember.objects.create(workspace=ws, user=owner, role_code=WorkspaceRole.OWNER)
        admin_mem = WorkspaceMember.objects.create(workspace=ws, user=admin, role_code=WorkspaceRole.ADMIN)

        c = _auth_client(admin, ws.id)
        # Cannot add a new OWNER
        r1 = c.post(
            f"/api/v1/workspaces/{ws.id}/members/",
            {"user_id": target.id, "role_code": WorkspaceRole.OWNER},
            format="json",
        )
        assert r1.status_code == 403
        # Cannot promote self to OWNER
        r2 = c.patch(
            f"/api/v1/workspaces/{ws.id}/members/{admin_mem.id}/",
            {"role_code": WorkspaceRole.OWNER},
            format="json",
        )
        assert r2.status_code == 403
        # Cannot demote or remove existing OWNER
        r3 = c.patch(
            f"/api/v1/workspaces/{ws.id}/members/{owner_mem.id}/",
            {"role_code": WorkspaceRole.VIEWER},
            format="json",
        )
        assert r3.status_code == 403
        r4 = c.delete(f"/api/v1/workspaces/{ws.id}/members/{owner_mem.id}/")
        assert r4.status_code == 403
        # Cannot batch-import as OWNER
        r5 = c.post(
            f"/api/v1/workspaces/{ws.id}/members/batch-import/",
            {"user_ids": [target.id], "role_code": WorkspaceRole.OWNER},
            format="json",
        )
        assert r5.status_code == 403

    def test_p1_cross_workspace_fk_injection_rejected(self):
        ws_a = Workspace.objects.create(name="FK WS A", slug="fk-ws-a")
        ws_b = Workspace.objects.create(name="FK WS B", slug="fk-ws-b")
        admin_a = _make_user("fk_admin_a")
        WorkspaceMember.objects.create(workspace=ws_a, user=admin_a, role_code=WorkspaceRole.ADMIN)

        team_b = Team.objects.create(workspace=ws_b, name="Other Team")
        tpl_b = NotificationTemplate.objects.create(workspace=ws_b, name="Other Tpl", content="{{ incident.title }}")
        ch_b = NotificationChannel.objects.create(
            workspace=ws_b,
            name="Other Ch",
            channel_type=NotificationChannelType.WEBHOOK,
            config={"url": "https://other.example.com"},
        )

        c = _auth_client(admin_a, ws_a.id)
        # 1. RoutingRule with team from WS B -> 400
        r_rule = c.post(
            "/api/v1/routing-rules/",
            {
                "name": "Bad Route",
                "matchers": [{"key": "severity", "op": "=", "value": "P1"}],
                "target_type": "team",
                "target_team": team_b.id,
            },
            format="json",
        )
        assert r_rule.status_code == 400

        # 2. NotificationChannel referencing template from WS B -> 400
        r_ch = c.post(
            "/api/v1/notifications/channels/",
            {
                "name": "Bad Ch",
                "channel_type": NotificationChannelType.WEBHOOK,
                "config": {"url": "https://a.example.com"},
                "template": tpl_b.id,
            },
            format="json",
        )
        assert r_ch.status_code == 400

        # 3. WorkspaceInsightConfig referencing channel from WS B -> 400
        r_cfg = c.patch(
            "/api/v1/incidents/insight-config/",
            {"action_reminder_channel": ch_b.id},
            format="json",
        )
        assert r_cfg.status_code == 400

        # 4. OnCallSchedule referencing team or notify_channel_ids from WS B -> 400
        r_sched = c.post(
            "/api/v1/oncall/schedules/",
            {"name": "Bad Sched", "team": team_b.id},
            format="json",
        )
        assert r_sched.status_code == 400
        r_sched_ch = c.post(
            "/api/v1/oncall/schedules/",
            {"name": "Bad Sched Ch", "notify_channel_ids": [ch_b.id]},
            format="json",
        )
        assert r_sched_ch.status_code == 400

        # 5. RoutingRule & EscalationPolicy referencing notify_channel_ids from WS B -> 400 (GA-BUG-009)
        r_rule_ch = c.post(
            "/api/v1/routing-rules/",
            {
                "name": "Bad Route Ch",
                "matchers": [{"key": "severity", "op": "=", "value": "P1"}],
                "target_type": "users",
                "target_user_ids": [admin_a.id],
                "notify_channel_ids": [ch_b.id],
            },
            format="json",
        )
        assert r_rule_ch.status_code == 400
        r_ep_ch = c.post(
            "/api/v1/oncall/escalation-policies/",
            {
                "name": "Bad EP Ch",
                "steps": [
                    {
                        "step_order": 1,
                        "delay_minutes": 0,
                        "target_type": "users",
                        "target_user_ids": [admin_a.id],
                        "notify_channel_ids": [ch_b.id],
                    }
                ],
            },
            format="json",
        )
        assert r_ep_ch.status_code == 400

    def test_p1_secret_masking_and_blank_secret_preservation(self):
        # 1. Notification & Identity crypto preserve existing secrets on blank edit and mask nested headers
        stored_ch = encrypt_channel_config(
            {"webhook_url": "https://qyapi.weixin.qq.com/secret-token-1234", "headers": {"Authorization": "Bearer supersecret999"}},
        )
        updated_ch = encrypt_channel_config({"webhook_url": "", "headers": {"Authorization": ""}}, stored_ch)
        dec_ch = decrypt_channel_config(updated_ch)
        assert dec_ch["webhook_url"] == "https://qyapi.weixin.qq.com/secret-token-1234"
        assert dec_ch["headers"]["Authorization"] == "Bearer supersecret999"
        masked_ch = mask_channel_config(updated_ch)
        assert "supersecret999" not in str(masked_ch)
        assert "****" in masked_ch["headers"]["Authorization"]

        stored_id = encrypt_identity_config({"corp_secret": "wecom_super_secret_888"})
        updated_id = encrypt_identity_config({"corp_secret": ""}, stored_id)
        assert decrypt_identity_config(updated_id)["corp_secret"] == "wecom_super_secret_888"
        assert "wecom_super_secret_888" not in str(mask_identity_config(updated_id))

        # 2. EnrichmentSourceSerializer masks HTTP Authorization header for Viewers & preserves on edit
        ws = Workspace.objects.create(name="Enrich Sec WS", slug="enrich-sec-ws")
        admin = _make_user("enrich_admin")
        viewer = _make_user("enrich_viewer")
        WorkspaceMember.objects.create(workspace=ws, user=admin, role_code=WorkspaceRole.ADMIN)
        WorkspaceMember.objects.create(workspace=ws, user=viewer, role_code=WorkspaceRole.VIEWER)

        c_admin = _auth_client(admin, ws.id)
        r_create = c_admin.post(
            "/api/v1/enrichments/sources/",
            {
                "name": "CMDB HTTP",
                "source_type": EnrichmentSourceType.HTTP_API,
                "match_label_key": "host",
                "config": {
                    "url_template": "https://cmdb.example.com/hosts/{key}",
                    "headers": {"Authorization": "Bearer secret_cmdb_token_xyz", "X-App": "bubusentry"},
                },
            },
            format="json",
        )
        assert r_create.status_code == 201
        src_id = r_create.data["id"]

        c_viewer = _auth_client(viewer, ws.id)
        r_view = c_viewer.get(f"/api/v1/enrichments/sources/{src_id}/")
        assert r_view.status_code == 200
        assert "secret_cmdb_token_xyz" not in str(r_view.data["config"])
        assert "****" in r_view.data["config"]["headers"]["Authorization"]
        assert r_view.data["config"]["headers"]["X-App"] == "bubusentry"

        # DB stores encrypted ciphertext
        src = EnrichmentSource.objects.get(pk=src_id)
        assert src.config["headers"]["Authorization"].startswith("enc::")

    def test_p1_auth_cooldown_by_user_id_and_sso_redirect_validation(self):
        policy = SystemLoginPolicy.get_solo()
        policy.allow_mobile_code_login = True
        policy.login_code_cooldown_seconds = 60
        policy.save()

        u = _make_user("otp_user", email="OtpUser@Corp.Example", mobile="13900001234")
        provider = IdentityProvider.objects.create(
            name="WeCom Auth Test",
            plugin_type="wecom_directory",
            is_active=True,
            sso_enabled=True,
            login_code_enabled=True,
            config_json=encrypt_identity_config({"corp_id": "ww123", "agent_id": "1000002", "corp_secret": "sec123"}),
        )
        UserNotificationProfile.objects.create(user=u, wecom_userid="otp_wecom_uid")

        from apps.identity.plugins.registry import identity_plugin_registry

        wecom_plugin = identity_plugin_registry.get("wecom_directory")
        anon = APIClient()
        with patch.object(
            wecom_plugin,
            "send_login_code",
            return_value=(True, "sent"),
        ):
            r1 = anon.post("/api/v1/identity/auth/send-code/", {"identifier": "otpuser@corp.example"}, format="json")
            assert r1.status_code == 200
            # Case variation or alternate identifier for same user must hit per-user cooldown (429)
            r2 = anon.post("/api/v1/identity/auth/send-code/", {"identifier": "OTPUSER@CORP.EXAMPLE"}, format="json")
            assert r2.status_code == 429
            r3 = anon.post("/api/v1/identity/auth/send-code/", {"identifier": "13900001234"}, format="json")
            assert r3.status_code == 429

        # Untrusted external redirect_uri must be rejected (400)
        r_evil = anon.get(
            f"/api/v1/identity/auth/sso/{provider.id}/authorize/",
            {"redirect_uri": "https://evil-phishing.example.com/steal"},
        )
        assert r_evil.status_code == 400

    def test_init_settings_never_exposes_default_password_or_secrets_to_anon_or_regular_user(self):
        import json
        from pathlib import Path
        from application import dispatch
        from core.system.models import SystemConfig

        # 1. Fixture must mark default_password as backend-only (status=False)
        fixture_path = (
            Path(__file__).resolve().parent.parent
            / "backend"
            / "core"
            / "system"
            / "fixtures"
            / "init_systemconfig.json"
        )
        fixture_data = json.loads(fixture_path.read_text(encoding="utf-8"))
        base_group = next(item for item in fixture_data if item.get("key") == "base")
        default_pwd_item = next(c for c in base_group["children"] if c.get("key") == "default_password")
        assert default_pwd_item["status"] is False

        # 2. Even if DB row for default_password or cloud secret has status=True, /api/init/settings/ allowlist MUST drop it
        base_parent, _ = SystemConfig.objects.update_or_create(
            key="base", parent=None, defaults={"title": "基础配置", "status": True}
        )
        storage_parent, _ = SystemConfig.objects.update_or_create(
            key="file_storage", parent=None, defaults={"title": "文件存储配置", "status": True}
        )
        SystemConfig.objects.update_or_create(
            key="web_title",
            parent=base_parent,
            defaults={"title": "网页标题", "value": "BubuSentry Public", "status": True, "form_item_type": 0},
        )
        SystemConfig.objects.update_or_create(
            key="default_password",
            parent=base_parent,
            defaults={"title": "默认密码", "value": "TOP_SECRET_INIT_PWD_999", "status": True, "form_item_type": 0},
        )
        SystemConfig.objects.update_or_create(
            key="aliyun_access_secret",
            parent=storage_parent,
            defaults={"title": "OSS Secret", "value": "OSS_SECRET_SHOULD_NOT_LEAK", "status": True, "form_item_type": 0},
        )
        dispatch.refresh_system_config()

        # Anonymous access
        anon = APIClient()
        for url in ("/api/init/settings/", "/api/init/settings/?key=base|file_storage"):
            resp = anon.get(url)
            assert resp.status_code == 200
            payload = resp.json()["data"]
            assert payload.get("base.web_title") == "BubuSentry Public"
            assert "base.default_password" not in payload
            assert "file_storage.aliyun_access_secret" not in payload
            raw = resp.content.decode("utf-8")
            assert "TOP_SECRET_INIT_PWD_999" not in raw
            assert "OSS_SECRET_SHOULD_NOT_LEAK" not in raw

        # Regular authenticated non-admin user
        regular_user = _make_user("regular_init_reader", is_superuser=False)
        reg_client = _auth_client(regular_user)
        resp_reg = reg_client.get("/api/init/settings/")
        assert resp_reg.status_code == 200
        reg_payload = resp_reg.json()["data"]
        assert "base.default_password" not in reg_payload
        assert "TOP_SECRET_INIT_PWD_999" not in resp_reg.content.decode("utf-8")

    def test_user_create_and_reset_default_password_server_side_only(self):
        import hashlib
        from django.contrib.auth.hashers import check_password
        from application import dispatch
        from core.system.models import Role, SystemConfig

        base_parent, _ = SystemConfig.objects.update_or_create(
            key="base", parent=None, defaults={"title": "基础配置", "status": True}
        )
        SystemConfig.objects.update_or_create(
            key="default_password",
            parent=base_parent,
            defaults={"title": "默认密码", "value": "ServerOnlyDefault#2026", "status": False, "form_item_type": 0},
        )
        dispatch.refresh_system_config()

        role, _ = Role.objects.get_or_create(key="member_test_role", defaults={"name": "测试角色", "sort": 1})
        admin = _make_user("pwd_superadmin", is_superuser=True)
        client = _auth_client(admin)

        # Create user without sending password -> server applies base.default_password and never returns it
        res_create = client.post(
            "/api/system/user/",
            {
                "username": "created_without_pwd",
                "name": "NoPwd User",
                "role": [role.id],
                "is_active": True,
            },
            format="json",
        )
        assert res_create.status_code == 200, res_create.content
        body_text = res_create.content.decode("utf-8")
        assert "ServerOnlyDefault#2026" not in body_text
        assert "password" not in (res_create.json().get("data") or {})

        created = User.objects.get(username="created_without_pwd")
        expected_md5 = hashlib.md5("ServerOnlyDefault#2026".encode("utf-8")).hexdigest()
        assert check_password(expected_md5, created.password)

        # Reset password endpoint also uses server-side default without echoing plaintext
        created.set_password("changed_before_reset")
        created.save(update_fields=["password"])
        res_reset = client.put(f"/api/system/user/{created.id}/reset_to_default_password/")
        assert res_reset.status_code == 200
        assert "ServerOnlyDefault#2026" not in res_reset.content.decode("utf-8")
        created.refresh_from_db()
        assert check_password(expected_md5, created.password)

    def test_system_config_secret_encryption_masking_preservation_and_operation_log_redaction(self):
        import secrets
        from application import dispatch
        from core.system.models import OperationLog, SystemConfig

        marker_initial = f"S18_PWD_{secrets.token_hex(6)}"
        marker_updated = f"S18_NEW_{secrets.token_hex(6)}"
        marker_patch = f"S18_PAT_{secrets.token_hex(6)}"
        marker_legacy_log = f"S18_LEG_{secrets.token_hex(6)}"

        admin = _make_user("cfg_superadmin", is_superuser=True)
        regular = _make_user("cfg_regular", is_superuser=False)
        admin_client = _auth_client(admin)
        reg_client = _auth_client(regular)
        anon_client = APIClient()

        base_parent, _ = SystemConfig.objects.update_or_create(
            key="base", parent=None, defaults={"title": "基础配置", "status": True}
        )
        pwd_cfg, _ = SystemConfig.objects.update_or_create(
            key="default_password",
            parent=base_parent,
            defaults={"title": "创建用户默认密码", "value": marker_initial, "status": False, "form_item_type": 0},
        )
        title_cfg, _ = SystemConfig.objects.update_or_create(
            key="web_title",
            parent=base_parent,
            defaults={"title": "网页标题", "value": "BubuSentry", "status": True, "form_item_type": 0},
        )
        pwd_cfg.refresh_from_db()

        # 1. DB stores encrypted ciphertext, internal dispatch decrypts plaintext
        assert isinstance(pwd_cfg.value, str) and pwd_cfg.value.startswith("enc::")
        assert marker_initial not in pwd_cfg.value
        dispatch.refresh_system_config()
        assert dispatch.get_system_config_values("base.default_password") == marker_initial

        # 2. Admin config endpoints (grouped list, child list, detail) mask sensitive values
        for url in (
            "/api/system/system_config/?parent__isnull=true",
            f"/api/system/system_config/?parent={base_parent.id}",
            f"/api/system/system_config/{pwd_cfg.id}/",
        ):
            r = admin_client.get(url)
            assert r.status_code == 200, r.content
            raw = r.content.decode("utf-8")
            assert marker_initial not in raw, f"Plaintext leaked in {url}"
            assert "enc::" not in raw, f"Raw ciphertext leaked in {url}"

        detail_data = admin_client.get(f"/api/system/system_config/{pwd_cfg.id}/").json()["data"]
        assert detail_data["is_sensitive"] is True
        assert detail_data["has_value"] is True
        assert "****" in detail_data["value"]
        masked_placeholder = detail_data["value"]

        # Anonymous and regular user init settings never see sensitive configs
        for c in (anon_client, reg_client):
            r_init = c.get("/api/init/settings/")
            assert r_init.status_code == 200
            assert "base.default_password" not in r_init.json()["data"]
            assert marker_initial not in r_init.content.decode("utf-8")

        # 3. Edit preservation (masked/blank preserves ciphertext), rotation, and operation log scrubbing
        # Saving with masked placeholder or blank preserves existing secret
        r_keep = admin_client.put(
            "/api/system/system_config/save_content/",
            [
                {"id": title_cfg.id, "parent": base_parent.id, "title": "网页标题", "key": "web_title", "value": "BubuSentry v2"},
                {"id": pwd_cfg.id, "parent": base_parent.id, "title": "创建用户默认密码", "key": "default_password", "value": masked_placeholder},
            ],
            format="json",
        )
        assert r_keep.status_code == 200, r_keep.content
        assert dispatch.get_system_config_values("base.default_password") == marker_initial

        r_keep_blank = admin_client.patch(
            f"/api/system/system_config/{pwd_cfg.id}/",
            {"value": ""},
            format="json",
        )
        assert r_keep_blank.status_code == 200 and r_keep_blank.json()["code"] == 2000, r_keep_blank.content
        assert dispatch.get_system_config_values("base.default_password") == marker_initial

        # Saving new secret encrypts it and NEVER writes plaintext into OperationLog
        r_rot = admin_client.put(
            "/api/system/system_config/save_content/",
            [
                {"id": pwd_cfg.id, "parent": base_parent.id, "title": "创建用户默认密码", "key": "default_password", "value": marker_updated},
            ],
            format="json",
        )
        assert r_rot.status_code == 200
        pwd_cfg.refresh_from_db()
        assert pwd_cfg.value.startswith("enc::")
        assert marker_updated not in pwd_cfg.value
        assert dispatch.get_system_config_values("base.default_password") == marker_updated

        # PATCH by PK without `key` in request body must also be scrubbed in OperationLog
        r_pat = admin_client.patch(
            f"/api/system/system_config/{pwd_cfg.id}/",
            {"value": marker_patch},
            format="json",
        )
        assert r_pat.status_code == 200 and r_pat.json()["code"] == 2000, r_pat.content
        assert marker_patch not in r_pat.content.decode("utf-8")
        assert dispatch.get_system_config_values("base.default_password") == marker_patch

        # Explicit clear_value=True clears stored secret
        r_clr = admin_client.patch(
            f"/api/system/system_config/{pwd_cfg.id}/",
            {"clear_value": True},
            format="json",
        )
        assert r_clr.status_code == 200 and r_clr.json()["code"] == 2000, r_clr.content
        pwd_cfg.refresh_from_db()
        assert pwd_cfg.value == ""
        assert not dispatch.get_system_config_values("base.default_password")

        # Assert zero plaintext markers persisted in OperationLog DB rows
        all_logs_db = list(OperationLog.objects.all())
        assert len(all_logs_db) >= 3
        for log_row in all_logs_db:
            combined = f"{log_row.request_body} {log_row.json_result} {log_row.request_msg}"
            for secret_marker in (marker_initial, marker_updated, marker_patch):
                assert secret_marker not in combined, f"Secret marker leaked in OperationLog DB row {log_row.id}"

        # 3b. String ID in save_content MUST still scrub OperationLog DB & API
        marker_str_id = f"S18_STRID_{secrets.token_hex(6)}"
        r_str = admin_client.put(
            "/api/system/system_config/save_content/",
            [{"id": str(pwd_cfg.id), "value": marker_str_id}],
            format="json",
        )
        assert r_str.status_code == 200 and r_str.json()["code"] == 2000, r_str.content
        assert dispatch.get_system_config_values("base.default_password") == marker_str_id
        for log_row in OperationLog.objects.all():
            assert marker_str_id not in f"{log_row.request_body} {log_row.json_result} {log_row.request_msg}"

        # 3c. Reject unsupported dict/list object written to scalar sensitive key + atomic save_content rollback
        marker_before_fail = marker_str_id
        marker_atomic_first = f"S18_ATOM_{secrets.token_hex(6)}"
        marker_bad_obj = f"S18_OBJ_{secrets.token_hex(6)}"
        r_bad_single = admin_client.patch(
            f"/api/system/system_config/{pwd_cfg.id}/",
            {"value": {"nested": marker_bad_obj}},
            format="json",
        )
        assert r_bad_single.status_code == 400 or r_bad_single.json().get("code") != 2000
        assert dispatch.get_system_config_values("base.default_password") == marker_before_fail

        # Batch save_content where item #1 updates password and item #2 fails validation -> BOTH DB and cache unchanged!
        r_batch_fail = admin_client.put(
            "/api/system/system_config/save_content/",
            [
                {"id": pwd_cfg.id, "value": marker_atomic_first},
                {"id": pwd_cfg.id, "value": {"bad": marker_bad_obj}},
            ],
            format="json",
        )
        assert r_batch_fail.status_code == 400 or r_batch_fail.json().get("code") != 2000
        pwd_cfg.refresh_from_db()
        assert dispatch.get_system_config_values("base.default_password") == marker_before_fail
        assert marker_atomic_first not in str(pwd_cfg.value)

        # 3d. Structured array config (form_item_type=11) with embedded api_key encrypts on save, masks on read, preserves on blank
        marker_arr_secret = f"S18_ARR_{secrets.token_hex(6)}"
        arr_cfg = SystemConfig.objects.create(
            parent=base_parent,
            title="扩展数组配置",
            key="extra_kv_items",
            form_item_type=11,
            status=False,
            value=[
                {"key": "endpoint", "title": "Endpoint", "value": "https://api.example.com"},
                {"key": "api_key", "title": "API Key", "value": marker_arr_secret},
            ],
        )
        arr_cfg.refresh_from_db()
        arr_api_item = next(e for e in arr_cfg.value if e["key"] == "api_key")
        assert arr_api_item["value"].startswith("enc::")
        assert marker_arr_secret not in arr_api_item["value"]
        # Read API masks embedded secret
        r_arr_detail = admin_client.get(f"/api/system/system_config/{arr_cfg.id}/")
        assert r_arr_detail.status_code == 200
        assert marker_arr_secret not in r_arr_detail.content.decode("utf-8")
        assert "enc::" not in r_arr_detail.content.decode("utf-8")
        # Dispatch decrypts embedded secret for internal callers
        dispatch.refresh_system_config()
        arr_decrypted = dispatch.get_system_config_values("base.extra_kv_items")
        assert next(e for e in arr_decrypted if e["key"] == "api_key")["value"] == marker_arr_secret

        # 3e. Redis cache branch MUST store encrypted ciphertexts, NEVER plaintext
        from django.core.cache import cache

        old_db_type = dispatch.dispatch_db_type
        try:
            dispatch.dispatch_db_type = "redis"
            cache.delete("init_system_config")
            dispatch.refresh_system_config()
            raw_cached = cache.get("init_system_config")
            assert isinstance(raw_cached, dict)
            assert str(raw_cached.get("base.default_password", "")).startswith("enc::")
            assert marker_str_id not in str(raw_cached)
            assert marker_arr_secret not in str(raw_cached)
            # Decrypted on read
            assert dispatch.get_system_config_values("base.default_password") == marker_str_id
            assert dispatch.get_system_config().get("base.default_password") == marker_str_id
        finally:
            dispatch.dispatch_db_type = old_db_type
            cache.delete("init_system_config")

        # 4. Migration 0003 + OperationLog read scrubs legacy array plaintext, string-ID request_body, and request_msg
        import importlib

        mig_0003 = importlib.import_module("core.system.migrations.0003_encrypt_sensitive_system_configs")
        marker_mig_arr = f"S18_MIGARR_{secrets.token_hex(6)}"
        marker_mig_msg = f"S18_MIGMSG_{secrets.token_hex(6)}"
        # Bypass model save to simulate pre-0003 legacy plaintext rows in DB
        SystemConfig.objects.filter(pk=arr_cfg.pk).update(
            value=[{"key": "api_key", "title": "API Key", "value": marker_mig_arr}]
        )
        legacy_log = OperationLog.objects.create(
            request_modular="系统配置",
            request_path="/api/system/system_config/save_content/",
            request_method="PUT",
            request_body=str({"data": [{"id": str(pwd_cfg.id), "value": marker_legacy_log}]}),
            json_result=str({"code": 2000, "msg": f"password={marker_legacy_log}"}),
            request_msg=f"updated secret={marker_mig_msg} and {marker_mig_arr}",
            response_code="2000",
        )

        class _AppsProxy:
            def get_model(self, app_label, model_name):
                return SystemConfig if model_name == "SystemConfig" else OperationLog

        mig_0003.encrypt_existing_sensitive_configs_and_scrub_logs(_AppsProxy(), None)
        arr_cfg.refresh_from_db()
        assert arr_cfg.value[0]["value"].startswith("enc::")
        assert marker_mig_arr not in str(arr_cfg.value)
        legacy_log.refresh_from_db()
        for tok in (marker_legacy_log, marker_mig_msg, marker_mig_arr):
            assert tok not in f"{legacy_log.request_body} {legacy_log.json_result} {legacy_log.request_msg}"

        r_oplog = admin_client.get("/api/system/operation_log/")
        assert r_oplog.status_code == 200
        oplog_raw = r_oplog.content.decode("utf-8")
        for secret_marker in (marker_initial, marker_updated, marker_patch, marker_str_id, marker_legacy_log, marker_mig_msg, marker_mig_arr):
            assert secret_marker not in oplog_raw

    def test_excel_gender_import_roundtrip_and_bootstrap_base_definitions(self):
        import io
        import openpyxl
        from django.core.management import call_command
        from core.system.models import SystemConfig
        from core.system.views.user import UserProfileImportSerializer, UserViewSet

        # 1. Verify import_field_dict gender mapping matches Users.GENDER_CHOICES (0=未知, 1=男, 2=女) via real Excel round-trip
        gender_map = UserViewSet.import_field_dict["gender"]["choices"]["data"]
        assert gender_map == {"未知": 0, "男": 1, "女": 2}
        assert dict((label, code) for code, label in User.GENDER_CHOICES) == gender_map

        base_parent, _ = SystemConfig.objects.update_or_create(
            key="base", parent=None, defaults={"title": "基础配置", "status": True}
        )
        SystemConfig.objects.update_or_create(
            key="default_password",
            parent=base_parent,
            defaults={"title": "默认密码", "value": "ExcelImportPwd#99", "status": False, "form_item_type": 0},
        )
        from application import dispatch

        dispatch.refresh_system_config()

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["登录账号", "用户名称", "用户性别"])
        ws.append(["xl_female", "Female User", "女"])
        ws.append(["xl_male", "Male User", "男"])
        ws.append(["xl_unknown", "Unknown User", "未知"])
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)

        wb_read = openpyxl.load_workbook(buf)
        rows = list(wb_read.active.iter_rows(values_only=True))
        for uname, display_name, gender_label in rows[1:]:
            ser = UserProfileImportSerializer(
                data={"username": uname, "name": display_name, "gender": gender_map[gender_label], "is_active": True}
            )
            assert ser.is_valid(), ser.errors
            ser.save()

        assert User.objects.get(username="xl_female").gender == 2
        assert User.objects.get(username="xl_male").gender == 1
        assert User.objects.get(username="xl_unknown").gender == 0

        # 2. Clean-DB bootstrap_bubusentry initializes base SystemConfig schema WITHOUT preset password
        SystemConfig.objects.all().delete()
        call_command("bootstrap_bubusentry", "--skip-workspace")

        default_pwd_cfg = SystemConfig.objects.get(parent__key="base", key="default_password")
        assert default_pwd_cfg.value == ""
        assert default_pwd_cfg.status is False

        # Idempotent re-run must preserve admin custom edits
        web_title_cfg = SystemConfig.objects.get(parent__key="base", key="web_title")
        web_title_cfg.value = "My Custom Sentry"
        web_title_cfg.save()
        call_command("bootstrap_bubusentry", "--skip-workspace")
        web_title_cfg.refresh_from_db()
        assert web_title_cfg.value == "My Custom Sentry"

    def test_structured_secret_no_cross_key_inheritance_and_strict_types(self):
        import secrets
        from application import dispatch
        from core.system.models import SystemConfig

        admin = _make_user("struct_cfg_admin", is_superuser=True)
        client = _auth_client(admin)

        base_parent, _ = SystemConfig.objects.update_or_create(
            key="base", parent=None, defaults={"title": "基础配置", "status": True}
        )
        orig_secret = f"OrigKey_{secrets.token_hex(6)}"
        arr_cfg = SystemConfig.objects.create(
            parent=base_parent,
            title="结构化密钥数组",
            key="structured_secrets",
            form_item_type=11,
            status=False,
            value=[{"key": "api_key", "title": "API Key", "value": orig_secret}],
        )

        # 1. Prepend a NEW blank secret with a DIFFERENT key while preserving old item -> NEVER inherit across keys!
        r_prepend = client.put(
            "/api/system/system_config/save_content/",
            [
                {
                    "id": arr_cfg.id,
                    "value": [
                        {"key": "other_api_key", "title": "Other Key", "value": ""},
                        {"key": "api_key", "title": "API Key", "value": ""},
                    ],
                }
            ],
            format="json",
        )
        assert r_prepend.status_code == 200 and r_prepend.json()["code"] == 2000, r_prepend.content
        arr_cfg.refresh_from_db()
        by_key = {item["key"]: item["value"] for item in arr_cfg.value}
        assert by_key["other_api_key"] == "", "New key MUST NOT inherit secret from old item at index 0"
        assert by_key["api_key"].startswith("enc::")
        decrypted_list = dispatch.get_system_config_values("base.structured_secrets")
        decrypted_by_key = {item["key"]: item["value"] for item in decrypted_list}
        assert decrypted_by_key["other_api_key"] == ""
        assert decrypted_by_key["api_key"] == orig_secret

        # 2. Numeric value for nested sensitive field MUST be rejected (neither DB nor cache stores raw number)
        r_num = client.put(
            "/api/system/system_config/save_content/",
            [{"id": arr_cfg.id, "value": [{"key": "api_key", "title": "API Key", "value": 987654321}]}],
            format="json",
        )
        assert r_num.status_code == 400 or r_num.json().get("code") != 2000
        arr_cfg.refresh_from_db()
        assert "987654321" not in str(arr_cfg.value)
        assert {i["key"]: i["value"] for i in dispatch.get_system_config_values("base.structured_secrets")}["api_key"] == orig_secret

        # 3. String "false" for clear_value (both nested and top-level) MUST be rejected and NOT clear existing secret
        r_str_bool_nested = client.put(
            "/api/system/system_config/save_content/",
            [{"id": arr_cfg.id, "value": [{"key": "api_key", "title": "API Key", "value": "", "clear_value": "false"}]}],
            format="json",
        )
        assert r_str_bool_nested.status_code == 400 or r_str_bool_nested.json().get("code") != 2000
        assert {i["key"]: i["value"] for i in dispatch.get_system_config_values("base.structured_secrets")}["api_key"] == orig_secret

        pwd_cfg, _ = SystemConfig.objects.update_or_create(
            key="default_password",
            parent=base_parent,
            defaults={"title": "默认密码", "value": orig_secret, "status": False, "form_item_type": 0},
        )
        r_str_bool_top = client.patch(
            f"/api/system/system_config/{pwd_cfg.id}/",
            {"clear_value": "false"},
            format="json",
        )
        assert r_str_bool_top.status_code == 400 or r_str_bool_top.json().get("code") != 2000
        assert dispatch.get_system_config_values("base.default_password") == orig_secret

        # 4. P2-1 masked round-trip: duplicate keys & keyless nested sensitive arrays MUST be rejected without mutating DB
        dup_sec_1 = f"DupSec1_{secrets.token_hex(5)}"
        dup_sec_2 = f"DupSec2_{secrets.token_hex(5)}"
        # 4a. Creating duplicate-key sensitive array via API is rejected
        r_dup_create = client.post(
            "/api/system/system_config/",
            {
                "parent": base_parent.id,
                "title": "重复键数组",
                "key": "dup_api_keys",
                "form_item_type": 11,
                "status": False,
                "value": [
                    {"key": "api_key", "title": "A", "value": dup_sec_1},
                    {"key": "api_key", "title": "B", "value": dup_sec_2},
                ],
            },
            format="json",
        )
        assert r_dup_create.status_code == 400 or r_dup_create.json().get("code") != 2000
        assert not SystemConfig.objects.filter(parent=base_parent, key="dup_api_keys").exists()

        # Even if legacy DB already has duplicate keys, GET masked -> save_content & PATCH MUST reject & keep DB intact
        legacy_dup = SystemConfig.objects.create(
            parent=base_parent, title="历史重复键", key="legacy_dup_keys", form_item_type=11, status=False, value=[]
        )
        from apps.common.secrets import encrypt_prefixed_secret

        legacy_dup_val = [
            {"key": "api_key", "title": "A", "value": encrypt_prefixed_secret(dup_sec_1)},
            {"key": "api_key", "title": "B", "value": encrypt_prefixed_secret(dup_sec_2)},
        ]
        SystemConfig.objects.filter(pk=legacy_dup.pk).update(value=legacy_dup_val)
        masked_dup_detail = client.get(f"/api/system/system_config/{legacy_dup.id}/").json()["data"]
        assert dup_sec_1 not in str(masked_dup_detail) and dup_sec_2 not in str(masked_dup_detail)

        r_dup_batch = client.put(
            "/api/system/system_config/save_content/",
            [{"id": legacy_dup.id, "value": masked_dup_detail["value"]}],
            format="json",
        )
        assert r_dup_batch.status_code == 400 or r_dup_batch.json().get("code") != 2000
        r_dup_single = client.patch(
            f"/api/system/system_config/{legacy_dup.id}/",
            {"value": masked_dup_detail["value"]},
            format="json",
        )
        assert r_dup_single.status_code == 400 or r_dup_single.json().get("code") != 2000
        legacy_dup.refresh_from_db()
        assert legacy_dup.value == legacy_dup_val

        # 4b. Keyless nested sensitive array (profiles with title + api_key, no key/id) rejected on create & masked round-trip
        prof_sec = f"ProfSec_{secrets.token_hex(5)}"
        r_keyless_create = client.post(
            "/api/system/system_config/",
            {
                "parent": base_parent.id,
                "title": "无键配置组",
                "key": "profiles",
                "form_item_type": 11,
                "status": False,
                "value": [{"title": "Primary", "api_key": prof_sec}],
            },
            format="json",
        )
        assert r_keyless_create.status_code == 400 or r_keyless_create.json().get("code") != 2000

        legacy_keyless = SystemConfig.objects.create(
            parent=base_parent, title="历史无键配置组", key="legacy_profiles", form_item_type=11, status=False, value=[]
        )
        legacy_keyless_val = [{"title": "Primary", "api_key": encrypt_prefixed_secret(prof_sec)}]
        SystemConfig.objects.filter(pk=legacy_keyless.pk).update(value=legacy_keyless_val)
        masked_kl = client.get(f"/api/system/system_config/{legacy_keyless.id}/").json()["data"]
        assert prof_sec not in str(masked_kl)
        r_kl_batch = client.put(
            "/api/system/system_config/save_content/",
            [{"id": legacy_keyless.id, "value": masked_kl["value"]}],
            format="json",
        )
        assert r_kl_batch.status_code == 400 or r_kl_batch.json().get("code") != 2000
        r_kl_single = client.patch(
            f"/api/system/system_config/{legacy_keyless.id}/",
            {"value": masked_kl["value"]},
            format="json",
        )
        assert r_kl_single.status_code == 400 or r_kl_single.json().get("code") != 2000
        legacy_keyless.refresh_from_db()
        assert legacy_keyless.value == legacy_keyless_val, "Keyless nested secret must NOT be silently cleared"

        # 4c. Valid unique-key array: reorder + masked round-trip preserves secrets, blank preserves, explicit clear_value clears
        sec_a = f"SecA_{secrets.token_hex(5)}"
        sec_b = f"SecB_{secrets.token_hex(5)}"
        r_valid_arr = client.post(
            "/api/system/system_config/",
            {
                "parent": base_parent.id,
                "title": "合规密钥数组",
                "key": "valid_profiles",
                "form_item_type": 11,
                "status": False,
                "value": [
                    {"key": "prof_a", "title": "A", "api_key": sec_a},
                    {"key": "prof_b", "title": "B", "api_key": sec_b},
                ],
            },
            format="json",
        )
        assert r_valid_arr.status_code == 200 and r_valid_arr.json()["code"] == 2000, r_valid_arr.content
        valid_id = r_valid_arr.json()["data"]["id"]
        masked_valid = client.get(f"/api/system/system_config/{valid_id}/").json()["data"]["value"]
        # Reorder [prof_b, prof_a] with masked values via save_content -> both secrets preserved cleanly
        r_reorder = client.put(
            "/api/system/system_config/save_content/",
            [{"id": valid_id, "value": [masked_valid[1], masked_valid[0]]}],
            format="json",
        )
        assert r_reorder.status_code == 200 and r_reorder.json()["code"] == 2000, r_reorder.content
        reordered_dec = {i["key"]: i["api_key"] for i in dispatch.get_system_config_values("base.valid_profiles")}
        assert reordered_dec == {"prof_a": sec_a, "prof_b": sec_b}
        # Blank preserves prof_a, explicit clear_value=True clears prof_b via PATCH
        r_blank_clear = client.patch(
            f"/api/system/system_config/{valid_id}/",
            {
                "value": [
                    {"key": "prof_a", "title": "A", "api_key": ""},
                    {"key": "prof_b", "title": "B", "api_key": "", "clear_value": True},
                ]
            },
            format="json",
        )
        assert r_blank_clear.status_code == 200 and r_blank_clear.json()["code"] == 2000, r_blank_clear.content
        after_bc = {i["key"]: i["api_key"] for i in dispatch.get_system_config_values("base.valid_profiles")}
        assert after_bc == {"prof_a": sec_a, "prof_b": ""}

    def test_nested_group_clear_value_propagates_recursively_via_patch_and_save_content(self):
        """P2-6: Group-level clear_value/clear_secret recursively clears all descendant credentials."""
        import secrets
        from application import dispatch
        from core.system.models import SystemConfig

        admin = _make_user("p2_6_cfg_admin", is_superuser=True)
        client = _auth_client(admin)
        base_parent, _ = SystemConfig.objects.update_or_create(
            key="base", parent=None, defaults={"title": "基础配置", "status": True}
        )

        a_api = f"GrpA_Api_{secrets.token_hex(4)}"
        a_tok = f"GrpA_Tok_{secrets.token_hex(4)}"
        a_ep = f"GrpA_Ep_{secrets.token_hex(4)}"
        b_api = f"GrpB_Api_{secrets.token_hex(4)}"
        b_tok = f"GrpB_Tok_{secrets.token_hex(4)}"

        r_create = client.post(
            "/api/system/system_config/",
            {
                "parent": base_parent.id,
                "title": "嵌套分组密钥",
                "key": "nested_secret_groups",
                "form_item_type": 11,
                "status": False,
                "value": [
                    {
                        "key": "grp_a",
                        "title": "Group A",
                        "api_key": a_api,
                        "auth": {"access_token": a_tok},
                        "endpoints": [{"key": "ep1", "secret_key": a_ep}],
                    },
                    {
                        "key": "grp_b",
                        "title": "Group B",
                        "api_key": b_api,
                        "auth": {"access_token": b_tok},
                    },
                ],
            },
            format="json",
        )
        assert r_create.status_code == 200 and r_create.json()["code"] == 2000, r_create.content
        cfg_id = r_create.json()["data"]["id"]

        # 1. Invalid string clear_value on intermediate group MUST be rejected and preserve all secrets
        r_bad = client.patch(
            f"/api/system/system_config/{cfg_id}/",
            {
                "value": [
                    {
                        "key": "grp_a",
                        "title": "Group A",
                        "clear_value": "false",
                        "api_key": "",
                        "auth": {"access_token": ""},
                        "endpoints": [{"key": "ep1", "secret_key": ""}],
                    },
                    {
                        "key": "grp_b",
                        "title": "Group B",
                        "api_key": "",
                        "auth": {"access_token": ""},
                    },
                ]
            },
            format="json",
        )
        assert r_bad.status_code == 400 or r_bad.json().get("code") != 2000
        dec_after_bad = {g["key"]: g for g in dispatch.get_system_config_values("base.nested_secret_groups")}
        assert dec_after_bad["grp_a"]["api_key"] == a_api
        assert dec_after_bad["grp_a"]["auth"]["access_token"] == a_tok
        assert dec_after_bad["grp_a"]["endpoints"][0]["secret_key"] == a_ep

        # 2. PATCH with intermediate group clear_value=True recursively clears ALL grp_a descendant secrets, keeps grp_b
        r_patch = client.patch(
            f"/api/system/system_config/{cfg_id}/",
            {
                "value": [
                    {
                        "key": "grp_a",
                        "title": "Group A",
                        "clear_value": True,
                        "api_key": "",
                        "auth": {"access_token": ""},
                        "endpoints": [{"key": "ep1", "secret_key": ""}],
                    },
                    {
                        "key": "grp_b",
                        "title": "Group B",
                        "api_key": "",
                        "auth": {"access_token": ""},
                    },
                ]
            },
            format="json",
        )
        assert r_patch.status_code == 200 and r_patch.json()["code"] == 2000, r_patch.content
        dec_after_patch = {g["key"]: g for g in dispatch.get_system_config_values("base.nested_secret_groups")}
        assert dec_after_patch["grp_a"]["api_key"] == ""
        assert dec_after_patch["grp_a"]["auth"]["access_token"] == ""
        assert dec_after_patch["grp_a"]["endpoints"][0]["secret_key"] == ""
        assert dec_after_patch["grp_b"]["api_key"] == b_api
        assert dec_after_patch["grp_b"]["auth"]["access_token"] == b_tok

        # 3. save_content PUT with intermediate group clear_secret=True recursively clears grp_b descendants
        r_save = client.put(
            "/api/system/system_config/save_content/",
            [
                {
                    "id": cfg_id,
                    "value": [
                        {
                            "key": "grp_a",
                            "title": "Group A",
                            "api_key": a_api,
                            "auth": {"access_token": a_tok},
                            "endpoints": [{"key": "ep1", "secret_key": a_ep}],
                        },
                        {
                            "key": "grp_b",
                            "title": "Group B",
                            "clear_secret": True,
                            "api_key": "",
                            "auth": {"access_token": ""},
                        },
                    ],
                }
            ],
            format="json",
        )
        assert r_save.status_code == 200 and r_save.json()["code"] == 2000, r_save.content
        dec_after_save = {g["key"]: g for g in dispatch.get_system_config_values("base.nested_secret_groups")}
        assert dec_after_save["grp_a"]["api_key"] == a_api
        assert dec_after_save["grp_a"]["auth"]["access_token"] == a_tok
        assert dec_after_save["grp_a"]["endpoints"][0]["secret_key"] == a_ep
        assert dec_after_save["grp_b"]["api_key"] == ""
        assert dec_after_save["grp_b"]["auth"]["access_token"] == ""


@pytest.mark.django_db(transaction=True)
class TestSystemConfigTransactionCacheConsistency:
    def test_batch_conflict_and_outer_rollback_never_pollute_cache_or_default_password(self):
        import hashlib
        import secrets
        from django.conf import settings as django_settings
        from django.contrib.auth.hashers import check_password
        from django.db import transaction
        from application import dispatch
        from core.system.models import Role, SystemConfig
        from core.system.views.user import _resolve_hashed_default_password

        admin = _make_user("tx_cfg_admin", is_superuser=True)
        client = _auth_client(admin)
        role, _ = Role.objects.get_or_create(key="tx_test_role", defaults={"name": "事务角色", "sort": 1})

        orig_pwd = f"TxOrig_{secrets.token_hex(5)}"
        uncommitted_batch_pwd = f"TxBatchBad_{secrets.token_hex(5)}"
        uncommitted_outer_pwd = f"TxOuterBad_{secrets.token_hex(5)}"
        committed_new_pwd = f"TxCommitOk_{secrets.token_hex(5)}"

        base_parent, _ = SystemConfig.objects.update_or_create(
            key="base", parent=None, defaults={"title": "基础配置", "status": True}
        )
        pwd_cfg, _ = SystemConfig.objects.update_or_create(
            key="default_password",
            parent=base_parent,
            defaults={"title": "默认密码", "value": orig_pwd, "status": False, "form_item_type": 0},
        )
        assert dispatch.get_system_config_values("base.default_password") == orig_pwd

        # 1. Batch save_content updates default_password AND inserts 2 conflicting new configs -> IntegrityError rollback
        r_conflict = client.put(
            "/api/system/system_config/save_content/",
            [
                {"id": pwd_cfg.id, "value": uncommitted_batch_pwd},
                {"parent": base_parent.id, "title": "冲突项1", "key": "dup_cfg_key", "value": "v1", "status": True},
                {"parent": base_parent.id, "title": "冲突项2", "key": "dup_cfg_key", "value": "v2", "status": True},
            ],
            format="json",
        )
        assert r_conflict.status_code != 200 or r_conflict.json().get("code") != 2000
        assert not SystemConfig.objects.filter(parent=base_parent, key="dup_cfg_key").exists()
        # Shared cache AND effective default password resolution MUST still use orig_pwd (NEVER uncommitted_batch_pwd)
        assert "base.dup_cfg_key" not in (django_settings.SYSTEM_CONFIG or {})
        assert dispatch.get_system_config_values("base.default_password") == orig_pwd
        resolved_hash = _resolve_hashed_default_password()
        assert check_password(hashlib.md5(orig_pwd.encode("utf-8")).hexdigest(), resolved_hash)
        assert not check_password(hashlib.md5(uncommitted_batch_pwd.encode("utf-8")).hexdigest(), resolved_hash)

        # 2. Outer transaction rollback after update + create + delete MUST NOT pollute shared cache
        try:
            with transaction.atomic():
                pwd_cfg.value = uncommitted_outer_pwd
                pwd_cfg.save()
                temp_cfg = SystemConfig.objects.create(
                    parent=base_parent, title="临时项", key="temp_rollback_key", value="temp", status=True
                )
                # Shared settings cache MUST NOT contain uncommitted values even mid-transaction
                assert "base.temp_rollback_key" not in (django_settings.SYSTEM_CONFIG or {})
                temp_cfg.delete()
                raise RuntimeError("force outer rollback")
        except RuntimeError:
            pass

        pwd_cfg.refresh_from_db()
        assert dispatch.get_system_config_values("base.default_password") == orig_pwd
        assert "base.temp_rollback_key" not in (django_settings.SYSTEM_CONFIG or {})
        # Creating a real user via API must receive orig_pwd, not uncommitted_outer_pwd
        r_user = client.post(
            "/api/system/user/",
            {"username": "tx_rollback_user", "name": "Tx User", "role": [role.id], "is_active": True},
            format="json",
        )
        assert r_user.status_code == 200 and r_user.json()["code"] == 2000
        created_u = User.objects.get(username="tx_rollback_user")
        assert check_password(hashlib.md5(orig_pwd.encode("utf-8")).hexdigest(), created_u.password)
        assert not check_password(hashlib.md5(uncommitted_outer_pwd.encode("utf-8")).hexdigest(), created_u.password)

        # 3. Successful commit refreshes cache and takes effect immediately
        with transaction.atomic():
            pwd_cfg.value = committed_new_pwd
            pwd_cfg.save()
        assert dispatch.get_system_config_values("base.default_password") == committed_new_pwd
        assert check_password(
            hashlib.md5(committed_new_pwd.encode("utf-8")).hexdigest(),
            _resolve_hashed_default_password(),
        )

    def test_system_config_batch_refresh_coalesced_to_once_per_commit(self):
        from django.core.cache import cache
        from django.db import transaction
        from application import dispatch
        from core.system.models import SystemConfig

        admin = _make_user("coalesce_cfg_admin", is_superuser=True)
        client = _auth_client(admin)

        login_parent, _ = SystemConfig.objects.update_or_create(
            key="login", parent=None, defaults={"title": "登录页配置", "status": True}
        )
        items = []
        for idx in range(9):
            obj, _ = SystemConfig.objects.update_or_create(
                parent=login_parent,
                key=f"field_{idx}",
                defaults={"title": f"字段 {idx}", "value": f"v0_{idx}", "status": True, "form_item_type": 0},
            )
            items.append(obj)

        orig_get_all = dispatch._get_all_system_config
        orig_cache_set = cache.set
        old_db_type = dispatch.dispatch_db_type
        read_calls = 0
        cache_writes = 0

        def counting_get_all():
            nonlocal read_calls
            read_calls += 1
            return orig_get_all()

        def counting_cache_set(key, val, *args, **kwargs):
            nonlocal cache_writes
            if key == "init_system_config":
                cache_writes += 1
            return orig_cache_set(key, val, *args, **kwargs)

        try:
            dispatch.dispatch_db_type = "redis"
            cache.delete("init_system_config")
            with patch.object(dispatch, "_get_all_system_config", side_effect=counting_get_all), patch.object(
                cache, "set", side_effect=counting_cache_set
            ):
                # 1. Batch saving 9 items triggers EXACTLY 1 full config read and 1 cache write after commit
                r_batch = client.put(
                    "/api/system/system_config/save_content/",
                    [{"id": obj.id, "value": f"v1_{i}"} for i, obj in enumerate(items)],
                    format="json",
                )
                assert r_batch.status_code == 200 and r_batch.json()["code"] == 2000, r_batch.content
                assert read_calls == 1, f"Expected 1 coalesced DB read for 9-item batch, got {read_calls}"
                assert cache_writes == 1, f"Expected 1 coalesced cache write for 9-item batch, got {cache_writes}"
                assert dispatch.get_system_config_values("login.field_8") == "v1_8"

                # 2. Rolled-back batch / outer transaction triggers 0 refreshes
                read_calls = 0
                cache_writes = 0
                try:
                    with transaction.atomic():
                        items[0].value = "rolled_back"
                        items[0].save()
                        items[1].value = "rolled_back"
                        items[1].save()
                        raise RuntimeError("rollback")
                except RuntimeError:
                    pass
                assert read_calls == 0 and cache_writes == 0
                assert dispatch.get_system_config_values("login.field_0") == "v1_0"

                # 3. Nested sibling savepoints still coalesce to 1 refresh on outermost commit
                read_calls = 0
                cache_writes = 0
                with transaction.atomic():
                    with transaction.atomic():
                        items[0].value = "sp1_ok"
                        items[0].save()
                    with transaction.atomic():
                        items[1].value = "sp2_ok"
                        items[1].save()
                assert read_calls == 1 and cache_writes == 1
                assert dispatch.get_system_config_values("login.field_0") == "sp1_ok"
                assert dispatch.get_system_config_values("login.field_1") == "sp2_ok"

                # 4. Standalone single save and single delete each trigger 1 refresh
                read_calls = 0
                cache_writes = 0
                items[0].value = "single_save"
                items[0].save()
                assert read_calls == 1 and cache_writes == 1
                assert dispatch.get_system_config_values("login.field_0") == "single_save"

                read_calls = 0
                cache_writes = 0
                items[8].delete()
                assert read_calls == 1 and cache_writes == 1
                assert dispatch.get_system_config_values("login.field_8") is None
        finally:
            dispatch.dispatch_db_type = old_db_type
            cache.delete("init_system_config")

    def test_user_import_preserves_existing_password_and_user_responses_never_expose_password_hash(self):
        import hashlib
        import secrets
        from django.contrib.auth.hashers import check_password
        from application import dispatch
        from core.system.models import Role, SystemConfig
        from core.system.views.user import UserProfileImportSerializer

        base_parent, _ = SystemConfig.objects.update_or_create(
            key="base", parent=None, defaults={"title": "基础配置", "status": True}
        )
        # 1. Without configured default_password, import-create without password MUST fail (no hardcoded admin123456)
        SystemConfig.objects.filter(parent=base_parent, key="default_password").delete()
        dispatch.refresh_system_config()

        ser_no_default = UserProfileImportSerializer(
            data={"username": "imp_no_default", "name": "Imp No Default", "is_active": True}
        )
        assert not ser_no_default.is_valid()
        assert any(k in ser_no_default.errors for k in ("password", "密码")), ser_no_default.errors

        # 2. With server default_password configured, import-create without password applies it and never exposes password
        server_default = f"ImpDef_{secrets.token_hex(5)}"
        SystemConfig.objects.update_or_create(
            key="default_password",
            parent=base_parent,
            defaults={"title": "默认密码", "value": server_default, "status": False, "form_item_type": 0},
        )
        dispatch.refresh_system_config()

        ser_create = UserProfileImportSerializer(
            data={"username": "imp_created_user", "name": "Imp Created", "is_active": True}
        )
        assert ser_create.is_valid(), ser_create.errors
        created_u = ser_create.save()
        assert "password" not in ser_create.data
        expected_def_md5 = hashlib.md5(server_default.encode("utf-8")).hexdigest()
        assert check_password(expected_def_md5, created_u.password)

        # 3. Import-update on existing user without password MUST preserve original password
        orig_pwd = f"OrigPwd_{secrets.token_hex(5)}"
        orig_md5 = hashlib.md5(orig_pwd.encode("utf-8")).hexdigest()
        created_u.set_password(orig_pwd)
        created_u.save(update_fields=["password"])
        assert check_password(orig_md5, created_u.password)

        ser_update_keep = UserProfileImportSerializer(
            created_u,
            data={"username": "imp_created_user", "name": "Imp Renamed", "is_active": True},
            partial=True,
        )
        assert ser_update_keep.is_valid(), ser_update_keep.errors
        ser_update_keep.save()
        assert "password" not in ser_update_keep.data
        created_u.refresh_from_db()
        assert created_u.name == "Imp Renamed"
        assert check_password(orig_md5, created_u.password), "Import update without password overwrote existing password!"

        # Explicit password in import-update rotates password
        rotated_pwd = f"RotPwd_{secrets.token_hex(5)}"
        rotated_md5 = hashlib.md5(rotated_pwd.encode("utf-8")).hexdigest()
        ser_update_rot = UserProfileImportSerializer(
            created_u,
            data={"username": "imp_created_user", "name": "Imp Rotated", "password": rotated_pwd},
            partial=True,
        )
        assert ser_update_rot.is_valid(), ser_update_rot.errors
        ser_update_rot.save()
        created_u.refresh_from_db()
        assert check_password(rotated_md5, created_u.password)
        assert not check_password(orig_md5, created_u.password)

        # 4. P2-1: User API list, detail, create, PUT update, PATCH update NEVER return password or password hash
        role, _ = Role.objects.get_or_create(key="pwd_hash_check_role", defaults={"name": "测试角色", "sort": 1})
        admin = _make_user("user_resp_superadmin", is_superuser=True)
        client = _auth_client(admin)

        r_create = client.post(
            "/api/system/user/",
            {"username": "resp_check_u", "name": "Resp Check", "role": [role.id], "is_active": True},
            format="json",
        )
        assert r_create.status_code == 200, r_create.content
        target = User.objects.get(username="resp_check_u")
        db_hash = target.password
        assert db_hash and "$" in db_hash

        for label, resp in (
            ("create", r_create),
            ("list", client.get("/api/system/user/")),
            ("detail", client.get(f"/api/system/user/{target.id}/")),
            (
                "put",
                client.put(
                    f"/api/system/user/{target.id}/",
                    {"username": "resp_check_u", "name": "Resp Updated", "role": [role.id], "is_active": True},
                    format="json",
                ),
            ),
            (
                "patch",
                client.patch(
                    f"/api/system/user/{target.id}/",
                    {"name": "Resp Patched"},
                    format="json",
                ),
            ),
        ):
            assert resp.status_code == 200 and resp.json()["code"] == 2000, f"{label} failed: {resp.content}"
            raw = resp.content.decode("utf-8")
            assert db_hash not in raw, f"Password hash leaked in user {label} response"
            payload = resp.json().get("data")
            if isinstance(payload, dict):
                assert "password" not in payload, f"`password` key leaked in user {label} response"
            elif isinstance(payload, list):
                for item in payload:
                    assert "password" not in item, f"`password` key leaked in user {label} list item"
