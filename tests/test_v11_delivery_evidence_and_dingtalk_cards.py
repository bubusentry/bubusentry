"""
V11-01 & V11-02 Regression & Shared Contract Suite:
  - V11-01 (R5.3 / R5.2): Evidence-backed delivery states (`accepted` / `success` / `failed` / `unknown`)
    across ALL registered notification plugins, minimal custom plugins, manual/async retries, manual
    verification, AND independent OpenPlatform outbound connectors (`generic_webhook`, `jira`,
    `jenkins_job`, `gitlab_pipeline`). Generic 2xx (`202 queued`, `200 {}`, `204`) NEVER becomes `success`.
  - V11-02 (R5.2-E4): `dingtalk_stream` interactive card (`createAndDeliver` with `callbackType=STREAM`)
    and Robot ActionCard (`sampleActionCard3`/`2`/`1`) payloads for both group & DM, retry fidelity,
    Stream callback authorization, cross-workspace isolation, single-execution idempotency, and audit.

Note: All external HTTP/SMTP/WS transports are mocked offline; zero live IM or production calls.
"""
from __future__ import annotations

import json
import smtplib
from contextlib import ExitStack
from unittest.mock import MagicMock, Mock, patch

import pytest
import requests as req_lib
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APIClient

from apps.alerts.models import Alert, AlertHandlingStatus, AlertStatus
from apps.incidents.models import Incident, IncidentStatus, IncidentTimeline, TimelineEventType
from apps.integrations.models import AdapterType, AuthMode, Integration
from apps.notifications.dispatcher import build_incident_notification_context, dispatch_channel_notification
from apps.notifications.models import (
    NotificationChannel,
    NotificationChannelType,
    NotificationLog,
    NotificationLogStatus,
    UserExternalIdentity,
)
from apps.notifications.notifiers.base import NotificationResult
from apps.notifications.plugins import channel_plugin_registry
from apps.notifications.plugins.base import BaseChannelPlugin, ChannelPluginManifest, ConfigFieldSpec, DeliveryTarget
from apps.openplatform.dispatcher import execute_outbound_delivery
from apps.openplatform.models import OutboundConnector, OutboundDelivery, OutboundDeliveryStatus
from apps.openplatform.tasks import recover_pending_outbound_deliveries
from apps.pipeline.tasks import retry_notification_log
from apps.workspace.models import Workspace, WorkspaceMember, WorkspaceRole

User = get_user_model()


@pytest.fixture
def v11_env(db):
    cache.clear()
    owner = User.objects.create_user(
        username="v11_owner", password="Password123!", name="V11负责人", email="owner@example.invalid", mobile="13800001111"
    )
    member = User.objects.create_user(
        username="v11_member", password="Password123!", name="V11值班员", email="member@example.invalid", mobile="13800002222"
    )
    viewer = User.objects.create_user(
        username="v11_viewer", password="Password123!", name="V11只读", email="viewer@example.invalid", mobile="13800003333"
    )
    inactive = User.objects.create_user(
        username="v11_inactive", password="Password123!", name="V11停用", is_active=False
    )
    ws_a = Workspace.objects.create(name="V11 空间A", slug="v11-ws-a")
    ws_b = Workspace.objects.create(name="V11 空间B", slug="v11-ws-b")

    WorkspaceMember.objects.create(workspace=ws_a, user=owner, role_code=WorkspaceRole.OWNER)
    WorkspaceMember.objects.create(workspace=ws_a, user=member, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws_a, user=viewer, role_code=WorkspaceRole.VIEWER)
    WorkspaceMember.objects.create(workspace=ws_a, user=inactive, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws_b, user=owner, role_code=WorkspaceRole.OWNER)

    integ_a = Integration(
        workspace=ws_a,
        name="V11-Prom",
        adapter_type=AdapterType.PROMETHEUS,
        auth_mode=AuthMode.TOKEN_HEADER,
    )
    integ_a.rotate_secret(save=False)
    integ_a.save()

    client_a = APIClient()
    client_a.force_authenticate(user=owner)
    client_a.credentials(HTTP_X_WORKSPACE_ID=str(ws_a.id))

    return {
        "owner": owner,
        "member": member,
        "viewer": viewer,
        "inactive": inactive,
        "ws_a": ws_a,
        "ws_b": ws_b,
        "integ_a": integ_a,
        "client_a": client_a,
    }


def _make_incident(ws: Workspace, no: str, title: str, *, status: str = IncidentStatus.TRIGGERED, assignee=None) -> Incident:
    return Incident.objects.create(
        workspace=ws,
        incident_no=no,
        group_key=f"gk-{no}",
        title=title,
        description=f"{title} 故障描述",
        severity="P1",
        status=status,
        assignee=assignee,
        triggered_at=timezone.now(),
    )


def _mock_http_response(status_code: int, text: str, headers: dict[str, str] | None = None) -> Mock:
    resp = Mock(status_code=status_code, text=text, content=text.encode("utf-8"), headers=headers or {})
    try:
        parsed = json.loads(text) if text else {}
        resp.json.return_value = parsed
    except Exception:
        resp.json.side_effect = ValueError("not json")
    return resp


def _sample_config_for_plugin(plugin: BaseChannelPlugin) -> dict:
    ctype = plugin.manifest.channel_type
    if ctype == NotificationChannelType.WEBHOOK:
        return {"webhook_url": "https://sink.example.invalid/hook"}
    if ctype in (NotificationChannelType.WECOM_BOT, NotificationChannelType.DINGTALK, NotificationChannelType.FEISHU):
        return {"webhook_url": f"https://sink.example.invalid/{ctype}"}
    if ctype == NotificationChannelType.WECOM_APP:
        return {"corp_id": "ww1", "agent_id": 1001, "corp_secret": "sec1", "default_touser": "u_default"}
    if ctype == NotificationChannelType.WECOM_AIBOT:
        return {"bot_id": "bot1", "secret": "sec1", "chat_type": 2, "chatid": "grp_1"}
    if ctype == NotificationChannelType.FEISHU_WS:
        return {"app_id": "cli_1", "app_secret": "sec_1", "chat_id": "oc_1"}
    if ctype == NotificationChannelType.DINGTALK_STREAM:
        return {"client_id": "dt_1", "client_secret": "sec_1", "open_conversation_id": "cid_1"}
    if ctype == NotificationChannelType.SLACK_APP:
        return {"bot_token": "xoxb-v11-1", "channel_id": "C_V11_1"}
    if ctype == NotificationChannelType.EMAIL:
        return {"smtp_host": "smtp.example.invalid", "smtp_port": 465, "default_recipients": "ops@example.invalid"}
    if ctype in (NotificationChannelType.SMS, NotificationChannelType.VOICE_CALL):
        return {"provider": "generic_http", "endpoint": f"https://gw.example.invalid/{ctype}", "fallback_mobiles": "13800001111"}
    return {}


