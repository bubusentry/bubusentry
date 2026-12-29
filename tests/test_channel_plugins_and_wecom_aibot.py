"""Tests for the Channel Plugin Registry, Unified IM Gateway Outbox/Inbound, and WeCom AI Bot plugin."""
from unittest.mock import patch

import pytest
from django.utils import timezone

from apps.incidents.models import Incident, IncidentStatus
from apps.notifications.models import (
    ChannelGatewayState,
    GatewayCommandStatus,
    GatewayConnectionStatus,
    GatewayOutboundCommand,
    NotificationChannel,
    NotificationChannelType,
    NotificationLogStatus,
    UserNotificationProfile,
)
from apps.notifications.notifiers.base import NotificationResult
from apps.notifications.plugins.inbound import (
    handle_incident_card_action,
    record_discovered_session,
    update_gateway_state,
)
from apps.notifications.plugins.wecom_aibot import (
    WeComAIBotPlugin,
    build_wecom_aibot_frame,
    build_wecom_aibot_send_body,
)


@pytest.mark.django_db
def test_channel_plugin_manifests_and_wecom_aibot_crud(workspace_a, alice, client_for):
    client = client_for(alice, workspace_a.id)

    # 1. Plugins endpoint exposes built-in stateless + long_connection manifests
    resp = client.get("/api/v1/notifications/channels/plugins/")
    assert resp.status_code == 200
    plugins = {p["channel_type"]: p for p in resp.data["results"]}
    assert "wecom_aibot" in plugins
    assert plugins["wecom_aibot"]["mode"] == "long_connection"
    assert "chat_discovery" in plugins["wecom_aibot"]["capabilities"]
    assert any(f["key"] == "secret" and f["sensitive"] for f in plugins["wecom_aibot"]["config_schema"])

    # 2. Create wecom_aibot channel -> secret encrypted at rest and masked in API response
    create_resp = client.post(
        "/api/v1/notifications/channels/",
        {
            "name": "SRE 智能机器人",
            "channel_type": NotificationChannelType.WECOM_AIBOT,
            "config": {
                "bot_id": "aibot_123456",
                "secret": "super-secret-longconn-key-999",
                "chat_type": 2,
                "chatid": "wrGroupChat001",
                "msg_mode": "template_card",
            },
        },
        format="json",
    )
    assert create_resp.status_code == 201
    ch_id = create_resp.data["id"]
    assert create_resp.data["plugin_mode"] == "long_connection"
    assert "****" in create_resp.data["masked_config"]["secret"]
    assert create_resp.data["gateway_state"]["status"] == "offline"
    assert create_resp.data["gateway_state"]["online"] is False

    # 3. Record discovered session & heartbeat -> reflected in channel detail API
    update_gateway_state(ch_id, status=GatewayConnectionStatus.CONNECTED, heartbeat=True)
    record_discovered_session(ch_id, chat_id="wrGroupChat999", chat_type=2, from_user="zhangsan")

    detail_resp = client.get(f"/api/v1/notifications/channels/{ch_id}/")
    assert detail_resp.status_code == 200
    gw = detail_resp.data["gateway_state"]
    assert gw["online"] is True
    assert gw["status"] == "connected"
    assert len(gw["discovered_sessions"]) == 1
    assert gw["discovered_sessions"][0]["chat_id"] == "wrGroupChat999"

    # 4. Admin reveal-config returns decrypted config + fresh discovered sessions for edit form
    reveal_resp = client.get(f"/api/v1/notifications/channels/{ch_id}/reveal-config/")
    assert reveal_resp.status_code == 200
    assert reveal_resp.data["config"]["bot_id"] == "aibot_123456"
    assert reveal_resp.data["config"]["secret"] == "super-secret-longconn-key-999"
    assert len(reveal_resp.data["gateway_state"]["discovered_sessions"]) == 1


