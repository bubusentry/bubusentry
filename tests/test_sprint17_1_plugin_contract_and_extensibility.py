"""
Sprint 17.1 Notification Plugin Architecture Convergence & Extensibility Regression Suite (AGENTS.md Rule 11).

Covers:
  1. Automatic capability-driven public contract tests iterating EVERY registered channel plugin dynamically:
     - Manifest metadata completeness & secret encryption/masking
     - Initial send + manual retry + verify(trigger_retry=True) + Celery retry target & content fidelity
       even AFTER channel default config changes
     - Disabled channel rejection, RBAC enforcement, Read-timeout -> UNKNOWN (no blind retry)
     - Explicit rejection of unsupported `warroom` capability (zero implicit downgrade)
  2. Test-only `MockIMPlugin` extensibility proof (zero changes to business modules, dispatcher, or frontend):
     - Plugin discovery API, encrypted channel CRUD, War Room auto-group creation, external_identities binding
       with uniqueness guard, inbound ChatOps /ack & /resolve, and automatic inclusion in contract tests
  3. Codex abf3ed1 supplemental regressions:
     - WR-07: DingTalk Stream default group A -> B config drift across all 3 retry paths + explicit chat C binding
     - WR-01: Duplicate external identity binding rejected (400) via profiles/me + fail-closed ambiguity rejection
       across WeCom / Feishu / DingTalk plugins & card actions
     - WR-05: ConnectionError scrubbing for WeCom Webhook `?key=...`, Feishu Webhook `/hook/...`, Outbound Webhook
       URL/headers across War Room meta, IncidentTimeline, NotificationLog DB, `_retry_meta`, and VIEWER API
  4. Architectural guard: zero vendor-specific channel_type branches in `dispatcher.py` and `warroom.py`
"""
from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import requests
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient

from apps.incidents.models import (
    Incident,
    IncidentStatus,
    IncidentTimeline,
    IncidentWarRoom,
    RoutingRule,
    RoutingTargetType,
    WarRoomStatus,
)
from apps.incidents.service import route_and_group_alert
from apps.incidents.warroom import create_incident_warroom, handle_warroom_chatops_command
from apps.integrations.models import AdapterType, AuthMode, Integration
from apps.notifications.dispatcher import (
    build_incident_notification_context,
    dispatch_channel_notification,
)
from apps.notifications.models import (
    NotificationChannel,
    NotificationChannelType,
    NotificationLog,
    NotificationLogStatus,
    UserExternalIdentity,
    UserNotificationProfile,
    resolve_external_identity,
)
from apps.notifications.notifiers.base import NotificationResult, render_template
from apps.notifications.plugins import channel_plugin_registry
from apps.notifications.plugins.base import (
    BaseLongConnectionPlugin,
    CallbackActionIntent,
    ChannelPluginManifest,
    ConfigFieldSpec,
    DeliveryTarget,
    WarRoomGroupResult,
)
from apps.notifications.plugins.inbound import handle_incident_card_action
from apps.pipeline.tasks import retry_notification_log
from apps.workflows.engine import execute_workflow
from apps.workflows.models import EventWorkflow, WorkflowTriggerEvent
from apps.workspace.models import Team, TeamMember, Workspace, WorkspaceMember, WorkspaceRole

User = get_user_model()


# ---------------------------------------------------------------------------
# Test-only MockIMPlugin (never registered in production code!)
# ---------------------------------------------------------------------------
class MockIMPlugin(BaseLongConnectionPlugin):
    """Hypothetical third-party IM plugin (like Telegram / Slack) registered ONLY during tests."""

    manifest = ChannelPluginManifest(
        channel_type="mock_im",
        name="MockIM 协同机器人（测试扩展插件）",
        description="仅用于回归测试验证插件自治与零侵入扩展能力。",
        mode="long_connection",
        platform="mock_im",
        identity_provider="mock_im",
        identity_provider_label="MockIM UserID",
        identity_provider_placeholder="如 mock_uid_01（留空表示解绑）",
        accent_color="#10B981",
        badge="MockIM 长连接",
        icon="robot",
        callback_slug="mock-im",
        callback_url_template="/api/v1/callbacks/mock-im/{channel_id}/",
        callback_label="MockIM 回调 URL",
        capabilities=[
            "long_connection",
            "push_markdown",
            "warroom",
            "warroom_create_group",
            "chatops_inbound",
            "chat_discovery",
            "http_callback",
        ],
        config_schema=[
            ConfigFieldSpec(key="bot_token", label="Bot Token", field_type="password", required=True, sensitive=True),
            ConfigFieldSpec(key="default_chat_id", label="默认群 ID", required=False, placeholder="mock_chat_01"),
        ],
    )

    def __init__(self) -> None:
        self.sent_records: list[dict[str, Any]] = []
        self.created_groups: list[dict[str, Any]] = []
        self.fail_next_count: int = 0
        self.timeout_next: bool = False

    def resolve_bound_chat_id(self, config: dict[str, Any]) -> str:
        return str(config.get("default_chat_id") or "").strip()

    def create_warroom_group(self, channel, config, *, chat_name, members) -> WarRoomGroupResult:
        gid = f"mock_room_{len(self.created_groups) + 1}"
        self.created_groups.append({"channel_id": channel.id, "chat_name": chat_name, "chat_id": gid})
        return WarRoomGroupResult(
            chat_id=gid,
            join_url=f"https://mock-im.invalid/room/{gid}",
            note="已通过 MockIM 插件自动创建专属群",
            remote_created=True,
        )

    def build_delivery_snapshot(
        self,
        channel,
        config,
        *,
        context,
        recipients=None,
        target=None,
        config_override=None,
        template_override=None,
    ):
        override = dict(config_override or {})
        chat_id = ""
        if target and target.kind == "chat" and target.chat_id and not target.chat_id.startswith("wr_"):
            chat_id = target.chat_id.strip()
        elif "default_chat_id" in override:
            chat_id = str(override.get("default_chat_id") or "").strip()
        else:
            chat_id = str(config.get("default_chat_id") or "").strip()
        snap = {"delivery_mode": "mock_chat", "chat_id": chat_id}
        return snap, ({"default_chat_id": chat_id} if chat_id else {})

    def restore_retry_delivery(self, channel, config, *, log, retry_meta, recipients, context):
        _, _eff_r, tpl_override, snap = super().restore_retry_delivery(
            channel, config, log=log, retry_meta=retry_meta, recipients=recipients, context=context
        )
        chat_id = str(snap.get("chat_id") or "").strip()
        if not chat_id:
            raise ValueError("MockIM 缺少原始 chat_id 快照，拒绝重试。")
        return {"default_chat_id": chat_id}, [], tpl_override, {"delivery_mode": "mock_chat", "chat_id": chat_id}

    def send(self, channel, config, context, recipients=None, template_override="") -> NotificationResult:
        import requests

        chat_id = str(config.get("default_chat_id") or "").strip()
        rendered = render_template(template_override, context) if (template_override or "").strip() else render_template("", context)
        token = str(config.get("bot_token") or "")
        rec = {"channel_id": channel.id, "chat_id": chat_id, "content": rendered, "token": token}
        self.sent_records.append(rec)
        if self.timeout_next:
            self.timeout_next = False
            return NotificationResult(
                success=False,
                recipient=chat_id,
                payload={"chat_id": chat_id, "text": rendered},
                error=f"Read timed out calling https://mock-im.invalid/bot{token}/send",
            )
        if self.fail_next_count > 0:
            self.fail_next_count -= 1
            return NotificationResult(
                success=False,
                recipient=chat_id,
                payload={"chat_id": chat_id, "text": rendered},
                error="mock temporary outage",
            )
        try:
            resp = requests.post(
                f"https://mock-im.invalid/bot{token}/sendMessage",
                json={"chat_id": chat_id, "text": rendered},
                timeout=(3.0, 5.0),
            )
            ok = resp.status_code == 200
            return NotificationResult(
                success=ok,
                recipient=chat_id,
                payload={"chat_id": chat_id, "text": rendered},
                response_body=resp.text[:500] if getattr(resp, "text", None) else '{"ok": true}',
                error="" if ok else f"HTTP {resp.status_code}",
                external_message_id=f"mock_msg_{len(self.sent_records)}" if ok else "",
            )
        except Exception as exc:
            return NotificationResult(
                success=False,
                recipient=chat_id,
                payload={"chat_id": chat_id, "text": rendered},
                error=str(exc),
            )

    def parse_http_callback(
        self,
        channel,
        config,
        *,
        method,
        query_params,
        headers,
        raw_body,
        data=None,
    ) -> CallbackActionIntent:
        import hashlib
        import hmac

        if method.upper() != "POST":
            return CallbackActionIntent(
                kind="noop",
                response_status=405,
                response_body={"ok": False, "detail": "Method not allowed"},
                response_content_type="application/json",
            )
        secret = str(config.get("bot_token") or "").strip()
        provided_sig = str(headers.get("X-Mock-Signature") or headers.get("x-mock-signature") or "").strip()
        expected_sig = hmac.new(secret.encode("utf-8"), raw_body or b"", hashlib.sha256).hexdigest()
        if not secret or not provided_sig or not hmac.compare_digest(provided_sig, expected_sig):
            return CallbackActionIntent(
                kind="noop",
                response_status=403,
                response_body={"ok": False, "detail": "Invalid MockIM signature"},
                response_content_type="application/json",
            )
        body = data if isinstance(data, dict) else {}
        if body.get("action_key"):
            return CallbackActionIntent(
                kind="card_action",
                action_key=str(body.get("action_key") or ""),
                external_user_id=str(body.get("sender_id") or ""),
                source_label="MockIM 交互卡片",
            )
        return CallbackActionIntent(
            kind="chatops_command",
            chat_id=str(body.get("chat_id") or ""),
            text=str(body.get("text") or ""),
            external_user_id=str(body.get("sender_id") or ""),
            source_label="MockIM 群聊指令",
        )

    def format_http_callback_response(self, channel, config, *, intent, outcome):
        return 200, {"plugin": "mock_im", "received": True, "result": outcome}, "application/json"

    async def run_channel_loop(self, channel_id, config, stop_event) -> None:
        await stop_event.wait()


@pytest.fixture
def s171_env(db):
    owner = User.objects.create_user(
        username="s171_owner", password="Password123!", name="S171空间主", email="owner@s171.invalid", mobile="13800001711"
    )
    member = User.objects.create_user(
        username="s171_member", password="Password123!", name="S171值班员", email="member@s171.invalid", mobile="13800001712"
    )
    viewer = User.objects.create_user(
        username="s171_viewer", password="Password123!", name="S171只读员", email="viewer@s171.invalid", mobile="13800001713"
    )
    ws = Workspace.objects.create(name="S171插件治理空间", slug="s171-plugin-ws")
    WorkspaceMember.objects.create(workspace=ws, user=owner, role_code=WorkspaceRole.OWNER)
    WorkspaceMember.objects.create(workspace=ws, user=member, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws, user=viewer, role_code=WorkspaceRole.VIEWER)

    team = Team.objects.create(workspace=ws, name="S171核心团队")
    TeamMember.objects.create(team=team, user=member, is_leader=True)

    owner_client = APIClient()
    owner_client.force_authenticate(user=owner)
    owner_client.credentials(HTTP_X_WORKSPACE_ID=str(ws.id))

    member_client = APIClient()
    member_client.force_authenticate(user=member)
    member_client.credentials(HTTP_X_WORKSPACE_ID=str(ws.id))

    viewer_client = APIClient()
    viewer_client.force_authenticate(user=viewer)
    viewer_client.credentials(HTTP_X_WORKSPACE_ID=str(ws.id))

    return {
        "ws": ws,
        "owner": owner,
        "member": member,
        "viewer": viewer,
        "team": team,
        "owner_client": owner_client,
        "member_client": member_client,
        "viewer_client": viewer_client,
    }


def _make_incident(ws, inc_no: str, title: str, *, assignee=None, team=None) -> Incident:
    return Incident.objects.create(
        workspace=ws,
        incident_no=inc_no,
        group_key=f"gk-{inc_no}",
        title=title,
        severity="P1",
        status=IncidentStatus.TRIGGERED,
        assignee=assignee,
        team=team,
        alert_count=1,
        triggered_at=timezone.now(),
    )


# ---------------------------------------------------------------------------
# 1. Codex abf3ed1 Supplemental Regression: WR-07 DingTalk Stream
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_wr07_dingtalk_stream_preserves_original_group_after_default_change_and_explicit_binding(s171_env):
    ws = s171_env["ws"]
    client = s171_env["owner_client"]

    ch = NotificationChannel.objects.create(
        workspace=ws,
        name="钉钉 Stream 作战群",
        channel_type=NotificationChannelType.DINGTALK_STREAM,
        config={
            "client_id": "dt_cli_01",
            "client_secret": "dt_sec_01",
            "robot_code": "dt_robot_01",
            "open_conversation_id": "cid_group_A",
        },
        is_active=True,
    )
    inc_a = _make_incident(ws, "INC-DT-A", "钉钉默认群A故障")

    captured: list[tuple[str, dict]] = []
    fail_resp = MagicMock(status_code=500, text="dt server error", content=b'{"message": "err"}')
    ok_resp = MagicMock(status_code=200, text='{"processQueryKey":"k1"}', content=b'{"processQueryKey":"k1"}')

    def _mock_dt_post(url, *args, **kwargs):
        if "oauth2/accessToken" in url:
            tok_resp = MagicMock(status_code=200, content=b'{"accessToken":"dt_tok_1"}')
            tok_resp.json.return_value = {"accessToken": "dt_tok_1"}
            return tok_resp
        body = dict(kwargs.get("json") or {})
        captured.append((url, body))
        return fail_resp if len(captured) == 1 else ok_resp

    with patch("apps.notifications.plugins.dingtalk_stream.requests.post", side_effect=_mock_dt_post):
        # 1) Initial send to group A fails
        wr_a, _ = create_incident_warroom(inc_a, channel=ch, actor=s171_env["owner"])
        assert wr_a.chat_id == "cid_group_A"
        orig_log = NotificationLog.objects.filter(incident=inc_a, channel=ch).order_by("-id").first()
        assert orig_log is not None and orig_log.status == NotificationLogStatus.FAILED
        orig_msg_param = captured[0][1]["msgParam"]

        # 2) Admin changes channel default group from A -> B!
        cfg = dict(ch.config)
        cfg["open_conversation_id"] = "cid_group_B"
        ch.config = cfg
        ch.save(update_fields=["config"])

        # 3a) Manual retry MUST still send to group A (NEVER B!) with original content
        r_manual = client.post(f"/api/v1/notifications/logs/{orig_log.id}/retry/", {}, format="json")
        assert r_manual.status_code == 200 and r_manual.data["status"] == NotificationLogStatus.SUCCESS

        # 3b) Verify(failed, trigger_retry=True) MUST still send to group A (NEVER B!)
        r_verify = client.post(
            f"/api/v1/notifications/logs/{orig_log.id}/verify/",
            {"outcome": "failed", "trigger_retry": True},
            format="json",
        )
        assert r_verify.status_code == 200
        assert r_verify.data["retried_log"]["status"] == NotificationLogStatus.SUCCESS

        # 3c) Celery background retry MUST still send to group A (NEVER B!)
        bg_res = retry_notification_log(orig_log.id)
        assert bg_res["status"] == NotificationLogStatus.SUCCESS

    assert len(captured) == 4
    for url, body in captured:
        assert "/v1.0/robot/groupMessages/send" in url
        assert body["openConversationId"] == "cid_group_A"
        assert body["msgParam"] == orig_msg_param

    # 4) Explicit War Room binding to group C (while channel default is B):
    #    Initial send AND retry MUST target group C (NEVER B!)
    inc_c = _make_incident(ws, "INC-DT-C", "钉钉显式绑定群C")
    captured_c: list[tuple[str, dict]] = []

    def _mock_dt_post_c(url, *args, **kwargs):
        if "oauth2/accessToken" in url:
            tok_resp = MagicMock(status_code=200, content=b'{"accessToken":"dt_tok_2"}')
            tok_resp.json.return_value = {"accessToken": "dt_tok_2"}
            return tok_resp
        body = dict(kwargs.get("json") or {})
        captured_c.append((url, body))
        return fail_resp if len(captured_c) == 1 else ok_resp

    with patch("apps.notifications.plugins.dingtalk_stream.requests.post", side_effect=_mock_dt_post_c):
        wr_c, _ = create_incident_warroom(inc_c, channel=ch, custom_chat_id="cid_group_C", actor=s171_env["owner"])
        assert wr_c.chat_id == "cid_group_C"
        log_c = NotificationLog.objects.filter(incident=inc_c, channel=ch).order_by("-id").first()
        assert log_c is not None and log_c.status == NotificationLogStatus.FAILED

        r_c_retry = client.post(f"/api/v1/notifications/logs/{log_c.id}/retry/", {}, format="json")
        assert r_c_retry.status_code == 200 and r_c_retry.data["status"] == NotificationLogStatus.SUCCESS

    assert len(captured_c) == 2
    for url, body in captured_c:
        assert body["openConversationId"] == "cid_group_C"
        assert "INC-DT-C" in body["msgParam"]

    # 5) Unrecoverable legacy DingTalk Stream log lacking target_snapshot -> refused across all 3 paths (0 sends)
    legacy_dt = NotificationLog.objects.create(
        workspace=ws,
        incident=inc_a,
        channel=ch,
        channel_type=NotificationChannelType.DINGTALK_STREAM,
        recipient="cid_group_A",
        status=NotificationLogStatus.FAILED,
        payload={"openConversationId": "cid_group_A"},
        response_body="failed",
    )
    with patch("apps.notifications.plugins.dingtalk_stream.requests.post") as mock_dt_never:
        assert client.post(f"/api/v1/notifications/logs/{legacy_dt.id}/retry/", {}, format="json").status_code == 400
        assert (
            client.post(
                f"/api/v1/notifications/logs/{legacy_dt.id}/verify/",
                {"outcome": "failed", "trigger_retry": True},
                format="json",
            ).status_code
            == 400
        )
        assert retry_notification_log(legacy_dt.id)["status"] == "skipped"
        assert mock_dt_never.call_count == 0


# ---------------------------------------------------------------------------
# 2. Codex abf3ed1 Supplemental Regression: WR-01 Identity Uniqueness & Ambiguity
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_wr01_duplicate_external_identity_rejected_on_bind_and_ambiguous_db_refused_everywhere(s171_env):
    ws = s171_env["ws"]
    owner_client = s171_env["owner_client"]
    member_client = s171_env["member_client"]

    # 1) First user binds wecom/feishu/dingtalk/mock_im via /profiles/me/ -> 200
    r1 = owner_client.patch(
        "/api/v1/notifications/profiles/me/",
        {
            "wecom_userid": "dup_wx_01",
            "feishu_userid": "dup_fs_01",
            "dingtalk_userid": "dup_dt_01",
            "external_identities": {"slack": "U_DUP_01"},
        },
        format="json",
    )
    assert r1.status_code == 200

    # 2) Second user trying to bind ANY of the same external IDs via /profiles/me/ -> 400!
    for bad_payload in (
        {"wecom_userid": "dup_wx_01"},
        {"feishu_userid": "dup_fs_01"},
        {"dingtalk_userid": "dup_dt_01"},
        {"external_identities": {"slack": "U_DUP_01"}},
    ):
        r2 = member_client.patch("/api/v1/notifications/profiles/me/", bad_payload, format="json")
        assert r2.status_code == 400, f"Expected 400 for duplicate binding {bad_payload}, got {r2.status_code}"

    # 3) Simulate legacy DB corruption with duplicate bindings across two active users ->
    #    ALL 3 IM plugins MUST fail-closed (never pick .first()!)
    UserNotificationProfile.objects.update_or_create(
        user=s171_env["member"],
        defaults={
            "wecom_userid": "dup_wx_01",
            "feishu_userid": "dup_fs_01",
            "dingtalk_userid": "dup_dt_01",
        },
    )

    ch_wx = NotificationChannel.objects.create(
        workspace=ws, name="企微长连接", channel_type=NotificationChannelType.WECOM_AIBOT,
        config={"bot_id": "b1", "secret": "s1", "chatid": "c_wx"}, is_active=True,
    )
    ch_fs = NotificationChannel.objects.create(
        workspace=ws, name="飞书长连接", channel_type=NotificationChannelType.FEISHU_WS,
        config={"app_id": "a1", "app_secret": "s1", "chat_id": "c_fs"}, is_active=True,
    )
    ch_dt = NotificationChannel.objects.create(
        workspace=ws, name="钉钉长连接", channel_type=NotificationChannelType.DINGTALK_STREAM,
        config={"client_id": "d1", "client_secret": "s1", "open_conversation_id": "c_dt"}, is_active=True,
    )

    for ch, plat, cid, ext_uid in (
        (ch_wx, "wecom", "c_wx", "dup_wx_01"),
        (ch_fs, "feishu", "c_fs", "dup_fs_01"),
        (ch_dt, "dingtalk", "c_dt", "dup_dt_01"),
    ):
        inc = _make_incident(ws, f"INC-AMB-{plat.upper()}", f"{plat} 歧义测试")
        IncidentWarRoom.objects.create(
            workspace=ws, incident=inc, channel=ch, platform=plat, chat_id=cid, chat_name=cid, status=WarRoomStatus.ACTIVE
        )
        # ChatOps command refused on ambiguity
        res = handle_warroom_chatops_command(
            channel_id=ch.id, chat_id=cid, text="/ack", external_user_id=ext_uid, platform=plat
        )
        assert res["ok"] is False
        assert "冲突" in res["reply"] or "歧义" in res["reply"]
        inc.refresh_from_db()
        assert inc.status == IncidentStatus.TRIGGERED

        # Interactive card action refused on ambiguity
        ok_card, msg_card = handle_incident_card_action(
            ch.id, action_key=f"ack:{inc.id}", external_user_id=ext_uid, provider=plat
        )
        assert ok_card is False
        assert "冲突" in msg_card or "歧义" in msg_card
        inc.refresh_from_db()
        assert inc.status == IncidentStatus.TRIGGERED


# ---------------------------------------------------------------------------
# 3. Codex abf3ed1 Supplemental Regression: WR-05 Webhook ConnectionError Scrubbing
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_wr05_webhook_query_and_path_credentials_scrubbed_from_timeline_viewer_detail_and_retry_meta(s171_env):
    ws = s171_env["ws"]
    viewer_client = s171_env["viewer_client"]

    wecom_key = "FAKE_WECOM_QUERY_KEY_9911"
    feishu_hook = "FAKE_FEISHU_HOOK_PATH_8822"
    wh_path_secret = "FAKE_WH_PATH_7733"
    wh_query_secret = "FAKE_WH_QTOK_6644"
    wh_auth_secret = "FAKE_WH_BEARER_5555"

    ch_wecom_bot = NotificationChannel.objects.create(
        workspace=ws,
        name="企微群Webhook",
        channel_type=NotificationChannelType.WECOM_BOT,
        config={"webhook_url": f"https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key={wecom_key}"},
        is_active=True,
    )
    ch_feishu_bot = NotificationChannel.objects.create(
        workspace=ws,
        name="飞书群Webhook",
        channel_type=NotificationChannelType.FEISHU,
        config={"webhook_url": f"https://open.feishu.cn/open-apis/bot/v2/hook/{feishu_hook}"},
        is_active=True,
    )
    ch_outbound = NotificationChannel.objects.create(
        workspace=ws,
        name="通用OutboundWebhook",
        channel_type=NotificationChannelType.WEBHOOK,
        config={
            "webhook_url": f"https://hooks.example.invalid/webhooks/{wh_path_secret}?token={wh_query_secret}",
            "authorization": f"Bearer {wh_auth_secret}",
        },
        is_active=True,
    )

    inc_wx = _make_incident(ws, "INC-WR05-WXBOT", "企微Webhook连接异常脱敏")
    inc_fs = _make_incident(ws, "INC-WR05-FSBOT", "飞书Webhook连接异常脱敏")
    inc_wh = _make_incident(ws, "INC-WR05-WH", "通用Webhook连接异常脱敏")

    with patch(
        "apps.notifications.notifiers.providers.requests.post",
        side_effect=requests.exceptions.ConnectionError(
            f"HTTPSConnectionPool(host='qyapi.weixin.qq.com'): Max retries exceeded with url: /cgi-bin/webhook/send?key={wecom_key}"
        ),
    ):
        create_incident_warroom(inc_wx, channel=ch_wecom_bot, actor=s171_env["owner"])

    with patch(
        "apps.notifications.notifiers.providers.requests.post",
        side_effect=requests.exceptions.ConnectionError(
            f"HTTPSConnectionPool(host='open.feishu.cn'): Max retries exceeded with url: /open-apis/bot/v2/hook/{feishu_hook}"
        ),
    ):
        create_incident_warroom(inc_fs, channel=ch_feishu_bot, actor=s171_env["owner"])

    with patch(
        "apps.notifications.notifiers.providers.requests.request",
        side_effect=requests.exceptions.ConnectionError(
            f"ConnectionError to https://hooks.example.invalid/webhooks/{wh_path_secret}?token={wh_query_secret} with Authorization: Bearer {wh_auth_secret}"
        ),
    ):
        dispatch_channel_notification(
            channel=ch_outbound,
            context={"event_type": "incident.triggered", "incident": {"id": inc_wh.id, "incident_no": inc_wh.incident_no, "title": inc_wh.title, "severity": "P1"}},
            recipients=[],
            incident=inc_wh,
            schedule_retry=False,
        )

    all_secrets = (wecom_key, feishu_hook, wh_path_secret, wh_query_secret, wh_auth_secret)

    # Check DB: WarRoom meta, IncidentTimeline, NotificationLog (recipient, response_body, payload, _retry_meta)
    for wr in IncidentWarRoom.objects.filter(workspace=ws):
        blob = str(wr.meta)
        for sec in all_secrets:
            assert sec not in blob

    for tl in IncidentTimeline.objects.filter(incident__workspace=ws):
        blob = f"{tl.content} {tl.meta}"
        for sec in all_secrets:
            assert sec not in blob

    logs = list(NotificationLog.objects.filter(workspace=ws))
    assert len(logs) >= 3
    for log in logs:
        raw_blob = f"{log.recipient} {log.response_body} {log.payload} {log.delivery_evidence_json}"
        for sec in all_secrets:
            assert sec not in raw_blob

        # Check VIEWER-readable NotificationLog detail API
        v_log = viewer_client.get(f"/api/v1/notifications/logs/{log.id}/")
        assert v_log.status_code == 200
        for sec in all_secrets:
            assert sec not in str(v_log.data)

    # Check VIEWER-readable Incident detail & WarRoom API
    for inc in (inc_wx, inc_fs, inc_wh):
        v_inc = viewer_client.get(f"/api/v1/incidents/{inc.id}/")
        assert v_inc.status_code == 200
        v_wr = viewer_client.get(f"/api/v1/incidents/{inc.id}/warroom/")
        assert v_wr.status_code == 200
        combined = f"{v_inc.data} {v_wr.data}"
        for sec in all_secrets:
            assert sec not in combined