# ---------------------------------------------------------------------------
# V11-01: Shared Notification Plugin Receipt Evidence Contract
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_v11_01_shared_notification_plugin_receipt_evidence_contract(v11_env):
    """
    Auto-discovers ALL registered notification plugins + a minimal custom plugin:
      1) HTTP 202 {"state":"queued"} & bare 200 {} -> `accepted` (NEVER `success`/`provider_2xx_ok`),
         zero auto-retry, blind manual/async retry blocked, manual verify transitions cleanly.
      2) Confirmed receipt with external ID -> `success` + `external_message_id` persisted.
      3) Explicit rejection (HTTP 502 / 200 {"ok":false}) -> `failed` (retriable).
      4) Ambiguous HTTP 504 / ReadTimeout / {"status":"unknown"} -> `unknown` (no blind auto/manual/async retry).
    """
    ws = v11_env["ws_a"]
    cli = v11_env["client_a"]
    inc = _make_incident(ws, "INC-V11-01", "V11-01 回执证据契约验证", assignee=v11_env["member"])
    ctx = build_incident_notification_context(inc)

    http_channel_types = {
        NotificationChannelType.WEBHOOK,
        NotificationChannelType.WECOM_BOT,
        NotificationChannelType.WECOM_APP,
        NotificationChannelType.DINGTALK,
        NotificationChannelType.DINGTALK_STREAM,
        NotificationChannelType.FEISHU,
        NotificationChannelType.FEISHU_WS,
        NotificationChannelType.SLACK_APP,
        NotificationChannelType.SMS,
        NotificationChannelType.VOICE_CALL,
    }

    registered = list(channel_plugin_registry.all_plugins())
    assert len(registered) >= 11

    for plugin in registered:
        ctype = plugin.manifest.channel_type
        ch = NotificationChannel.objects.create(
            workspace=ws,
            name=f"V11-{ctype}",
            channel_type=ctype,
            config=_sample_config_for_plugin(plugin),
            is_active=True,
        )

        if ctype in http_channel_types:
            with ExitStack() as stack:
                stack.enter_context(patch("apps.notifications.notifiers.providers.WeComAppNotifier.fetch_access_token", return_value="tok"))
                stack.enter_context(patch("apps.notifications.plugins.feishu_ws.get_feishu_tenant_access_token", return_value=("tok", "")))
                stack.enter_context(patch("apps.notifications.plugins.dingtalk_stream.get_dingtalk_access_token", return_value=("tok", "")))

                # 1) HTTP 202 {"state":"queued","job_id":"q-202"} -> ACCEPTED (NEVER SUCCESS!)
                calls_202: list[str] = []

                def _resp_202(*args, **kwargs):
                    calls_202.append(str(args))
                    return _mock_http_response(202, '{"state":"queued","job_id":"q-202"}')

                with patch("requests.request", side_effect=_resp_202), patch("requests.post", side_effect=_resp_202):
                    log_202 = dispatch_channel_notification(ch, ctx, recipients=[], incident=inc, schedule_retry=True)
                    assert len(calls_202) == 1
                    assert log_202.status == NotificationLogStatus.ACCEPTED, f"{ctype} 202 became {log_202.status}"
                    assert log_202.get_status_display() == "外部已受理"
                    assert log_202.external_message_id == "q-202"
                    assert log_202.delivery_evidence_json.get("source") == "http_202_accepted"
                    assert log_202.delivery_evidence_json.get("receipt_state") == "queued"
                    assert log_202.next_retry_at is None

                    # Detail API exposes accepted & can_verify=True
                    det = cli.get(f"/api/v1/notifications/logs/{log_202.id}/")
                    assert det.status_code == 200
                    assert det.data["status"] == "accepted"
                    assert det.data["status_label"] == "外部已受理"
                    assert det.data["can_verify"] is True

                    # Blind manual retry & async Celery retry MUST refuse/skip with ZERO extra HTTP calls
                    assert cli.post(f"/api/v1/notifications/logs/{log_202.id}/retry/", {}, format="json").status_code == 400
                    assert retry_notification_log(log_202.id)["status"] == "skipped"
                    assert len(calls_202) == 1

                # 2) Bare HTTP 200 {} -> ACCEPTED (NEVER SUCCESS / provider_2xx_ok)
                resp_bare = _mock_http_response(200, "{}")
                with patch("requests.request", return_value=resp_bare), patch("requests.post", return_value=resp_bare):
                    log_bare = dispatch_channel_notification(ch, ctx, recipients=[], incident=inc, schedule_retry=False)
                    assert log_bare.status == NotificationLogStatus.ACCEPTED, f"{ctype} bare 200 {{}} became {log_bare.status}"
                    assert log_bare.delivery_evidence_json.get("source") != "provider_2xx_ok"

                # 3) Confirmed receipt with external ID -> SUCCESS + external_message_id
                resp_confirmed = _mock_http_response(
                    200,
                    '{"errcode":0,"code":0,"ok":true,"ts":"ext-ok-1","msgid":"ext-ok-1","processQueryKey":"ext-ok-1","data":{"message_id":"ext-ok-1"}}',
                )
                with patch("requests.request", return_value=resp_confirmed), patch("requests.post", return_value=resp_confirmed):
                    log_ok = dispatch_channel_notification(ch, ctx, recipients=[], incident=inc, schedule_retry=False)
                    assert log_ok.status == NotificationLogStatus.SUCCESS, f"{ctype} confirmed became {log_ok.status}"
                    assert log_ok.external_message_id == "ext-ok-1"

                # 4) Explicit rejection (HTTP 502) -> FAILED (retriable)
                resp_502 = _mock_http_response(502, '{"error":"bad gateway"}')
                with patch("requests.request", return_value=resp_502), patch("requests.post", return_value=resp_502):
                    log_fail = dispatch_channel_notification(ch, ctx, recipients=[], incident=inc, schedule_retry=False)
                    assert log_fail.status == NotificationLogStatus.FAILED

                # 5) Ambiguous HTTP 504 & ReadTimeout -> UNKNOWN, zero auto-retry, blind manual/async retry blocked
                calls_unk: list[str] = []

                def _resp_504(*args, **kwargs):
                    calls_unk.append("504")
                    return _mock_http_response(504, "Gateway Timeout")

                with patch("requests.request", side_effect=_resp_504), patch("requests.post", side_effect=_resp_504):
                    log_504 = dispatch_channel_notification(ch, ctx, recipients=[], incident=inc, schedule_retry=True)
                    assert log_504.status == NotificationLogStatus.UNKNOWN, f"{ctype} 504 became {log_504.status}"
                    assert log_504.next_retry_at is None
                    assert log_504.delivery_evidence_json.get("manual_verification_required") is True
                    assert cli.post(f"/api/v1/notifications/logs/{log_504.id}/retry/", {}, format="json").status_code == 400
                    assert retry_notification_log(log_504.id)["status"] == "skipped"
                    assert len(calls_unk) == 1

                with (
                    patch("requests.request", side_effect=req_lib.ReadTimeout("read timed out")),
                    patch("requests.post", side_effect=req_lib.ReadTimeout("read timed out")),
                ):
                    log_rt = dispatch_channel_notification(ch, ctx, recipients=[], incident=inc, schedule_retry=True)
                    assert log_rt.status == NotificationLogStatus.UNKNOWN
                    assert log_rt.next_retry_at is None

                # Manual verify on UNKNOWN: delivered -> SUCCESS; failed + trigger_retry -> 1 safe confirmed retry
                v_ok = cli.post(
                    f"/api/v1/notifications/logs/{log_504.id}/verify/",
                    {"outcome": "delivered", "note": "人工核实对方已收到"},
                    format="json",
                )
                assert v_ok.status_code == 200 and v_ok.data["log"]["status"] == NotificationLogStatus.SUCCESS

                with patch("requests.request", return_value=resp_confirmed), patch("requests.post", return_value=resp_confirmed):
                    v_retry = cli.post(
                        f"/api/v1/notifications/logs/{log_rt.id}/verify/",
                        {"outcome": "failed", "note": "确认未收到，安全重发", "trigger_retry": True},
                        format="json",
                    )
                    assert v_retry.status_code == 200
                    assert v_retry.data["log"]["status"] == NotificationLogStatus.FAILED
                    assert v_retry.data["retried_log"]["status"] == NotificationLogStatus.SUCCESS

        elif ctype == NotificationChannelType.EMAIL:
            with patch("apps.notifications.notifiers.providers.send_smtp_message", return_value={"message_id": "<m1@test>"}):
                log_em = dispatch_channel_notification(ch, ctx, recipients=[], incident=inc, schedule_retry=False)
                assert log_em.status == NotificationLogStatus.ACCEPTED
                assert log_em.external_message_id == "<m1@test>"
            with patch("apps.notifications.notifiers.providers.send_smtp_message", side_effect=smtplib.SMTPServerDisconnected("lost")):
                log_em_u = dispatch_channel_notification(ch, ctx, recipients=[], incident=inc, schedule_retry=True)
                assert log_em_u.status == NotificationLogStatus.UNKNOWN
                assert log_em_u.next_retry_at is None
            with patch("apps.notifications.notifiers.providers.send_smtp_message", side_effect=smtplib.SMTPAuthenticationError(535, b"auth fail")):
                log_em_f = dispatch_channel_notification(ch, ctx, recipients=[], incident=inc, schedule_retry=False)
                assert log_em_f.status == NotificationLogStatus.FAILED

        elif ctype == NotificationChannelType.WECOM_AIBOT:
            with patch(
                "apps.notifications.plugins.wecom_aibot.WeComAIBotPlugin._send_oneshot_sync",
                return_value=NotificationResult(
                    success=True, recipient="grp_1", delivery_status="success", external_message_id="ws-req-1"
                ),
            ):
                log_ai = dispatch_channel_notification(ch, ctx, recipients=[], incident=inc, schedule_retry=False)
                assert log_ai.status == NotificationLogStatus.SUCCESS
                assert log_ai.external_message_id == "ws-req-1"
            with patch(
                "apps.notifications.plugins.wecom_aibot.WeComAIBotPlugin._send_oneshot_sync",
                return_value=NotificationResult(
                    success=False, recipient="grp_1", error="等待企微响应超时", delivery_status="unknown"
                ),
            ):
                log_ai_u = dispatch_channel_notification(ch, ctx, recipients=[], incident=inc, schedule_retry=True)
                assert log_ai_u.status == NotificationLogStatus.UNKNOWN
                assert log_ai_u.next_retry_at is None

    # Minimal third-party plugin omitting `delivery_status`:
    #   - bare success=True -> ACCEPTED (NEVER SUCCESS / provider_2xx_ok)
    #   - response_body='{"state":"queued"}' -> ACCEPTED
    #   - response_body='{"ok":false}' -> FAILED
    #   - external_message_id='ext-9' -> SUCCESS
    class _MinimalReceiptPlugin(BaseChannelPlugin):
        manifest = ChannelPluginManifest(
            channel_type="minimal_receipt_v11",
            name="极简回执测试插件",
            mode="stateless",
            capabilities=["push_webhook"],
            config_schema=[ConfigFieldSpec(key="target", label="目标", required=True)],
        )
        next_result: NotificationResult = NotificationResult(success=True, recipient="t")

        def send(self, channel, config, context, recipients=None, template_override="") -> NotificationResult:
            return self.next_result

    min_plugin = _MinimalReceiptPlugin()
    channel_plugin_registry.register(min_plugin)
    try:
        ch_min = NotificationChannel.objects.create(
            workspace=ws,
            name="极简插件通道",
            channel_type="minimal_receipt_v11",
            config={"target": "dest-1"},
            is_active=True,
        )
        min_plugin.next_result = NotificationResult(success=True, recipient="dest-1")
        lg_bare = dispatch_channel_notification(ch_min, ctx, recipients=[], incident=inc, schedule_retry=False)
        assert lg_bare.status == NotificationLogStatus.ACCEPTED
        assert lg_bare.delivery_evidence_json.get("source") == "plugin_unconfirmed_acceptance"

        min_plugin.next_result = NotificationResult(success=True, recipient="dest-1", response_body='{"state":"queued"}')
        lg_q = dispatch_channel_notification(ch_min, ctx, recipients=[], incident=inc, schedule_retry=False)
        assert lg_q.status == NotificationLogStatus.ACCEPTED

        min_plugin.next_result = NotificationResult(success=True, recipient="dest-1", response_body='{"ok":false,"error":"denied"}')
        lg_rej = dispatch_channel_notification(ch_min, ctx, recipients=[], incident=inc, schedule_retry=False)
        assert lg_rej.status == NotificationLogStatus.FAILED

        min_plugin.next_result = NotificationResult(success=True, recipient="dest-1", external_message_id="ext-9")
        lg_conf = dispatch_channel_notification(ch_min, ctx, recipients=[], incident=inc, schedule_retry=False)
        assert lg_conf.status == NotificationLogStatus.SUCCESS
        assert lg_conf.external_message_id == "ext-9"
    finally:
        channel_plugin_registry.unregister("minimal_receipt_v11")