@pytest.mark.django_db
def test_wecom_aibot_frames_outbox_and_card_action(workspace_a, alice, client_for):
    UserNotificationProfile.objects.create(user=alice, wecom_userid="alice_wx")
    client = client_for(alice, workspace_a.id)

    create_resp = client.post(
        "/api/v1/notifications/channels/",
        {
            "name": "值班群智能机器人",
            "channel_type": NotificationChannelType.WECOM_AIBOT,
            "config": {
                "bot_id": "aibot_test",
                "secret": "secret_test_value",
                "chat_type": 2,
                "chatid": "wrGroupChat001",
                "msg_mode": "template_card",
            },
        },
        format="json",
    )
    ch_id = create_resp.data["id"]

    # 1. Verify official 101837 frame structure for both markdown & template_card
    ctx = {
        "assignee_name": "Alice",
        "detail_url": "http://localhost:8080/#/bubusentry/incidents?id=42",
        "incident": {
            "id": 42,
            "incident_no": "INC-20261128-0001",
            "title": "Checkout API 5xx Surge",
            "description": "5xx rate > 10%",
            "severity": "P0",
            "status": "triggered",
            "alert_count": 3,
            "current_escalation_level": 1,
        },
    }
    chatid, ctype, card_body, err = build_wecom_aibot_send_body(
        {"chat_type": 2, "chatid": "wrGroupChat001", "msg_mode": "template_card"},
        ctx,
    )
    assert err == ""
    assert chatid == "wrGroupChat001"
    assert ctype == 2
    assert card_body["msgtype"] == "template_card"
    assert card_body["template_card"]["card_type"] == "button_interaction"
    assert card_body["template_card"]["button_list"][0]["key"] == "ack:42"
    frame = build_wecom_aibot_frame("aibot_send_msg", body=card_body)
    assert frame["cmd"] == "aibot_send_msg"
    assert frame["headers"]["req_id"]

    # 2. When gateway is offline, test endpoint uses oneshot path cleanly
    with patch.object(
        WeComAIBotPlugin,
        "_send_oneshot_sync",
        return_value=NotificationResult(success=True, recipient="wrGroupChat001", response_body='{"errcode":0,"errmsg":"ok"}'),
    ) as mock_oneshot:
        test_resp = client.post(f"/api/v1/notifications/channels/{ch_id}/test/")
        assert test_resp.status_code == 200
        assert test_resp.data["status"] == NotificationLogStatus.SUCCESS
        assert mock_oneshot.call_count == 1

    # 3. When gateway is online, send routes through GatewayOutboundCommand outbox (never kicking active WS!)
    update_gateway_state(ch_id, status=GatewayConnectionStatus.CONNECTED, heartbeat=True)

    def _simulate_gateway_completion(channel_id, recipient, send_frame):
        cmd = GatewayOutboundCommand.objects.create(
            channel_id=channel_id,
            recipient=recipient,
            payload={"frame": send_frame},
            status=GatewayCommandStatus.SUCCEEDED,
            response_body='{"errcode": 0, "errmsg": "ok"}',
            completed_at=timezone.now(),
        )
        return NotificationResult(success=True, recipient=recipient, payload=send_frame, response_body=cmd.response_body)

    with patch.object(WeComAIBotPlugin, "_send_via_gateway_outbox", side_effect=_simulate_gateway_completion) as mock_outbox:
        test_resp2 = client.post(f"/api/v1/notifications/channels/{ch_id}/test/")
        assert test_resp2.status_code == 200
        assert test_resp2.data["status"] == NotificationLogStatus.SUCCESS
        assert mock_outbox.call_count == 1
        assert GatewayOutboundCommand.objects.filter(channel_id=ch_id, status=GatewayCommandStatus.SUCCEEDED).count() == 1

    # 4. Unified inbound card action (`ack:<id>` / `resolve:<id>`) updates Incident state
    inc = Incident.objects.create(
        workspace=workspace_a,
        incident_no="INC-20261128-0099",
        group_key="grp-aibot",
        title="Redis OOM",
        severity="P0",
        assignee=alice,
        alert_count=1,
        triggered_at=timezone.now(),
    )
    ok_ack, text_ack = handle_incident_card_action(
        ch_id,
        action_key=f"ack:{inc.id}",
        external_user_id="alice_wx",
        provider="wecom",
    )
    assert ok_ack is True
    assert "认领" in text_ack
    inc.refresh_from_db()
    assert inc.status == IncidentStatus.ACKNOWLEDGED

    ok_res, text_res = handle_incident_card_action(
        ch_id,
        action_key=f"resolve:{inc.id}",
        external_user_id="alice_wx",
        provider="wecom",
    )
    assert ok_res is True
    assert "解决" in text_res
    inc.refresh_from_db()
    assert inc.status == IncidentStatus.RESOLVED