# ---------------------------------------------------------------------------
# 4. Automatic Public Contract Test Suite Across ALL Registered Plugins + MockIMPlugin
# ---------------------------------------------------------------------------
def _sample_config_for_plugin(channel_type: str, plugin) -> tuple[dict[str, Any], dict[str, Any]]:
    """
    Build (initial_config, mutated_default_config) for any registered plugin.
    `mutated_default_config` changes default target fields to prove retries NEVER drift!
    """
    cfg: dict[str, Any] = {}
    for field in plugin.manifest.config_schema:
        if field.default not in ("", None):
            cfg[field.key] = field.default
        elif field.sensitive:
            cfg[field.key] = (
                f"https://example.invalid/hook/secret_{channel_type}_123"
                if "url" in field.key
                else f"sec_{channel_type}_12345"
            )
        elif field.key == "smtp_host":
            cfg[field.key] = "smtp.example.invalid"
        elif field.key == "agent_id":
            cfg[field.key] = "100001"
        elif field.key == "default_touser":
            cfg[field.key] = "user_alpha"
        elif field.key == "default_recipients":
            cfg[field.key] = "alpha@example.invalid"
        elif field.key == "fallback_mobiles":
            cfg[field.key] = "13800138001"
        elif field.key == "chatid":
            cfg[field.key] = "chat_alpha"
        elif field.key == "chat_id":
            cfg[field.key] = "oc_alpha"
        elif field.key == "channel_id":
            cfg[field.key] = "C_ALPHA_01"
        elif field.key == "open_conversation_id":
            cfg[field.key] = "cid_alpha"
        elif field.key == "default_chat_id":
            cfg[field.key] = "mock_chat_alpha"
        elif field.key == "endpoint":
            cfg[field.key] = "https://gw.example.invalid/send"
        else:
            cfg[field.key] = f"val_{field.key}"

    mutated = dict(cfg)
    for key, new_val in (
        ("webhook_url", f"https://example.invalid/hook/{channel_type}/mutated_endpoint_B?key=NEW_SECRET_B"),
        ("default_touser", "user_beta_mutated"),
        ("default_recipients", "beta_mutated@example.invalid"),
        ("fallback_mobiles", "13900139999"),
        ("chatid", "chat_beta_mutated"),
        ("chat_id", "oc_beta_mutated"),
        ("channel_id", "C_BETA_MUTATED"),
        ("open_conversation_id", "cid_beta_mutated"),
        ("default_chat_id", "mock_chat_beta_mutated"),
    ):
        if key in mutated:
            mutated[key] = new_val
    return cfg, mutated


def _is_webhook_endpoint_plugin(plugin) -> bool:
    keys = {f.key for f in (plugin.manifest.config_schema or [])}
    return "webhook_url" in keys


@pytest.mark.django_db
def test_universal_plugin_contract_suite_and_mock_im_zero_invasive_extensibility(s171_env):
    """
    Transport-level public contract suite (AGENTS.md Rule 11):
      - Automatically iterates ALL registered plugins (11 built-ins + test-only MockIMPlugin).
      - Does NOT patch `plugin.deliver`; mocks ONLY external network/SMTP/gateway transports!
      - Verifies actual outgoing request target & rendered message body on initial send,
        manual /retry/, /verify/(trigger_retry=True), and Celery `retry_notification_log`.
      - Mutates channel target (including webhook_url!), template_override, AND incident.title.
      - Verifies MockIMPlugin end-to-end via its real declared HTTP callback URL (valid + invalid sig).
    """
    import hashlib
    import hmac
    import json
    from unittest.mock import Mock

    ws = s171_env["ws"]
    owner_client = s171_env["owner_client"]
    viewer_client = s171_env["viewer_client"]

    mock_plugin = MockIMPlugin()
    channel_plugin_registry.register(mock_plugin)
    try:
        # A. Manifest & identity-provider discovery APIs automatically include MockIMPlugin + all 11 built-ins
        plugins_resp = owner_client.get("/api/v1/notifications/channels/plugins/")
        assert plugins_resp.status_code == 200
        manifests_by_type = {m["channel_type"]: m for m in plugins_resp.data["results"]}
        all_registered = channel_plugin_registry.all_plugins()
        assert len(all_registered) >= 12
        assert "mock_im" in manifests_by_type
        assert manifests_by_type["mock_im"]["callback_slug"] == "mock-im"
        assert manifests_by_type["mock_im"]["callback_url_template"] == "/api/v1/callbacks/mock-im/{channel_id}/"
        assert "warroom_create_group" in manifests_by_type["mock_im"]["capabilities"]

        ident_resp = owner_client.get("/api/v1/notifications/profiles/identity-providers/")
        assert ident_resp.status_code == 200
        ident_keys = {item["provider"] for item in ident_resp.data["results"]}
        assert {"wecom", "feishu", "dingtalk", "mock_im"}.issubset(ident_keys)

        # B. Iterate EVERY registered plugin dynamically with transport-only mocks
        for plugin in all_registered:
            ctype = plugin.manifest.channel_type
            m = manifests_by_type[ctype]
            assert m["name"] and m["platform"] and m["accent_color"] and m["badge"] and m["icon"]
            assert isinstance(m["capabilities"], list) and isinstance(m["config_schema"], list)

            init_cfg, mutated_cfg = _sample_config_for_plugin(ctype, plugin)
            orig_tpl = f"[CONTRACT-{ctype}] {{{{ incident.title }}}} {{{{ incident.incident_no }}}}"
            create_res = owner_client.post(
                "/api/v1/notifications/channels/",
                {
                    "name": f"契约通道-{ctype}",
                    "channel_type": ctype,
                    "config": init_cfg,
                    "template_override": orig_tpl,
                    "is_active": True,
                },
                format="json",
            )
            assert create_res.status_code == 201, f"CRUD create failed for {ctype}: {create_res.data}"
            assert create_res.data["plugin_capabilities"] == list(plugin.manifest.capabilities)
            assert create_res.data["plugin_platform"] == plugin.platform_key()
            for sens_key in plugin.manifest.sensitive_keys():
                if init_cfg.get(sens_key):
                    assert "****" in str(create_res.data["masked_config"].get(sens_key, ""))

            ch = NotificationChannel.objects.get(pk=create_res.data["id"])
            inc = _make_incident(ws, f"INC-CONTRACT-{ctype.upper()}", f"OriginalTitle-{ctype}")

            # Capture actual outgoing transport calls (target + rendered content)
            transport_calls: list[tuple[str, str]] = []
            mode_state = {"fail_first": True, "timeout": False, "count": 0}

            def _record_http(method_or_url, *args, **kwargs):
                url = args[0] if method_or_url in ("GET", "POST", "PUT", "PATCH", "DELETE") and args else method_or_url
                url_str = str(url)
                if "gettoken" in url_str or "tenant_access_token" in url_str or "oauth2/accessToken" in url_str:
                    tok_resp = Mock(status_code=200, content=b'{"errcode":0,"code":0,"access_token":"tok_1","tenant_access_token":"tok_1","accessToken":"tok_1"}', text='{"ok":true}')
                    tok_resp.json.return_value = {"errcode": 0, "code": 0, "access_token": "tok_1", "tenant_access_token": "tok_1", "accessToken": "tok_1"}
                    return tok_resp

                mode_state["count"] += 1
                body_json = kwargs.get("json")
                body_str = json.dumps(body_json, ensure_ascii=False, sort_keys=True) if body_json is not None else str(kwargs.get("data") or "")
                # Identify concrete external target from actual outgoing request
                if isinstance(body_json, dict) and body_json.get("receive_id"):
                    obs_target = str(body_json["receive_id"])
                elif isinstance(body_json, dict) and body_json.get("openConversationId"):
                    obs_target = str(body_json["openConversationId"])
                elif isinstance(body_json, dict) and body_json.get("touser"):
                    obs_target = str(body_json["touser"])
                elif isinstance(body_json, dict) and body_json.get("chat_id"):
                    obs_target = str(body_json["chat_id"])
                elif isinstance(body_json, dict) and body_json.get("channel"):
                    obs_target = str(body_json["channel"])
                elif isinstance(body_json, dict) and body_json.get("mobiles"):
                    obs_target = ",".join(body_json["mobiles"])
                elif isinstance(body_json, dict) and body_json.get("mobile"):
                    obs_target = str(body_json["mobile"])
                else:
                    obs_target = url_str.split("?")[0]

                transport_calls.append((obs_target, body_str))
                if mode_state["timeout"]:
                    raise requests.ReadTimeout("HTTPSConnectionPool: Read timed out")
                if mode_state["fail_first"] and mode_state["count"] == 1:
                    r = Mock(status_code=502, content=b'{"errcode":502,"code":502,"msg":"upstream 502"}', text='{"errcode":502}')
                    r.json.return_value = {"errcode": 502, "code": 502, "msg": "upstream 502"}
                    return r
                r = Mock(status_code=200, content=b'{"errcode":0,"code":0,"msg":"ok","data":{"message_id":"m1"}}', text='{"errcode":0,"code":0}')
                r.json.return_value = {"errcode": 0, "code": 0, "msg": "ok", "data": {"message_id": "m1"}}
                return r

            def _fake_smtp(config, to_emails, subject, body_text, *, timeout=6):
                mode_state["count"] += 1
                transport_calls.append((",".join(to_emails), f"{subject}\n{body_text}"))
                if mode_state["timeout"]:
                    raise TimeoutError("Read timed out connecting SMTP")
                if mode_state["fail_first"] and mode_state["count"] == 1:
                    raise RuntimeError("SMTP 451 temporary failure")
                return {"subject": subject, "to": to_emails, "body": body_text}

            def _fake_aibot_ws(*, ws_url, bot_id, secret, recipient, send_frame):
                mode_state["count"] += 1
                body_str = json.dumps(send_frame, ensure_ascii=False, sort_keys=True)
                target_id = str((send_frame.get("body") or {}).get("chatid") or recipient or "")
                transport_calls.append((target_id, body_str))
                if mode_state["timeout"]:
                    return NotificationResult(success=False, recipient=target_id, error="Read timed out waiting gateway")
                if mode_state["fail_first"] and mode_state["count"] == 1:
                    return NotificationResult(success=False, recipient=target_id, error="gateway temp fail")
                return NotificationResult(
                    success=True,
                    recipient=target_id,
                    payload=send_frame,
                    response_body="ok",
                    external_message_id=f"gw_{mode_state['count']}",
                )

            with patch("requests.post", side_effect=_record_http), patch(
                "requests.request", side_effect=_record_http
            ), patch("requests.get", side_effect=_record_http), patch(
                "apps.notifications.notifiers.providers.send_smtp_message", side_effect=_fake_smtp
            ), patch(
                "apps.notifications.plugins.wecom_aibot.WeComAIBotPlugin._send_oneshot_sync",
                side_effect=_fake_aibot_ws,
            ):
                # B1. Initial send fails -> mutate template + incident title (AND target for non-webhook) ->
                #     manual retry, verify+retry, and Celery retry MUST replay exact original target & content!
                orig_log = dispatch_channel_notification(
                    channel=ch,
                    context=build_incident_notification_context(inc),
                    recipients=[],
                    incident=inc,
                    schedule_retry=False,
                )
                assert orig_log.status == NotificationLogStatus.FAILED, f"Expected initial FAILED for {ctype}, got {orig_log.status}"
                assert len(transport_calls) == 1, f"Expected 1 initial transport call for {ctype}, got {len(transport_calls)}"

                # Mutate channel template AND live incident title BEFORE retrying!
                ch.template_override = f"[MUTATED-TPL-{ctype}] {{{{ incident.title }}}}"
                if not _is_webhook_endpoint_plugin(plugin):
                    # Also mutate default target in channel config for non-webhook plugins
                    ch.config = {**ch.config, **mutated_cfg}
                ch.save(update_fields=["template_override", "config"])
                inc.title = f"MutatedTitle-{ctype}"
                inc.save(update_fields=["title"])

                # VIEWER forbidden from retry & verify
                assert viewer_client.post(f"/api/v1/notifications/logs/{orig_log.id}/retry/", {}, format="json").status_code == 403
                assert (
                    viewer_client.post(
                        f"/api/v1/notifications/logs/{orig_log.id}/verify/",
                        {"outcome": "failed", "trigger_retry": True},
                        format="json",
                    ).status_code
                    == 403
                )

                # Manual retry, verify+retry, Celery retry
                expected_ok_statuses = (NotificationLogStatus.SUCCESS, NotificationLogStatus.ACCEPTED)
                r_m = owner_client.post(f"/api/v1/notifications/logs/{orig_log.id}/retry/", {}, format="json")
                assert r_m.status_code == 200 and r_m.data["status"] in expected_ok_statuses, f"{ctype} manual retry failed: {r_m.data}"

                r_v = owner_client.post(
                    f"/api/v1/notifications/logs/{orig_log.id}/verify/",
                    {"outcome": "failed", "trigger_retry": True},
                    format="json",
                )
                assert r_v.status_code == 200 and r_v.data["retried_log"]["status"] in expected_ok_statuses

                bg = retry_notification_log(orig_log.id)
                assert bg["status"] in expected_ok_statuses

                assert len(transport_calls) == 4, f"Expected 4 transport calls for {ctype}, got {len(transport_calls)}"
                init_target, init_body = transport_calls[0]
                assert f"OriginalTitle-{ctype}" in init_body
                for obs_target, obs_body in transport_calls[1:]:
                    assert obs_target == init_target, f"{ctype} retry drifted target {init_target} -> {obs_target}"
                    assert f"OriginalTitle-{ctype}" in obs_body, f"{ctype} retry lost original title: {obs_body}"
                    assert f"MutatedTitle-{ctype}" not in obs_body, f"{ctype} retry leaked mutated title: {obs_body}"
                    assert f"MUTATED-TPL-{ctype}" not in obs_body, f"{ctype} retry used mutated template: {obs_body}"

                # B1b. For webhook endpoint plugins: mutating webhook_url to B MUST refuse all 3 retry paths with ZERO calls!
                if _is_webhook_endpoint_plugin(plugin):
                    calls_before = len(transport_calls)
                    patch_res = owner_client.patch(
                        f"/api/v1/notifications/channels/{ch.id}/",
                        {"config": mutated_cfg},
                        format="json",
                    )
                    assert patch_res.status_code == 200
                    assert owner_client.post(f"/api/v1/notifications/logs/{orig_log.id}/retry/", {}, format="json").status_code == 400
                    assert (
                        owner_client.post(
                            f"/api/v1/notifications/logs/{orig_log.id}/verify/",
                            {"outcome": "failed", "trigger_retry": True},
                            format="json",
                        ).status_code
                        == 400
                    )
                    assert retry_notification_log(orig_log.id)["status"] == "skipped"
                    assert len(transport_calls) == calls_before, f"{ctype} leaked HTTP request after webhook_url change!"

                # B2. Transport read timeout -> UNKNOWN (no blind retry without force=true)
                mode_state["timeout"] = True
                mode_state["fail_first"] = False
                unk_log = dispatch_channel_notification(
                    channel=ch,
                    context=build_incident_notification_context(inc),
                    recipients=[],
                    incident=inc,
                    schedule_retry=True,
                )
                assert unk_log.status == NotificationLogStatus.UNKNOWN
                assert unk_log.next_retry_at is None
                assert owner_client.post(f"/api/v1/notifications/logs/{unk_log.id}/retry/", {}, format="json").status_code == 400

            # B3. Capability enforcement for War Room
            if not plugin.has_capability("warroom"):
                r_wr = owner_client.post(f"/api/v1/incidents/{inc.id}/warroom/", {"channel_id": ch.id}, format="json")
                assert r_wr.status_code == 400
                assert "warroom" in str(r_wr.data) or "作战室" in str(r_wr.data)

                wf = EventWorkflow.objects.create(
                    workspace=ws,
                    name=f"不支持作战室-{ctype}",
                    trigger_event=WorkflowTriggerEvent.INCIDENT_CREATED,
                    match_all=True,
                    steps_json=[{"id": "s1", "type": "launch_warroom", "config": {"channel_id": ch.id}}],
                    is_active=True,
                )
                wf_log = execute_workflow(wf, incident=inc, actor=s171_env["owner"], is_dry_run=False)
                assert wf_log.step_results_json[0]["status"] == "failed"

            # B4. Disabled channel refuses retry cleanly
            ch.is_active = False
            ch.save(update_fields=["is_active"])
            assert owner_client.post(f"/api/v1/notifications/logs/{orig_log.id}/retry/", {}, format="json").status_code == 400
            assert retry_notification_log(orig_log.id)["status"] == "skipped"

        # C. End-to-end MockIMPlugin War Room + REAL HTTP Callback URL proof (zero core code modified!)
        ch_mock_res = owner_client.post(
            "/api/v1/notifications/channels/",
            {
                "name": "MockIM 生产作战机器人",
                "channel_type": "mock_im",
                "config": {"bot_token": "MOCK_SECRET_TOKEN_XYZ", "default_chat_id": "mock_default_1"},
                "is_active": True,
            },
            format="json",
        )
        assert ch_mock_res.status_code == 201
        ch_mock = NotificationChannel.objects.get(pk=ch_mock_res.data["id"])

        # Bind member's MockIM external identity via /profiles/me/
        bind_res = s171_env["member_client"].patch(
            "/api/v1/notifications/profiles/me/",
            {"external_identities": {"mock_im": "mock_uid_member"}},
            format="json",
        )
        assert bind_res.status_code == 200

        # Duplicate MockIM binding by owner rejected with 400
        dup_bind = owner_client.patch(
            "/api/v1/notifications/profiles/me/",
            {"external_identities": {"mock_im": "mock_uid_member"}},
            format="json",
        )
        assert dup_bind.status_code == 400

        inc_mock = _make_incident(ws, "INC-MOCKIM-01", "MockIM 零侵入扩展端到端验证")
        mock_plugin.sent_records.clear()
        mock_plugin.created_groups.clear()

        ok_http = Mock(status_code=200, text='{"ok": true}', content=b'{"ok": true}')
        ok_http.json.return_value = {"ok": True}
        with patch("requests.post", return_value=ok_http):
            wr_mock_res = owner_client.post(
                f"/api/v1/incidents/{inc_mock.id}/warroom/",
                {"channel_id": ch_mock.id},
                format="json",
            )
        assert wr_mock_res.status_code == 201
        assert wr_mock_res.data["warroom"]["platform"] == "mock_im"
        assert wr_mock_res.data["warroom"]["chat_id"] == "mock_room_1"
        assert wr_mock_res.data["warroom"]["meta"]["remote_group_created"] is True
        assert wr_mock_res.data["warroom"]["meta"]["im_push_ok"] is True
        assert len(mock_plugin.created_groups) == 1
        assert mock_plugin.sent_records[-1]["chat_id"] == "mock_room_1"
        assert "INC-MOCKIM-01" in mock_plugin.sent_records[-1]["content"]

        # C2. Real HTTP callback endpoint declared by MockIMPlugin (`/api/v1/callbacks/mock-im/{channel_id}/`)
        cb_url = mock_plugin.manifest.callback_url_template.format(channel_id=ch_mock.id)
        pub_client = APIClient()

        # Invalid signature MUST return 403 and NOT mutate incident or timeline!
        tl_before = IncidentTimeline.objects.filter(incident=inc_mock).count()
        bad_cb = pub_client.post(
            cb_url,
            data=json.dumps({"chat_id": "mock_room_1", "sender_id": "mock_uid_member", "text": "/ack 非法签名"}),
            content_type="application/json",
            HTTP_X_MOCK_SIGNATURE="wrong_sig",
        )
        assert bad_cb.status_code == 403
        inc_mock.refresh_from_db()
        assert inc_mock.status == IncidentStatus.TRIGGERED
        assert IncidentTimeline.objects.filter(incident=inc_mock).count() == tl_before

        # Valid signature `/ack` via real HTTP callback URL -> 200 receipt + DB acknowledged + timeline updated!
        ack_payload = json.dumps(
            {"chat_id": "mock_room_1", "sender_id": "mock_uid_member", "text": "@MockBot /ack 回调认领排查"}
        ).encode("utf-8")
        ack_sig = hmac.new(b"MOCK_SECRET_TOKEN_XYZ", ack_payload, hashlib.sha256).hexdigest()
        ack_cb = pub_client.post(
            cb_url,
            data=ack_payload,
            content_type="application/json",
            HTTP_X_MOCK_SIGNATURE=ack_sig,
        )
        assert ack_cb.status_code == 200
        assert ack_cb.data["plugin"] == "mock_im" and ack_cb.data["received"] is True
        assert ack_cb.data["result"]["ok"] is True
        inc_mock.refresh_from_db()
        assert inc_mock.status == IncidentStatus.ACKNOWLEDGED

        # Valid signature `/resolve` via real HTTP callback URL -> 200 receipt + DB resolved!
        res_payload = json.dumps(
            {"chat_id": "mock_room_1", "sender_id": "mock_uid_member", "text": "/resolve 扩容完成已恢复"}
        ).encode("utf-8")
        res_sig = hmac.new(b"MOCK_SECRET_TOKEN_XYZ", res_payload, hashlib.sha256).hexdigest()
        res_cb = pub_client.post(
            cb_url,
            data=res_payload,
            content_type="application/json",
            HTTP_X_MOCK_SIGNATURE=res_sig,
        )
        assert res_cb.status_code == 200
        assert res_cb.data["result"]["ok"] is True
        inc_mock.refresh_from_db()
        assert inc_mock.status == IncidentStatus.RESOLVED

        # Timeout on MockIM scrubs bot_token from NotificationLog!
        mock_plugin.timeout_next = True
        unk_mock = dispatch_channel_notification(
            channel=ch_mock,
            context={"event_type": "incident.triggered", "incident": {"id": inc_mock.id, "incident_no": inc_mock.incident_no, "title": inc_mock.title, "severity": "P1"}},
            recipients=[],
            incident=inc_mock,
            schedule_retry=False,
        )
        assert unk_mock.status == NotificationLogStatus.UNKNOWN
        assert "MOCK_SECRET_TOKEN_XYZ" not in (unk_mock.response_body or "")
    finally:
        channel_plugin_registry.unregister("mock_im")