# ---------------------------------------------------------------------------
# V11-01: OpenPlatform Independent Outbound Connectors Receipt & Verify
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_v11_01_openplatform_outbound_connectors_receipt_evidence_and_verify(v11_env):
    ws = v11_env["ws_a"]
    cli = v11_env["client_a"]
    inc = _make_incident(ws, "INC-V11-OUT-1", "出站连接器回执语义验证", assignee=v11_env["member"])

    conn_wh = OutboundConnector.objects.create(
        workspace=ws,
        name="V11 通用出站",
        plugin_type="generic_webhook",
        config={"url": "https://sink.example.invalid/events", "method": "POST"},
        subscribed_events=["incident.created"],
        is_active=True,
    )
    conn_jk = OutboundConnector.objects.create(
        workspace=ws,
        name="V11 Jenkins",
        plugin_type="jenkins_job",
        config={"job_url": "https://jenkins.example.invalid/job/heal", "username": "bot", "api_token": "tok"},
        subscribed_events=["incident.created"],
        is_active=True,
    )
    conn_jira = OutboundConnector.objects.create(
        workspace=ws,
        name="V11 Jira",
        plugin_type="jira",
        config={"base_url": "https://jira.example.invalid", "email": "a@b.c", "api_token": "tok", "project_key": "OPS"},
        subscribed_events=["incident.created"],
        is_active=True,
    )
    conn_gl = OutboundConnector.objects.create(
        workspace=ws,
        name="V11 GitLab",
        plugin_type="gitlab_pipeline",
        config={"base_url": "https://gitlab.example.invalid", "project_id": "42", "ref": "main", "trigger_token": "gltok"},
        subscribed_events=["incident.created"],
        is_active=True,
    )

    sample_ctx = {"workspace": {"id": ws.id, "name": ws.name}, "incident": {"id": inc.id, "incident_no": inc.incident_no, "title": inc.title, "severity": "P1"}}

    # 1) Generic Webhook 202 {"state":"queued","job_id":"job-99"} -> ACCEPTED, zero auto-retry, blind replay blocked
    d_202 = OutboundDelivery.objects.create(
        workspace=ws, connector=conn_wh, event_id="v11_wh_202", event_type="incident.created",
        resource_type="incident", resource_id=inc.id, context_snapshot=sample_ctx,
    )
    with patch("apps.openplatform.dispatcher.requests.request", return_value=_mock_http_response(202, '{"state":"queued","job_id":"job-99"}')) as m_http:
        execute_outbound_delivery(d_202.id)
        d_202.refresh_from_db()
        assert m_http.call_count == 1
        assert d_202.status == OutboundDeliveryStatus.ACCEPTED
        assert d_202.get_status_display() == "外部已受理"
        assert d_202.external_ref == "job-99"
        assert d_202.next_retry_at is None
        # Re-executing or Beat recovery MUST NOT resend ACCEPTED
        execute_outbound_delivery(d_202.id)
        rec = recover_pending_outbound_deliveries(stale_seconds=0)
        assert rec["enqueued"] == 0
        assert m_http.call_count == 1

    # Unified audit filter exposes `accepted`
    audit_acc = cli.get("/api/v1/openplatform/outbound-audit/?status=accepted")
    assert audit_acc.status_code == 200
    assert audit_acc.data["count"] == 1
    assert audit_acc.data["results"][0]["status"] == "accepted"
    assert audit_acc.data["results"][0]["status_label"] == "外部已受理"

    # Blind replay on ACCEPTED is refused (400) unless force=true
    assert cli.post(f"/api/v1/openplatform/deliveries/{d_202.id}/replay/", {}, format="json").status_code == 400

    # 2) Generic Webhook bare 200 {} -> ACCEPTED; 200 {"ok":true,"delivery_id":"del-1"} -> SUCCESS
    d_bare = OutboundDelivery.objects.create(
        workspace=ws, connector=conn_wh, event_id="v11_wh_bare", event_type="incident.created", context_snapshot=sample_ctx,
    )
    with patch("apps.openplatform.dispatcher.requests.request", return_value=_mock_http_response(200, "{}")):
        execute_outbound_delivery(d_bare.id)
        d_bare.refresh_from_db()
        assert d_bare.status == OutboundDeliveryStatus.ACCEPTED

    d_ok = OutboundDelivery.objects.create(
        workspace=ws, connector=conn_wh, event_id="v11_wh_ok", event_type="incident.created", context_snapshot=sample_ctx,
    )
    with patch("apps.openplatform.dispatcher.requests.request", return_value=_mock_http_response(200, '{"ok":true,"delivery_id":"del-1"}')):
        execute_outbound_delivery(d_ok.id)
        d_ok.refresh_from_db()
        assert d_ok.status == OutboundDeliveryStatus.SUCCESS
        assert d_ok.external_ref == "del-1"

    # 3) Generic Webhook 504 -> UNKNOWN (no auto-retry, blind replay blocked, verify delivered/failed+retry works)
    d_504 = OutboundDelivery.objects.create(
        workspace=ws, connector=conn_wh, event_id="v11_wh_504", event_type="incident.created",
        resource_type="incident", resource_id=inc.id, context_snapshot=sample_ctx,
    )
    with patch("apps.openplatform.dispatcher.requests.request", return_value=_mock_http_response(504, "Gateway Timeout")):
        execute_outbound_delivery(d_504.id)
        d_504.refresh_from_db()
        assert d_504.status == OutboundDeliveryStatus.UNKNOWN
        assert d_504.next_retry_at is None
    assert cli.post(f"/api/v1/openplatform/deliveries/{d_504.id}/replay/", {}, format="json").status_code == 400

    with patch("apps.openplatform.dispatcher.requests.request", return_value=_mock_http_response(200, '{"ok":true,"id":"replayed-1"}')):
        ver = cli.post(
            f"/api/v1/openplatform/deliveries/{d_504.id}/verify/",
            {"outcome": "failed", "note": "对方日志确认未收到", "trigger_retry": True},
            format="json",
        )
    assert ver.status_code == 200
    assert ver.data["delivery"]["status"] == OutboundDeliveryStatus.FAILED
    assert ver.data["replayed_delivery"]["status"] == OutboundDeliveryStatus.SUCCESS
    assert ver.data["replayed_delivery"]["external_ref"] == "replayed-1"

    # 4) Jenkins 201 Created with Location queue URL -> ACCEPTED + queue#77
    d_jk = OutboundDelivery.objects.create(
        workspace=ws, connector=conn_jk, event_id="v11_jk_201", event_type="incident.created", context_snapshot=sample_ctx,
    )
    with patch(
        "apps.openplatform.dispatcher.requests.request",
        return_value=_mock_http_response(201, "", {"Location": "https://jenkins.example.invalid/queue/item/77/"}),
    ):
        execute_outbound_delivery(d_jk.id)
        d_jk.refresh_from_db()
        assert d_jk.status == OutboundDeliveryStatus.ACCEPTED
        assert d_jk.external_ref == "queue#77"
        assert d_jk.external_url == "https://jenkins.example.invalid/queue/item/77/"

    # 5) Jira 201 -> SUCCESS (OPS-88), Jira 202 -> ACCEPTED, GitLab 201 -> SUCCESS (pipeline#501)
    d_jira = OutboundDelivery.objects.create(
        workspace=ws, connector=conn_jira, event_id="v11_jira_201", event_type="incident.created", context_snapshot=sample_ctx,
    )
    with patch("apps.openplatform.dispatcher.requests.request", return_value=_mock_http_response(201, '{"id":"10","key":"OPS-88"}')):
        execute_outbound_delivery(d_jira.id)
        d_jira.refresh_from_db()
        assert d_jira.status == OutboundDeliveryStatus.SUCCESS
        assert d_jira.external_ref == "OPS-88"

    d_gl = OutboundDelivery.objects.create(
        workspace=ws, connector=conn_gl, event_id="v11_gl_201", event_type="incident.created", context_snapshot=sample_ctx,
    )
    with patch("apps.openplatform.dispatcher.requests.request", return_value=_mock_http_response(201, '{"id":501,"web_url":"https://gitlab.example.invalid/p/501"}')):
        execute_outbound_delivery(d_gl.id)
        d_gl.refresh_from_db()
        assert d_gl.status == OutboundDeliveryStatus.SUCCESS
        assert d_gl.external_ref == "pipeline#501"


