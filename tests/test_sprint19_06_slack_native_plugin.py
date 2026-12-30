"""
Sprint 19-06 Regression Suite: Native Slack App Plugin (`slack_app`, Socket Mode & HTTP Dual-Mode).

Covers:
  1. Block Kit rendering from `IncidentCardSpec`: buttons + `static_select` pickers (`snooze` /
     `severity` / `reassign` strictly filtered to active workspace MEMBER+ users), channel name
     sanitization, frozen-context retry fidelity, and resolved postmortem CTA.
  2. Auto-receipt recording for channel & DM (`conversations.open` -> `chat.postMessage`),
     in-place refresh via `chat.update` & unchanged-hash skip, expired stop-loss (`message_not_found`),
     and full `bot_token` secret scrubbing.
  3. War Room channel full lifecycle: `conversations.create` (public & private toggle) + initial
     invite, `conversations.invite` (add-only & `already_in_channel` idempotency),
     `conversations.rename`, and `conversations.archive`.
  4. HTTP dual-mode callback: `X-Slack-Signature` HMAC verification + ±5min replay guard,
     `url_verification` challenge, form-encoded `block_actions` (`VIEWER` denied, `MEMBER` allowed
     + live `chat.update` refresh).
  5. Socket Mode envelope handling: `interactive` (`block_actions`) + `events_api` (`reaction_added`
     with configurable `capture_emoji_types` default `pushpin`, empty-string disable, idempotent dedup,
     and explicit `app_mention` capture for `timeline` + `action_item` with ordinary chat ignored).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from unittest.mock import MagicMock, patch
from urllib.parse import urlencode

import pytest
import requests
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient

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
from apps.notifications.plugins.slack_api import verify_slack_signature
from apps.notifications.plugins.slack_app import SlackAppPlugin
from apps.notifications.plugins.slack_blocks import (
    build_slack_blocks_from_spec,
    build_slack_message_from_context,
    detect_slack_evidence_capture,
    parse_slack_capture_emoji_types,
    sanitize_slack_channel_name,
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
        incident_no=f"INC-S1906-{_INC_SEQ:04d}",
        group_key=f"gk-s1906-{_INC_SEQ}",
        title=title,
        severity=severity,
        status=status,
        assignee=assignee,
        triggered_at=timezone.now(),
    )


def _create_slack_channel(ws: Workspace, *, name: str = "Slack Ops", extra_cfg: dict | None = None):
    cfg = {
        "bot_token": "xoxb_super_secret_1906",
        "app_token": "xapp_super_secret_1906",
        "signing_secret": "slack_signing_secret_1906",
        "channel_id": "C_OPS_1906",
        "warroom_is_private": False,
        "capture_emoji_types": "pushpin",
        "api_base": "https://slack.com/api",
        **(extra_cfg or {}),
    }
    return NotificationChannel.objects.create(
        workspace=ws,
        name=name,
        channel_type=NotificationChannelType.SLACK_APP,
        config=encrypt_channel_config(cfg),
        is_active=True,
    )


def _sign_slack(secret: str, ts: str, raw_body: bytes) -> str:
    return "v0=" + hmac.new(secret.encode("utf-8"), f"v0:{ts}:".encode("utf-8") + raw_body, hashlib.sha256).hexdigest()


@pytest.mark.django_db
def test_slack_block_kit_rendering_rbac_channel_name_and_retry_fidelity(settings):
    settings.BUBUSENTRY_WEB_BASE_URL = "https://ops.example.com"
    ws_a = Workspace.objects.create(name="S1906 WS A", slug="s1906-ws-a")
    ws_b = Workspace.objects.create(name="S1906 WS B", slug="s1906-ws-b")

    member_a = User.objects.create(username="s1906_mem_a", name="Alice Member", is_active=True)
    admin_a = User.objects.create(username="s1906_adm_a", name="Bob Admin", is_active=True)
    viewer_a = User.objects.create(username="s1906_view_a", name="Charlie Viewer", is_active=True)
    inactive_a = User.objects.create(username="s1906_inact_a", name="Dave Inactive", is_active=False)
    member_b = User.objects.create(username="s1906_mem_b", name="Eve OtherWS", is_active=True)

    WorkspaceMember.objects.create(workspace=ws_a, user=member_a, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws_a, user=admin_a, role_code=WorkspaceRole.ADMIN)
    WorkspaceMember.objects.create(workspace=ws_a, user=viewer_a, role_code=WorkspaceRole.VIEWER)
    WorkspaceMember.objects.create(workspace=ws_a, user=inactive_a, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws_b, user=member_b, role_code=WorkspaceRole.MEMBER)

    inc = _create_incident(ws_a, title="Billing API 5xx surge", severity="P1", assignee=member_a)
    plugin = SlackAppPlugin()
    spec = build_incident_card_spec(inc, capabilities=plugin.manifest.capabilities)
    fallback_txt, blocks = build_slack_blocks_from_spec(spec)

    assert "[P1]" in fallback_txt
    action_blocks = [b for b in blocks if b.get("type") == "actions"]
    assert len(action_blocks) == 2

    btn_vals = {el.get("value") for el in action_blocks[0]["elements"] if el.get("value")}
    assert {f"ack:{inc.id}", f"resolve:{inc.id}", f"create_warroom:{inc.id}", f"ai_triage:{inc.id}"}.issubset(btn_vals)

    pickers = {el["action_id"]: el for el in action_blocks[1]["elements"]}
    reassign_vals = {o["value"] for o in pickers[f"bubu_reassign_{inc.id}"]["options"]}
    assert f"reassign:{inc.id}:user:{member_a.id}" in reassign_vals
    assert f"reassign:{inc.id}:user:{admin_a.id}" in reassign_vals
    assert f"reassign:{inc.id}:user:{viewer_a.id}" not in reassign_vals
    assert f"reassign:{inc.id}:user:{inactive_a.id}" not in reassign_vals
    assert f"reassign:{inc.id}:user:{member_b.id}" not in reassign_vals

    # Channel name sanitization strictly enforces Slack rules
    clean_cn = sanitize_slack_channel_name("P1 核心支付网关异常 INC-2026-001")
    assert clean_cn.startswith("inc-")
    assert len(clean_cn) <= 80
    assert re.fullmatch(r"[a-z0-9-]+", clean_cn)

    # Frozen context preserves original title after live DB mutation (retry fidelity)
    frozen_ctx = build_incident_notification_context(inc, event_type="incident.triggered")
    inc.title = "MUTATED_SLACK_TITLE_NO_LEAK"
    inc.save(update_fields=["title"])
    fb_retry, blocks_retry = build_slack_message_from_context(frozen_ctx, capabilities=plugin.manifest.capabilities)
    assert "Billing API 5xx surge" in fb_retry
    assert "MUTATED_SLACK_TITLE_NO_LEAK" not in json.dumps(blocks_retry, ensure_ascii=False)

    # Resolved incident removes pickers and links View Postmortem
    inc.status = IncidentStatus.RESOLVED
    inc.save(update_fields=["status"])
    res_spec = build_incident_card_spec(inc, capabilities=plugin.manifest.capabilities)
    _, res_blocks = build_slack_blocks_from_spec(res_spec)
    res_actions = [b for b in res_blocks if b.get("type") == "actions"]
    assert len(res_actions) == 1
    assert any(f"/bubusentry/postmortems?incident_id={inc.id}" in el.get("url", "") for el in res_actions[0]["elements"])


@pytest.mark.django_db
def test_slack_auto_receipt_chat_update_dm_open_expired_and_secret_scrubbing():
    ws = Workspace.objects.create(name="S1906 Sync WS", slug="s1906-sync-ws")
    actor = User.objects.create(username="s1906_sync_u", name="Slack Sync U", is_active=True)
    WorkspaceMember.objects.create(workspace=ws, user=actor, role_code=WorkspaceRole.MEMBER)
    UserExternalIdentity.objects.create(user=actor, provider="slack", external_user_id="U_DM_ACTOR")

    ch_chan = _create_slack_channel(ws, name="Slack Channel", extra_cfg={"channel_id": "C_OPS_SYNC"})
    ch_dm = _create_slack_channel(ws, name="Slack DM", extra_cfg={"channel_id": ""})
    inc = _create_incident(ws, title="Checkout queue stalled", severity="P1", assignee=actor)
    ctx = build_incident_notification_context(inc, event_type="incident.triggered")

    with patch(
        "apps.notifications.plugins.slack_app.requests.post",
        side_effect=[
            _mk_response(200, {"ok": True, "channel": "C_OPS_SYNC", "ts": "1700000001.000100"}),
            _mk_response(200, {"ok": True, "channel": {"id": "D_DM_001"}}),
            _mk_response(200, {"ok": True, "channel": "D_DM_001", "ts": "1700000002.000200"}),
        ],
    ):
        log_ch = dispatch_channel_notification(ch_chan, ctx, incident=inc, recipients=[actor], schedule_retry=False)
        log_dm = dispatch_channel_notification(ch_dm, ctx, incident=inc, recipients=[actor], schedule_retry=False)

    assert log_ch.external_message_id == "1700000001.000100"
    assert log_dm.external_message_id == "1700000002.000200"

    r_ch = IncidentMessageReceipt.objects.get(channel=ch_chan, external_message_id="1700000001.000100")
    assert r_ch.meta == {"slack_channel": "C_OPS_SYNC", "slack_ts": "1700000001.000100"}
    r_dm = IncidentMessageReceipt.objects.get(channel=ch_dm, external_message_id="1700000002.000200")
    assert r_dm.meta == {"slack_channel": "D_DM_001", "slack_ts": "1700000002.000200"}

    # Acknowledge incident -> chat.update refreshes both cards in place
    inc.status = IncidentStatus.ACKNOWLEDGED
    inc.save(update_fields=["status"])
    with patch(
        "apps.notifications.plugins.slack_app.requests.post",
        return_value=_mk_response(200, {"ok": True, "channel": "C_OPS_SYNC", "ts": "1700000001.000100"}),
    ) as mock_upd:
        s1 = sync_incident_cards_impl(inc.id)
        assert s1["synced"] == 2
        assert mock_upd.call_count == 2
        assert mock_upd.call_args_list[0].args[0].endswith("/chat.update")

        # Second sync with identical state skips both via content_hash
        s2 = sync_incident_cards_impl(inc.id)
        assert s2["skipped"] == 2
        assert mock_upd.call_count == 2

    # ConnectionError scrubs bot_token; message_not_found marks terminal EXPIRED
    inc.status = IncidentStatus.RESOLVED
    inc.save(update_fields=["status"])
    with patch(
        "apps.notifications.plugins.slack_app.requests.post",
        side_effect=requests.ConnectionError("leak xoxb_super_secret_1906"),
    ):
        s_err = sync_incident_cards_impl(inc.id)
        assert s_err["failed"] == 2
    r_ch.refresh_from_db()
    assert "xoxb_super_secret_1906" not in r_ch.last_sync_error

    with patch(
        "apps.notifications.plugins.slack_app.requests.post",
        return_value=_mk_response(200, {"ok": False, "error": "message_not_found"}),
    ) as mock_exp:
        s_exp = sync_incident_cards_impl(inc.id)
        assert s_exp["expired"] == 2
        r_ch.refresh_from_db()
        assert r_ch.sync_status == CardSyncStatus.EXPIRED

        # Subsequent sync makes ZERO outbound calls for EXPIRED receipts
        sync_incident_cards_impl(inc.id)
        assert mock_exp.call_count == 2


@pytest.mark.django_db
def test_slack_warroom_channel_full_lifecycle_public_and_private():
    ws = Workspace.objects.create(name="S1906 WR WS", slug="s1906-wr-ws")
    ch = _create_slack_channel(ws, name="Slack WR", extra_cfg={"warroom_is_private": True})
    u1 = User.objects.create(username="s1906_wr_u1", name="U1", is_active=True)
    u2 = User.objects.create(username="s1906_wr_u2", name="U2", is_active=True)
    u3 = User.objects.create(username="s1906_wr_u3", name="U3 Unbound", is_active=True)
    UserExternalIdentity.objects.create(user=u1, provider="slack", external_user_id="U_SLACK_1")
    UserExternalIdentity.objects.create(user=u2, provider="slack", external_user_id="U_SLACK_2")

    plugin = SlackAppPlugin()
    cfg = ch.get_decrypted_config()

    with patch(
        "apps.notifications.plugins.slack_app.requests.post",
        side_effect=[
            _mk_response(200, {"ok": True, "channel": {"id": "C_WR_PRIV_1"}}),
            _mk_response(200, {"ok": True}),
            _mk_response(200, {"ok": False, "error": "already_in_channel"}),
            _mk_response(200, {"ok": True}),
            _mk_response(200, {"ok": False, "error": "already_archived"}),
        ],
    ) as mock_post:
        cr = plugin.create_warroom_group(ch, cfg, chat_name="INC-1906 Checkout Outage", members=[u1, u2, u3])
        assert cr.remote_created is True and cr.chat_id == "C_WR_PRIV_1"
        assert mock_post.call_args_list[0].kwargs["json"]["is_private"] is True
        assert mock_post.call_args_list[1].args[0].endswith("/conversations.invite")

        sr = plugin.sync_warroom_members(ch, cfg, chat_id="C_WR_PRIV_1", members=[u1, u2, u3])
        assert sr.ok is True and sr.added_count == 2 and sr.skipped_count == 1

        rr = plugin.rename_warroom_group(ch, cfg, chat_id="C_WR_PRIV_1", new_name="resolved-inc-1906")
        assert rr.ok is True and rr.status == "applied"
        assert mock_post.call_args_list[3].args[0].endswith("/conversations.rename")

        ar = plugin.archive_warroom_group(ch, cfg, chat_id="C_WR_PRIV_1")
        assert ar.ok is True and ar.status == "applied"
        assert mock_post.call_args_list[4].args[0].endswith("/conversations.archive")
        for call in mock_post.call_args_list:
            assert isinstance(call.kwargs["timeout"], tuple)


@pytest.mark.django_db
def test_slack_http_callback_signature_replay_challenge_and_block_actions():
    ws = Workspace.objects.create(name="S1906 HTTP WS", slug="s1906-http-ws")
    ch = _create_slack_channel(ws, name="Slack HTTP")
    cfg = ch.get_decrypted_config()
    member = User.objects.create(username="s1906_http_mem", name="HTTP Member", is_active=True)
    viewer = User.objects.create(username="s1906_http_view", name="HTTP Viewer", is_active=True)
    WorkspaceMember.objects.create(workspace=ws, user=member, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws, user=viewer, role_code=WorkspaceRole.VIEWER)
    UserExternalIdentity.objects.create(user=member, provider="slack", external_user_id="U_HTTP_MEM")
    UserExternalIdentity.objects.create(user=viewer, provider="slack", external_user_id="U_HTTP_VIEW")

    inc = _create_incident(ws, title="HTTP callback test", severity="P2", assignee=member)
    now_ts = str(int(time.time()))
    stale_ts = str(int(time.time()) - 600)

    # Signature unit check: valid, tampered, stale replay
    sample_raw = b'{"type":"url_verification","challenge":"ch_123"}'
    good_sig = _sign_slack(cfg["signing_secret"], now_ts, sample_raw)
    stale_sig = _sign_slack(cfg["signing_secret"], stale_ts, sample_raw)
    assert verify_slack_signature(cfg["signing_secret"], now_ts, good_sig, sample_raw) is True
    assert verify_slack_signature(cfg["signing_secret"], now_ts, good_sig, b"tampered") is False
    assert verify_slack_signature(cfg["signing_secret"], stale_ts, stale_sig, sample_raw) is False

    pub = APIClient()
    url = f"/api/v1/callbacks/slack/{ch.id}/"

    # 1) Invalid signature -> 403
    r_bad = pub.post(url, data=sample_raw, content_type="application/json", HTTP_X_SLACK_REQUEST_TIMESTAMP=now_ts, HTTP_X_SLACK_SIGNATURE="v0=bad")
    assert r_bad.status_code == 403

    # 2) url_verification challenge -> 200 JSON challenge
    r_ch = pub.post(url, data=sample_raw, content_type="application/json", HTTP_X_SLACK_REQUEST_TIMESTAMP=now_ts, HTTP_X_SLACK_SIGNATURE=good_sig)
    assert r_ch.status_code == 200 and r_ch.json() == {"challenge": "ch_123"}

    # 3) Form-encoded block_actions static_select (VIEWER denied, MEMBER snoozes + chat.update)
    def _post_block_action(uid: str, action_obj: dict):
        raw = urlencode(
            {
                "payload": json.dumps(
                    {
                        "type": "block_actions",
                        "user": {"id": uid},
                        "channel": {"id": "C_OPS_1906"},
                        "message": {"ts": "1700000100.000100"},
                        "actions": [action_obj],
                    }
                )
            }
        ).encode("utf-8")
        sig = _sign_slack(cfg["signing_secret"], now_ts, raw)
        return pub.post(
            url,
            data=raw,
            content_type="application/x-www-form-urlencoded",
            HTTP_X_SLACK_REQUEST_TIMESTAMP=now_ts,
            HTTP_X_SLACK_SIGNATURE=sig,
        )

    r_v = _post_block_action("U_HTTP_VIEW", {"type": "static_select", "selected_option": {"value": f"snooze:{inc.id}:60"}})
    assert r_v.status_code == 200
    inc.refresh_from_db()
    assert inc.snoozed_until is None

    with patch("apps.notifications.plugins.slack_app.requests.post", return_value=_mk_response(200, {"ok": True})) as mock_upd:
        r_m = _post_block_action("U_HTTP_MEM", {"type": "static_select", "selected_option": {"value": f"snooze:{inc.id}:60"}})
        assert r_m.status_code == 200
        inc.refresh_from_db()
        assert inc.snoozed_until is not None
        assert mock_upd.call_count == 1
        assert mock_upd.call_args.args[0].endswith("/chat.update")


@pytest.mark.django_db
def test_slack_socket_mode_envelope_reaction_capture_and_explicit_mention_capture():
    ws = Workspace.objects.create(name="S1906 Socket WS", slug="s1906-socket-ws")
    ch = _create_slack_channel(ws, name="Slack Socket")
    member = User.objects.create(username="s1906_sk_mem", name="Socket Member", is_active=True)
    viewer = User.objects.create(username="s1906_sk_view", name="Socket Viewer", is_active=True)
    WorkspaceMember.objects.create(workspace=ws, user=member, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws, user=viewer, role_code=WorkspaceRole.VIEWER)
    UserExternalIdentity.objects.create(user=member, provider="slack", external_user_id="U_SK_MEM")
    UserExternalIdentity.objects.create(user=viewer, provider="slack", external_user_id="U_SK_VIEW")

    inc = _create_incident(ws, title="Kafka consumer lag", severity="P2", assignee=member)
    pm = IncidentPostmortem.objects.create(workspace=ws, incident=inc, title="PM Kafka Lag")
    IncidentWarRoom.objects.create(
        workspace=ws,
        incident=inc,
        channel=ch,
        platform="slack",
        chat_name="WR Kafka",
        chat_id="C_WR_SLACK_1",
        status=WarRoomStatus.ACTIVE,
    )
    plugin = SlackAppPlugin()

    # 1) Socket Mode interactive envelope updates severity and refreshes card
    with patch("apps.notifications.plugins.slack_app.requests.post", return_value=_mk_response(200, {"ok": True})) as mock_upd:
        res_int = plugin.handle_socket_envelope(
            ch.id,
            {
                "type": "interactive",
                "envelope_id": "env_1",
                "payload": {
                    "type": "block_actions",
                    "user": {"id": "U_SK_MEM"},
                    "channel": {"id": "C_WR_SLACK_1"},
                    "message": {"ts": "1700000200.000100"},
                    "actions": [{"type": "static_select", "selected_option": {"value": f"severity:{inc.id}:P0"}}],
                },
            },
        )
        assert res_int["handled"] is True
        inc.refresh_from_db()
        assert inc.severity == "P0"
        assert mock_upd.call_count == 1

    # 2) Socket Mode reaction_added (pushpin) captures timeline; non-configured emoji & VIEWER blocked
    assert parse_slack_capture_emoji_types({}) == {"pushpin"}
    assert parse_slack_capture_emoji_types({"capture_emoji_types": ""}) == set()
    before_cnt = IncidentTimeline.objects.filter(incident=inc, event_type=TimelineEventType.COMMENTED).count()

    def _react_env(reaction: str, user: str, ts: str = "1700000300.000100"):
        return {
            "type": "events_api",
            "payload": {
                "type": "event_callback",
                "event": {
                    "type": "reaction_added",
                    "user": user,
                    "reaction": reaction,
                    "item": {"type": "message", "channel": "C_WR_SLACK_1", "ts": ts},
                },
            },
        }

    with patch(
        "apps.notifications.plugins.slack_app.requests.get",
        return_value=_mk_response(
            200, {"ok": True, "messages": [{"ts": "1700000300.000100", "text": "Broker-3 disk IO saturated"}]}
        ),
    ) as mock_get:
        assert plugin.handle_socket_envelope(ch.id, _react_env("thumbsup", "U_SK_MEM"))["handled"] is False
        assert mock_get.call_count == 0

        assert plugin.handle_socket_envelope(ch.id, _react_env("pushpin", "U_SK_VIEW"))["handled"] is False
        assert IncidentTimeline.objects.filter(incident=inc, event_type=TimelineEventType.COMMENTED).count() == before_cnt

        r_ok1 = plugin.handle_socket_envelope(ch.id, _react_env("pushpin", "U_SK_MEM"))
        assert r_ok1["handled"] is True
        assert IncidentTimeline.objects.filter(incident=inc, event_type=TimelineEventType.COMMENTED).count() == before_cnt + 1

        # Duplicate reaction on same ts is idempotent
        r_ok2 = plugin.handle_socket_envelope(ch.id, _react_env("pushpin", "U_SK_MEM"))
        assert r_ok2["outcome"]["idempotent_replay"] is True
        assert IncidentTimeline.objects.filter(incident=inc, event_type=TimelineEventType.COMMENTED).count() == before_cnt + 1

    # 3) Explicit app_mention capture (ordinary chat ignored!)
    assert detect_slack_evidence_capture("let's check the metrics") == (None, "")
    cur_cnt = IncidentTimeline.objects.filter(incident=inc, event_type=TimelineEventType.COMMENTED).count()

    def _mention_env(text: str, ts: str):
        return {
            "type": "events_api",
            "payload": {
                "type": "event_callback",
                "event": {"type": "app_mention", "user": "U_SK_MEM", "channel": "C_WR_SLACK_1", "text": text, "ts": ts},
            },
        }

    plugin.handle_socket_envelope(ch.id, _mention_env("<@U_BOT> let's check broker metrics", "1700000400.1"))
    assert IncidentTimeline.objects.filter(incident=inc, event_type=TimelineEventType.COMMENTED).count() == cur_cnt

    r_tl = plugin.handle_socket_envelope(ch.id, _mention_env("<@U_BOT> capture Broker-3 partition imbalance", "1700000400.2"))
    assert r_tl["handled"] is True and r_tl["kind"] == "evidence_capture"
    assert IncidentTimeline.objects.filter(incident=inc, event_type=TimelineEventType.COMMENTED).count() == cur_cnt + 1

    r_ai = plugin.handle_socket_envelope(ch.id, _mention_env("<@U_BOT> 记入改进项 Add Kafka partition skew alert", "1700000400.3"))
    assert r_ai["handled"] is True and r_ai["kind"] == "evidence_capture"
    assert PostmortemActionItem.objects.filter(postmortem=pm).count() == 1
    assert "Kafka partition skew" in PostmortemActionItem.objects.get(postmortem=pm).title