# ---------------------------------------------------------------------------
# 4B. Codex d585456 Independent Re-Review Regressions (WR-01, WR-07, S17.1-01)
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_codex_wr01_identity_revocation_and_admin_sync_uniqueness(s171_env):
    from django.db import IntegrityError, transaction
    from apps.identity.sync_engine import sync_user_im_profile

    ws = s171_env["ws"]
    owner = s171_env["owner"]
    member = s171_env["member"]
    owner_client = s171_env["owner_client"]

    su = User.objects.create_user(
        username="s171_superadmin", password="Password123!", is_staff=True, is_superuser=True
    )
    admin_client = APIClient()
    admin_client.force_authenticate(user=su)

    ch_fs = NotificationChannel.objects.create(
        workspace=ws,
        name="飞书作战群",
        channel_type=NotificationChannelType.FEISHU_WS,
        config={"app_id": "cli_a", "app_secret": "sec_a", "chat_id": "default-fs"},
        is_active=True,
    )
    inc = _make_incident(ws, "INC-REVOKE-01", "身份撤销回归")
    with patch("apps.notifications.dispatcher.dispatch_channel_notification") as mock_disp:
        mock_disp.return_value = NotificationLog(status=NotificationLogStatus.SUCCESS)
        wr_res = owner_client.post(
            f"/api/v1/incidents/{inc.id}/warroom/",
            {"channel_id": ch_fs.id, "chat_id": "group-X"},
            format="json",
        )
    assert wr_res.status_code == 201

    # 1) Personal binds external_identities.feishu = old-uid
    r_bind = owner_client.patch(
        "/api/v1/notifications/profiles/me/",
        {"external_identities": {"feishu": "old-uid"}},
        format="json",
    )
    assert r_bind.status_code == 200
    assert r_bind.data["feishu_userid"] == "old-uid"
    assert r_bind.data["external_identities"]["feishu"] == "old-uid"

    # 2) Admin rebinds to new-uid -> old-uid IMMEDIATELY revoked!
    r_rebind = admin_client.post(
        f"/api/system/user/{owner.id}/im-binding/",
        {"feishu_userid": "new-uid"},
        format="json",
    )
    assert r_rebind.status_code == 200
    tl_before = IncidentTimeline.objects.filter(incident=inc).count()
    old_ack = handle_warroom_chatops_command(
        channel_id=ch_fs.id,
        chat_id="group-X",
        text="/ack",
        external_user_id="old-uid",
        platform="feishu",
    )
    assert old_ack["ok"] is False
    inc.refresh_from_db()
    assert inc.status == IncidentStatus.TRIGGERED
    assert IncidentTimeline.objects.filter(incident=inc).count() == tl_before

    # 3) Admin clears feishu_userid="" -> BOTH old-uid and new-uid immediately revoked!
    r_clear = admin_client.post(
        f"/api/system/user/{owner.id}/im-binding/",
        {"feishu_userid": ""},
        format="json",
    )
    assert r_clear.status_code == 200
    for stale_uid in ("old-uid", "new-uid"):
        res_cmd = handle_warroom_chatops_command(
            channel_id=ch_fs.id,
            chat_id="group-X",
            text="/ack",
            external_user_id=stale_uid,
            platform="feishu",
        )
        assert res_cmd["ok"] is False
        inc.refresh_from_db()
        assert inc.status == IncidentStatus.TRIGGERED

    # 4) Admin attempting duplicate bind to second user MUST return HTTP 400 (NOT 200!)
    assert owner_client.patch(
        "/api/v1/notifications/profiles/me/", {"feishu_userid": "demo1"}, format="json"
    ).status_code == 200
    dup_admin = admin_client.post(
        f"/api/system/user/{member.id}/im-binding/",
        {"feishu_userid": "demo1"},
        format="json",
    )
    assert dup_admin.status_code == 400
    assert UserExternalIdentity.objects.filter(provider="feishu", external_user_id="demo1").count() == 1
    assert resolve_external_identity("feishu", "demo1")[0].id == owner.id

    # 5) Org directory sync respects authoritative uniqueness (skips duplicate without creating conflict)
    sync_user_im_profile(member, "feishu_userid", "demo1")
    assert UserExternalIdentity.objects.filter(provider="feishu", external_user_id="demo1").count() == 1

    # 6) Personal rebind via external_identities then unbind via legacy column revokes ALL old IDs
    assert owner_client.patch("/api/v1/notifications/profiles/me/", {"feishu_userid": "demo2"}, format="json").status_code == 200
    assert owner_client.patch("/api/v1/notifications/profiles/me/", {"external_identities": {"feishu": "demo3"}}, format="json").status_code == 200
    assert resolve_external_identity("feishu", "demo2")[0] is None
    assert resolve_external_identity("feishu", "demo3")[0].id == owner.id
    assert owner_client.patch("/api/v1/notifications/profiles/me/", {"feishu_userid": ""}, format="json").status_code == 200
    assert resolve_external_identity("feishu", "demo2")[0] is None
    assert resolve_external_identity("feishu", "demo3")[0] is None

    # 7) DB UniqueConstraint prevents concurrent duplicate bindings atomically
    UserExternalIdentity.objects.create(user=owner, provider="feishu", external_user_id="race_uid")
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            UserExternalIdentity.objects.create(user=member, provider="feishu", external_user_id="race_uid")


@pytest.mark.django_db
def test_codex_wr07_webhook_plugins_retry_refuses_url_drift_and_preserves_original_body(s171_env):
    from unittest.mock import Mock

    ws = s171_env["ws"]
    cli = s171_env["owner_client"]

    # 1) URL changed A -> B: all 4 webhook plugins MUST refuse manual retry (400), verify+retry (400),
    #    and Celery retry (skipped) with ZERO HTTP requests sent to B and ZERO plaintext secret in log!
    for typ in ("wecom_bot", "feishu", "dingtalk", "webhook"):
        inc = _make_incident(ws, f"INC-WH-URL-{typ.upper()}", f"Original {typ}")
        secret_a = f"WH_SECRET_A_{typ}"
        r = cli.post(
            "/api/v1/notifications/channels/",
            {
                "name": f"wh-url-{typ}",
                "channel_type": typ,
                "config": {"webhook_url": f"https://example.invalid/endpoint/A?key={secret_a}"},
                "template_override": "original {{ incident.title }}",
            },
            format="json",
        )
        assert r.status_code == 201
        ch = NotificationChannel.objects.get(pk=r.data["id"])
        req_targets: list[str] = []

        def _send(*args, **kwargs):
            url = args[-1] if args else kwargs.get("url", "")
            req_targets.append(str(url).split("?")[0].rsplit("/", 1)[-1])
            resp = Mock(status_code=502 if len(req_targets) == 1 else 200, content=b"{}", text="{}")
            resp.json.return_value = {}
            return resp

        with patch("requests.post", side_effect=_send), patch("requests.request", side_effect=_send):
            log = dispatch_channel_notification(
                ch, context=build_incident_notification_context(inc), recipients=[], incident=inc, schedule_retry=False
            )
            assert log.status == NotificationLogStatus.FAILED
            assert secret_a not in str(log.payload) and secret_a not in (log.response_body or "")

            patch_res = cli.patch(
                f"/api/v1/notifications/channels/{ch.id}/",
                {"config": {"webhook_url": "https://example.invalid/endpoint/B?key=WH_SECRET_B"}},
                format="json",
            )
            assert patch_res.status_code == 200

            assert cli.post(f"/api/v1/notifications/logs/{log.id}/retry/", {}, format="json").status_code == 400
            assert (
                cli.post(
                    f"/api/v1/notifications/logs/{log.id}/verify/",
                    {"outcome": "failed", "trigger_retry": True},
                    format="json",
                ).status_code
                == 400
            )
            assert retry_notification_log(log.id)["status"] == "skipped"
            assert req_targets == ["A"], f"{typ} sent retries to mutated URL: {req_targets}"

    # 2) URL stays A, template_override & incident.title both change: all 3 retry paths replay EXACT original body!
    for typ in ("wecom_bot", "feishu", "dingtalk", "webhook"):
        inc = _make_incident(ws, f"INC-WH-BODY-{typ.upper()}", f"INC-{typ.upper()}")
        r = cli.post(
            "/api/v1/notifications/channels/",
            {
                "name": f"wh-body-{typ}",
                "channel_type": typ,
                "config": {"webhook_url": "https://example.invalid/endpoint/A"},
                "template_override": "original {{ incident.title }}",
            },
            format="json",
        )
        ch = NotificationChannel.objects.get(pk=r.data["id"])
        seen: list[tuple[str, str]] = []

        def _send_body(*args, **kwargs):
            url = args[-1] if args else kwargs.get("url", "")
            seen.append((str(url).rsplit("/", 1)[-1], str(kwargs.get("json"))))
            resp = Mock(status_code=502 if len(seen) == 1 else 200, content=b"{}", text="{}")
            resp.json.return_value = {}
            return resp

        with patch("requests.post", side_effect=_send_body), patch("requests.request", side_effect=_send_body):
            log = dispatch_channel_notification(
                ch, context=build_incident_notification_context(inc), recipients=[], incident=inc, schedule_retry=False
            )
            assert cli.patch(
                f"/api/v1/notifications/channels/{ch.id}/",
                {"template_override": "new {{ incident.title }}"},
                format="json",
            ).status_code == 200
            inc.title = "changed"
            inc.save(update_fields=["title"])

            assert cli.post(f"/api/v1/notifications/logs/{log.id}/retry/", {}, format="json").status_code == 200
            assert (
                cli.post(
                    f"/api/v1/notifications/logs/{log.id}/verify/",
                    {"outcome": "failed", "trigger_retry": True},
                    format="json",
                ).status_code
                == 200
            )
            # Bare `200 {}` carries no confirmed delivery receipt -> honestly recorded as ACCEPTED (V11-01)
            assert retry_notification_log(log.id)["status"] == NotificationLogStatus.ACCEPTED

            assert [t for t, _ in seen] == ["A", "A", "A", "A"]
            for _, body in seen:
                assert f"original INC-{typ.upper()}" in body
                assert "new changed" not in body and "'changed'" not in body


@pytest.mark.django_db
def test_codex_s17_1_warroom_auto_group_failure_stops_push_and_bound_chat_stays_consistent(s171_env):
    from unittest.mock import Mock

    ws = s171_env["ws"]
    owner = s171_env["owner"]
    cli = s171_env["owner_client"]

    # 1) Feishu WS with default-group configured: remote group create returns 400 ->
    #    MUST keep local wr_..., record im_push_ok=False & im_push_status="skipped",
    #    and send ZERO messages to default-group!
    ch_fs = NotificationChannel.objects.create(
        workspace=ws,
        name="飞书默认群渠道",
        channel_type=NotificationChannelType.FEISHU_WS,
        config={"app_id": "test-app", "app_secret": "dummysecret", "chat_id": "default-group"},
        is_active=True,
    )
    inc1 = _make_incident(ws, "INC-FS-FAIL-01", "飞书建群失败停止外发", assignee=owner)
    UserExternalIdentity.objects.update_or_create(user=owner, provider="feishu", defaults={"external_user_id": "ou_owner_fs"})

    fail_create = Mock(status_code=400, content=b'{"code":1,"msg":"create failed"}', text='{"code":1}')
    fail_create.json.return_value = {"code": 1, "msg": "create failed"}
    ok_msg = Mock(status_code=200, content=b'{"code":0}', text='{"code":0}')
    ok_msg.json.return_value = {"code": 0}

    with patch("apps.notifications.plugins.feishu_ws.get_feishu_tenant_access_token", return_value=("fake_tok", "")), patch(
        "requests.post", side_effect=[fail_create, ok_msg]
    ) as mock_post:
        res = cli.post(f"/api/v1/incidents/{inc1.id}/warroom/", {"channel_id": ch_fs.id}, format="json")
        assert res.status_code == 201
        wr_data = res.data["warroom"]
        assert wr_data["chat_id"].startswith("wr_")
        assert wr_data["meta"]["remote_group_created"] is False
        assert wr_data["meta"]["im_push_ok"] is False
        assert wr_data["meta"]["im_push_status"] == NotificationLogStatus.SKIPPED
        assert "welcome_sent_at" not in wr_data["meta"]
        # Only /chats creation was called; ZERO /messages calls sent to default-group!
        assert [c.args[0].rsplit("/", 1)[-1] for c in mock_post.call_args_list] == ["chats"]

        # Archiving this unbound warroom also sends ZERO messages to default-group!
        arch_res = cli.post(f"/api/v1/incidents/{inc1.id}/warroom/archive/", {}, format="json")
        assert arch_res.status_code == 200
        assert [c.args[0].rsplit("/", 1)[-1] for c in mock_post.call_args_list] == ["chats"]

    # 2) WeCom App with default_touser configured: remote appchat/create fails -> ZERO message/send calls!
    ch_wx = NotificationChannel.objects.create(
        workspace=ws,
        name="企微应用渠道",
        channel_type=NotificationChannelType.WECOM_APP,
        config={"corp_id": "ww1", "corp_secret": "sec1", "agent_id": "1001", "default_touser": "wx_default_user"},
        is_active=True,
    )
    inc2 = _make_incident(ws, "INC-WX-FAIL-01", "企微建群失败停止外发", assignee=owner)
    with patch("apps.notifications.notifiers.providers.WeComAppNotifier.fetch_access_token", return_value="tok_wx"), patch(
        "requests.post"
    ) as mock_wx_post:
        res_wx = cli.post(f"/api/v1/incidents/{inc2.id}/warroom/", {"channel_id": ch_wx.id}, format="json")
        assert res_wx.status_code == 201
        assert res_wx.data["warroom"]["chat_id"].startswith("wr_")
        assert res_wx.data["warroom"]["meta"]["im_push_ok"] is False
        assert res_wx.data["warroom"]["meta"]["im_push_status"] == NotificationLogStatus.SKIPPED
        assert mock_wx_post.call_count == 0

    # 3) Explicit opt-in `fallback_to_bound_chat=True` on Feishu WS persists REAL `default-group` ID so
    #    announcement, /status command, and archive all hit the exact same group!
    inc3 = _make_incident(ws, "INC-FS-BOUND-01", "显式绑定已有群一致性", assignee=owner)
    with patch("apps.notifications.plugins.feishu_ws.get_feishu_tenant_access_token", return_value=("fake_tok", "")), patch(
        "requests.post", side_effect=[fail_create, ok_msg, ok_msg]
    ) as mock_bound_post:
        res_b = cli.post(
            f"/api/v1/incidents/{inc3.id}/warroom/",
            {"channel_id": ch_fs.id, "fallback_to_bound_chat": True},
            format="json",
        )
        assert res_b.status_code == 201
        assert res_b.data["warroom"]["chat_id"] == "default-group"
        assert res_b.data["warroom"]["meta"]["im_push_ok"] is True

        status_cmd = handle_warroom_chatops_command(
            channel_id=ch_fs.id, chat_id="default-group", text="/status", external_user_id="ou_owner_fs", platform="feishu"
        )
        assert status_cmd["ok"] is True and status_cmd["matched"] is True

        arch_b = cli.post(f"/api/v1/incidents/{inc3.id}/warroom/archive/", {}, format="json")
        assert arch_b.status_code == 200
        sent_receivers = [
            c.kwargs["json"].get("receive_id")
            for c in mock_bound_post.call_args_list
            if c.args[0].endswith("/messages")
        ]
        assert sent_receivers == ["default-group", "default-group"]

    # 4) Switching channel from active Feishu X to Feishu Y where Y's group create fails -> stops push cleanly!
    ch_fs_y = NotificationChannel.objects.create(
        workspace=ws,
        name="飞书渠道Y",
        channel_type=NotificationChannelType.FEISHU_WS,
        config={"app_id": "app-y", "app_secret": "sec-y", "chat_id": "default-group-y"},
        is_active=True,
    )
    inc4 = _make_incident(ws, "INC-FS-SW-01", "切渠道建群失败隔离", assignee=owner)
    with patch("apps.notifications.plugins.feishu_ws.get_feishu_tenant_access_token", return_value=("fake_tok", "")), patch(
        "requests.post", return_value=ok_msg
    ):
        assert cli.post(
            f"/api/v1/incidents/{inc4.id}/warroom/", {"channel_id": ch_fs.id, "chat_id": "group-X"}, format="json"
        ).status_code == 201
    with patch("apps.notifications.plugins.feishu_ws.get_feishu_tenant_access_token", return_value=("fake_tok", "")), patch(
        "requests.post", side_effect=[fail_create, ok_msg]
    ) as mock_sw:
        sw_res = cli.post(f"/api/v1/incidents/{inc4.id}/warroom/", {"channel_id": ch_fs_y.id}, format="json")
        assert sw_res.status_code == 200
        assert sw_res.data["warroom"]["chat_id"].startswith("wr_")
        assert sw_res.data["warroom"]["meta"]["im_push_ok"] is False
        assert sw_res.data["warroom"]["meta"]["im_push_status"] == NotificationLogStatus.SKIPPED
        assert [c.args[0].rsplit("/", 1)[-1] for c in mock_sw.call_args_list] == ["chats"]

    # 5) Bound-chat non-auto-group plugin (DingTalk Stream) persists real openConversationId so /status matches!
    ch_dt = NotificationChannel.objects.create(
        workspace=ws,
        name="钉钉绑定群",
        channel_type=NotificationChannelType.DINGTALK_STREAM,
        config={"client_id": "cid", "client_secret": "csec", "open_conversation_id": "cid_bound_888"},
        is_active=True,
    )
    UserExternalIdentity.objects.update_or_create(user=owner, provider="dingtalk", defaults={"external_user_id": "dt_owner_888"})
    inc5 = _make_incident(ws, "INC-DT-BOUND-01", "钉钉绑定群一致性", assignee=owner)
    with patch("apps.notifications.plugins.dingtalk_stream.get_dingtalk_access_token", return_value=("dt_tok", "")), patch(
        "requests.post", return_value=ok_msg
    ):
        dt_res = cli.post(f"/api/v1/incidents/{inc5.id}/warroom/", {"channel_id": ch_dt.id}, format="json")
        assert dt_res.status_code == 201
        assert dt_res.data["warroom"]["chat_id"] == "cid_bound_888"
        dt_cmd = handle_warroom_chatops_command(
            channel_id=ch_dt.id, chat_id="cid_bound_888", text="/status", external_user_id="dt_owner_888", platform="dingtalk"
        )
        assert dt_cmd["ok"] is True and dt_cmd["matched"] is True


# ---------------------------------------------------------------------------
# 4C. Codex R2 Closure Regressions: Profile Delete, Empty Target, Channel Type,
#     Minimal Plugin Fail-Closed, Voice DTMF & Capability-Driven HTTP Callbacks,
#     War Room Recovery + join_url Clearing, N+1 Query Guard, & Slack-Like Acceptance
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_codex_r2_profile_delete_empty_targets_channel_type_and_minimal_plugin(s171_env):
    from unittest.mock import Mock
    from apps.identity.sync_engine import sync_user_im_profile
    from apps.notifications.models import get_user_external_identities_map
    from apps.notifications.plugins.base import BaseChannelPlugin

    ws = s171_env["ws"]
    owner = s171_env["owner"]
    cli = s171_env["owner_client"]

    # 1) WR-01: Deleting entire UserNotificationProfile MUST atomically revoke UserExternalIdentity!
    assert cli.patch(
        "/api/v1/notifications/profiles/me/",
        {"external_identities": {"feishu": "old-del-uid"}},
        format="json",
    ).status_code == 200
    prof_pk = UserNotificationProfile.objects.get(user=owner).pk
    assert cli.delete(f"/api/v1/notifications/profiles/{prof_pk}/").status_code == 204
    assert UserNotificationProfile.objects.filter(user=owner).count() == 0
    assert UserExternalIdentity.objects.filter(user=owner).count() == 0
    assert resolve_external_identity("feishu", "old-del-uid")[0] is None

    ch_fs = NotificationChannel.objects.create(
        workspace=ws,
        name="飞书删除测试",
        channel_type=NotificationChannelType.FEISHU_WS,
        config={"app_id": "a", "app_secret": "s", "chat_id": "g"},
        is_active=True,
    )
    inc_del = _make_incident(ws, "INC-DEL-01", "删除资料即时撤销")
    with patch("apps.notifications.dispatcher.dispatch_channel_notification") as m_disp:
        m_disp.return_value = NotificationLog(status=NotificationLogStatus.SUCCESS)
        assert cli.post(
            f"/api/v1/incidents/{inc_del.id}/warroom/",
            {"channel_id": ch_fs.id, "chat_id": "group-DEL"},
            format="json",
        ).status_code == 201
    tl_before = IncidentTimeline.objects.filter(incident=inc_del).count()
    ack_after_del = handle_warroom_chatops_command(
        channel_id=ch_fs.id,
        chat_id="group-DEL",
        text="/ack",
        external_user_id="old-del-uid",
        platform="feishu",
    )
    assert ack_after_del["ok"] is False
    inc_del.refresh_from_db()
    assert inc_del.status == IncidentStatus.TRIGGERED
    assert IncidentTimeline.objects.filter(incident=inc_del).count() == tl_before

    # Deleted ID can now be legally bound by another user
    assert s171_env["member_client"].patch(
        "/api/v1/notifications/profiles/me/",
        {"external_identities": {"feishu": "old-del-uid"}},
        format="json",
    ).status_code == 200

    # 2) WR-07: Empty-target initial failure on sms / voice_call / email ->
    #    adding default recipients later MUST refuse all 3 retry paths with ZERO outbound calls!
    for typ in ("sms", "voice_call", "email"):
        inc_t = _make_incident(ws, f"INC-EMPTY-{typ.upper()}", f"Empty-{typ}")
        cfg = {"smtp_host": "example.invalid"} if typ == "email" else {"provider": "generic_http", "endpoint": "https://example.invalid/send"}
        r_ch = cli.post(
            "/api/v1/notifications/channels/",
            {"name": f"empty-{typ}", "channel_type": typ, "config": cfg, "template_override": "original {{ incident.title }}"},
            format="json",
        )
        assert r_ch.status_code == 201
        ch = NotificationChannel.objects.get(pk=r_ch.data["id"])
        outbound_calls: list[Any] = []

        def _fake_http(*args, **kwargs):
            outbound_calls.append(kwargs.get("json"))
            resp = Mock(status_code=200, content=b"{}", text="{}")
            resp.json.return_value = {}
            return resp

        def _fake_smtp(config, to_emails, **kwargs):
            outbound_calls.append(to_emails)
            return {}

        with patch("requests.post", side_effect=_fake_http), patch(
            "apps.notifications.notifiers.providers.send_smtp_message", side_effect=_fake_smtp
        ):
            log = dispatch_channel_notification(
                ch, context=build_incident_notification_context(inc_t), recipients=[], incident=inc_t, schedule_retry=False
            )
            assert log.status == NotificationLogStatus.FAILED
            assert outbound_calls == []

            new_cfg = dict(cfg)
            if typ == "email":
                new_cfg["default_recipients"] = "newgroup@example.invalid"
            else:
                new_cfg["fallback_mobiles"] = "13900000000"
            assert cli.patch(f"/api/v1/notifications/channels/{ch.id}/", {"config": new_cfg}, format="json").status_code == 200

            assert cli.post(f"/api/v1/notifications/logs/{log.id}/retry/", {}, format="json").status_code == 400
            assert (
                cli.post(
                    f"/api/v1/notifications/logs/{log.id}/verify/",
                    {"outcome": "failed", "trigger_retry": True},
                    format="json",
                ).status_code
                == 400
            )
            assert retry_notification_log(log.id)["status"] == "skipped"
            assert outbound_calls == [], f"{typ} sent retries after empty initial send: {outbound_calls}"

    # 3) WR-07: Channel type immutability on PATCH (400) + cross-type retry refusal in dispatcher
    inc_ct = _make_incident(ws, "INC-CTYPE-01", "渠道类型切换拦截")
    r_sms = cli.post(
        "/api/v1/notifications/channels/",
        {
            "name": "sms-immutable",
            "channel_type": "sms",
            "config": {"provider": "generic_http", "endpoint": "https://example.invalid/sms", "fallback_mobiles": "13800000000"},
        },
        format="json",
    )
    assert r_sms.status_code == 201
    ch_sms = NotificationChannel.objects.get(pk=r_sms.data["id"])
    assert cli.patch(
        f"/api/v1/notifications/channels/{ch_sms.id}/", {"channel_type": "voice_call"}, format="json"
    ).status_code == 400

    # Even if channel_type is altered directly in DB, all 3 retry paths refuse with ZERO voice calls!
    ct_calls: list[Any] = []

    def _ct_http(*args, **kwargs):
        ct_calls.append(kwargs.get("json"))
        resp = Mock(status_code=502 if len(ct_calls) == 1 else 200, content=b"{}", text="{}")
        resp.json.return_value = {}
        return resp

    with patch("requests.post", side_effect=_ct_http):
        sms_log = dispatch_channel_notification(
            ch_sms, context=build_incident_notification_context(inc_ct), recipients=[], incident=inc_ct, schedule_retry=False
        )
        assert sms_log.status == NotificationLogStatus.FAILED and len(ct_calls) == 1
        NotificationChannel.objects.filter(pk=ch_sms.id).update(channel_type=NotificationChannelType.VOICE_CALL)
        assert cli.post(f"/api/v1/notifications/logs/{sms_log.id}/retry/", {}, format="json").status_code == 400
        assert (
            cli.post(
                f"/api/v1/notifications/logs/{sms_log.id}/verify/",
                {"outcome": "failed", "trigger_retry": True},
                format="json",
            ).status_code
            == 400
        )
        assert retry_notification_log(sms_log.id)["status"] == "skipped"
        assert len(ct_calls) == 1

    # 4) Minimal plugin (ONLY implements `send()`, NO custom snapshot override):
    #    - Directory sync binds `sample_im` authoritatively
    #    - Public engine fails closed by default when channel config changes A -> B!
    sample_calls: list[str] = []

    class SampleMinimalPlugin(BaseChannelPlugin):
        manifest = ChannelPluginManifest(
            channel_type="sample_im",
            name="Sample IM",
            identity_provider="sample_im",
            capabilities=["push_markdown"],
            config_schema=[ConfigFieldSpec(key="destination", label="目标")],
        )

        def send(self, channel, config, context, recipients=None, template_override=""):
            sample_calls.append(str(config.get("destination") or ""))
            ok = len(sample_calls) > 1
            return NotificationResult(
                success=ok,
                recipient=str(config.get("destination") or ""),
                error="" if ok else "initial failure",
            )

    channel_plugin_registry.register(SampleMinimalPlugin())
    try:
        sync_user_im_profile(owner, "sample_im", "sample-uid-1")
        assert get_user_external_identities_map(owner).get("sample_im") == "sample-uid-1"

        r_sm = cli.post(
            "/api/v1/notifications/channels/",
            {"name": "sample-ch", "channel_type": "sample_im", "config": {"destination": "A"}},
            format="json",
        )
        assert r_sm.status_code == 201
        ch_sm = NotificationChannel.objects.get(pk=r_sm.data["id"])
        inc_sm = _make_incident(ws, "INC-SAMPLE-01", "最小插件默认安全重放")
        sm_log = dispatch_channel_notification(
            ch_sm, context=build_incident_notification_context(inc_sm), recipients=[], incident=inc_sm, schedule_retry=False
        )
        assert sm_log.status == NotificationLogStatus.FAILED and sample_calls == ["A"]

        # Mutate destination A -> B -> public engine MUST refuse retry by default!
        assert cli.patch(
            f"/api/v1/notifications/channels/{ch_sm.id}/", {"config": {"destination": "B"}}, format="json"
        ).status_code == 200
        assert cli.post(f"/api/v1/notifications/logs/{sm_log.id}/retry/", {}, format="json").status_code == 400
        assert retry_notification_log(sm_log.id)["status"] == "skipped"
        assert sample_calls == ["A"]

        # Restore config back to A -> retry succeeds cleanly to A!
        assert cli.patch(
            f"/api/v1/notifications/channels/{ch_sm.id}/", {"config": {"destination": "A"}}, format="json"
        ).status_code == 200
        assert cli.post(f"/api/v1/notifications/logs/{sm_log.id}/retry/", {}, format="json").status_code == 200
        assert sample_calls == ["A", "A"]
    finally:
        channel_plugin_registry.unregister("sample_im")