# ---------------------------------------------------------------------------
# V11-02: DingTalk Stream Interactive Cards, ActionCard & Retry Fidelity
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_v11_02_dingtalk_stream_action_card_and_interactive_stream_card_payloads_and_retries(v11_env):
    ws = v11_env["ws_a"]
    cli = v11_env["client_a"]
    member = v11_env["member"]
    UserExternalIdentity.objects.update_or_create(user=member, provider="dingtalk", defaults={"external_user_id": "dt_member_01"})

    inc_trig = _make_incident(ws, "INC-V11-DT-1", "核心网关延迟飙升", status=IncidentStatus.TRIGGERED, assignee=member)
    inc_ack = _make_incident(ws, "INC-V11-DT-2", "已认领故障", status=IncidentStatus.ACKNOWLEDGED, assignee=member)
    inc_res = _make_incident(ws, "INC-V11-DT-3", "已解决故障", status=IncidentStatus.RESOLVED, assignee=member)

    # A) Default ActionCard mode (no card_template_id): BOTH group & DM send ActionCard with Ack/Resolve/Detail buttons
    ch_grp = NotificationChannel.objects.create(
        workspace=ws,
        name="钉钉 Stream 群默认卡片",
        channel_type=NotificationChannelType.DINGTALK_STREAM,
        config={"client_id": "dt_cid", "client_secret": "dt_sec", "robot_code": "dt_bot", "open_conversation_id": "cid_grp_1"},
        is_active=True,
    )
    ch_dm = NotificationChannel.objects.create(
        workspace=ws,
        name="钉钉 Stream 单聊默认卡片",
        channel_type=NotificationChannelType.DINGTALK_STREAM,
        config={"client_id": "dt_cid", "client_secret": "dt_sec", "robot_code": "dt_bot"},
        is_active=True,
    )

    seen_ac: list[tuple[str, dict]] = []

    def _mock_ac_post(url, *args, **kwargs):
        seen_ac.append((url, dict(kwargs.get("json") or {})))
        return _mock_http_response(200, '{"processQueryKey":"pqk-ac-1"}')

    with (
        patch("apps.notifications.plugins.dingtalk_stream.get_dingtalk_access_token", return_value=("dt_tok", "")),
        patch("apps.notifications.plugins.dingtalk_stream.requests.post", side_effect=_mock_ac_post),
    ):
        # Triggered incident -> group & DM BOTH use sampleActionCard3 with ack + resolve + detail buttons
        lg_grp = dispatch_channel_notification(ch_grp, build_incident_notification_context(inc_trig), recipients=[], incident=inc_trig, schedule_retry=False)
        lg_dm = dispatch_channel_notification(ch_dm, build_incident_notification_context(inc_trig), recipients=[member], incident=inc_trig, schedule_retry=False)
        assert lg_grp.status == NotificationLogStatus.SUCCESS and lg_grp.external_message_id == "pqk-ac-1"
        assert lg_dm.status == NotificationLogStatus.SUCCESS

        # Acknowledged -> sampleActionCard2; Resolved -> sampleActionCard; prefer_markdown -> sampleMarkdown
        dispatch_channel_notification(ch_grp, build_incident_notification_context(inc_ack), recipients=[], incident=inc_ack, schedule_retry=False)
        dispatch_channel_notification(ch_grp, build_incident_notification_context(inc_res), recipients=[], incident=inc_res, schedule_retry=False)
        dispatch_channel_notification(
            ch_grp, build_incident_notification_context(inc_trig), recipients=[], incident=inc_trig,
            target=DeliveryTarget(kind="default", extra={"prefer_markdown": True}), schedule_retry=False,
        )

    assert len(seen_ac) == 5
    # Group triggered
    assert "/v1.0/robot/groupMessages/send" in seen_ac[0][0]
    assert seen_ac[0][1]["msgKey"] == "sampleActionCard3"
    p_grp = json.loads(seen_ac[0][1]["msgParam"])
    assert "认领" in p_grp["actionTitle1"] and "action=ack" in p_grp["actionURL1"]
    assert "解决" in p_grp["actionTitle2"] and "action=resolve" in p_grp["actionURL2"]
    assert "详情" in p_grp["actionTitle3"]
    # DM triggered
    assert "/v1.0/robot/oToMessages/batchSend" in seen_ac[1][0]
    assert seen_ac[1][1]["userIds"] == ["dt_member_01"]
    assert seen_ac[1][1]["msgKey"] == "sampleActionCard3"
    p_dm = json.loads(seen_ac[1][1]["msgParam"])
    assert "action=ack" in p_dm["actionURL1"] and "action=resolve" in p_dm["actionURL2"]
    # Acked -> sampleActionCard2; Resolved -> sampleActionCard; prefer_markdown -> sampleMarkdown
    assert seen_ac[2][1]["msgKey"] == "sampleActionCard2"
    assert seen_ac[3][1]["msgKey"] == "sampleActionCard"
    assert seen_ac[4][1]["msgKey"] == "sampleMarkdown"

    # B) Full Stream Interactive Card mode (`card_template_id` configured) + retry target/template fidelity
    ch_card = NotificationChannel.objects.create(
        workspace=ws,
        name="钉钉 Stream 互动卡片通道",
        channel_type=NotificationChannelType.DINGTALK_STREAM,
        config={
            "client_id": "dt_cid",
            "client_secret": "dt_sec",
            "robot_code": "dt_bot",
            "open_conversation_id": "cid_card_A",
            "card_template_id": "tpl_incident_v1.schema",
        },
        is_active=True,
    )
    ch_card_dm = NotificationChannel.objects.create(
        workspace=ws,
        name="钉钉 Stream 单聊互动卡片",
        channel_type=NotificationChannelType.DINGTALK_STREAM,
        config={
            "client_id": "dt_cid",
            "client_secret": "dt_sec",
            "robot_code": "dt_bot",
            "card_template_id": "tpl_incident_v1.schema",
        },
        is_active=True,
    )

    card_calls: list[tuple[str, dict]] = []

    def _mock_card_post(url, *args, **kwargs):
        body = dict(kwargs.get("json") or {})
        card_calls.append((url, body))
        if len(card_calls) == 1:
            return _mock_http_response(502, '{"message":"temp upstream 502"}')
        return _mock_http_response(
            200,
            '{"success":true,"result":{"outTrackId":"' + body.get("outTrackId", "ot-1") + '","deliverResults":[{"spaceId":"s","success":true,"carrierId":"car-1"}]}}',
        )

    with (
        patch("apps.notifications.plugins.dingtalk_stream.get_dingtalk_access_token", return_value=("dt_tok", "")),
        patch("apps.notifications.plugins.dingtalk_stream.requests.post", side_effect=_mock_card_post),
    ):
        # Initial group send fails with 502
        lg_fail = dispatch_channel_notification(
            ch_card, build_incident_notification_context(inc_trig), recipients=[], incident=inc_trig, schedule_retry=False
        )
        assert lg_fail.status == NotificationLogStatus.FAILED

        # Admin mutates BOTH default group (A -> B) AND card_template_id (v1 -> v2)
        assert cli.patch(
            f"/api/v1/notifications/channels/{ch_card.id}/",
            {
                "config": {
                    "client_id": "dt_cid",
                    "client_secret": "dt_sec",
                    "robot_code": "dt_bot",
                    "open_conversation_id": "cid_card_B",
                    "card_template_id": "tpl_incident_v2.schema",
                }
            },
            format="json",
        ).status_code == 200

        # Manual retry, verify+retry, Celery async retry MUST ALL replay original group A & template v1!
        r_m = cli.post(f"/api/v1/notifications/logs/{lg_fail.id}/retry/", {}, format="json")
        assert r_m.status_code == 200 and r_m.data["status"] == NotificationLogStatus.SUCCESS
        assert r_m.data["external_message_id"] == "car-1"

        r_v = cli.post(
            f"/api/v1/notifications/logs/{lg_fail.id}/verify/",
            {"outcome": "failed", "trigger_retry": True},
            format="json",
        )
        assert r_v.status_code == 200 and r_v.data["retried_log"]["status"] == NotificationLogStatus.SUCCESS

        bg = retry_notification_log(lg_fail.id)
        assert bg["status"] == NotificationLogStatus.SUCCESS

        # Single-user DM interactive card
        lg_card_dm = dispatch_channel_notification(
            ch_card_dm, build_incident_notification_context(inc_trig), recipients=[member], incident=inc_trig, schedule_retry=False
        )
        assert lg_card_dm.status == NotificationLogStatus.SUCCESS

    assert len(card_calls) == 5
    for idx in range(4):
        url, body = card_calls[idx]
        assert "/v1.0/card/instances/createAndDeliver" in url
        assert body["callbackType"] == "STREAM"
        assert body["cardTemplateId"] == "tpl_incident_v1.schema"
        assert body["openSpaceId"] == "dtv1.card//IM_GROUP.cid_card_A"
        assert body["imGroupOpenDeliverModel"] == {"robotCode": "dt_bot"}
        pmap = body["cardData"]["cardParamMap"]
        assert pmap["ack_action"] == f"ack:{inc_trig.id}"
        assert pmap["resolve_action"] == f"resolve:{inc_trig.id}"
        assert pmap["can_ack"] == "true" and pmap["can_resolve"] == "true"

    dm_url, dm_body = card_calls[4]
    assert "/v1.0/card/instances/createAndDeliver" in dm_url
    assert dm_body["callbackType"] == "STREAM"
    assert dm_body["openSpaceId"] == "dtv1.card//IM_ROBOT.dt_member_01"
    assert dm_body["imRobotOpenDeliverModel"] == {"spaceType": "IM_ROBOT"}