def test_feishu_pbbp2_frame_codec_and_card_action_sync_refresh(workspace_a, make_user):
    import base64
    import json

    from apps.incidents.models import Incident, IncidentStatus
    from apps.notifications.models import (
        NotificationChannel,
        NotificationChannelType,
        sync_user_external_identities,
    )
    from apps.notifications.plugins.feishu_ws import (
        FeishuWsPlugin,
        PBBP2_METHOD_DATA,
        Pbbp2Frame,
        build_feishu_ws_ack_frame,
        decode_pbbp2_frame,
        encode_pbbp2_frame,
    )
    from apps.workspace.models import WorkspaceMember, WorkspaceRole

    bob = make_user("fs_bob")
    WorkspaceMember.objects.create(workspace=workspace_a, user=bob, role_code=WorkspaceRole.MEMBER)
    sync_user_external_identities(bob, updates={"feishu": "ou_bob_fs_01"})

    ch = NotificationChannel.objects.create(
        workspace=workspace_a,
        name="Feishu WS Test",
        channel_type=NotificationChannelType.FEISHU_WS,
        config={"app_id": "cli_test", "app_secret": "sec_test"},
        is_active=True,
    )
    inc = Incident.objects.create(
        workspace=workspace_a,
        incident_no="INC-20261223-9901",
        group_key="grp-fs-pbbp2",
        title="支付清算延迟飙升",
        severity="P0",
        assignee=bob,
        alert_count=1,
        triggered_at=timezone.now(),
    )

    # 1. pbbp2.Frame binary wire roundtrip
    evt_payload = {
        "schema": "2.0",
        "header": {"event_type": "card.action.trigger"},
        "event": {
            "operator": {"open_id": "ou_bob_fs_01"},
            "action": {"value": {"action": "ack", "incident_id": inc.id}},
        },
    }
    raw_in = encode_pbbp2_frame(
        Pbbp2Frame(
            seq_id=42,
            log_id=10086,
            service=777,
            method=PBBP2_METHOD_DATA,
            headers=[("type", "card"), ("message_id", "msg_001"), ("sum", "1"), ("seq", "0")],
            payload_encoding="utf8",
            payload_type="json",
            payload=json.dumps(evt_payload).encode("utf-8"),
            log_id_new="log-new-1",
        )
    )
    decoded = decode_pbbp2_frame(raw_in)
    assert decoded.seq_id == 42 and decoded.log_id == 10086 and decoded.service == 777
    assert decoded.method == PBBP2_METHOD_DATA
    assert decoded.get_header("type") == "card" and decoded.get_header("message_id") == "msg_001"
    assert decoded.log_id_new == "log-new-1"

    # 2. Authorized card click -> updates Incident & returns toast + refreshed raw card inside ACK frame
    plugin = FeishuWsPlugin()
    res = plugin.handle_inbound_event(ch.id, json.loads(decoded.payload.decode("utf-8")))
    assert res["handled"] is True
    assert res["kind"] == "card_action"
    card_resp = res["card_response"]
    assert card_resp["toast"]["type"] == "success"
    assert card_resp["card"]["type"] == "raw"
    assert card_resp["card"]["data"]["header"]["template"] == "turquoise"
    assert "`" not in card_resp["card"]["data"]["elements"][0]["content"]
    inc.refresh_from_db()
    assert inc.status == IncidentStatus.ACKNOWLEDGED

    ack_bytes = build_feishu_ws_ack_frame(decoded, status_code=200, data_payload=card_resp, biz_rt_ms=15)
    ack_frame = decode_pbbp2_frame(ack_bytes)
    assert ack_frame.seq_id == 42 and ack_frame.get_header("biz_rt") == "15"
    ack_env = json.loads(ack_frame.payload.decode("utf-8"))
    assert ack_env["code"] == 200
    inner = json.loads(base64.b64decode(ack_env["data"]).decode("utf-8"))
    assert inner["toast"]["type"] == "success" and inner["card"]["type"] == "raw"

    # 3. Unauthorized caller -> error toast, NO card replacement, zero state mutation
    res_unauth = plugin.handle_inbound_event(
        ch.id,
        {
            "header": {"event_type": "card.action.trigger"},
            "event": {
                "operator": {"open_id": "ou_unknown_stranger"},
                "action": {"value": {"action": "resolve", "incident_id": inc.id}},
            },
        },
    )
    assert res_unauth["handled"] is False
    assert res_unauth["card_response"]["toast"]["type"] == "error"
    assert "card" not in res_unauth["card_response"]
    inc.refresh_from_db()
    assert inc.status == IncidentStatus.ACKNOWLEDGED