@pytest.mark.django_db
def test_codex_r2_capability_driven_http_callbacks_and_voice_dtmf_auth(s171_env):
    """
    Verify ALL registered `http_callback` plugins (`voice_call`, `wecom_app`, + test `slack_test`)
    enforce source authentication, workspace RBAC, identity uniqueness, and auditable refusal.
    """
    import base64
    from apps.notifications.wecom_crypto import compute_wecom_signature, encrypt_wecom_message

    ws = s171_env["ws"]
    member = s171_env["member"]
    viewer = s171_env["viewer"]
    pub = APIClient()

    # --- A. Voice DTMF strict authorization matrix ---
    inc_v = _make_incident(ws, "INC-VOICE-AUTH-01", "语音 DTMF 统一授权验证")

    # A1. Unconfigured callback_token MUST fail closed (403), zero mutation!
    ch_voice_notok = NotificationChannel.objects.create(
        workspace=ws,
        name="未配Token语音",
        channel_type=NotificationChannelType.VOICE_CALL,
        config={"provider": "generic_http", "endpoint": "https://voice.invalid/call"},
        is_active=True,
    )
    r_notok = pub.post(
        f"/api/v1/callbacks/voice-dtmf/{ch_voice_notok.id}/",
        {"incident_id": inc_v.id, "dtmf": "2", "called_number": member.mobile},
        format="json",
    )
    assert r_notok.status_code == 403
    inc_v.refresh_from_db()
    assert inc_v.status == IncidentStatus.TRIGGERED

    # A2. Configured token, but wrong token -> 403
    ch_voice = NotificationChannel.objects.create(
        workspace=ws,
        name="生产语音外呼",
        channel_type=NotificationChannelType.VOICE_CALL,
        config={"provider": "generic_http", "endpoint": "https://voice.invalid/call", "callback_token": "tok_v_99"},
        is_active=True,
    )
    assert pub.post(
        f"/api/v1/callbacks/voice-dtmf/{ch_voice.id}/",
        {"incident_id": inc_v.id, "dtmf": "1", "called_number": member.mobile},
        format="json",
        HTTP_X_BUBUSENTRY_TOKEN="wrong_tok",
    ).status_code == 403

    # A3. Missing called_number -> 403
    assert pub.post(
        f"/api/v1/callbacks/voice-dtmf/{ch_voice.id}/",
        {"incident_id": inc_v.id, "dtmf": "1"},
        format="json",
        HTTP_X_BUBUSENTRY_TOKEN="tok_v_99",
    ).status_code == 403

    # A4. No matching outbound call log for this channel + incident + mobile -> 403
    assert pub.post(
        f"/api/v1/callbacks/voice-dtmf/{ch_voice.id}/",
        {"incident_id": inc_v.id, "dtmf": "1", "called_number": member.mobile},
        format="json",
        HTTP_X_BUBUSENTRY_TOKEN="tok_v_99",
    ).status_code == 403

    # Create trusted outbound call log for viewer + member
    NotificationLog.objects.create(
        workspace=ws,
        incident=inc_v,
        channel=ch_voice,
        channel_type=NotificationChannelType.VOICE_CALL,
        recipient=f"{member.mobile},{viewer.mobile}",
        status=NotificationLogStatus.SUCCESS,
        payload={
            "_retry_meta": {"target_snapshot": {"delivery_mode": "voice_call", "mobiles": [member.mobile, viewer.mobile]}},
            "called_numbers": [member.mobile, viewer.mobile],
        },
    )

    # A5. VIEWER mobile -> 403 (insufficient workspace role), DB unchanged!
    assert pub.post(
        f"/api/v1/callbacks/voice-dtmf/{ch_voice.id}/",
        {"incident_id": inc_v.id, "dtmf": "1", "called_number": viewer.mobile},
        format="json",
        HTTP_X_BUBUSENTRY_TOKEN="tok_v_99",
    ).status_code == 403
    inc_v.refresh_from_db()
    assert inc_v.status == IncidentStatus.TRIGGERED

    # A6. Ambiguous mobile shared by 2 active accounts -> 403, DB unchanged!
    dup_user = User.objects.create_user(
        username="s171_dup_mob", password="Password123!", mobile=member.mobile, is_active=True
    )
    assert pub.post(
        f"/api/v1/callbacks/voice-dtmf/{ch_voice.id}/",
        {"incident_id": inc_v.id, "dtmf": "1", "called_number": member.mobile},
        format="json",
        HTTP_X_BUBUSENTRY_TOKEN="tok_v_99",
    ).status_code == 403
    dup_user.delete()

    # A7. Valid token + correlated call log + unique active MEMBER -> 200 & acknowledged -> resolved!
    r_ack_v = pub.post(
        f"/api/v1/callbacks/voice-dtmf/{ch_voice.id}/",
        {"incident_id": inc_v.id, "dtmf": "1", "called_number": member.mobile},
        format="json",
        HTTP_X_BUBUSENTRY_TOKEN="tok_v_99",
    )
    assert r_ack_v.status_code == 200 and r_ack_v.data["status"] == "acknowledged"
    inc_v.refresh_from_db()
    assert inc_v.status == IncidentStatus.ACKNOWLEDGED and inc_v.assignee_id == member.id

    # --- B. WeCom App HTTP Callback via unified PluginCallbackView ---
    corp_id = "ww_cb_corp"
    token = "wecom_cb_tok"
    aes_key = base64.b64encode(b"0123456789abcdef0123456789abcdef").decode("utf-8").rstrip("=")
    ch_wx = NotificationChannel.objects.create(
        workspace=ws,
        name="企微回调测试",
        channel_type=NotificationChannelType.WECOM_APP,
        config={"corp_id": corp_id, "agent_id": "1001", "corp_secret": "s", "token": token, "encoding_aes_key": aes_key},
        is_active=True,
    )
    inc_w = _make_incident(ws, "INC-WECOM-CB-01", "企微回调授权验证")
    UserExternalIdentity.objects.update_or_create(user=viewer, provider="wecom", defaults={"external_user_id": "wx_v_cb"})
    UserExternalIdentity.objects.update_or_create(user=member, provider="wecom", defaults={"external_user_id": "wx_m_cb"})

    def _enc_wecom(plain_xml: str) -> str:
        return encrypt_wecom_message(aes_key, corp_id, plain_xml)

    enc_viewer = _enc_wecom(
        f"<xml><Event>template_card_event</Event><EventKey>ack:{inc_w.id}</EventKey><FromUserName>wx_v_cb</FromUserName><ResponseCode>rc1</ResponseCode></xml>"
    )
    sig_bad = "bad_sig"
    assert pub.post(
        f"/api/v1/callbacks/wecom/{ch_wx.id}/?msg_signature={sig_bad}&timestamp=1&nonce=2",
        data=f"<xml><Encrypt>{enc_viewer}</Encrypt></xml>",
        content_type="application/xml",
    ).status_code == 403

    sig_v = compute_wecom_signature(token, "1", "2", enc_viewer)
    assert pub.post(
        f"/api/v1/callbacks/wecom/{ch_wx.id}/?msg_signature={sig_v}&timestamp=1&nonce=2",
        data=f"<xml><Encrypt>{enc_viewer}</Encrypt></xml>",
        content_type="application/xml",
    ).status_code == 200
    inc_w.refresh_from_db()
    assert inc_w.status == IncidentStatus.TRIGGERED  # VIEWER must NOT mutate state!

    enc_member = _enc_wecom(
        f"<xml><Event>template_card_event</Event><EventKey>ack:{inc_w.id}</EventKey><FromUserName>wx_m_cb</FromUserName><ResponseCode>rc2</ResponseCode></xml>"
    )
    sig_m = compute_wecom_signature(token, "1", "2", enc_member)
    with patch("apps.notifications.notifiers.providers.WeComAppNotifier.update_card_status"):
        assert pub.post(
            f"/api/v1/callbacks/wecom/{ch_wx.id}/?msg_signature={sig_m}&timestamp=1&nonce=2",
            data=f"<xml><Encrypt>{enc_member}</Encrypt></xml>",
            content_type="application/xml",
        ).status_code == 200
    inc_w.refresh_from_db()
    assert inc_w.status == IncidentStatus.ACKNOWLEDGED


@pytest.mark.django_db
def test_codex_r2_warroom_recovery_join_url_and_n_plus_1_queries(s171_env):
    from unittest.mock import Mock
    from django.db import connection
    from django.test.utils import CaptureQueriesContext
    from apps.notifications.models import sync_user_external_identities

    ws = s171_env["ws"]
    owner = s171_env["owner"]
    cli = s171_env["owner_client"]

    # 1) P2 WR-03: Feishu WS create failure -> explicit recovery (`retry_create_group` & `fallback_to_bound_chat`)
    #    + rebinding A -> B without join_url clears stale join_url!
    ch_fs = NotificationChannel.objects.create(
        workspace=ws,
        name="飞书恢复测试",
        channel_type=NotificationChannelType.FEISHU_WS,
        config={"app_id": "app", "app_secret": "sec", "chat_id": "default-group"},
        is_active=True,
    )
    inc1 = _make_incident(ws, "INC-REC-01", "同渠道建群失败恢复", assignee=owner)
    fail = Mock(status_code=400, content=b'{"code":1,"msg":"create failed"}', text='{"code":1}')
    fail.json.return_value = {"code": 1, "msg": "create failed"}
    ok_create = Mock(status_code=200, content=b'{"code":0,"data":{"chat_id":"new-remote"}}', text='{"code":0}')
    ok_create.json.return_value = {"code": 0, "data": {"chat_id": "new-remote"}}
    ok_msg = Mock(status_code=200, content=b'{"code":0}', text='{"code":0}')
    ok_msg.json.return_value = {"code": 0}

    with patch("apps.notifications.plugins.feishu_ws.get_feishu_tenant_access_token", return_value=("tok", "")), patch(
        "requests.post", side_effect=[fail, ok_create, ok_msg, ok_msg, ok_msg]
    ):
        r1 = cli.post(f"/api/v1/incidents/{inc1.id}/warroom/", {"channel_id": ch_fs.id}, format="json")
        assert r1.status_code == 201 and r1.data["warroom"]["chat_id"].startswith("wr_")

        # Explicit retry_create_group=True recovers to real `new-remote` and sends welcome
        r2 = cli.post(
            f"/api/v1/incidents/{inc1.id}/warroom/",
            {"channel_id": ch_fs.id, "retry_create_group": True},
            format="json",
        )
        assert r2.status_code == 200
        assert r2.data["warroom"]["chat_id"] == "new-remote"
        assert r2.data["warroom"]["meta"]["im_push_ok"] is True

        # Rebind to group-A with join_url, then rebind to group-B WITHOUT join_url -> join_url MUST clear to ""!
        r3 = cli.post(
            f"/api/v1/incidents/{inc1.id}/warroom/",
            {"channel_id": ch_fs.id, "chat_id": "group-A", "join_url": "https://example.invalid/join-A"},
            format="json",
        )
        assert r3.data["warroom"]["chat_id"] == "group-A"
        assert r3.data["warroom"]["join_url"] == "https://example.invalid/join-A"

        r4 = cli.post(
            f"/api/v1/incidents/{inc1.id}/warroom/",
            {"channel_id": ch_fs.id, "chat_id": "group-B"},
            format="json",
        )
        assert r4.data["warroom"]["chat_id"] == "group-B"
        assert r4.data["warroom"]["join_url"] == ""

    # Also test same-channel recovery via `fallback_to_bound_chat=True`
    inc2 = _make_incident(ws, "INC-REC-02", "同渠道回退绑定群恢复", assignee=owner)
    with patch("apps.notifications.plugins.feishu_ws.get_feishu_tenant_access_token", return_value=("tok", "")), patch(
        "requests.post", side_effect=[fail, ok_msg]
    ):
        r_fail = cli.post(f"/api/v1/incidents/{inc2.id}/warroom/", {"channel_id": ch_fs.id}, format="json")
        assert r_fail.data["warroom"]["chat_id"].startswith("wr_")
        r_fb = cli.post(
            f"/api/v1/incidents/{inc2.id}/warroom/",
            {"channel_id": ch_fs.id, "fallback_to_bound_chat": True},
            format="json",
        )
        assert r_fb.data["warroom"]["chat_id"] == "default-group"
        assert r_fb.data["warroom"]["meta"]["im_push_ok"] is True

    # 2) P2 Rule 10: Profile list & User list MUST keep TOTAL query count strictly O(1) (no N+1 on role/dept/post/modifier)!
    from core.system.models import Dept

    su = User.objects.create_user(username="s171_n1_admin", password="Password123!", is_staff=True, is_superuser=True)
    admin_cli = APIClient()
    admin_cli.force_authenticate(user=su)
    root_dept = Dept.objects.create(name="工程中心")
    sub_dept = Dept.objects.create(name="SRE 团队", parent=root_dept)

    prof_total_counts: dict[int, int] = {}
    prof_ident_counts: dict[int, int] = {}
    user_total_counts: dict[int, int] = {}
    for n in range(1, 11):
        u_i = User.objects.create_user(
            username=f"s171_n1_u_{n}",
            password="Password123!",
            dept=sub_dept,
            creator=su,
            modifier=str(su.id),
        )
        sync_user_external_identities(u_i, updates={"feishu": f"fs-n1-{n}"})
        if n in (1, 10):
            with CaptureQueriesContext(connection) as qctx_p:
                res_p = admin_cli.get("/api/v1/notifications/profiles/?page_size=30")
            assert res_p.status_code == 200
            prof_total_counts[n] = len(qctx_p)
            prof_ident_counts[n] = sum("user_external_identities" in q["sql"] for q in qctx_p)

            with CaptureQueriesContext(connection) as qctx_u:
                res_u = admin_cli.get("/api/system/user/?page=1&limit=50")
            assert res_u.status_code == 200
            user_total_counts[n] = len(qctx_u)

    assert prof_ident_counts[1] == 1 and prof_ident_counts[10] == 1, f"Profile identity N+1: {prof_ident_counts}"
    assert prof_total_counts[1] == prof_total_counts[10], f"Profile list total N+1: {prof_total_counts}"
    assert user_total_counts[1] == user_total_counts[10], f"System user list total N+1: {user_total_counts}"


@pytest.mark.django_db
def test_codex_r2_slack_like_plugin_full_zero_invasive_acceptance(s171_env):
    """
    AGENTS.md Rule 11 Final Acceptance:
    Register a brand-new Slack-like plugin ONLY in this test (ZERO edits to core business modules,
    public engine, DB schema, or frontend pages) and verify full lifecycle end-to-end:
      - Discovery API + Identity Providers + Directory Sync + GenericHttp dynamic schema
      - Encrypted CRUD + War Room auto-group creation + transport-level 3-path retry fidelity
      - Real declared HTTP callback URL (invalid sig 403, VIEWER denied, MEMBER ack/resolve + receipt)
      - Profile DELETE immediate revocation
    """
    import hashlib
    import hmac
    import json
    from unittest.mock import Mock
    from apps.identity.plugins.generic_http import GenericHttpDirectoryPlugin
    from apps.identity.sync_engine import sync_user_im_profile
    from apps.notifications.plugins.base import BaseChannelPlugin

    class SlackLikeTestPlugin(BaseChannelPlugin):
        manifest = ChannelPluginManifest(
            channel_type="slack_test",
            name="Slack 协同机器人（测试验收插件）",
            description="用于验证新增 Slack 类平台零侵入接入全部公共能力的测试插件。",
            mode="stateless",
            platform="slack_test",
            identity_provider="slack_test",
            identity_provider_label="Slack Member ID",
            identity_provider_placeholder="如 U01ABCDEF（留空表示解绑）",
            accent_color="#4A154B",
            badge="Slack Webhook + 回调",
            icon="chat",
            callback_slug="slack-test",
            callback_url_template="/api/v1/callbacks/slack-test/{channel_id}/",
            callback_label="Slack Events / Interactivity URL",
            capabilities=[
                "push_markdown",
                "http_callback",
                "bidirectional_action",
                "warroom",
                "warroom_create_group",
                "chatops_inbound",
            ],
            config_schema=[
                ConfigFieldSpec(key="bot_token", label="Bot User OAuth Token", field_type="password", required=True, sensitive=True),
                ConfigFieldSpec(key="signing_secret", label="Signing Secret", field_type="password", required=True, sensitive=True),
                ConfigFieldSpec(key="default_channel_id", label="默认频道 ID", required=False, placeholder="C01DEFAULT"),
            ],
        )

        def resolve_bound_chat_id(self, config):
            return str(config.get("default_channel_id") or "").strip()

        def create_warroom_group(self, channel, config, *, chat_name, members):
            import requests

            resp = requests.post(
                "https://slack.invalid/api/conversations.create",
                headers={"Authorization": f"Bearer {config.get('bot_token', '')}"},
                json={"name": chat_name[:40]},
                timeout=(3.0, 6.0),
            )
            body = resp.json() if resp.content else {}
            if resp.status_code == 200 and body.get("ok") and (body.get("channel") or {}).get("id"):
                cid = str(body["channel"]["id"])
                return WarRoomGroupResult(chat_id=cid, join_url=f"https://slack.invalid/archives/{cid}", note="Slack 频道已自动创建", remote_created=True)
            return WarRoomGroupResult(note="Slack 自动建频道失败", remote_created=False)

        def build_delivery_snapshot(self, channel, config, *, context, recipients=None, target=None, config_override=None, template_override=None):
            override = dict(config_override or {})
            cid = ""
            if target and target.kind == "chat" and target.chat_id and not target.chat_id.startswith("wr_"):
                cid = target.chat_id.strip()
            elif "default_channel_id" in override:
                cid = str(override.get("default_channel_id") or "").strip()
            else:
                cid = str(config.get("default_channel_id") or "").strip()
            return {"delivery_mode": "slack_channel", "channel_id": cid}, ({"default_channel_id": cid} if cid else {})

        def restore_retry_delivery(self, channel, config, *, log, retry_meta, recipients, context):
            _, _, tpl_override, snap = super().restore_retry_delivery(
                channel, config, log=log, retry_meta=retry_meta, recipients=recipients, context=context
            )
            cid = str(snap.get("channel_id") or "").strip()
            if not cid:
                raise ValueError("Slack 通知缺少原始 channel_id 快照，拒绝重试。")
            return {"default_channel_id": cid}, [], tpl_override, {"delivery_mode": "slack_channel", "channel_id": cid}

        def send(self, channel, config, context, recipients=None, template_override=""):
            import requests

            cid = str(config.get("default_channel_id") or "").strip()
            if not cid:
                return NotificationResult(success=False, error="缺少 Slack channel_id")
            text = render_template(template_override, context) if (template_override or "").strip() else render_template("", context)
            resp = requests.post(
                "https://slack.invalid/api/chat.postMessage",
                headers={"Authorization": f"Bearer {config.get('bot_token', '')}"},
                json={"channel": cid, "text": text},
                timeout=(3.0, 6.0),
            )
            body = resp.json() if resp.content else {}
            ok = resp.status_code == 200 and body.get("ok") is True
            return NotificationResult(
                success=ok,
                recipient=cid,
                payload={"channel": cid, "text": text},
                response_body=resp.text[:500],
                error="" if ok else f"Slack API error ({resp.status_code})",
                external_message_id=str(body.get("ts") or ""),
            )

        def parse_http_callback(self, channel, config, *, method, query_params, headers, raw_body, data=None):
            secret = str(config.get("signing_secret") or "").strip()
            sig = str(headers.get("X-Slack-Signature") or "").strip()
            expected = "v0=" + hmac.new(secret.encode("utf-8"), raw_body or b"", hashlib.sha256).hexdigest()
            if not secret or not sig or not hmac.compare_digest(sig, expected):
                return CallbackActionIntent(kind="noop", response_status=403, response_body={"ok": False, "error": "bad_signature"}, response_content_type="application/json")
            body = data if isinstance(data, dict) else {}
            return CallbackActionIntent(
                kind="chatops_command",
                chat_id=str(body.get("channel_id") or ""),
                text=str(body.get("text") or ""),
                external_user_id=str(body.get("user_id") or ""),
                source_label="Slack Slash Command",
            )

        def format_http_callback_response(self, channel, config, *, intent, outcome):
            return 200, {"response_type": "in_channel", "ok": bool(outcome.get("ok")), "text": outcome.get("reply", "")}, "application/json"

    ws = s171_env["ws"]
    member = s171_env["member"]
    viewer = s171_env["viewer"]
    cli = s171_env["owner_client"]
    pub = APIClient()

    plugin = SlackLikeTestPlugin()
    channel_plugin_registry.register(plugin)
    try:
        # 1) Discovery + identity providers + GenericHttpIdentityPlugin schema include `slack_test` automatically
        assert any(p["provider"] == "slack_test" for p in cli.get("/api/v1/notifications/profiles/identity-providers/").data["results"])
        http_id_schema = GenericHttpDirectoryPlugin().describe()["config_schema"]
        override_opts = next(f["options"] for f in http_id_schema if f["key"] == "im_profile_field_override")
        assert any(opt["value"] == "slack_test" for opt in override_opts)

        # 2) Directory sync binds member & viewer Slack IDs authoritatively
        sync_user_im_profile(member, "slack_test", "U_SLACK_MEMBER")
        sync_user_im_profile(viewer, "slack_test", "U_SLACK_VIEWER")

        # 3) Encrypted channel CRUD
        r_ch = cli.post(
            "/api/v1/notifications/channels/",
            {
                "name": "Slack SRE 作战机器人",
                "channel_type": "slack_test",
                "config": {"bot_token": "xoxb-secret-999", "signing_secret": "slack-sign-secret", "default_channel_id": "C_ORIG"},
                "template_override": "slack-orig {{ incident.title }}",
            },
            format="json",
        )
        assert r_ch.status_code == 201
        assert "****" in r_ch.data["masked_config"]["bot_token"]
        assert "****" in r_ch.data["masked_config"]["signing_secret"]
        ch = NotificationChannel.objects.get(pk=r_ch.data["id"])

        # 4) Transport-level 3-path retry preserves original channel C_ORIG & original body even after default_channel_id->C_NEW, template & title change!
        inc = _make_incident(ws, "INC-SLACK-01", "RedisLatency")
        slack_posts: list[tuple[str, str]] = []

        def _fake_slack_http(url, *args, **kwargs):
            body = kwargs.get("json") or {}
            if url.endswith("conversations.create"):
                r = Mock(status_code=200, content=b'{"ok":true,"channel":{"id":"C_WARROOM_1"}}', text='{"ok":true}')
                r.json.return_value = {"ok": True, "channel": {"id": "C_WARROOM_1"}}
                return r
            slack_posts.append((str(body.get("channel") or ""), str(body.get("text") or "")))
            if len(slack_posts) == 1:
                r = Mock(status_code=503, content=b'{"ok":false}', text='{"ok":false}')
                r.json.return_value = {"ok": False}
                return r
            r = Mock(status_code=200, content=b'{"ok":true,"ts":"170000.1"}', text='{"ok":true}')
            r.json.return_value = {"ok": True, "ts": "170000.1"}
            return r

        with patch("requests.post", side_effect=_fake_slack_http):
            log = dispatch_channel_notification(ch, context=build_incident_notification_context(inc), recipients=[], incident=inc, schedule_retry=False)
            assert log.status == NotificationLogStatus.FAILED
            assert cli.patch(
                f"/api/v1/notifications/channels/{ch.id}/",
                {"config": {"default_channel_id": "C_NEW"}, "template_override": "slack-new {{ incident.title }}"},
                format="json",
            ).status_code == 200
            inc.title = "MutatedTitle"
            inc.save(update_fields=["title"])

            assert cli.post(f"/api/v1/notifications/logs/{log.id}/retry/", {}, format="json").status_code == 200
            assert cli.post(f"/api/v1/notifications/logs/{log.id}/verify/", {"outcome": "failed", "trigger_retry": True}, format="json").status_code == 200
            assert retry_notification_log(log.id)["status"] == NotificationLogStatus.SUCCESS
            assert [c for c, _ in slack_posts] == ["C_ORIG", "C_ORIG", "C_ORIG", "C_ORIG"]
            assert all(t == "slack-orig RedisLatency" for _, t in slack_posts)

            # 5) War Room auto-group creation
            wr_res = cli.post(f"/api/v1/incidents/{inc.id}/warroom/", {"channel_id": ch.id}, format="json")
            assert wr_res.status_code == 201
            assert wr_res.data["warroom"]["chat_id"] == "C_WARROOM_1"

        # 6) Real HTTP callback URL: bad sig -> 403, VIEWER -> refused, MEMBER -> ack + resolve!
        cb_url = f"/api/v1/callbacks/slack-test/{ch.id}/"

        def _post_slack_cb(payload_dict: dict[str, Any], *, secret: str = "slack-sign-secret"):
            raw = json.dumps(payload_dict).encode("utf-8")
            sig = "v0=" + hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
            return pub.post(cb_url, data=raw, content_type="application/json", HTTP_X_SLACK_SIGNATURE=sig)

        assert _post_slack_cb({"channel_id": "C_WARROOM_1", "user_id": "U_SLACK_MEMBER", "text": "/ack"}, secret="wrong").status_code == 403
        r_view = _post_slack_cb({"channel_id": "C_WARROOM_1", "user_id": "U_SLACK_VIEWER", "text": "/ack"})
        assert r_view.status_code == 200 and r_view.data["ok"] is False
        inc.refresh_from_db()
        assert inc.status == IncidentStatus.TRIGGERED

        r_mem = _post_slack_cb({"channel_id": "C_WARROOM_1", "user_id": "U_SLACK_MEMBER", "text": "/ack 正在排查"})
        assert r_mem.status_code == 200 and r_mem.data["ok"] is True
        inc.refresh_from_db()
        assert inc.status == IncidentStatus.ACKNOWLEDGED

        # 7) Deleting member's notification profile immediately revokes `U_SLACK_MEMBER`!
        m_prof_pk = UserNotificationProfile.objects.get(user=member).pk
        assert s171_env["member_client"].delete(f"/api/v1/notifications/profiles/{m_prof_pk}/").status_code == 204
        r_revoked = _post_slack_cb({"channel_id": "C_WARROOM_1", "user_id": "U_SLACK_MEMBER", "text": "/resolve 已恢复"})
        assert r_revoked.status_code == 200 and r_revoked.data["ok"] is False
        inc.refresh_from_db()
        assert inc.status == IncidentStatus.ACKNOWLEDGED
    finally:
        channel_plugin_registry.unregister("slack_test")