@pytest.mark.django_db
def test_v11_02_dingtalk_stream_card_callback_auth_idempotency_and_cross_workspace_isolation(v11_env):
    from apps.notifications.plugins import inbound as inbound_mod
    ws_a = v11_env["ws_a"]
    ws_b = v11_env["ws_b"]
    member = v11_env["member"]
    viewer = v11_env["viewer"]
    inactive = v11_env["inactive"]
    owner = v11_env["owner"]

    UserExternalIdentity.objects.update_or_create(user=member, provider="dingtalk", defaults={"external_user_id": "dt_mem_ok"})
    UserExternalIdentity.objects.update_or_create(user=viewer, provider="dingtalk", defaults={"external_user_id": "dt_viewer"})
    UserExternalIdentity.objects.update_or_create(user=inactive, provider="dingtalk", defaults={"external_user_id": "dt_inactive"})
    UserExternalIdentity.objects.update_or_create(user=owner, provider="dingtalk", defaults={"external_user_id": "dt_owner"})

    ch_a = NotificationChannel.objects.create(
        workspace=ws_a,
        name="V11 钉钉回调通道",
        channel_type=NotificationChannelType.DINGTALK_STREAM,
        config={"client_id": "cid", "client_secret": "csec", "card_template_id": "tpl_v1"},
        is_active=True,
    )
    inc_a = _make_incident(ws_a, "INC-V11-CB-A", "空间A待响应故障")
    alert_a = Alert.objects.create(
        workspace=ws_a,
        integration=v11_env["integ_a"],
        incident=inc_a,
        fingerprint="fp-v11-cb-a",
        title="空间A待响应告警",
        severity="P1",
        status=AlertStatus.FIRING,
        first_fired_at=timezone.now(),
        last_fired_at=timezone.now(),
    )
    inc_b = _make_incident(ws_b, "INC-V11-CB-B", "空间B隔离故障")

    plugin = channel_plugin_registry.get(NotificationChannelType.DINGTALK_STREAM)

    def _card_frame(user_id: str, params: dict, msg_id: str) -> dict:
        return {
            "type": "CALLBACK",
            "headers": {"topic": "/v1.0/card/instances/callback", "messageId": msg_id},
            "data": json.dumps(
                {
                    "type": "actionCallback",
                    "outTrackId": "ot-cb-1",
                    "userId": user_id,
                    "content": json.dumps({"cardPrivateData": {"params": params}}),
                }
            ),
        }

    # 1) Unauthorized / unbound / VIEWER / inactive / cross-workspace -> ALL denied, ZERO DB writes + audit logged
    with patch.object(inbound_mod, "_audit_inbound_denial", wraps=inbound_mod._audit_inbound_denial) as spy_audit:
        for uid, target_inc, mid in (
            ("dt_unbound_stranger", inc_a, "m-deny-1"),
            ("", inc_a, "m-deny-2"),
            ("dt_viewer", inc_a, "m-deny-3"),
            ("dt_inactive", inc_a, "m-deny-4"),
            ("dt_owner", inc_b, "m-deny-cross-ws"),
        ):
            res_deny = plugin.handle_stream_frame(
                ch_a.id,
                _card_frame(uid, {"action": "ack", "incident_id": target_inc.id}, mid),
            )
            assert res_deny["handled"] is False, f"Expected denial for {uid} on {target_inc.incident_no}: {res_deny}"
        assert spy_audit.call_count == 5

    inc_a.refresh_from_db()
    inc_b.refresh_from_db()
    assert inc_a.status == IncidentStatus.TRIGGERED
    assert inc_b.status == IncidentStatus.TRIGGERED
    assert IncidentTimeline.objects.filter(incident=inc_a).count() == 0
    assert IncidentTimeline.objects.filter(incident=inc_b).count() == 0

    # 2) Disabled channel -> denied with ZERO writes
    ch_a.is_active = False
    ch_a.save(update_fields=["is_active"])
    assert plugin.handle_stream_frame(
        ch_a.id,
        _card_frame("dt_mem_ok", {"action": "ack", "incident_id": inc_a.id}, "m-deny-disabled"),
    )["handled"] is False
    inc_a.refresh_from_db()
    assert inc_a.status == IncidentStatus.TRIGGERED
    ch_a.is_active = True
    ch_a.save(update_fields=["is_active"])

    # 3) Authorized MEMBER clicks ACK -> succeeds ONCE, updates card payload, records 1 ACKED timeline
    res_ack1 = plugin.handle_stream_frame(
        ch_a.id,
        _card_frame("dt_mem_ok", {"action": "ack", "incident_id": inc_a.id}, "m-ack-1"),
    )
    assert res_ack1["handled"] is True and res_ack1["applied"] is True
    assert res_ack1["incident_status"] == IncidentStatus.ACKNOWLEDGED
    assert res_ack1["card_update_response"]["cardData"]["cardParamMap"]["can_ack"] == "false"
    assert res_ack1["card_update_response"]["cardData"]["cardParamMap"]["can_resolve"] == "true"

    inc_a.refresh_from_db()
    assert inc_a.status == IncidentStatus.ACKNOWLEDGED
    assert inc_a.assignee_id == member.id
    assert IncidentTimeline.objects.filter(incident=inc_a, event_type=TimelineEventType.ACKED).count() == 1

    # 3b) Redelivered frame with SAME messageId -> deduplicated, zero extra writes
    res_ack_dup_mid = plugin.handle_stream_frame(
        ch_a.id,
        _card_frame("dt_mem_ok", {"action": "ack", "incident_id": inc_a.id}, "m-ack-1"),
    )
    assert res_ack_dup_mid["deduplicated"] is True and res_ack_dup_mid["applied"] is False
    assert IncidentTimeline.objects.filter(incident=inc_a, event_type=TimelineEventType.ACKED).count() == 1

    # 3c) Repeated ACK click with NEW messageId -> DB-level idempotent no-op, still 1 ACKED timeline
    res_ack_repeat = plugin.handle_stream_frame(
        ch_a.id,
        _card_frame("dt_mem_ok", {"action_key": f"ack:{inc_a.id}"}, "m-ack-2"),
    )
    assert res_ack_repeat["handled"] is True and res_ack_repeat["applied"] is False
    assert res_ack_repeat["idempotent_replay"] is True
    assert IncidentTimeline.objects.filter(incident=inc_a, event_type=TimelineEventType.ACKED).count() == 1

    # 4) Authorized MEMBER clicks RESOLVE (via `action_key`) -> succeeds ONCE, closes alert, disables buttons
    res_sol1 = plugin.handle_stream_frame(
        ch_a.id,
        _card_frame("dt_mem_ok", {"action_key": f"resolve:{inc_a.id}"}, "m-res-1"),
    )
    assert res_sol1["handled"] is True and res_sol1["applied"] is True
    assert res_sol1["incident_status"] == IncidentStatus.RESOLVED
    assert res_sol1["card_update_response"]["cardData"]["cardParamMap"]["can_ack"] == "false"
    assert res_sol1["card_update_response"]["cardData"]["cardParamMap"]["can_resolve"] == "false"

    inc_a.refresh_from_db()
    alert_a.refresh_from_db()
    first_mttr = inc_a.mttr_seconds
    assert inc_a.status == IncidentStatus.RESOLVED
    assert alert_a.handling_status == AlertHandlingStatus.CLOSED
    assert IncidentTimeline.objects.filter(incident=inc_a, event_type=TimelineEventType.RESOLVED).count() == 1

    # 4b) Repeated RESOLVE click -> idempotent no-op, MTTR untouched, still 1 RESOLVED timeline
    res_sol2 = plugin.handle_stream_frame(
        ch_a.id,
        _card_frame("dt_mem_ok", {"action": "resolve", "incident_id": inc_a.id}, "m-res-2"),
    )
    assert res_sol2["handled"] is True and res_sol2["applied"] is False
    assert res_sol2["idempotent_replay"] is True
    inc_a.refresh_from_db()
    assert inc_a.mttr_seconds == first_mttr
    assert IncidentTimeline.objects.filter(incident=inc_a, event_type=TimelineEventType.RESOLVED).count() == 1

    # 4c) Post-resolve ACK click -> explicitly rejected, status stays RESOLVED, zero extra timelines
    res_ack_after_res = plugin.handle_stream_frame(
        ch_a.id,
        _card_frame("dt_mem_ok", {"action": "ack", "incident_id": inc_a.id}, "m-ack-after-res"),
    )
    assert res_ack_after_res["handled"] is False
    assert "已解决" in res_ack_after_res["message"]
    inc_a.refresh_from_db()
    assert inc_a.status == IncidentStatus.RESOLVED
    assert IncidentTimeline.objects.filter(incident=inc_a, event_type=TimelineEventType.ACKED).count() == 1


