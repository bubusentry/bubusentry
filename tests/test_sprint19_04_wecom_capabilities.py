"""
Sprint 19-04 Regression Suite: Enterprise WeChat Dual Plugins (`wecom_app` + `wecom_aibot`).

Covers:
  1. Shared `wecom_card.py` rendering from `IncidentCardSpec`: `button_interaction` buttons +
     `button_selection` dropdown (`snooze`/`severity`/`reassign` with active workspace MEMBER+ only),
     resolved `text_notice` + postmortem CTA, and frozen-context retry content fidelity.
  2. `wecom_app` auto-receipt recording with non-leaking `receipt_meta` (`response_code`),
     single-use `update_template_card` sync -> `response_code_used=True` -> subsequent `skipped`,
     72-hour TTL expiry, WeCom errcode `60140` terminal `EXPIRED` stop-loss, `appchat` explicit `skipped`,
     and full secret scrubbing on network error.
  3. `wecom_app` War Room `appchat/update` (`sync_warroom_members` add-only + `rename_warroom_group`)
     and honest omission of unsupported `warroom_archive_group`.
  4. `wecom_app` encrypted XML `template_card_event` callback parsing `<SelectedItems>` & refreshing card.
  5. `wecom_aibot` honest omission of `card_update`, 5-second callback window `aibot_respond_update_msg`
     with `selected_items` & RBAC denial, and explicit War Room evidence capture (`timeline` + `action_item`)
     with zero silent capture of ordinary conversation.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import struct
import time
import xml.etree.ElementTree as ET
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import requests
from django.contrib.auth import get_user_model
from django.utils import timezone

from apps.incidents.models import (
    Incident,
    IncidentPostmortem,
    IncidentStatus,
    IncidentTimeline,
    IncidentWarRoom,
    PostmortemActionItem,
    TimelineEventType,
    WarRoomStatus,
)
from apps.notifications.card_spec import build_incident_card_spec
from apps.notifications.card_sync import sync_incident_cards_impl
from apps.notifications.crypto_config import encrypt_channel_config
from apps.notifications.dispatcher import (
    build_incident_notification_context,
    dispatch_channel_notification,
)
from apps.notifications.models import (
    CardSyncStatus,
    IncidentMessageReceipt,
    NotificationChannel,
    NotificationChannelType,
    UserExternalIdentity,
)
from apps.notifications.plugins.wecom_aibot import WeComAIBotPlugin
from apps.notifications.plugins.wecom_app import WeComAppPlugin
from apps.notifications.plugins.wecom_card import (
    WECOM_RESPONSE_CODE_TTL_SECONDS,
    build_wecom_template_card_from_context,
    build_wecom_template_card_from_spec,
    detect_wecom_evidence_capture,
    parse_wecom_aibot_card_action,
    parse_wecom_xml_card_action,
)
from apps.workspace.models import Workspace, WorkspaceMember, WorkspaceRole

User = get_user_model()
_INC_SEQ = 0


def _mk_response(status_code: int = 200, body: dict | None = None, text: str | None = None):
    resp = MagicMock()
    resp.status_code = status_code
    payload = body if body is not None else {}
    raw = text if text is not None else json.dumps(payload, ensure_ascii=False)
    resp.text = raw
    resp.content = raw.encode("utf-8")
    resp.json.return_value = payload
    resp.headers = {}
    return resp


def _create_incident(ws: Workspace, *, title: str, severity: str = "P1", status: str = IncidentStatus.TRIGGERED, assignee=None):
    global _INC_SEQ
    _INC_SEQ += 1
    return Incident.objects.create(
        workspace=ws,
        incident_no=f"INC-S1904-{_INC_SEQ:04d}",
        group_key=f"gk-s1904-{_INC_SEQ}",
        title=title,
        severity=severity,
        status=status,
        assignee=assignee,
        triggered_at=timezone.now(),
    )


def _encrypt_wecom_xml(aes_key_43: str, corp_id: str, plain_xml: str) -> str:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    aes_key = base64.b64decode(aes_key_43 + "=")
    raw_bytes = plain_xml.encode("utf-8")
    content = b"0123456789abcdef" + struct.pack(">I", len(raw_bytes)) + raw_bytes + corp_id.encode("utf-8")
    pad_len = 32 - (len(content) % 32)
    padded = content + bytes([pad_len] * pad_len)
    cipher = Cipher(algorithms.AES(aes_key), modes.CBC(aes_key[:16]))
    enc = cipher.encryptor()
    return base64.b64encode(enc.update(padded) + enc.finalize()).decode("ascii")


def _sign_wecom(token: str, timestamp: str, nonce: str, encrypted: str) -> str:
    parts = sorted([token, timestamp, nonce, encrypted])
    return hashlib.sha1("".join(parts).encode("utf-8")).hexdigest()


def _create_wecom_app_channel(ws: Workspace, *, name: str = "WeCom App", extra_cfg: dict | None = None):
    aes_key_43 = base64.b64encode(b"A" * 32).decode("ascii").rstrip("=")
    cfg = {
        "corp_id": "ww_s1904_corp",
        "agent_id": "1000042",
        "corp_secret": "wx_super_secret_1904",
        "token": "wx_cb_tok_1904",
        "encoding_aes_key": aes_key_43,
        "default_touser": "alice_wx",
        **(extra_cfg or {}),
    }
    return NotificationChannel.objects.create(
        workspace=ws,
        name=name,
        channel_type=NotificationChannelType.WECOM_APP,
        config=encrypt_channel_config(cfg),
        is_active=True,
    )


def _create_wecom_aibot_channel(ws: Workspace, *, name: str = "WeCom AIBot", extra_cfg: dict | None = None):
    cfg = {
        "bot_id": "bot_s1904",
        "secret": "aibot_secret_1904",
        "chat_type": 2,
        "chatid": "wr_aibot_chat_1",
        "msg_mode": "template_card",
        **(extra_cfg or {}),
    }
    return NotificationChannel.objects.create(
        workspace=ws,
        name=name,
        channel_type=NotificationChannelType.WECOM_AIBOT,
        config=encrypt_channel_config(cfg),
        is_active=True,
    )


@pytest.mark.django_db
def test_wecom_shared_card_rendering_buttons_selection_rbac_and_resolved():
    ws_a = Workspace.objects.create(name="S1904 WS A", slug="s1904-ws-a")
    ws_b = Workspace.objects.create(name="S1904 WS B", slug="s1904-ws-b")

    member_a = User.objects.create(username="s1904_mem_a", name="Alice Member", is_active=True)
    admin_a = User.objects.create(username="s1904_adm_a", name="Bob Admin", is_active=True)
    viewer_a = User.objects.create(username="s1904_view_a", name="Charlie Viewer", is_active=True)
    inactive_a = User.objects.create(username="s1904_inact_a", name="Dave Inactive", is_active=False)
    member_b = User.objects.create(username="s1904_mem_b", name="Eve OtherWS", is_active=True)

    WorkspaceMember.objects.create(workspace=ws_a, user=member_a, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws_a, user=admin_a, role_code=WorkspaceRole.ADMIN)
    WorkspaceMember.objects.create(workspace=ws_a, user=viewer_a, role_code=WorkspaceRole.VIEWER)
    WorkspaceMember.objects.create(workspace=ws_a, user=inactive_a, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws_b, user=member_b, role_code=WorkspaceRole.MEMBER)

    inc = _create_incident(ws_a, title="Gateway 502 spike", severity="P1", assignee=member_a)
    plugin = WeComAppPlugin()
    spec = build_incident_card_spec(inc, capabilities=plugin.manifest.capabilities)
    card = build_wecom_template_card_from_spec(spec)

    assert card["card_type"] == "button_interaction"
    btn_keys = {b["key"] for b in card["button_list"]}
    assert {f"ack:{inc.id}", f"resolve:{inc.id}", f"create_warroom:{inc.id}", f"ai_triage:{inc.id}"}.issubset(btn_keys)

    sel_opts = card["button_selection"]["option_list"]
    assert len(sel_opts) <= 10
    opt_ids = {o["id"] for o in sel_opts}
    assert any(oid.startswith(f"snooze:{inc.id}:") for oid in opt_ids)
    assert any(oid.startswith(f"severity:{inc.id}:") for oid in opt_ids)
    assert f"reassign:{inc.id}:user:{member_a.id}" in opt_ids
    assert f"reassign:{inc.id}:user:{admin_a.id}" in opt_ids
    assert f"reassign:{inc.id}:user:{viewer_a.id}" not in opt_ids
    assert f"reassign:{inc.id}:user:{inactive_a.id}" not in opt_ids
    assert f"reassign:{inc.id}:user:{member_b.id}" not in opt_ids

    # Frozen context preserves original title even after DB mutation (retry fidelity)
    frozen_ctx = build_incident_notification_context(inc, event_type="incident.triggered")
    inc.title = "MUTATED_TITLE_SHOULD_NOT_LEAK"
    inc.save(update_fields=["title"])
    retry_card = build_wecom_template_card_from_context(frozen_ctx, capabilities=plugin.manifest.capabilities)
    assert "Gateway 502 spike" in retry_card["main_title"]["title"]
    assert "MUTATED_TITLE_SHOULD_NOT_LEAK" not in json.dumps(retry_card, ensure_ascii=False)

    # Resolved incident switches to text_notice with postmortem URL
    inc.status = IncidentStatus.RESOLVED
    inc.save(update_fields=["status"])
    res_spec = build_incident_card_spec(inc, capabilities=plugin.manifest.capabilities)
    res_card = build_wecom_template_card_from_spec(res_spec)
    assert res_card["card_type"] == "text_notice"
    assert f"/bubusentry/postmortems?incident_id={inc.id}" in res_card["card_action"]["url"]


@pytest.mark.django_db
def test_wecom_app_auto_receipt_single_use_72h_and_expired_stop_loss():
    ws = Workspace.objects.create(name="S1904 Sync WS", slug="s1904-sync-ws")
    actor = User.objects.create(username="s1904_sync_u", name="Sync User", is_active=True)
    WorkspaceMember.objects.create(workspace=ws, user=actor, role_code=WorkspaceRole.MEMBER)
    UserExternalIdentity.objects.create(user=actor, provider="wecom", external_user_id="alice_wx")

    ch = _create_wecom_app_channel(ws, name="WeCom Sync App")
    inc = _create_incident(ws, title="Payment timeout", severity="P1", assignee=actor)
    ctx = build_incident_notification_context(inc, event_type="incident.triggered")

    with patch("apps.notifications.notifiers.providers.WeComAppNotifier.fetch_access_token", return_value="tok_wx_secret_99"), patch(
        "apps.notifications.notifiers.providers.requests.post",
        return_value=_mk_response(200, {"errcode": 0, "errmsg": "ok", "msgid": "wx_msg_001", "response_code": "rc_once_001"}),
    ):
        log = dispatch_channel_notification(ch, ctx, incident=inc, recipients=[actor], schedule_retry=False)

    assert log.external_message_id == "wx_msg_001"
    # Security (QA19-01): response_code must NOT be leaked in logs or stored in plaintext
    assert "rc_once_001" not in json.dumps(log.delivery_evidence_json or {})
    assert "rc_once_001" not in (log.response_body or "")

    rcpt = IncidentMessageReceipt.objects.get(channel=ch, external_message_id="wx_msg_001")
    assert rcpt.meta["response_code"].startswith("enc::")
    assert "rc_once_001" not in str(rcpt.meta)
    assert rcpt.meta["response_code_used"] is False

    # 1) First state transition consumes single-use response_code via update_template_card
    inc.status = IncidentStatus.ACKNOWLEDGED
    inc.save(update_fields=["status"])
    with patch("apps.notifications.notifiers.providers.WeComAppNotifier.fetch_access_token", return_value="tok_wx_secret_99"), patch(
        "apps.notifications.plugins.wecom_app.requests.post",
        return_value=_mk_response(200, {"errcode": 0, "errmsg": "ok"}),
    ) as mock_update:
        s1 = sync_incident_cards_impl(inc.id)
        assert s1["synced"] == 1
        assert mock_update.call_count == 1
        sent_body = mock_update.call_args.kwargs["json"]
        assert sent_body["response_code"] == "rc_once_001"
        assert sent_body["template_card"]["card_type"] == "button_interaction"

    rcpt.refresh_from_db()
    assert rcpt.sync_status == CardSyncStatus.SYNCED
    assert rcpt.meta["response_code_used"] is True

    # 2) Second state transition sees response_code_used=True -> explicit SKIPPED with ZERO outbound calls
    inc.status = IncidentStatus.RESOLVED
    inc.save(update_fields=["status"])
    with patch("apps.notifications.plugins.wecom_app.requests.post") as mock_update2:
        s2 = sync_incident_cards_impl(inc.id)
        assert s2["skipped"] == 1
        assert mock_update2.call_count == 0
    rcpt.refresh_from_db()
    assert rcpt.sync_status == CardSyncStatus.SKIPPED
    assert "一次性" in rcpt.last_sync_error

    # 3) > 72h TTL receipt -> terminal EXPIRED with ZERO outbound calls
    inc2 = _create_incident(ws, title="Old card TTL", severity="P2")
    rcpt_old = IncidentMessageReceipt.objects.create(
        workspace=ws,
        incident=inc2,
        channel=ch,
        platform="wecom",
        external_message_id="wx_msg_old",
        meta={
            "delivery_mode": "app_card",
            "response_code": "rc_expired_ttl",
            "response_code_issued_at": int(time.time()) - WECOM_RESPONSE_CODE_TTL_SECONDS - 60,
            "response_code_used": False,
        },
    )
    with patch("apps.notifications.plugins.wecom_app.requests.post") as mock_old:
        s_old = sync_incident_cards_impl(inc2.id)
        assert s_old["expired"] == 1
        assert mock_old.call_count == 0
    rcpt_old.refresh_from_db()
    assert rcpt_old.sync_status == CardSyncStatus.EXPIRED

    # 4) WeCom errcode 60140 -> terminal EXPIRED + secret scrubbing on connection error
    inc3 = _create_incident(ws, title="60140 and secret scrub", severity="P2")
    rcpt_err = IncidentMessageReceipt.objects.create(
        workspace=ws,
        incident=inc3,
        channel=ch,
        platform="wecom",
        external_message_id="wx_msg_60140",
        meta={"delivery_mode": "app_card", "response_code": "rc_60140", "response_code_issued_at": int(time.time())},
    )
    with patch("apps.notifications.notifiers.providers.WeComAppNotifier.fetch_access_token", return_value="tok_leak_999"), patch(
        "apps.notifications.plugins.wecom_app.requests.post",
        side_effect=requests.ConnectionError("err tok_leak_999 wx_super_secret_1904"),
    ):
        s_err = sync_incident_cards_impl(inc3.id)
        assert s_err["failed"] == 1
    rcpt_err.refresh_from_db()
    assert "tok_leak_999" not in rcpt_err.last_sync_error
    assert "wx_super_secret_1904" not in rcpt_err.last_sync_error

    with patch("apps.notifications.notifiers.providers.WeComAppNotifier.fetch_access_token", return_value="tok_leak_999"), patch(
        "apps.notifications.plugins.wecom_app.requests.post",
        return_value=_mk_response(200, {"errcode": 60140, "errmsg": "invalid response_code"}),
    ):
        s_60140 = sync_incident_cards_impl(inc3.id)
        assert s_60140["expired"] == 1
    rcpt_err.refresh_from_db()
    assert rcpt_err.sync_status == CardSyncStatus.EXPIRED

    # 5) appchat group markdown receipt (no response_code) -> explicit SKIPPED
    inc4 = _create_incident(ws, title="Appchat no response_code", severity="P2")
    IncidentMessageReceipt.objects.create(
        workspace=ws,
        incident=inc4,
        channel=ch,
        platform="wecom",
        external_message_id="wx_appchat_1",
        chat_id="wr_chat_1",
        meta={"delivery_mode": "appchat"},
    )
    with patch("apps.notifications.plugins.wecom_app.requests.post") as mock_chat:
        s_chat = sync_incident_cards_impl(inc4.id)
        assert s_chat["skipped"] == 1
        assert mock_chat.call_count == 0


@pytest.mark.django_db
def test_wecom_app_warroom_sync_members_rename_and_honest_archive_boundary():
    ws = Workspace.objects.create(name="S1904 WR WS", slug="s1904-wr-ws")
    ch = _create_wecom_app_channel(ws, name="WeCom WR App")
    u1 = User.objects.create(username="s1904_wr_u1", name="U1", is_active=True)
    u2 = User.objects.create(username="s1904_wr_u2", name="U2", is_active=True)
    u3 = User.objects.create(username="s1904_wr_u3", name="U3 Unbound", is_active=True)
    UserExternalIdentity.objects.create(user=u1, provider="wecom", external_user_id="wx_u1")
    UserExternalIdentity.objects.create(user=u2, provider="wecom", external_user_id="wx_u2")

    plugin = WeComAppPlugin()
    cfg = ch.get_decrypted_config()
    assert plugin.has_capability("warroom_sync_members") is True
    assert plugin.has_capability("warroom_rename_group") is True
    # Honest boundary: WeCom appchat has no delete/archive API
    assert plugin.has_capability("warroom_archive_group") is False
    assert plugin.archive_warroom_group(ch, cfg, chat_id="wr_wx_1").status == "skipped"

    with patch("apps.notifications.notifiers.providers.WeComAppNotifier.fetch_access_token", return_value="tok_wr_wx"), patch(
        "apps.notifications.plugins.wecom_app.requests.post",
        return_value=_mk_response(200, {"errcode": 0, "errmsg": "ok"}),
    ) as mock_post:
        res_sync = plugin.sync_warroom_members(ch, cfg, chat_id="wr_wx_1", members=[u1, u2, u3])
        assert res_sync.ok is True
        assert res_sync.added_count == 2
        assert res_sync.skipped_count == 1
        sync_json = mock_post.call_args.kwargs["json"]
        assert sync_json == {"chatid": "wr_wx_1", "add_user_list": ["wx_u1", "wx_u2"]}
        assert "del_user_list" not in sync_json
        assert isinstance(mock_post.call_args.kwargs["timeout"], tuple)

        res_ren = plugin.rename_warroom_group(ch, cfg, chat_id="wr_wx_1", new_name="[已恢复] P1 Checkout")
        assert res_ren.ok is True
        assert res_ren.status == "applied"
        assert mock_post.call_args.kwargs["json"] == {"chatid": "wr_wx_1", "name": "[已恢复] P1 Checkout"}


@pytest.mark.django_db
def test_wecom_app_http_callback_xml_selected_items_and_card_refresh():
    ws = Workspace.objects.create(name="S1904 CB WS", slug="s1904-cb-ws")
    ch = _create_wecom_app_channel(ws, name="WeCom CB App")
    cfg = ch.get_decrypted_config()

    member = User.objects.create(username="s1904_cb_mem", name="CB Member", is_active=True)
    WorkspaceMember.objects.create(workspace=ws, user=member, role_code=WorkspaceRole.MEMBER)
    UserExternalIdentity.objects.create(user=member, provider="wecom", external_user_id="cb_member_wx")
    inc = _create_incident(ws, title="MQ lag alert", severity="P2", assignee=member)

    inner_xml = (
        f"<xml>"
        f"<FromUserName><![CDATA[cb_member_wx]]></FromUserName>"
        f"<Event><![CDATA[template_card_event]]></Event>"
        f"<EventKey><![CDATA[quick_action:{inc.id}]]></EventKey>"
        f"<TaskId><![CDATA[bs-inc-{inc.id}-100]]></TaskId>"
        f"<ResponseCode><![CDATA[rc_cb_fresh_01]]></ResponseCode>"
        f"<SelectedItems><SelectedItem>"
        f"<QuestionKey><![CDATA[quick_action:{inc.id}]]></QuestionKey>"
        f"<OptionIds><OptionId><![CDATA[snooze:{inc.id}:60]]></OptionId></OptionIds>"
        f"</SelectedItem></SelectedItems>"
        f"</xml>"
    )
    assert parse_wecom_xml_card_action(ET.fromstring(inner_xml)) == f"snooze:{inc.id}:60"

    encrypted = _encrypt_wecom_xml(cfg["encoding_aes_key"], cfg["corp_id"], inner_xml)
    ts, nonce = "1700000000", "nonce123"
    sig = _sign_wecom(cfg["token"], ts, nonce, encrypted)
    outer_body = f"<xml><Encrypt><![CDATA[{encrypted}]]></Encrypt></xml>".encode("utf-8")

    plugin = WeComAppPlugin()
    intent = plugin.parse_http_callback(
        ch,
        cfg,
        method="POST",
        query_params={"msg_signature": sig, "timestamp": ts, "nonce": nonce},
        headers={},
        raw_body=outer_body,
    )
    assert intent.kind == "card_action"
    assert intent.action_key == f"snooze:{inc.id}:60"
    assert intent.post_action_meta["response_code"] == "rc_cb_fresh_01"

    from apps.notifications.plugins.inbound import execute_inbound_intent

    outcome = execute_inbound_intent(ch, plugin, intent)
    assert outcome["ok"] is True
    inc.refresh_from_db()
    assert inc.snoozed_until is not None

    with patch("apps.notifications.notifiers.providers.WeComAppNotifier.update_card_status") as mock_upd:
        status_code, body, ctype = plugin.format_http_callback_response(ch, cfg, intent=intent, outcome=outcome)
        assert status_code == 200 and body == "success"
        mock_upd.assert_called_once()
        assert mock_upd.call_args.args[1] == "rc_cb_fresh_01"
        assert isinstance(mock_upd.call_args.kwargs.get("template_card"), dict)


@pytest.mark.django_db(transaction=True)
def test_wecom_aibot_honest_capabilities_5s_callback_and_explicit_evidence_capture():
    ws = Workspace.objects.create(name="S1904 AIBot WS", slug="s1904-aibot-ws")
    ch = _create_wecom_aibot_channel(ws, name="WeCom AIBot")
    member = User.objects.create(username="s1904_ai_mem", name="AIBot Member", is_active=True)
    viewer = User.objects.create(username="s1904_ai_view", name="AIBot Viewer", is_active=True)
    WorkspaceMember.objects.create(workspace=ws, user=member, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws, user=viewer, role_code=WorkspaceRole.VIEWER)
    UserExternalIdentity.objects.create(user=member, provider="wecom", external_user_id="ai_mem_wx")
    UserExternalIdentity.objects.create(user=viewer, provider="wecom", external_user_id="ai_view_wx")

    inc = _create_incident(ws, title="DB replica lag", severity="P1", assignee=member)
    pm = IncidentPostmortem.objects.create(workspace=ws, incident=inc, title="PM Replica Lag")
    IncidentWarRoom.objects.create(
        workspace=ws,
        incident=inc,
        channel=ch,
        platform="wecom",
        chat_name="WR Replica",
        chat_id="wr_aibot_chat_1",
        status=WarRoomStatus.ACTIVE,
    )

    plugin = WeComAIBotPlugin()
    # Honest boundary: AI Bot WS does not support unsolicited cross-entry card_update
    assert plugin.has_capability("card_update") is False
    assert plugin.has_capability("warroom_archive_group") is False

    # Verify JSON selected_items parser & explicit capture detector
    assert (
        parse_wecom_aibot_card_action(
            {
                "event_key": f"quick_action:{inc.id}",
                "selected_items": {
                    "selected_item": [{"question_key": "quick_action", "option_ids": {"option_id": [f"severity:{inc.id}:P0"]}}]
                },
            }
        )
        == f"severity:{inc.id}:P0"
    )
    assert detect_wecom_evidence_capture("大家先看看日志") == (None, "")
    assert detect_wecom_evidence_capture("@机器人 收录 主从延迟 12s") == ("timeline", "主从延迟 12s")
    assert detect_wecom_evidence_capture("@机器人 记入改进项 增加主从熔断告警") == ("action_item", "增加主从熔断告警")

    # 1) 5-second callback window: VIEWER denied, MEMBER severity picker updates incident & sends refreshed card
    fake_ws = MagicMock()
    fake_ws.send = AsyncMock()

    asyncio.run(
        plugin._handle_event_callback(
            ch.id,
            fake_ws,
            "req_view_1",
            {
                "chattype": "group",
                "chatid": "wr_aibot_chat_1",
                "from": {"userid": "ai_view_wx"},
                "event": {
                    "eventtype": "template_card_event",
                    "template_card_event": {
                        "event_key": f"quick_action:{inc.id}",
                        "task_id": "bs-aibot-task-1",
                        "selected_items": {
                            "selected_item": [{"option_ids": {"option_id": [f"severity:{inc.id}:P0"]}}]
                        },
                    },
                },
            },
        )
    )
    inc.refresh_from_db()
    assert inc.severity == "P1"
    view_frame = json.loads(fake_ws.send.call_args.args[0])
    assert view_frame["cmd"] == "aibot_respond_msg"
    assert view_frame["headers"]["req_id"] == "req_view_1"

    fake_ws.send.reset_mock()
    asyncio.run(
        plugin._handle_event_callback(
            ch.id,
            fake_ws,
            "req_mem_1",
            {
                "chattype": "group",
                "chatid": "wr_aibot_chat_1",
                "from": {"userid": "ai_mem_wx"},
                "event": {
                    "eventtype": "template_card_event",
                    "template_card_event": {
                        "event_key": f"quick_action:{inc.id}",
                        "task_id": "bs-aibot-task-1",
                        "selected_items": {
                            "selected_item": [{"option_ids": {"option_id": [f"severity:{inc.id}:P0"]}}]
                        },
                    },
                },
            },
        )
    )
    inc.refresh_from_db()
    assert inc.severity == "P0"
    mem_frame = json.loads(fake_ws.send.call_args.args[0])
    assert mem_frame["cmd"] == "aibot_respond_update_msg"
    assert "[P0]" in mem_frame["body"]["template_card"]["main_title"]["title"]

    # 2) Explicit War Room evidence capture via aibot_msg_callback (ordinary chat ignored!)
    before_comment_cnt = IncidentTimeline.objects.filter(
        incident=inc, event_type=TimelineEventType.COMMENTED
    ).count()
    fake_ws.send.reset_mock()
    asyncio.run(
        plugin._handle_msg_callback(
            ch.id,
            fake_ws,
            "req_chat_normal",
            {
                "chattype": "group",
                "chatid": "wr_aibot_chat_1",
                "msgid": "msg_norm_1",
                "from": {"userid": "ai_mem_wx"},
                "text": {"content": "大家先看看数据库慢查询"},
            },
            auto_reply_bind=False,
        )
    )
    assert IncidentTimeline.objects.filter(incident=inc, event_type=TimelineEventType.COMMENTED).count() == before_comment_cnt

    fake_ws.send.reset_mock()
    asyncio.run(
        plugin._handle_msg_callback(
            ch.id,
            fake_ws,
            "req_cap_tl",
            {
                "chattype": "group",
                "chatid": "wr_aibot_chat_1",
                "msgid": "msg_cap_1",
                "from": {"userid": "ai_mem_wx"},
                "text": {"content": "@机器人 收录 主从同步延迟飙升至 12s"},
            },
            auto_reply_bind=False,
        )
    )
    assert IncidentTimeline.objects.filter(incident=inc, event_type=TimelineEventType.COMMENTED).count() == before_comment_cnt + 1
    assert fake_ws.send.call_count == 1
    assert "已将消息收录" in fake_ws.send.call_args.args[0]

    # Duplicate msgid is idempotent
    asyncio.run(
        plugin._handle_msg_callback(
            ch.id,
            fake_ws,
            "req_cap_tl_dup",
            {
                "chattype": "group",
                "chatid": "wr_aibot_chat_1",
                "msgid": "msg_cap_1",
                "from": {"userid": "ai_mem_wx"},
                "text": {"content": "@机器人 收录 主从同步延迟飙升至 12s"},
            },
            auto_reply_bind=False,
        )
    )
    assert IncidentTimeline.objects.filter(incident=inc, event_type=TimelineEventType.COMMENTED).count() == before_comment_cnt + 1

    # Explicit action_item capture creates PostmortemActionItem
    asyncio.run(
        plugin._handle_msg_callback(
            ch.id,
            fake_ws,
            "req_cap_ai",
            {
                "chattype": "group",
                "chatid": "wr_aibot_chat_1",
                "msgid": "msg_cap_2",
                "from": {"userid": "ai_mem_wx"},
                "text": {"content": "@机器人 记入改进项 增加主从延迟熔断告警"},
            },
            auto_reply_bind=False,
        )
    )
    assert PostmortemActionItem.objects.filter(postmortem=pm).count() == 1
    assert "熔断告警" in PostmortemActionItem.objects.get(postmortem=pm).title