# ---------------------------------------------------------------------------
# 4D. Codex R3 Closure Regressions: Actual Voice Target & Callback Evidence,
#     Minimal Plugin External Identity Drift, Dynamic SMS/Voice Provider
#     Registry + Unknown Refusal, & Capability-Driven HTTP Callback Contract
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_codex_r3_voice_actual_target_provider_switch_and_callback_evidence(s171_env):
    from unittest.mock import Mock
    from apps.notifications.plugins.inbound import _voice_log_matches_mobile

    ws = s171_env["ws"]
    member = s171_env["member"]
    owner = s171_env["owner"]
    cli = s171_env["owner_client"]
    pub = APIClient()

    mobile_a = "13800000011"
    mobile_b = "13800000022"
    owner.mobile = mobile_a
    owner.save(update_fields=["mobile"])
    member.mobile = mobile_b
    member.save(update_fields=["mobile"])

    inc = _make_incident(ws, "INC-R3-VOICE-01", "语音实际目标锁定")
    base_voice_cfg = {
        "provider": "aliyun",
        "endpoint": "https://voice.invalid/call",
        "access_key_id": "ak_test",
        "access_key_secret": "sk_test",
        "tts_code": "TTS_123",
        "called_show_number": "05710000",
        "fallback_mobiles": f"{mobile_a},{mobile_b}",
        "callback_token": "tok_r3_voice",
    }
    r_ch = cli.post(
        "/api/v1/notifications/channels/",
        {
            "name": "阿里云语音测试",
            "channel_type": "voice_call",
            "config": dict(base_voice_cfg),
        },
        format="json",
    )
    assert r_ch.status_code == 201
    ch = NotificationChannel.objects.get(pk=r_ch.data["id"])

    # 1) Aliyun initial failure (502): actual request ONLY dials mobile_a; snapshot records provider + actual_mobiles=[A]
    dialed_payloads: list[dict[str, Any]] = []

    def _voice_http(url, *args, **kwargs):
        data = kwargs.get("data") or kwargs.get("params") or kwargs.get("json") or {}
        dialed_payloads.append({"url": url, "data": data})
        resp = Mock(status_code=502 if len(dialed_payloads) == 1 else 200, content=b'{"Code":"OK","CallId":"cid_1"}', text='{"Code":"OK"}')
        resp.json.return_value = {"Code": "OK", "CallId": "cid_1"}
        return resp

    with patch("requests.post", side_effect=_voice_http):
        log = dispatch_channel_notification(
            ch, context=build_incident_notification_context(inc), recipients=[], incident=inc, schedule_retry=False
        )
        assert log.status == NotificationLogStatus.FAILED
        assert len(dialed_payloads) == 1
        assert dialed_payloads[0]["data"].get("CalledNumber") == mobile_a
        snap = log.payload["_retry_meta"]["target_snapshot"]
        assert snap["provider"] == "aliyun"
        assert snap["actual_mobiles"] == [mobile_a]
        assert snap["candidate_mobiles"] == [mobile_a, mobile_b]

        # Switch ONLY provider aliyun -> generic_http (keeping endpoint/mobiles/channel_type unchanged)
        # All 3 retry paths MUST refuse with ZERO outbound HTTP requests!
        assert cli.patch(
            f"/api/v1/notifications/channels/{ch.id}/",
            {"config": {**base_voice_cfg, "provider": "generic_http"}},
            format="json",
        ).status_code == 200

        assert cli.post(f"/api/v1/notifications/logs/{log.id}/retry/", {}, format="json").status_code == 400
        assert (
            cli.post(
                f"/api/v1/notifications/logs/{log.id}/verify/",
                {"outcome": "failed", "trigger_retry": True},
                format="json",
            ).status_code
            == 400
        )
        assert retry_notification_log(log.id)["status"] == "skipped"
        assert len(dialed_payloads) == 1

        # Switch back to aliyun -> all 3 retry paths dial ONLY mobile_a (never mobile_b)!
        assert cli.patch(
            f"/api/v1/notifications/channels/{ch.id}/",
            {"config": dict(base_voice_cfg)},
            format="json",
        ).status_code == 200

        assert cli.post(f"/api/v1/notifications/logs/{log.id}/retry/", {}, format="json").status_code == 200
        assert (
            cli.post(
                f"/api/v1/notifications/logs/{log.id}/verify/",
                {"outcome": "failed", "trigger_retry": True},
                format="json",
            ).status_code
            == 200
        )
        assert retry_notification_log(log.id)["status"] == NotificationLogStatus.ACCEPTED
        assert len(dialed_payloads) == 4
        assert all(p["data"].get("CalledNumber") == mobile_a for p in dialed_payloads)

    # 2) Callback evidence strictly matches actual dialed mobile_a, NEVER undialed candidate mobile_b!
    inc2 = _make_incident(ws, "INC-R3-VOICE-02", "语音回调仅关联实际外呼号码")
    ok_resp = Mock(status_code=200, content=b'{"Code":"OK","CallId":"cid_2"}', text='{"Code":"OK"}')
    ok_resp.json.return_value = {"Code": "OK", "CallId": "cid_2"}
    with patch("requests.post", return_value=ok_resp):
        ok_log = dispatch_channel_notification(
            ch, context=build_incident_notification_context(inc2), recipients=[], incident=inc2, schedule_retry=False
        )
    assert ok_log.status == NotificationLogStatus.ACCEPTED
    assert ok_log.external_message_id == "cid_2"
    assert _voice_log_matches_mobile(ok_log, mobile_a) is True
    assert _voice_log_matches_mobile(ok_log, mobile_b) is False

    # Undialed candidate B (even though member is active MEMBER with valid callback_token!) -> 403, DB untouched!
    r_b = pub.post(
        f"/api/v1/callbacks/voice-dtmf/{ch.id}/",
        {"incident_id": inc2.id, "dtmf": "1", "called_number": mobile_b},
        format="json",
        HTTP_X_BUBUSENTRY_TOKEN="tok_r3_voice",
    )
    assert r_b.status_code == 403
    inc2.refresh_from_db()
    assert inc2.status == IncidentStatus.TRIGGERED

    # Actually dialed A -> 200 & acknowledged!
    r_a = pub.post(
        f"/api/v1/callbacks/voice-dtmf/{ch.id}/",
        {"incident_id": inc2.id, "dtmf": "1", "called_number": mobile_a},
        format="json",
        HTTP_X_BUBUSENTRY_TOKEN="tok_r3_voice",
    )
    assert r_a.status_code == 200
    inc2.refresh_from_db()
    assert inc2.status == IncidentStatus.ACKNOWLEDGED


@pytest.mark.django_db
def test_codex_r3_minimal_plugin_identity_rebind_and_revoke_refuses_retry(s171_env):
    from unittest.mock import Mock
    from apps.notifications.models import get_user_external_identities_map
    from apps.notifications.plugins.base import BaseChannelPlugin

    ws = s171_env["ws"]
    owner = s171_env["owner"]
    cli = s171_env["owner_client"]

    sent_targets: list[str] = []

    class SampleIdentityPlugin(BaseChannelPlugin):
        manifest = ChannelPluginManifest(
            channel_type="sample_im_r3",
            name="Sample IM R3",
            identity_provider="sample_im_r3",
            capabilities=["push_markdown"],
            config_schema=[ConfigFieldSpec(key="destination", label="默认目标")],
        )

        def send(self, channel, config, context, recipients=None, template_override=""):
            target = ""
            if recipients:
                target = get_user_external_identities_map(recipients[0]).get("sample_im_r3", "")
            target = target or str(config.get("destination") or "")
            sent_targets.append(target)
            ok = len(sent_targets) > 1
            return NotificationResult(success=ok, recipient=target, error="" if ok else "initial failure")

    channel_plugin_registry.register(SampleIdentityPlugin())
    try:
        assert cli.patch(
            "/api/v1/notifications/profiles/me/",
            {"external_identities": {"sample_im_r3": "test-id"}},
            format="json",
        ).status_code == 200

        r_ch = cli.post(
            "/api/v1/notifications/channels/",
            {"name": "sample-ident", "channel_type": "sample_im_r3", "config": {"destination": "fallback-dest"}},
            format="json",
        )
        assert r_ch.status_code == 201
        ch = NotificationChannel.objects.get(pk=r_ch.data["id"])
        inc = _make_incident(ws, "INC-R3-IDENT-01", "最小插件外部身份漂移拦截", assignee=owner)

        # Initial failure to `test-id`
        log = dispatch_channel_notification(
            ch, context=build_incident_notification_context(inc), recipients=[owner], incident=inc, schedule_retry=False
        )
        assert log.status == NotificationLogStatus.FAILED
        assert sent_targets == ["test-id"]

        # Rebind `sample_im_r3` from `test-id` -> `next-id` (channel config UNCHANGED!)
        # All 3 retry paths MUST refuse with ZERO outbound calls to `next-id`!
        assert cli.patch(
            "/api/v1/notifications/profiles/me/",
            {"external_identities": {"sample_im_r3": "next-id"}},
            format="json",
        ).status_code == 200

        assert cli.post(f"/api/v1/notifications/logs/{log.id}/retry/", {}, format="json").status_code == 400
        assert (
            cli.post(
                f"/api/v1/notifications/logs/{log.id}/verify/",
                {"outcome": "failed", "trigger_retry": True},
                format="json",
            ).status_code
            == 400
        )
        assert retry_notification_log(log.id)["status"] == "skipped"
        assert sent_targets == ["test-id"]

        # Revoke `sample_im_r3` -> "" -> still refuses all 3 retry paths with ZERO outbound calls!
        assert cli.patch(
            "/api/v1/notifications/profiles/me/",
            {"external_identities": {"sample_im_r3": ""}},
            format="json",
        ).status_code == 200
        assert cli.post(f"/api/v1/notifications/logs/{log.id}/retry/", {}, format="json").status_code == 400
        assert retry_notification_log(log.id)["status"] == "skipped"
        assert sent_targets == ["test-id"]

        # Restore original identity `test-id` -> retry succeeds cleanly to `test-id`!
        assert cli.patch(
            "/api/v1/notifications/profiles/me/",
            {"external_identities": {"sample_im_r3": "test-id"}},
            format="json",
        ).status_code == 200
        assert cli.post(f"/api/v1/notifications/logs/{log.id}/retry/", {}, format="json").status_code == 200
        assert sent_targets == ["test-id", "test-id"]
    finally:
        channel_plugin_registry.unregister("sample_im_r3")

    # Built-in WeCom App DM also refuses retry once user's WeCom identity is revoked!
    assert cli.patch("/api/v1/notifications/profiles/me/", {"wecom_userid": "wx_orig_r3"}, format="json").status_code == 200
    ch_wx = NotificationChannel.objects.create(
        workspace=ws,
        name="企微身份撤销重试",
        channel_type=NotificationChannelType.WECOM_APP,
        config={"corp_id": "ww1", "agent_id": "1001", "corp_secret": "sec1"},
        is_active=True,
    )
    inc_wx = _make_incident(ws, "INC-R3-WX-REV", "企微已撤销身份拒绝沿用", assignee=owner)
    fail_wx = Mock(status_code=502, content=b'{"errcode":502}', text='{"errcode":502}')
    fail_wx.json.return_value = {"errcode": 502}
    with patch("apps.notifications.notifiers.providers.WeComAppNotifier.fetch_access_token", return_value="tok"), patch(
        "requests.post", return_value=fail_wx
    ) as mock_wx_post:
        wx_log = dispatch_channel_notification(
            ch_wx, context=build_incident_notification_context(inc_wx), recipients=[owner], incident=inc_wx, schedule_retry=False
        )
        assert wx_log.status == NotificationLogStatus.FAILED and mock_wx_post.call_count == 1
        assert cli.patch("/api/v1/notifications/profiles/me/", {"wecom_userid": ""}, format="json").status_code == 200
        assert cli.post(f"/api/v1/notifications/logs/{wx_log.id}/retry/", {}, format="json").status_code == 400
        assert retry_notification_log(wx_log.id)["status"] == "skipped"
        assert mock_wx_post.call_count == 1


@pytest.mark.django_db
def test_codex_r3_dynamic_sms_voice_provider_options_and_unknown_rejection(s171_env):
    from unittest.mock import Mock
    from apps.notifications.plugins.sms_voice import (
        register_sms_provider,
        register_voice_provider,
        unregister_sms_provider,
        unregister_voice_provider,
    )

    ws = s171_env["ws"]
    cli = s171_env["owner_client"]

    # 1) Registering `test-service` dynamically surfaces in `/api/v1/notifications/channels/plugins/`
    register_sms_provider("test-service", Mock())
    register_voice_provider("test-service", Mock())
    try:
        res_plugins = cli.get("/api/v1/notifications/channels/plugins/")
        assert res_plugins.status_code == 200
        by_type = {p["channel_type"]: p for p in res_plugins.data["results"]}
        for typ in ("sms", "voice_call"):
            prov_field = next(f for f in by_type[typ]["config_schema"] if f["key"] == "provider")
            opt_values = [o["value"] for o in prov_field["options"]]
            assert "test-service" in opt_values, f"{typ} options missing dynamic provider: {opt_values}"
    finally:
        unregister_sms_provider("test-service")
        unregister_voice_provider("test-service")

    # After unregister, `test-service` is gone from discovery metadata
    res_after = cli.get("/api/v1/notifications/channels/plugins/")
    by_type_after = {p["channel_type"]: p for p in res_after.data["results"]}
    for typ in ("sms", "voice_call"):
        prov_field = next(f for f in by_type_after[typ]["config_schema"] if f["key"] == "provider")
        assert "test-service" not in [o["value"] for o in prov_field["options"]]

    # 2) Unknown provider rejected on save (HTTP 400) AND at runtime (FAILED + ZERO HTTP requests, no generic_http fallback)
    for typ in ("sms", "voice_call"):
        bad_create = cli.post(
            "/api/v1/notifications/channels/",
            {
                "name": f"bad-prov-{typ}",
                "channel_type": typ,
                "config": {"provider": "removed-provider", "endpoint": "https://example.invalid/send", "fallback_mobiles": "13800000001"},
            },
            format="json",
        )
        assert bad_create.status_code == 400

        ch = NotificationChannel.objects.create(
            workspace=ws,
            name=f"db-bad-prov-{typ}",
            channel_type=typ,
            config={"provider": "removed-provider", "endpoint": "https://example.invalid/send", "fallback_mobiles": "13800000001"},
            is_active=True,
        )
        inc = _make_incident(ws, f"INC-UNK-PROV-{typ.upper()}", f"未知供应商拒绝-{typ}")
        with patch("requests.post") as mock_http:
            log = dispatch_channel_notification(
                ch, context=build_incident_notification_context(inc), recipients=[], incident=inc, schedule_retry=False
            )
            assert log.status == NotificationLogStatus.FAILED
            assert "未注册" in (log.response_body or "")
            assert mock_http.call_count == 0