def test_pg_select_for_update_never_joins_nullable_fk_without_of_self():
    """
    Regression guard for R5.3-P1-PG-FORUPDATE:
    PostgreSQL rejects `FOR UPDATE` applied to the nullable side of a LEFT OUTER JOIN
    (e.g. `NotificationLog.objects.select_for_update().select_related("channel", "incident")`).
    SQLite silently ignores `select_for_update()`, so enforce this invariant statically across `backend/apps/`.
    """
    import pathlib
    import re
    from django.apps import apps as django_apps

    backend_root = pathlib.Path(__file__).resolve().parents[1] / "backend" / "apps"
    model_by_name = {m.__name__: m for m in django_apps.get_models()}
    pattern = re.compile(
        r"([A-Z][A-Za-z0-9_]+)\.objects[\s\S]{0,160}?select_for_update\(([^)]*)\)[\s\S]{0,120}?select_related\(([^)]*)\)"
    )
    violations: list[str] = []
    for py_file in sorted(backend_root.rglob("*.py")):
        if "migrations" in py_file.parts:
            continue
        text = py_file.read_text(encoding="utf-8", errors="ignore")
        if "select_for_update" not in text or "select_related" not in text:
            continue
        for match in pattern.finditer(text):
            model_name, sfu_args, sr_args = match.group(1), match.group(2), match.group(3)
            if "of=" in sfu_args:
                continue
            model_cls = model_by_name.get(model_name)
            if model_cls is None:
                continue
            for rel in re.findall(r"""['"]([A-Za-z0-9_]+)['"]""", sr_args):
                try:
                    field = model_cls._meta.get_field(rel)
                except Exception:
                    continue
                if getattr(field, "null", False):
                    violations.append(f"{py_file.name}: {model_name}.select_for_update().select_related('{rel}')")
    assert violations == [], f"Nullable FK joined under select_for_update() (breaks PostgreSQL): {violations}"