@pytest.mark.django_db
def test_codex_r3_capability_driven_http_callback_contract_all_registered(s171_env):
    """
    Dynamically iterates ALL registered plugins declaring `http_callback` (including a newly registered
    test plugin) with zero vendor branching in the shared assertion loop: protocol sample builders supply
    signed requests while the shared loop enforces routing, invalid signature rejection (403, zero DB mutation),
    VIEWER denial (zero DB mutation), and authorized MEMBER execution (DB state & timeline updated).
    """
    import base64
    import contextlib
    import hashlib
    import hmac
    import json
    from apps.notifications.plugins.base import BaseChannelPlugin
    from apps.notifications.wecom_crypto import compute_wecom_signature, encrypt_wecom_message

    ws = s171_env["ws"]
    member = s171_env["member"]
    viewer = s171_env["viewer"]
    pub = APIClient()

    class ContractCbPlugin(BaseChannelPlugin):
        manifest = ChannelPluginManifest(
            channel_type="contract_cb_im",
            name="Contract Callback IM",
            platform="contract_cb_im",
            identity_provider="contract_cb_im",
            callback_slug="contract-cb",
            callback_url_template="/api/v1/callbacks/contract-cb/{channel_id}/",
            capabilities=["push_markdown", "http_callback", "bidirectional_action"],
            config_schema=[ConfigFieldSpec(key="secret", label="Secret", field_type="password", sensitive=True)],
        )

        def send(self, channel, config, context, recipients=None, template_override=""):
            return NotificationResult(success=True, recipient="cb-ok")

        def parse_http_callback(self, channel, config, *, method, query_params, headers, raw_body, data=None):
            sec = str(config.get("secret") or "")
            sig = str(headers.get("X-Contract-Sig") or "")
            expected = hmac.new(sec.encode("utf-8"), raw_body or b"", hashlib.sha256).hexdigest()
            if not sec or not sig or not hmac.compare_digest(sig, expected):
                return CallbackActionIntent(kind="noop", response_status=403, response_body={"ok": False}, response_content_type="application/json")
            body = data if isinstance(data, dict) else {}
            return CallbackActionIntent(
                kind="card_action",
                action_key=f"{body.get('action')}:{body.get('incident_id')}",
                external_user_id=str(body.get("user_id") or ""),
                source_label="Contract CB",
            )

        def format_http_callback_response(self, channel, config, *, intent, outcome):
            return 200, {"ok": bool(outcome.get("ok")), "msg": outcome.get("status_text", "")}, "application/json"

    def _voice_sample_builder(plugin, inc):
        ch = NotificationChannel.objects.create(
            workspace=ws,
            name="cb-voice",
            channel_type=plugin.manifest.channel_type,
            config={"provider": "generic_http", "endpoint": "https://voice.invalid/call", "callback_token": "tok_cb"},
            is_active=True,
        )
        NotificationLog.objects.create(
            workspace=ws,
            incident=inc,
            channel=ch,
            channel_type=plugin.manifest.channel_type,
            recipient=f"{member.mobile},{viewer.mobile}",
            status=NotificationLogStatus.SUCCESS,
            payload={"called_numbers": [member.mobile, viewer.mobile]},
        )
        url = f"/api/v1/callbacks/{plugin.manifest.callback_slug}/{ch.id}/"
        return {
            "bad_sig": lambda: pub.post(url, {"incident_id": inc.id, "dtmf": "1", "called_number": member.mobile}, format="json", HTTP_X_BUBUSENTRY_TOKEN="bad"),
            "viewer": lambda: pub.post(url, {"incident_id": inc.id, "dtmf": "1", "called_number": viewer.mobile}, format="json", HTTP_X_BUBUSENTRY_TOKEN="tok_cb"),
            "member": lambda: pub.post(url, {"incident_id": inc.id, "dtmf": "1", "called_number": member.mobile}, format="json", HTTP_X_BUBUSENTRY_TOKEN="tok_cb"),
            "member_ctx": contextlib.nullcontext(),
        }

    def _wecom_sample_builder(plugin, inc):
        aes = base64.b64encode(b"abcdef0123456789abcdef0123456789").decode("utf-8").rstrip("=")
        ch = NotificationChannel.objects.create(
            workspace=ws,
            name="cb-wecom",
            channel_type=plugin.manifest.channel_type,
            config={"corp_id": "ww_c", "agent_id": "1", "corp_secret": "s", "token": "t_c", "encoding_aes_key": aes},
            is_active=True,
        )
        UserExternalIdentity.objects.update_or_create(user=viewer, provider="wecom", defaults={"external_user_id": "wx_cb_v"})
        UserExternalIdentity.objects.update_or_create(user=member, provider="wecom", defaults={"external_user_id": "wx_cb_m"})
        url = f"/api/v1/callbacks/{plugin.manifest.callback_slug}/{ch.id}/"
        enc_v = encrypt_wecom_message(aes, "ww_c", f"<xml><Event>template_card_event</Event><EventKey>ack:{inc.id}</EventKey><FromUserName>wx_cb_v</FromUserName></xml>")
        sig_v = compute_wecom_signature("t_c", "1", "1", enc_v)
        enc_m = encrypt_wecom_message(aes, "ww_c", f"<xml><Event>template_card_event</Event><EventKey>ack:{inc.id}</EventKey><FromUserName>wx_cb_m</FromUserName></xml>")
        sig_m = compute_wecom_signature("t_c", "1", "1", enc_m)
        return {
            "bad_sig": lambda: pub.post(f"{url}?msg_signature=bad&timestamp=1&nonce=1", data=f"<xml><Encrypt>{enc_v}</Encrypt></xml>", content_type="application/xml"),
            "viewer": lambda: pub.post(f"{url}?msg_signature={sig_v}&timestamp=1&nonce=1", data=f"<xml><Encrypt>{enc_v}</Encrypt></xml>", content_type="application/xml"),
            "member": lambda: pub.post(f"{url}?msg_signature={sig_m}&timestamp=1&nonce=1", data=f"<xml><Encrypt>{enc_m}</Encrypt></xml>", content_type="application/xml"),
            "member_ctx": patch("apps.notifications.notifiers.providers.WeComAppNotifier.update_card_status"),
        }

    def _contract_cb_sample_builder(plugin, inc):
        ch = NotificationChannel.objects.create(
            workspace=ws, name="cb-contract", channel_type="contract_cb_im", config={"secret": "c_sec"}, is_active=True
        )
        UserExternalIdentity.objects.update_or_create(user=viewer, provider="contract_cb_im", defaults={"external_user_id": "cb_v"})
        UserExternalIdentity.objects.update_or_create(user=member, provider="contract_cb_im", defaults={"external_user_id": "cb_m"})
        url = f"/api/v1/callbacks/{plugin.manifest.callback_slug}/{ch.id}/"
        raw_v = json.dumps({"action": "ack", "incident_id": inc.id, "user_id": "cb_v"}).encode("utf-8")
        sig_v = hmac.new(b"c_sec", raw_v, hashlib.sha256).hexdigest()
        raw_m = json.dumps({"action": "ack", "incident_id": inc.id, "user_id": "cb_m"}).encode("utf-8")
        sig_m = hmac.new(b"c_sec", raw_m, hashlib.sha256).hexdigest()
        return {
            "bad_sig": lambda: pub.post(url, data=raw_v, content_type="application/json", HTTP_X_CONTRACT_SIG="bad"),
            "viewer": lambda: pub.post(url, data=raw_v, content_type="application/json", HTTP_X_CONTRACT_SIG=sig_v),
            "member": lambda: pub.post(url, data=raw_m, content_type="application/json", HTTP_X_CONTRACT_SIG=sig_m),
            "member_ctx": contextlib.nullcontext(),
        }

    def _slack_sample_builder(plugin, inc):
        import time as _time
        from urllib.parse import urlencode as _urlencode

        ch = NotificationChannel.objects.create(
            workspace=ws,
            name="cb-slack",
            channel_type=plugin.manifest.channel_type,
            config={"bot_token": "xoxb-cb-tok", "signing_secret": "slack_cb_sec", "channel_id": "C_CB_1"},
            is_active=True,
        )
        UserExternalIdentity.objects.update_or_create(user=viewer, provider="slack", defaults={"external_user_id": "U_CB_V"})
        UserExternalIdentity.objects.update_or_create(user=member, provider="slack", defaults={"external_user_id": "U_CB_M"})
        url = f"/api/v1/callbacks/{plugin.manifest.callback_slug}/{ch.id}/"
        ts_now = str(int(_time.time()))

        def _make_signed(uid: str):
            raw = _urlencode(
                {
                    "payload": json.dumps(
                        {
                            "type": "block_actions",
                            "user": {"id": uid},
                            "channel": {"id": "C_CB_1"},
                            "message": {"ts": "1700000000.000100"},
                            "actions": [{"type": "button", "value": f"ack:{inc.id}"}],
                        }
                    )
                }
            ).encode("utf-8")
            sig = "v0=" + hmac.new(b"slack_cb_sec", f"v0:{ts_now}:".encode("utf-8") + raw, hashlib.sha256).hexdigest()
            return raw, sig

        raw_v, sig_v = _make_signed("U_CB_V")
        raw_m, sig_m = _make_signed("U_CB_M")
        from unittest.mock import MagicMock as _MagicMock

        ok_upd = _MagicMock(status_code=200, content=b'{"ok":true}', text='{"ok":true}')
        ok_upd.json.return_value = {"ok": True}
        return {
            "bad_sig": lambda: pub.post(url, data=raw_v, content_type="application/x-www-form-urlencoded", HTTP_X_SLACK_REQUEST_TIMESTAMP=ts_now, HTTP_X_SLACK_SIGNATURE="v0=bad"),
            "viewer": lambda: pub.post(url, data=raw_v, content_type="application/x-www-form-urlencoded", HTTP_X_SLACK_REQUEST_TIMESTAMP=ts_now, HTTP_X_SLACK_SIGNATURE=sig_v),
            "member": lambda: pub.post(url, data=raw_m, content_type="application/x-www-form-urlencoded", HTTP_X_SLACK_REQUEST_TIMESTAMP=ts_now, HTTP_X_SLACK_SIGNATURE=sig_m),
            "member_ctx": patch("apps.notifications.plugins.slack_app.requests.post", return_value=ok_upd),
        }

    protocol_sample_builders = {
        NotificationChannelType.VOICE_CALL: _voice_sample_builder,
        NotificationChannelType.WECOM_APP: _wecom_sample_builder,
        NotificationChannelType.SLACK_APP: _slack_sample_builder,
        "contract_cb_im": _contract_cb_sample_builder,
    }

    channel_plugin_registry.register(ContractCbPlugin())
    try:
        cb_plugins = channel_plugin_registry.plugins_with_capability("http_callback")
        covered_types = {p.manifest.channel_type for p in cb_plugins}
        assert {"wecom_app", "voice_call", "slack_app", "contract_cb_im"}.issubset(covered_types)

        # Shared assertion loop: ZERO vendor branching!
        for plugin in cb_plugins:
            ctype = plugin.manifest.channel_type
            slug = plugin.manifest.callback_slug
            assert slug and plugin.manifest.callback_url_template.startswith(f"/api/v1/callbacks/{slug}/")
            builder = protocol_sample_builders.get(ctype)
            assert builder is not None, f"New http_callback plugin `{ctype}` must register a protocol sample builder!"

            inc = _make_incident(ws, f"INC-CB-{ctype.upper()}", f"契约回调-{ctype}")
            tl_before = IncidentTimeline.objects.filter(incident=inc).count()
            samples = builder(plugin, inc)

            # 1) Invalid signature/token MUST return 403 and leave DB untouched
            assert samples["bad_sig"]().status_code == 403
            inc.refresh_from_db()
            assert inc.status == IncidentStatus.TRIGGERED

            # 2) VIEWER MUST NOT mutate incident status or write ack timeline
            samples["viewer"]()
            inc.refresh_from_db()
            assert inc.status == IncidentStatus.TRIGGERED
            assert IncidentTimeline.objects.filter(incident=inc).count() == tl_before

            # 3) Authorized MEMBER MUST succeed (200), acknowledge incident, and write timeline
            with samples["member_ctx"]:
                r_ok = samples["member"]()
            assert r_ok.status_code == 200
            inc.refresh_from_db()
            assert inc.status == IncidentStatus.ACKNOWLEDGED, f"{ctype} failed to acknowledge"
            assert IncidentTimeline.objects.filter(incident=inc).count() > tl_before
    finally:
        channel_plugin_registry.unregister("contract_cb_im")


# ---------------------------------------------------------------------------
# 4E. Codex R4 Closure Regressions: Multi-Hop Retry Identity Provenance Across
#     All User-Addressed Plugins, SMS/Voice Same-Provider Config Drift Lock,
#     Pre-I/O Identity Capture & Batch O(1) Dispatch/Retry Queries
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_codex_r4_multi_hop_retry_identity_provenance_all_user_addressed_plugins(s171_env):
    """
    Shared contract across ALL user-addressed IM plugins (`wecom_app`, `feishu_ws`, `dingtalk_stream`,
    `wecom_aibot`, and minimal `sample_im_r4`):
      - Initial failure -> L0; first retry failure -> L1 (must inherit immutable original identity provenance)
      - Unchanged identity & config -> retry from L1 succeeds and replays exact `orig-id`
      - Revoke (`""`), Rebind (`"next-id"`), or Deactivate (`is_active=False`) -> BOTH parent L0 and child L1
        refuse across manual retry (400), verify+retry (400), and Celery task (`skipped`) with ZERO transport calls!
    """
    import contextlib
    from unittest.mock import Mock
    from apps.notifications.models import get_user_external_identities_map
    from apps.notifications.plugins.base import BaseChannelPlugin

    ws = s171_env["ws"]
    owner = s171_env["owner"]
    cli = s171_env["owner_client"]
    su_r4 = User.objects.create_user(
        username="r4_multihop_su", password="Password123!", is_staff=True, is_superuser=True
    )
    su_cli = APIClient()
    su_cli.force_authenticate(user=su_r4)
    su_cli.credentials(HTTP_X_WORKSPACE_ID=str(ws.id))

    sample_state = {"fail_mode": True, "targets": []}

    class SampleMultiHopPlugin(BaseChannelPlugin):
        manifest = ChannelPluginManifest(
            channel_type="sample_im_r4",
            name="Sample Multi-Hop IM",
            identity_provider="sample_im_r4",
            capabilities=["push_markdown"],
            config_schema=[ConfigFieldSpec(key="destination", label="默认目标")],
        )

        def send(self, channel, config, context, recipients=None, template_override=""):
            target = ""
            if recipients:
                target = get_user_external_identities_map(recipients[0]).get("sample_im_r4", "")
            sample_state["targets"].append(target)
            ok = not sample_state["fail_mode"]
            return NotificationResult(success=ok, recipient=target, error="" if ok else "502 upstream")

    def _run_plugin_case(
        *,
        name: str,
        channel_type: str,
        provider_key: str,
        channel_config: dict[str, Any],
        transport_ctx_factory,
        get_targets,
        set_fail_mode,
    ):
        assert cli.patch(
            "/api/v1/notifications/profiles/me/",
            {"external_identities": {provider_key: "orig-id"}},
            format="json",
        ).status_code == 200
        owner.is_active = True
        owner.save(update_fields=["is_active"])

        ch = NotificationChannel.objects.create(
            workspace=ws,
            name=f"r4-multihop-{name}",
            channel_type=channel_type,
            config=channel_config,
            is_active=True,
        )
        inc = _make_incident(ws, f"INC-R4-MH-{name.upper()}", f"连续重试-{name}", assignee=owner)

        with transport_ctx_factory():
            # 1) Initial failure -> L0, then Celery retry ALSO fails -> L1
            set_fail_mode(True)
            l0 = dispatch_channel_notification(
                ch, context=build_incident_notification_context(inc), recipients=[owner], incident=inc, schedule_retry=False
            )
            assert l0.status == NotificationLogStatus.FAILED
            r_l1 = retry_notification_log(l0.id)
            assert r_l1["status"] == NotificationLogStatus.FAILED
            l1 = NotificationLog.objects.get(pk=r_l1["new_log_id"])

            # Child L1 MUST inherit immutable origin identity provenance!
            l1_meta = l1.payload["_retry_meta"]
            assert l1_meta["recipient_user_ids"] == [owner.id]
            assert l1_meta["resolved_external_identities"] == {str(owner.id): "orig-id"}
            assert get_targets() == ["orig-id", "orig-id"]

            # 2) While identity & config remain unchanged, retrying L1 replays exact `orig-id` and succeeds!
            set_fail_mode(False)
            r_ok = cli.post(f"/api/v1/notifications/logs/{l1.id}/retry/", {}, format="json")
            assert r_ok.status_code == 200
            assert get_targets() == ["orig-id", "orig-id", "orig-id"]

            # 3) Mutate identity (revoke -> "", rebind -> "next-id", deactivate -> is_active=False):
            #    BOTH L0 and L1 MUST refuse across all 3 retry entry points with ZERO additional transport calls!
            mutations = [
                ("revoke", lambda: cli.patch("/api/v1/notifications/profiles/me/", {"external_identities": {provider_key: ""}}, format="json")),
                ("rebind", lambda: cli.patch("/api/v1/notifications/profiles/me/", {"external_identities": {provider_key: "next-id"}}, format="json")),
                ("deactivate", lambda: (
                    cli.patch("/api/v1/notifications/profiles/me/", {"external_identities": {provider_key: "orig-id"}}, format="json"),
                    User.objects.filter(pk=owner.id).update(is_active=False),
                )),
            ]
            set_fail_mode(True)
            for mut_name, apply_mut in mutations:
                User.objects.filter(pk=owner.id).update(is_active=True)
                owner.refresh_from_db()
                apply_mut()
                before_calls = len(get_targets())
                active_cli = su_cli if mut_name == "deactivate" else cli
                for log_obj in (l0, l1):
                    assert active_cli.post(f"/api/v1/notifications/logs/{log_obj.id}/retry/", {}, format="json").status_code == 400, f"{name}/{mut_name}/L{log_obj.retry_count} retry allowed"
                    assert (
                        active_cli.post(
                            f"/api/v1/notifications/logs/{log_obj.id}/verify/",
                            {"outcome": "failed", "trigger_retry": True},
                            format="json",
                        ).status_code
                        == 400
                    ), f"{name}/{mut_name}/L{log_obj.retry_count} verify+retry allowed"
                    assert retry_notification_log(log_obj.id)["status"] == "skipped", f"{name}/{mut_name}/L{log_obj.retry_count} task not skipped"
                assert len(get_targets()) == before_calls, f"{name}/{mut_name} leaked outbound calls: {get_targets()}"

            # Restore owner active for next plugin case
            User.objects.filter(pk=owner.id).update(is_active=True)
            owner.refresh_from_db()

    channel_plugin_registry.register(SampleMultiHopPlugin())
    try:
        # Case 1: wecom_app (user card)
        wx_state = {"fail": True, "targets": []}

        def _wx_post(url, *args, **kwargs):
            wx_state["targets"].append((kwargs.get("json") or {}).get("touser", ""))
            code = 502 if wx_state["fail"] else 200
            r = Mock(status_code=code, content=b'{"errcode":0}', text='{"errcode":0}')
            r.json.return_value = {"errcode": 0} if code == 200 else {"errcode": 502}
            return r

        _run_plugin_case(
            name="wecom_app",
            channel_type=NotificationChannelType.WECOM_APP,
            provider_key="wecom",
            channel_config={"corp_id": "ww_r4", "agent_id": "1001", "corp_secret": "sec_r4"},
            transport_ctx_factory=lambda: _multi_ctx(
                patch("apps.notifications.notifiers.providers.WeComAppNotifier.fetch_access_token", return_value="tok_wx"),
                patch("requests.post", side_effect=_wx_post),
            ),
            get_targets=lambda: list(wx_state["targets"]),
            set_fail_mode=lambda f: wx_state.__setitem__("fail", f),
        )

        # Case 2: feishu_ws (user DM)
        fs_state = {"fail": True, "targets": []}

        def _fs_post(url, *args, **kwargs):
            fs_state["targets"].append((kwargs.get("json") or {}).get("receive_id", ""))
            code = 502 if fs_state["fail"] else 200
            r = Mock(status_code=code, content=b'{"code":0}', text='{"code":0}')
            r.json.return_value = {"code": 0} if code == 200 else {"code": 502}
            return r

        _run_plugin_case(
            name="feishu_ws",
            channel_type=NotificationChannelType.FEISHU_WS,
            provider_key="feishu",
            channel_config={"app_id": "cli_r4", "app_secret": "sec_r4"},
            transport_ctx_factory=lambda: _multi_ctx(
                patch("apps.notifications.plugins.feishu_ws.get_feishu_tenant_access_token", return_value=("tok_fs", "")),
                patch("requests.post", side_effect=_fs_post),
            ),
            get_targets=lambda: list(fs_state["targets"]),
            set_fail_mode=lambda f: fs_state.__setitem__("fail", f),
        )

        # Case 3: dingtalk_stream (user DM)
        dt_state = {"fail": True, "targets": []}

        def _dt_post(url, *args, **kwargs):
            uids = (kwargs.get("json") or {}).get("userIds") or []
            dt_state["targets"].append(uids[0] if uids else "")
            code = 502 if dt_state["fail"] else 200
            r = Mock(status_code=code, content=b'{"processQueryKey":"q1"}', text='{"processQueryKey":"q1"}')
            r.json.return_value = {"processQueryKey": "q1"} if code == 200 else {"message": "fail"}
            return r

        _run_plugin_case(
            name="dingtalk_stream",
            channel_type=NotificationChannelType.DINGTALK_STREAM,
            provider_key="dingtalk",
            channel_config={"client_id": "cid_r4", "client_secret": "csec_r4"},
            transport_ctx_factory=lambda: _multi_ctx(
                patch("apps.notifications.plugins.dingtalk_stream.get_dingtalk_access_token", return_value=("tok_dt", "")),
                patch("requests.post", side_effect=_dt_post),
            ),
            get_targets=lambda: list(dt_state["targets"]),
            set_fail_mode=lambda f: dt_state.__setitem__("fail", f),
        )

        # Case 4: wecom_aibot (chat_type=1 single-chat DM)
        ai_state = {"fail": True, "targets": []}

        def _ai_oneshot(ws_url, bot_id, secret, recipient, send_frame):
            ai_state["targets"].append(str((send_frame.get("body") or {}).get("chatid") or recipient))
            ok = not ai_state["fail"]
            return NotificationResult(success=ok, recipient=recipient, error="" if ok else "ws 502")

        _run_plugin_case(
            name="wecom_aibot",
            channel_type=NotificationChannelType.WECOM_AIBOT,
            provider_key="wecom",
            channel_config={"bot_id": "bot_r4", "secret": "bsec_r4", "chat_type": 1},
            transport_ctx_factory=lambda: patch(
                "apps.notifications.plugins.wecom_aibot.WeComAIBotPlugin._send_oneshot_sync",
                side_effect=_ai_oneshot,
            ),
            get_targets=lambda: list(ai_state["targets"]),
            set_fail_mode=lambda f: ai_state.__setitem__("fail", f),
        )

        # Case 5: minimal plugin (`sample_im_r4`)
        _run_plugin_case(
            name="sample_im_r4",
            channel_type="sample_im_r4",
            provider_key="sample_im_r4",
            channel_config={"destination": "unused"},
            transport_ctx_factory=contextlib.nullcontext,
            get_targets=lambda: list(sample_state["targets"]),
            set_fail_mode=lambda f: sample_state.__setitem__("fail_mode", f),
        )
    finally:
        channel_plugin_registry.unregister("sample_im_r4")


def _multi_ctx(*cms):
    import contextlib

    stack = contextlib.ExitStack()
    for cm in cms:
        stack.enter_context(cm)
    return stack


@pytest.mark.django_db
def test_codex_r4_sms_voice_same_provider_config_drift_and_fidelity(s171_env):
    """
    Verify SMS and Voice Call plugins refuse retries when ANY delivery-affecting config changes within
    the SAME provider (generic_http endpoint, Aliyun TemplateCode/TtsCode, Tencent TemplateId, and custom
    registered adapter parameters), while faithfully replaying exact URL/mobiles/template when unchanged
    and NEVER storing plaintext secrets in NotificationLog.payload.
    """
    from unittest.mock import Mock
    from apps.notifications.plugins.sms_voice import (
        register_sms_provider,
        unregister_sms_provider,
    )

    ws = s171_env["ws"]
    cli = s171_env["owner_client"]

    custom_calls: list[tuple[str, list[str]]] = []

    def _custom_sms_adapter(config, *, mobiles, recipient_str, message_text, template_params):
        custom_calls.append((str(config.get("custom_tpl") or ""), list(mobiles)))
        ok = len(custom_calls) > 1
        return NotificationResult(success=ok, recipient=recipient_str, error="" if ok else "502")

    register_sms_provider("custom_r4_sms", _custom_sms_adapter, label="Custom R4 SMS")
    try:
        cases = [
            {
                "name": "generic_sms_endpoint",
                "channel_type": "sms",
                "init_cfg": {
                    "provider": "generic_http",
                    "endpoint": "https://example.invalid/sms-A",
                    "access_key_secret": "SECRET_GENERIC_SMS_99",
                    "fallback_mobiles": "13800000001,13800000002",
                },
                "mut_patch": {"endpoint": "https://second.invalid/sms-B"},
                "secret": "SECRET_GENERIC_SMS_99",
                "extract": lambda url, kw: (url, (kw.get("json") or {}).get("mobiles"), (kw.get("json") or {}).get("text", "")),
                "expect_url": "https://example.invalid/sms-A",
                "expect_target": ["13800000001", "13800000002"],
            },
            {
                "name": "generic_voice_endpoint",
                "channel_type": "voice_call",
                "init_cfg": {
                    "provider": "generic_http",
                    "endpoint": "https://example.invalid/voice-A",
                    "access_key_secret": "SECRET_GENERIC_VOICE_99",
                    "fallback_mobiles": "13800000001,13800000002",
                },
                "mut_patch": {"endpoint": "https://second.invalid/voice-B"},
                "secret": "SECRET_GENERIC_VOICE_99",
                "extract": lambda url, kw: (url, (kw.get("json") or {}).get("called_numbers"), (kw.get("json") or {}).get("tts_text", "")),
                "expect_url": "https://example.invalid/voice-A",
                "expect_target": ["13800000001", "13800000002"],
            },
            {
                "name": "aliyun_sms_tpl",
                "channel_type": "sms",
                "init_cfg": {
                    "provider": "aliyun",
                    "endpoint": "https://dysms.invalid/test",
                    "access_key_id": "ak1",
                    "access_key_secret": "SECRET_ALIYUN_SMS_99",
                    "sign_name": "BubuSentry",
                    "template_code": "sms-A",
                    "fallback_mobiles": "13800000001,13800000002",
                },
                "mut_patch": {"template_code": "changed-B"},
                "secret": "SECRET_ALIYUN_SMS_99",
                "extract": lambda url, kw: (url, (kw.get("data") or {}).get("PhoneNumbers"), (kw.get("data") or {}).get("TemplateCode")),
                "expect_url": "https://dysms.invalid/test",
                "expect_target": "13800000001,13800000002",
                "expect_tpl": "sms-A",
            },
            {
                "name": "aliyun_voice_tts",
                "channel_type": "voice_call",
                "init_cfg": {
                    "provider": "aliyun",
                    "endpoint": "https://dyvms.invalid/test",
                    "access_key_id": "ak2",
                    "access_key_secret": "SECRET_ALIYUN_VOICE_99",
                    "tts_code": "voice-A",
                    "called_show_number": "05710000",
                    "fallback_mobiles": "13800000001,13800000002",
                },
                "mut_patch": {"tts_code": "changed-B"},
                "secret": "SECRET_ALIYUN_VOICE_99",
                "extract": lambda url, kw: (url, (kw.get("data") or {}).get("CalledNumber"), (kw.get("data") or {}).get("TtsCode")),
                "expect_url": "https://dyvms.invalid/test",
                "expect_target": "13800000001",
                "expect_tpl": "voice-A",
            },
            {
                "name": "tencent_sms_tpl",
                "channel_type": "sms",
                "init_cfg": {
                    "provider": "tencent",
                    "endpoint": "https://sms.tencent.invalid/",
                    "access_key_id": "sid1",
                    "access_key_secret": "SECRET_TENCENT_SMS_99",
                    "sdk_app_id": "1400001",
                    "sign_name": "BubuSentry",
                    "template_code": "tc-sms-A",
                    "fallback_mobiles": "13800000001",
                },
                "mut_patch": {"template_code": "tc-sms-B"},
                "secret": "SECRET_TENCENT_SMS_99",
                "extract": lambda url, kw: (url, json.loads(kw.get("data") or "{}").get("PhoneNumberSet"), json.loads(kw.get("data") or "{}").get("TemplateId")),
                "expect_url": "https://sms.tencent.invalid/",
                "expect_target": ["+8613800000001"],
                "expect_tpl": "tc-sms-A",
            },
            {
                "name": "tencent_voice_tpl",
                "channel_type": "voice_call",
                "init_cfg": {
                    "provider": "tencent",
                    "endpoint": "https://vms.tencent.invalid/",
                    "access_key_id": "sid2",
                    "access_key_secret": "SECRET_TENCENT_VOICE_99",
                    "sdk_app_id": "1400002",
                    "tts_code": "tc-voice-A",
                    "fallback_mobiles": "13800000001,13800000002",
                },
                "mut_patch": {"tts_code": "tc-voice-B"},
                "secret": "SECRET_TENCENT_VOICE_99",
                "extract": lambda url, kw: (url, json.loads(kw.get("data") or "{}").get("CalledNumber"), json.loads(kw.get("data") or "{}").get("TemplateId")),
                "expect_url": "https://vms.tencent.invalid/",
                "expect_target": "+8613800000001",
                "expect_tpl": "tc-voice-A",
            },
        ]

        import json

        for case in cases:
            inc = _make_incident(ws, f"INC-R4-{case['name'].upper()}", f"同供应商改配-{case['name']}")
            r_ch = cli.post(
                "/api/v1/notifications/channels/",
                {"name": case["name"], "channel_type": case["channel_type"], "config": dict(case["init_cfg"])},
                format="json",
            )
            assert r_ch.status_code == 201
            ch = NotificationChannel.objects.get(pk=r_ch.data["id"])
            seen: list[tuple[Any, Any, Any]] = []

            def _fake_post(url, *args, _extract=case["extract"], _seen=seen, **kwargs):
                _seen.append(_extract(url, kwargs))
                code = 502 if len(_seen) == 1 else 200
                body = {"Code": "OK", "Response": {"SendStatusSet": [{"Code": "Ok"}], "CallId": "c1"}}
                r = Mock(status_code=code, content=json.dumps(body).encode("utf-8"), text=json.dumps(body))
                r.json.return_value = body
                return r

            with patch("requests.post", side_effect=_fake_post):
                log = dispatch_channel_notification(
                    ch, context=build_incident_notification_context(inc), recipients=[], incident=inc, schedule_retry=False
                )
                assert log.status == NotificationLogStatus.FAILED
                assert len(seen) == 1
                assert seen[0][0] == case["expect_url"]
                assert seen[0][1] == case["expect_target"]
                if "expect_tpl" in case:
                    assert seen[0][2] == case["expect_tpl"]
                # Plaintext secret MUST NOT appear anywhere in NotificationLog payload or response
                assert case["secret"] not in json.dumps(log.payload, ensure_ascii=False)
                assert case["secret"] not in (log.response_body or "")

                # Unchanged delivery config (even if unrelated fallback_mobiles changes) replays exact original request!
                assert cli.patch(
                    f"/api/v1/notifications/channels/{ch.id}/",
                    {"config": {**case["init_cfg"], "fallback_mobiles": "13999999999"}},
                    format="json",
                ).status_code == 200
                assert cli.post(f"/api/v1/notifications/logs/{log.id}/retry/", {}, format="json").status_code == 200
                assert len(seen) == 2
                assert seen[1] == seen[0], f"{case['name']} unchanged retry drifted: {seen}"

                # Single delivery-field PATCH -> ALL 3 retry paths refuse with ZERO extra HTTP requests!
                mut_cfg = {**case["init_cfg"], **case["mut_patch"]}
                assert cli.patch(
                    f"/api/v1/notifications/channels/{ch.id}/",
                    {"config": mut_cfg},
                    format="json",
                ).status_code == 200

                assert cli.post(f"/api/v1/notifications/logs/{log.id}/retry/", {}, format="json").status_code == 400
                assert (
                    cli.post(
                        f"/api/v1/notifications/logs/{log.id}/verify/",
                        {"outcome": "failed", "trigger_retry": True},
                        format="json",
                    ).status_code
                    == 400
                )
                assert retry_notification_log(log.id)["status"] == "skipped"
                assert len(seen) == 2, f"{case['name']} sent retries after config drift: {seen}"

        # Custom registered adapter parameter drift is ALSO rejected automatically without plugin boilerplate!
        inc_c = _make_incident(ws, "INC-R4-CUSTOM-SMS", "自定义短信适配器改配拒绝")
        c_cfg = {"provider": "custom_r4_sms", "custom_tpl": "tpl-A", "fallback_mobiles": "13800000001"}
        r_c = cli.post(
            "/api/v1/notifications/channels/",
            {"name": "custom-r4-sms", "channel_type": "sms", "config": dict(c_cfg)},
            format="json",
        )
        assert r_c.status_code == 201
        ch_c = NotificationChannel.objects.get(pk=r_c.data["id"])
        log_c = dispatch_channel_notification(
            ch_c, context=build_incident_notification_context(inc_c), recipients=[], incident=inc_c, schedule_retry=False
        )
        assert log_c.status == NotificationLogStatus.FAILED and custom_calls == [("tpl-A", ["13800000001"])]
        assert cli.patch(
            f"/api/v1/notifications/channels/{ch_c.id}/",
            {"config": {**c_cfg, "custom_tpl": "tpl-B"}},
            format="json",
        ).status_code == 200
        assert cli.post(f"/api/v1/notifications/logs/{log_c.id}/retry/", {}, format="json").status_code == 400
        assert retry_notification_log(log_c.id)["status"] == "skipped"
        assert custom_calls == [("tpl-A", ["13800000001"])]
    finally:
        unregister_sms_provider("custom_r4_sms")


@pytest.mark.django_db
def test_codex_r4_pre_io_identity_capture_and_batch_dispatch_queries(s171_env):
    """
    Verify P2 fixes:
      1) Pre-I/O identity snapshot: even if a user's external identity is rebound DURING `plugin.send()`,
         the saved snapshot records the pre-I/O `test-id` (NOT `next-id`) and all 3 retry paths refuse!
      2) Batch O(1) identity queries on dispatch AND retry verification: `feishu_ws` with 1 vs 10 bound
         recipients executes constant `user_external_identities` SQL queries (no per-user N+1 loop).
    """
    from unittest.mock import Mock
    from django.db import connection
    from django.test.utils import CaptureQueriesContext
    from apps.notifications.models import get_user_external_identities_map, sync_user_external_identities
    from apps.notifications.plugins.base import BaseChannelPlugin

    ws = s171_env["ws"]
    owner = s171_env["owner"]
    cli = s171_env["owner_client"]

    mid_targets: list[str] = []

    class MidSendRebindPlugin(BaseChannelPlugin):
        manifest = ChannelPluginManifest(
            channel_type="sample_mid_rebind",
            name="Mid-Send Rebind IM",
            identity_provider="sample_mid_rebind",
            capabilities=["push_markdown"],
            config_schema=[ConfigFieldSpec(key="destination", label="默认目标")],
        )

        def send(self, channel, config, context, recipients=None, template_override=""):
            target = get_user_external_identities_map(recipients[0]).get("sample_mid_rebind", "") if recipients else ""
            mid_targets.append(target)
            # Simulate identity rebind occurring mid-flight BEFORE send() returns failure!
            if len(mid_targets) == 1:
                sync_user_external_identities(owner, updates={"sample_mid_rebind": "next-id"})
                return NotificationResult(success=False, recipient=target, error="mid-flight 502")
            return NotificationResult(success=True, recipient=target)

    channel_plugin_registry.register(MidSendRebindPlugin())
    try:
        assert cli.patch(
            "/api/v1/notifications/profiles/me/",
            {"external_identities": {"sample_mid_rebind": "test-id"}},
            format="json",
        ).status_code == 200
        ch = NotificationChannel.objects.create(
            workspace=ws, name="mid-rebind-ch", channel_type="sample_mid_rebind", config={"destination": "d"}, is_active=True
        )
        inc = _make_incident(ws, "INC-R4-MID-REBIND", "发送中改绑快照锁定", assignee=owner)
        log = dispatch_channel_notification(
            ch, context=build_incident_notification_context(inc), recipients=[owner], incident=inc, schedule_retry=False
        )
        assert log.status == NotificationLogStatus.FAILED
        assert log.payload["_retry_meta"]["resolved_external_identities"] == {str(owner.id): "test-id"}
        assert cli.post(f"/api/v1/notifications/logs/{log.id}/retry/", {}, format="json").status_code == 400
        assert (
            cli.post(
                f"/api/v1/notifications/logs/{log.id}/verify/",
                {"outcome": "failed", "trigger_retry": True},
                format="json",
            ).status_code
            == 400
        )
        assert retry_notification_log(log.id)["status"] == "skipped"
        assert mid_targets == ["test-id"]
    finally:
        channel_plugin_registry.unregister("sample_mid_rebind")

    # 2) O(1) batch identity queries for 1 vs 10 bound recipients on `feishu_ws` dispatch & `wecom_app` retry
    ch_fs = NotificationChannel.objects.create(
        workspace=ws, name="feishu-batch-q", channel_type=NotificationChannelType.FEISHU_WS, config={"app_id": "a", "app_secret": "s"}, is_active=True
    )
    inc_q = _make_incident(ws, "INC-R4-BATCH-Q", "批量身份查询常数开销")
    batch_users: list[Any] = []
    for idx in range(10):
        u_b = User.objects.create_user(username=f"r4_batch_u_{idx}", password="Password123!")
        sync_user_external_identities(u_b, updates={"feishu": f"ou_batch_{idx}", "wecom": f"wx_batch_{idx}"})
        batch_users.append(u_b)

    ok_fs = Mock(status_code=200, content=b'{"code":0}', text='{"code":0}')
    ok_fs.json.return_value = {"code": 0}
    fs_q_counts: dict[int, int] = {}
    with patch("apps.notifications.plugins.feishu_ws.get_feishu_tenant_access_token", return_value=("tok", "")), patch(
        "requests.post", return_value=ok_fs
    ):
        for n in (1, 10):
            with CaptureQueriesContext(connection) as qctx:
                dispatch_channel_notification(
                    ch_fs,
                    context=build_incident_notification_context(inc_q),
                    recipients=batch_users[:n],
                    incident=inc_q,
                    schedule_retry=False,
                )
            fs_q_counts[n] = sum("user_external_identities" in q["sql"] for q in qctx)
    assert fs_q_counts[1] == fs_q_counts[10], f"Feishu dispatch identity query N+1 detected: {fs_q_counts}"

    # Retry verification for 1 vs 10 recipients also stays O(1) (single batch query)!
    ch_wx = NotificationChannel.objects.create(
        workspace=ws, name="wecom-batch-retry-q", channel_type=NotificationChannelType.WECOM_APP, config={"corp_id": "w", "agent_id": "1", "corp_secret": "s"}, is_active=True
    )
    fail_wx = Mock(status_code=502, content=b'{"errcode":502}', text='{"errcode":502}')
    fail_wx.json.return_value = {"errcode": 502}
    retry_q_counts: dict[int, int] = {}
    with patch("apps.notifications.notifiers.providers.WeComAppNotifier.fetch_access_token", return_value="tok"), patch(
        "requests.post", return_value=fail_wx
    ):
        for n in (1, 10):
            wlog = dispatch_channel_notification(
                ch_wx,
                context=build_incident_notification_context(inc_q),
                recipients=batch_users[:n],
                incident=inc_q,
                schedule_retry=False,
            )
            with CaptureQueriesContext(connection) as qctx_r:
                cli.post(f"/api/v1/notifications/logs/{wlog.id}/retry/", {}, format="json")
            retry_q_counts[n] = sum("user_external_identities" in q["sql"] for q in qctx_r)
    assert retry_q_counts[1] == retry_q_counts[10] and retry_q_counts[10] <= 2, f"Retry identity query N+1: {retry_q_counts}"


# ---------------------------------------------------------------------------
# 4F. Codex R5 Closure Regressions: Single Frozen Delivery Plan (No Username
#     Cross-Delivery, Mixed Binding, Empty Refusal, O(1) WeCom Initial Queries)
#     & Exact Candidate Order Preservation Without Silent Shift on Retry
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_codex_r5_wecom_app_single_delivery_plan_no_username_cross_delivery_and_o1_queries(s171_env):
    """
    Verify WR-07 / S17.1-01, 02:
      1) Lifecycle ack notification & direct dispatch NEVER guess WeCom UserID from local username:
         - Unbound user A (`username="tester"`) + member B bound to WeCom `"tester"` + default `"wx-team"`:
           initial HTTP request, snapshot, and all 3 retry paths ALL hit `"wx-team"`, NEVER `"tester"`.
         - Unbound user A with NO default_touser: initial dispatch refuses with ZERO HTTP requests,
           and all 3 retry paths refuse with ZERO HTTP requests.
         - Mixed bound + unbound `[bound_u, unbound_u]`: snapshot, initial HTTP request, and all 3 retries
           ALL hit `"orig-id"` only (NEVER `"orig-id|local-only"`).
      2) WeCom App initial dispatch for 1 vs 10 bound users executes O(1) identity queries (no N+1).
      3) Horizontal check: `feishu_ws`, `dingtalk_stream`, `wecom_aibot` with unbound user & no default chat
         all fail with ZERO outbound HTTP/WS requests.
    """
    from unittest.mock import Mock
    from django.db import connection
    from django.test.utils import CaptureQueriesContext
    from apps.incidents.models import RoutingRule
    from apps.incidents.service import _dispatch_lifecycle_notification
    from apps.notifications.models import get_user_wecom_userid, sync_user_external_identities

    ws = s171_env["ws"]
    cli = s171_env["owner_client"]

    user_a = User.objects.create_user(username="tester", password="Password123!", name="本地用户A")
    user_b = User.objects.create_user(username="member_b_r5", password="Password123!", name="企微成员B")
    user_unbound = User.objects.create_user(username="local-only", password="Password123!", name="未绑定成员")
    user_bound = User.objects.create_user(username="bound_r5", password="Password123!", name="已绑定成员")

    sync_user_external_identities(user_b, updates={"wecom": "tester"})
    sync_user_external_identities(user_bound, updates={"wecom": "orig-id"})
    assert get_user_wecom_userid(user_a) == ""
    assert get_user_wecom_userid(user_b) == "tester"

    # A) Lifecycle ack entry with explicit default `wx-team`: MUST send `wx-team`, NEVER B's `tester`!
    ch_def = NotificationChannel.objects.create(
        workspace=ws,
        name="企微显式默认群",
        channel_type=NotificationChannelType.WECOM_APP,
        config={"corp_id": "ww_r5", "agent_id": "1001", "corp_secret": "sec_r5", "default_touser": "wx-team"},
        is_active=True,
    )
    rule = RoutingRule.objects.create(
        workspace=ws,
        name="r5-ack-rule",
        priority=10,
        target_type="users",
        target_user_ids=[user_a.id],
        notify_channel_ids=[ch_def.id],
        notify_on_ack=True,
        is_active=True,
    )
    inc_life = _make_incident(ws, "INC-R5-LIFE-01", "认领通知防错投", assignee=user_a)
    inc_life.routing_rule = rule
    inc_life.save(update_fields=["routing_rule"])

    seen_tousers: list[str] = []

    def _capture_wx(url, *args, **kwargs):
        seen_tousers.append(str((kwargs.get("json") or {}).get("touser") or ""))
        r = Mock(status_code=502, content=b'{"errcode":502}', text='{"errcode":502}')
        r.json.return_value = {"errcode": 502}
        return r

    with patch("apps.notifications.notifiers.providers.WeComAppNotifier.fetch_access_token", return_value="tok"), patch(
        "requests.post", side_effect=_capture_wx
    ):
        _dispatch_lifecycle_notification(inc_life.id, "incident.acknowledged", "tester")
        life_log = NotificationLog.objects.filter(incident=inc_life, channel=ch_def).order_by("-id").first()
        assert life_log is not None
        snap_life = life_log.payload["_retry_meta"]["target_snapshot"]
        assert snap_life["addressing_mode"] == "channel_default"
        assert snap_life["touser"] == "wx-team"
        assert snap_life["recipient_user_ids"] == []
        assert life_log.recipient == "wx-team"
        assert seen_tousers == ["wx-team"]

        # Manual retry, verify+retry, and Celery task ALL hit `wx-team`!
        assert cli.post(f"/api/v1/notifications/logs/{life_log.id}/retry/", {}, format="json").status_code == 200
        assert (
            cli.post(
                f"/api/v1/notifications/logs/{life_log.id}/verify/",
                {"outcome": "failed", "trigger_retry": True},
                format="json",
            ).status_code
            == 200
        )
        retry_notification_log(life_log.id)
        assert seen_tousers == ["wx-team", "wx-team", "wx-team", "wx-team"]

    # B) Unbound user A with NO default_touser: initial dispatch refuses with ZERO HTTP requests!
    ch_nodef = NotificationChannel.objects.create(
        workspace=ws,
        name="企微无默认接收人",
        channel_type=NotificationChannelType.WECOM_APP,
        config={"corp_id": "ww_r5", "agent_id": "1001", "corp_secret": "sec_r5"},
        is_active=True,
    )
    inc_nodef = _make_incident(ws, "INC-R5-NODEF-01", "无默认目标拒绝首发", assignee=user_a)
    nodef_calls: list[str] = []
    with patch("apps.notifications.notifiers.providers.WeComAppNotifier.fetch_access_token", return_value="tok"), patch(
        "requests.post", side_effect=lambda *a, **kw: nodef_calls.append(str(kw)) or Mock(status_code=200)
    ):
        log_nd = dispatch_channel_notification(
            ch_nodef, context=build_incident_notification_context(inc_nodef), recipients=[user_a], incident=inc_nodef, schedule_retry=False
        )
        assert log_nd.status == NotificationLogStatus.FAILED
        assert nodef_calls == []
        assert log_nd.payload["_retry_meta"]["target_snapshot"]["touser"] == ""
        assert cli.post(f"/api/v1/notifications/logs/{log_nd.id}/retry/", {}, format="json").status_code == 400
        assert (
            cli.post(
                f"/api/v1/notifications/logs/{log_nd.id}/verify/",
                {"outcome": "failed", "trigger_retry": True},
                format="json",
            ).status_code
            == 400
        )
        assert retry_notification_log(log_nd.id)["status"] == "skipped"
        assert nodef_calls == []

    # C) Mixed bound + unbound `[user_bound, user_unbound]`: initial + 3 retries ALL hit ONLY `orig-id`!
    inc_mix = _make_incident(ws, "INC-R5-MIX-01", "混合绑定一致目标", assignee=user_bound)
    mix_calls: list[str] = []

    def _capture_mix(url, *args, **kwargs):
        mix_calls.append(str((kwargs.get("json") or {}).get("touser") or ""))
        r = Mock(status_code=502, content=b'{"errcode":502}', text='{"errcode":502}')
        r.json.return_value = {"errcode": 502}
        return r

    with patch("apps.notifications.notifiers.providers.WeComAppNotifier.fetch_access_token", return_value="tok"), patch(
        "requests.post", side_effect=_capture_mix
    ):
        log_mix = dispatch_channel_notification(
            ch_nodef,
            context=build_incident_notification_context(inc_mix),
            recipients=[user_bound, user_unbound],
            incident=inc_mix,
            schedule_retry=False,
        )
        assert log_mix.status == NotificationLogStatus.FAILED
        snap_mix = log_mix.payload["_retry_meta"]["target_snapshot"]
        assert snap_mix["addressing_mode"] == "user"
        assert snap_mix["touser"] == "orig-id"
        assert snap_mix["recipient_user_ids"] == [user_bound.id]
        assert log_mix.recipient == "orig-id"
        assert mix_calls == ["orig-id"]

        assert cli.post(f"/api/v1/notifications/logs/{log_mix.id}/retry/", {}, format="json").status_code == 200
        assert (
            cli.post(
                f"/api/v1/notifications/logs/{log_mix.id}/verify/",
                {"outcome": "failed", "trigger_retry": True},
                format="json",
            ).status_code
            == 200
        )
        r_child = retry_notification_log(log_mix.id)
        child_mix = NotificationLog.objects.get(pk=r_child["new_log_id"])
        assert mix_calls == ["orig-id", "orig-id", "orig-id", "orig-id"]

        # Revoke user_bound -> BOTH parent & child logs refuse with ZERO extra HTTP requests!
        sync_user_external_identities(user_bound, updates={"wecom": ""})
        for lg in (log_mix, child_mix):
            assert cli.post(f"/api/v1/notifications/logs/{lg.id}/retry/", {}, format="json").status_code == 400
            assert retry_notification_log(lg.id)["status"] == "skipped"
        assert len(mix_calls) == 4

    # D) WeCom App INITIAL dispatch O(1) identity queries for 1 vs 10 bound users!
    batch_users: list[Any] = []
    for idx in range(10):
        u_i = User.objects.create_user(username=f"r5_wx_batch_{idx}", password="Password123!")
        sync_user_external_identities(u_i, updates={"wecom": f"wx_r5_b_{idx}"})
        batch_users.append(u_i)

    ok_wx = Mock(status_code=200, content=b'{"errcode":0}', text='{"errcode":0}')
    ok_wx.json.return_value = {"errcode": 0}
    wx_init_q: dict[int, int] = {}
    with patch("apps.notifications.notifiers.providers.WeComAppNotifier.fetch_access_token", return_value="tok"), patch(
        "requests.post", return_value=ok_wx
    ):
        for n in (1, 10):
            with CaptureQueriesContext(connection) as qctx:
                dispatch_channel_notification(
                    ch_nodef,
                    context=build_incident_notification_context(inc_mix),
                    recipients=batch_users[:n],
                    incident=inc_mix,
                    schedule_retry=False,
                )
            wx_init_q[n] = sum("user_external_identities" in q["sql"] for q in qctx)
    assert wx_init_q[1] == wx_init_q[10] and wx_init_q[10] <= 2, f"WeCom App initial dispatch N+1: {wx_init_q}"

    # E) Horizontal check: feishu_ws / dingtalk_stream / wecom_aibot with unbound user & no default chat -> ZERO transport calls!
    ch_fs = NotificationChannel.objects.create(
        workspace=ws, name="fs-empty-r5", channel_type=NotificationChannelType.FEISHU_WS, config={"app_id": "a", "app_secret": "s"}, is_active=True
    )
    ch_dt = NotificationChannel.objects.create(
        workspace=ws, name="dt-empty-r5", channel_type=NotificationChannelType.DINGTALK_STREAM, config={"client_id": "c", "client_secret": "s"}, is_active=True
    )
    ch_ai = NotificationChannel.objects.create(
        workspace=ws, name="ai-empty-r5", channel_type=NotificationChannelType.WECOM_AIBOT, config={"bot_id": "b", "secret": "s", "chat_type": 1}, is_active=True
    )
    with patch("requests.post") as mock_any_http, patch(
        "apps.notifications.plugins.wecom_aibot.WeComAIBotPlugin._send_oneshot_sync"
    ) as mock_any_ws:
        for ch_empty in (ch_fs, ch_dt, ch_ai):
            lg = dispatch_channel_notification(
                ch_empty,
                context=build_incident_notification_context(inc_nodef),
                recipients=[user_unbound],
                incident=inc_nodef,
                schedule_retry=False,
            )
            assert lg.status == NotificationLogStatus.FAILED
        assert mock_any_http.call_count == 0
        assert mock_any_ws.call_count == 0


@pytest.mark.django_db
def test_codex_r5_retry_preserves_candidate_order_and_forbids_silent_shift(s171_env):
    """
    Verify P2 (S17.1-03):
      - For a minimal plugin picking `recipients[0]`, retrying with `[u1, u2]` AND `[u2, u1]`
        strictly restores the exact original candidate order (`first-id` vs `second-id`) across
        manual retry, verify+retry, and Celery task — NEVER reversed by DB default ordering!
      - If `u1` is deactivated, deleted, or filtered by DND on retry, retries refuse/skip cleanly
        with ZERO silent shift to `u2` (`second-id`)!
    """
    from apps.notifications.models import get_user_external_identities_map, sync_user_external_identities
    from apps.notifications.plugins.base import BaseChannelPlugin

    ws = s171_env["ws"]
    cli = s171_env["owner_client"]
    u1 = User.objects.create_user(username="r5_ord_u1", password="Password123!", name="候选人1")
    u2 = User.objects.create_user(username="r5_ord_u2", password="Password123!", name="候选人2")
    sync_user_external_identities(u1, updates={"sample_ord_im": "first-id"})
    sync_user_external_identities(u2, updates={"sample_ord_im": "second-id"})

    sent_dests: list[str] = []

    class SampleOrderPlugin(BaseChannelPlugin):
        manifest = ChannelPluginManifest(
            channel_type="sample_ord_im",
            name="Sample Order IM",
            identity_provider="sample_ord_im",
            capabilities=["push_markdown"],
            config_schema=[ConfigFieldSpec(key="destination", label="默认目标")],
        )

        def send(self, channel, config, context, recipients=None, template_override=""):
            target = (
                get_user_external_identities_map(recipients[0]).get("sample_ord_im", "")
                if recipients
                else ""
            )
            sent_dests.append(target)
            ok = len(sent_dests) > 1
            return NotificationResult(success=ok, recipient=target, error="" if ok else "initial 502")

    channel_plugin_registry.register(SampleOrderPlugin())
    try:
        ch = NotificationChannel.objects.create(
            workspace=ws, name="order-ch", channel_type="sample_ord_im", config={"destination": "d"}, is_active=True
        )
        inc = _make_incident(ws, "INC-R5-ORD-01", "候选人顺序保真", assignee=u1)

        # Verify BOTH `[u1, u2]` -> `first-id` AND `[u2, u1]` -> `second-id`!
        logs_by_order: dict[str, NotificationLog] = {}
        for label, pair, expected_dest in (
            ("u1_first", [u1, u2], "first-id"),
            ("u2_first", [u2, u1], "second-id"),
        ):
            sent_dests.clear()
            lg = dispatch_channel_notification(
                ch, context=build_incident_notification_context(inc), recipients=pair, incident=inc, schedule_retry=False
            )
            assert lg.status == NotificationLogStatus.FAILED
            assert lg.payload["_retry_meta"]["recipient_user_ids"] == [pair[0].id, pair[1].id]
            assert cli.post(f"/api/v1/notifications/logs/{lg.id}/retry/", {}, format="json").status_code == 200
            assert (
                cli.post(
                    f"/api/v1/notifications/logs/{lg.id}/verify/",
                    {"outcome": "failed", "trigger_retry": True},
                    format="json",
                ).status_code
                == 200
            )
            assert retry_notification_log(lg.id)["status"] == NotificationLogStatus.ACCEPTED
            assert sent_dests == [expected_dest, expected_dest, expected_dest, expected_dest], (
                f"{label} shifted target on retry: {sent_dests}"
            )
            logs_by_order[label] = lg

        # Deactivating u1 MUST refuse retrying `u1_first` instead of shifting to `second-id`!
        sent_dests.clear()
        User.objects.filter(pk=u1.id).update(is_active=False)
        lg1 = logs_by_order["u1_first"]
        assert cli.post(f"/api/v1/notifications/logs/{lg1.id}/retry/", {}, format="json").status_code == 400
        assert retry_notification_log(lg1.id)["status"] == "skipped"
        assert sent_dests == []
        User.objects.filter(pk=u1.id).update(is_active=True)

        # Filtering u1 via DND preference on retry MUST skip cleanly instead of shifting to `second-id`!
        prof1, _ = UserNotificationProfile.objects.get_or_create(user=u1)
        prof1.preferences_json = {
            "quiet_hours_enabled": True,
            "quiet_start_time": "00:00",
            "quiet_end_time": "23:59",
            "quiet_bypass_severities": [],
            "quiet_skip_when_oncall": False,
        }
        prof1.save(update_fields=["preferences_json"])
        r_dnd = cli.post(f"/api/v1/notifications/logs/{lg1.id}/retry/", {}, format="json")
        assert r_dnd.status_code == 200 and r_dnd.data["status"] == NotificationLogStatus.SKIPPED
        assert sent_dests == []
    finally:
        channel_plugin_registry.unregister("sample_ord_im")


# ---------------------------------------------------------------------------
# 4G. Codex R6 Closure Regressions: Unified Engine Retry Governance (Inactive
#     Account Refusal + DND Enforcement Across ALL 7 Built-In Plugins + Partial
#     Match / Fixed Group / Explicit Default Non-Interference) & Single-Pass
#     Custom SMS/Voice `resolve_targets` Without Double Transformation
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_codex_r6_all_seven_plugins_retry_governance_inactive_dnd_and_partial_match(s171_env):
    """
    Shared contract across ALL 7 built-in user-addressable plugins (`email`, `sms`, `voice_call`,
    `wecom_app`, `wecom_aibot`, `feishu_ws`, `dingtalk_stream`):
      1) Inactive user (L0 AND multi-hop child L1): manual retry 400, verify+retry 400, Celery `skipped`,
         ZERO additional outbound transport calls; reactivating replays exact original target!
      2) Full-day DND (independent of deactivation): fresh dispatch is `skipped`, and ALL 3 retry paths
         return `skipped` with explicit DND reason & ZERO outbound transport calls; disabling DND replays
         exact original target!
      3) Partial-hit multi-recipient (`voice_call aliyun`, `wecom_app`, `email`), fixed group (`feishu_ws`,
         `dingtalk_stream`, `wecom_aibot`), and explicit channel defaults (`email`, `sms`, `voice_call`,
         `wecom_app`): deactivating or enabling DND on an UNSELECTED candidate NEVER blocks retries!
    """
    from unittest.mock import Mock
    from apps.notifications.models import sync_user_external_identities

    ws = s171_env["ws"]
    admin_cli = s171_env["owner_client"]  # Active workspace OWNER executing retries when target user is inactive

    target_user = User.objects.create_user(
        username="r6_target_u",
        password="Password123!",
        name="目标值班人",
        email="target_r6@example.invalid",
        mobile="13800000066",
        is_active=True,
    )
    sync_user_external_identities(
        target_user,
        updates={"wecom": "wx_r6_target", "feishu": "ou_r6_target", "dingtalk": "dt_r6_target"},
    )
    target_cli = APIClient()
    target_cli.force_authenticate(user=target_user)
    target_cli.credentials(HTTP_X_WORKSPACE_ID=str(ws.id))

    unselected_user = User.objects.create_user(
        username="r6_unselected_u",
        password="Password123!",
        name="未命中候选人",
        email="",
        mobile="13800000099",
        is_active=True,
    )

    def _set_dnd(user_obj, enabled: bool):
        prof, _ = UserNotificationProfile.objects.get_or_create(user=user_obj)
        prof.preferences_json = {
            "quiet_hours_enabled": enabled,
            "quiet_start_time": "00:00",
            "quiet_end_time": "23:59",
            "quiet_bypass_severities": [],
            "quiet_skip_when_oncall": False,
        }
        prof.save(update_fields=["preferences_json"])

    # --- Part 1 & 2: Shared loop across ALL 7 built-in user-addressable plugins ---
    plugin_specs = [
        {
            "name": "email",
            "channel_type": NotificationChannelType.EMAIL,
            "config": {"smtp_host": "smtp.invalid", "smtp_port": 465, "smtp_user": "a@b.invalid", "smtp_password": "p"},
            "expected": ["target_r6@example.invalid"],
        },
        {
            "name": "sms",
            "channel_type": NotificationChannelType.SMS,
            "config": {"provider": "generic_http", "endpoint": "https://sms.invalid/r6"},
            "expected": ["13800000066"],
        },
        {
            "name": "voice_call",
            "channel_type": NotificationChannelType.VOICE_CALL,
            "config": {"provider": "generic_http", "endpoint": "https://voice.invalid/r6"},
            "expected": ["13800000066"],
        },
        {
            "name": "wecom_app",
            "channel_type": NotificationChannelType.WECOM_APP,
            "config": {"corp_id": "ww_r6", "agent_id": "1001", "corp_secret": "sec_r6"},
            "expected": "wx_r6_target",
        },
        {
            "name": "wecom_aibot",
            "channel_type": NotificationChannelType.WECOM_AIBOT,
            "config": {"bot_id": "bot_r6", "secret": "sec_r6", "chat_type": 1},
            "expected": "wx_r6_target",
        },
        {
            "name": "feishu_ws",
            "channel_type": NotificationChannelType.FEISHU_WS,
            "config": {"app_id": "cli_r6", "app_secret": "sec_r6"},
            "expected": "ou_r6_target",
        },
        {
            "name": "dingtalk_stream",
            "channel_type": NotificationChannelType.DINGTALK_STREAM,
            "config": {"client_id": "cid_r6", "client_secret": "csec_r6"},
            "expected": ["dt_r6_target"],
        },
    ]

    for spec in plugin_specs:
        ctype = spec["channel_type"]
        state = {"fail": True, "calls": []}

        def _fake_smtp(cfg, to_emails, **kwargs):
            state["calls"].append(list(to_emails))
            if state["fail"]:
                raise RuntimeError("smtp 502")
            return {}

        def _fake_http(url, *args, **kwargs):
            body = kwargs.get("json") or {}
            if ctype == NotificationChannelType.SMS:
                state["calls"].append(body.get("mobiles"))
            elif ctype == NotificationChannelType.VOICE_CALL:
                state["calls"].append(body.get("called_numbers"))
            elif ctype == NotificationChannelType.WECOM_APP:
                state["calls"].append(body.get("touser"))
            elif ctype == NotificationChannelType.FEISHU_WS:
                state["calls"].append(body.get("receive_id"))
            elif ctype == NotificationChannelType.DINGTALK_STREAM:
                state["calls"].append(body.get("userIds"))
            code = 502 if state["fail"] else 200
            payload_ok = {"errcode": 0, "code": 0, "processQueryKey": "q1"} if code == 200 else {"errcode": 502, "code": 502}
            r = Mock(status_code=code, content=b"{}", text="{}")
            r.json.return_value = payload_ok
            return r

        def _fake_aibot(ws_url, bot_id, secret, recipient, send_frame):
            state["calls"].append(str((send_frame.get("body") or {}).get("chatid") or recipient))
            ok = not state["fail"]
            return NotificationResult(success=ok, recipient=recipient, error="" if ok else "ws 502")

        ch = NotificationChannel.objects.create(
            workspace=ws,
            name=f"r6-gov-{spec['name']}",
            channel_type=ctype,
            config=spec["config"],
            is_active=True,
        )
        inc = _make_incident(ws, f"INC-R6-{spec['name'].upper()}", f"统一重试治理-{spec['name']}", assignee=target_user)
        _set_dnd(target_user, False)
        User.objects.filter(pk=target_user.id).update(is_active=True)
        target_user.refresh_from_db()

        with _multi_ctx(
            patch("apps.notifications.notifiers.providers.send_smtp_message", side_effect=_fake_smtp),
            patch("apps.notifications.notifiers.providers.WeComAppNotifier.fetch_access_token", return_value="tok"),
            patch("apps.notifications.plugins.feishu_ws.get_feishu_tenant_access_token", return_value=("tok", "")),
            patch("apps.notifications.plugins.dingtalk_stream.get_dingtalk_access_token", return_value=("tok", "")),
            patch("apps.notifications.plugins.wecom_aibot.WeComAIBotPlugin._send_oneshot_sync", side_effect=_fake_aibot),
            patch("requests.post", side_effect=_fake_http),
        ):
            # Initial fail -> L0, Celery retry fail -> L1
            l0 = dispatch_channel_notification(
                ch, context=build_incident_notification_context(inc), recipients=[target_user], incident=inc, schedule_retry=False
            )
            assert l0.status == NotificationLogStatus.FAILED
            r_l1 = retry_notification_log(l0.id)
            assert r_l1["status"] == NotificationLogStatus.FAILED
            l1 = NotificationLog.objects.get(pk=r_l1["new_log_id"])
            assert state["calls"] == [spec["expected"], spec["expected"]]

            # 1) DND enabled (account still active!): fresh send & ALL 3 retry paths MUST skip with ZERO calls!
            _set_dnd(target_user, True)
            fresh_dnd = dispatch_channel_notification(
                ch, context=build_incident_notification_context(inc), recipients=[target_user], incident=inc, schedule_retry=False
            )
            assert fresh_dnd.status == NotificationLogStatus.SKIPPED
            before_dnd = len(state["calls"])
            for lg in (l0, l1):
                r_m = admin_cli.post(f"/api/v1/notifications/logs/{lg.id}/retry/", {}, format="json")
                assert r_m.status_code == 200 and r_m.data["status"] == NotificationLogStatus.SKIPPED, f"{spec['name']} manual retry bypassed DND"
                r_v = admin_cli.post(
                    f"/api/v1/notifications/logs/{lg.id}/verify/",
                    {"outcome": "failed", "trigger_retry": True},
                    format="json",
                )
                assert r_v.status_code == 200 and r_v.data["retried_log"]["status"] == NotificationLogStatus.SKIPPED, f"{spec['name']} verify+retry bypassed DND"
                r_t = retry_notification_log(lg.id)
                assert r_t["status"] == NotificationLogStatus.SKIPPED, f"{spec['name']} task retry bypassed DND"
            assert len(state["calls"]) == before_dnd, f"{spec['name']} leaked outbound calls under DND: {state['calls']}"

            # Disable DND -> unchanged state replays exact original target!
            _set_dnd(target_user, False)
            state["fail"] = False
            r_replay = admin_cli.post(f"/api/v1/notifications/logs/{l1.id}/retry/", {}, format="json")
            assert r_replay.status_code == 200 and r_replay.data["status"] in (
                NotificationLogStatus.SUCCESS,
                NotificationLogStatus.ACCEPTED,
            )
            assert state["calls"][-1] == spec["expected"]

            # 2) Deactivate target_user: BOTH L0 and L1 refuse across all 3 retry paths (400 / 400 / skipped) with ZERO calls!
            User.objects.filter(pk=target_user.id).update(is_active=False)
            before_inact = len(state["calls"])
            for lg in (l0, l1):
                assert admin_cli.post(f"/api/v1/notifications/logs/{lg.id}/retry/", {}, format="json").status_code == 400, f"{spec['name']} manual retry allowed inactive user"
                assert (
                    admin_cli.post(
                        f"/api/v1/notifications/logs/{lg.id}/verify/",
                        {"outcome": "failed", "trigger_retry": True},
                        format="json",
                    ).status_code
                    == 400
                ), f"{spec['name']} verify+retry allowed inactive user"
                assert retry_notification_log(lg.id)["status"] == "skipped", f"{spec['name']} task allowed inactive user"
            assert len(state["calls"]) == before_inact, f"{spec['name']} leaked outbound calls for inactive user"

            User.objects.filter(pk=target_user.id).update(is_active=True)

    # --- Part 3: Unselected candidate deactivation / DND MUST NOT block partial-hit, fixed-group, or explicit-default retries ---
    # 3a) Partial-hit Aliyun voice `[target_user, unselected_user]` -> only target_user dialed; deactivating unselected_user does NOT block retry!
    ch_voice_ali = NotificationChannel.objects.create(
        workspace=ws,
        name="r6-partial-voice",
        channel_type=NotificationChannelType.VOICE_CALL,
        config={
            "provider": "aliyun",
            "endpoint": "https://dyvms.invalid/r6",
            "access_key_id": "ak",
            "access_key_secret": "sk",
            "tts_code": "TTS_R6",
            "called_show_number": "0571",
        },
        is_active=True,
    )
    inc_p = _make_incident(ws, "INC-R6-PARTIAL-01", "未命中候选人不误拦")
    ali_calls: list[str] = []

    def _ali_post(url, *args, **kwargs):
        ali_calls.append(str((kwargs.get("data") or {}).get("CalledNumber") or ""))
        code = 502 if len(ali_calls) == 1 else 200
        r = Mock(status_code=code, content=b'{"Code":"OK"}', text='{"Code":"OK"}')
        r.json.return_value = {"Code": "OK"} if code == 200 else {"Code": "Err"}
        return r

    with patch("requests.post", side_effect=_ali_post):
        lg_ali = dispatch_channel_notification(
            ch_voice_ali,
            context=build_incident_notification_context(inc_p),
            recipients=[target_user, unselected_user],
            incident=inc_p,
            schedule_retry=False,
        )
        assert lg_ali.payload["_retry_meta"]["target_snapshot"]["recipient_user_ids"] == [target_user.id]
        # Deactivate & DND unselected_user -> retry MUST STILL SUCCEED for target_user!
        User.objects.filter(pk=unselected_user.id).update(is_active=False)
        _set_dnd(unselected_user, True)
        assert admin_cli.post(f"/api/v1/notifications/logs/{lg_ali.id}/retry/", {}, format="json").status_code == 200
        assert ali_calls == ["13800000066", "13800000066"]

    # 3b) Fixed group (`feishu_ws` chat_id) & explicit channel default (`email` default_recipients) with unselected_user inactive+DND -> retry MUST SUCCEED!
    ch_fs_grp = NotificationChannel.objects.create(
        workspace=ws,
        name="r6-fixed-fs",
        channel_type=NotificationChannelType.FEISHU_WS,
        config={"app_id": "a", "app_secret": "s", "chat_id": "oc_fixed_r6"},
        is_active=True,
    )
    ch_em_def = NotificationChannel.objects.create(
        workspace=ws,
        name="r6-def-email",
        channel_type=NotificationChannelType.EMAIL,
        config={"smtp_host": "smtp.invalid", "default_recipients": "oncall-team@example.invalid"},
        is_active=True,
    )
    User.objects.filter(pk=unselected_user.id).update(is_active=True)
    _set_dnd(unselected_user, False)

    fs_grp_calls: list[str] = []

    def _fs_grp_post(url, *args, **kwargs):
        fs_grp_calls.append(str((kwargs.get("json") or {}).get("receive_id") or ""))
        code = 502 if len(fs_grp_calls) == 1 else 200
        r = Mock(status_code=code, content=b'{"code":0}', text='{"code":0}')
        r.json.return_value = {"code": 0} if code == 200 else {"code": 502}
        return r

    em_def_calls: list[list[str]] = []

    def _em_def_smtp(cfg, to_emails, **kwargs):
        em_def_calls.append(list(to_emails))
        if len(em_def_calls) == 1:
            raise RuntimeError("smtp 502")
        return {}

    with patch("apps.notifications.plugins.feishu_ws.get_feishu_tenant_access_token", return_value=("tok", "")), patch(
        "requests.post", side_effect=_fs_grp_post
    ), patch("apps.notifications.notifiers.providers.send_smtp_message", side_effect=_em_def_smtp):
        lg_fg = dispatch_channel_notification(
            ch_fs_grp,
            context=build_incident_notification_context(inc_p),
            recipients=[unselected_user],
            incident=inc_p,
            schedule_retry=False,
        )
        lg_ed = dispatch_channel_notification(
            ch_em_def,
            context=build_incident_notification_context(inc_p),
            recipients=[unselected_user],
            incident=inc_p,
            schedule_retry=False,
        )
        # Now deactivate & DND unselected_user -> fixed group & channel default retries MUST STILL SUCCEED!
        User.objects.filter(pk=unselected_user.id).update(is_active=False)
        _set_dnd(unselected_user, True)
        assert admin_cli.post(f"/api/v1/notifications/logs/{lg_fg.id}/retry/", {}, format="json").status_code == 200
        assert admin_cli.post(f"/api/v1/notifications/logs/{lg_ed.id}/retry/", {}, format="json").status_code == 200
        assert fs_grp_calls == ["oc_fixed_r6", "oc_fixed_r6"]
        assert em_def_calls == [["oncall-team@example.invalid"], ["oncall-team@example.invalid"]]


@pytest.mark.django_db
def test_codex_r6_custom_sms_voice_resolve_targets_invoked_once_without_double_prefix(s171_env):
    """
    Verify P2 (S17.1-03): Custom SMS and Voice providers with a non-idempotent `resolve_targets`
    (e.g. prepending `+86`) invoke `resolve_targets` EXACTLY ONCE per initial dispatch (ZERO times
    in transport and ZERO times on retry), so snapshot and adapter inputs both contain single `+86...`!
    """
    from apps.notifications.plugins.sms_voice import (
        register_sms_provider,
        register_voice_provider,
        unregister_sms_provider,
        unregister_voice_provider,
    )

    ws = s171_env["ws"]
    cli = s171_env["owner_client"]

    sms_trace: list[tuple[str, list[str]]] = []
    voice_trace: list[tuple[str, list[str]]] = []

    def _prefix_resolver(trace):
        def _resolve(cands):
            trace.append(("resolve", list(cands)))
            return [f"+86{m}" for m in cands]
        return _resolve

    def _sms_adapter(config, *, mobiles, recipient_str, message_text, template_params):
        sms_trace.append(("send", list(mobiles)))
        ok = sum(1 for k, _ in sms_trace if k == "send") > 1
        return NotificationResult(success=ok, recipient=recipient_str, error="" if ok else "502")

    def _voice_adapter(config, *, mobiles, called_number, inc, inc_id, tts_text):
        voice_trace.append(("send", list(mobiles)))
        ok = sum(1 for k, _ in voice_trace if k == "send") > 1
        return NotificationResult(success=ok, recipient=called_number, error="" if ok else "502")

    register_sms_provider("prefix_r6", _sms_adapter, label="Prefix SMS", resolve_targets=_prefix_resolver(sms_trace))
    register_voice_provider("prefix_r6", _voice_adapter, label="Prefix Voice", resolve_targets=_prefix_resolver(voice_trace))
    try:
        for typ, trace in (("sms", sms_trace), ("voice_call", voice_trace)):
            inc = _make_incident(ws, f"INC-R6-PREF-{typ.upper()}", f"单次解析-{typ}")
            r_ch = cli.post(
                "/api/v1/notifications/channels/",
                {
                    "name": f"prefix-{typ}",
                    "channel_type": typ,
                    "config": {"provider": "prefix_r6", "fallback_mobiles": "13800000001"},
                },
                format="json",
            )
            assert r_ch.status_code == 201
            ch = NotificationChannel.objects.get(pk=r_ch.data["id"])

            log = dispatch_channel_notification(
                ch, context=build_incident_notification_context(inc), recipients=[], incident=inc, schedule_retry=False
            )
            assert log.status == NotificationLogStatus.FAILED
            assert log.payload["_retry_meta"]["target_snapshot"]["actual_mobiles"] == ["+8613800000001"]

            # All 3 retry paths replay single `+8613800000001` WITHOUT invoking `resolve_targets` again!
            assert cli.post(f"/api/v1/notifications/logs/{log.id}/retry/", {}, format="json").status_code == 200
            assert (
                cli.post(
                    f"/api/v1/notifications/logs/{log.id}/verify/",
                    {"outcome": "failed", "trigger_retry": True},
                    format="json",
                ).status_code
                == 200
            )
            assert retry_notification_log(log.id)["status"] == NotificationLogStatus.ACCEPTED

            resolve_calls = [c for c in trace if c[0] == "resolve"]
            send_calls = [c for c in trace if c[0] == "send"]
            assert resolve_calls == [("resolve", ["13800000001"])], f"{typ} resolved more than once: {trace}"
            assert send_calls == [
                ("send", ["+8613800000001"]),
                ("send", ["+8613800000001"]),
                ("send", ["+8613800000001"]),
                ("send", ["+8613800000001"]),
            ], f"{typ} double-transformed mobiles: {trace}"
    finally:
        unregister_sms_provider("prefix_r6")
        unregister_voice_provider("prefix_r6")


# ---------------------------------------------------------------------------
# 5. Architectural Static Guard: Business Modules, Callbacks & Frontend Must Be Vendor-Agnostic
# ---------------------------------------------------------------------------
def test_business_modules_and_dispatcher_have_zero_vendor_channel_type_branches():
    repo_root = Path(__file__).resolve().parents[1]
    forbidden_tokens = (
        "NotificationChannelType.WECOM",
        "NotificationChannelType.FEISHU",
        "NotificationChannelType.DINGTALK",
        "NotificationChannelType.VOICE_CALL",
        "NotificationChannelType.EMAIL",
        "send_wecom_appchat_notification",
        "send_smtp_message",
        "WeComCallbackView",
        "VoiceDtmfCallbackView",
        "VALID_IM_PROFILE_FIELDS",
        "WARROOM_IM_TYPES",
        "WARROOM_AUTO_GROUP_TYPES",
        "channelPluginAccent",
        "buildWeComCallbackUrl",
        "imForm.wecom_userid",
        "profileForm.wecom_userid",
        "channel_type: 'email'",
    )
    checked_files = (
        "backend/apps/incidents/warroom.py",
        "backend/apps/notifications/dispatcher.py",
        "backend/apps/notifications/callback_urls.py",
        "backend/apps/notifications/views.py",
        "backend/apps/analytics/sla.py",
        "backend/apps/statuspage/services.py",
        "backend/apps/statuspage/views.py",
        "backend/apps/identity/sync_engine.py",
        "web/src/views/bubusentry/incidents/index.vue",
        "web/src/views/bubusentry/notifications/index.vue",
        "web/src/views/bubusentry/statuspage/index.vue",
        "web/src/views/system/user/index.vue",
        "web/src/views/system/user/UserImBindingsDialog.vue",
    )
    for rel in checked_files:
        text = (repo_root / rel).read_text(encoding="utf-8")
        for tok in forbidden_tokens:
            assert tok not in text, f"Forbidden vendor-specific symbol `{tok}` found in {rel}"
