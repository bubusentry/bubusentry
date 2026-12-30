"""
Sprint 19-03 Regression Suite: Feishu WebSocket Plugin Full Capabilities Benchmark (`feishu_ws`).

Covers:
  1. `build_feishu_card_from_spec`: Card-First buttons + `select_static` pickers (snooze/severity/reassign),
     workspace MEMBER+ candidate filtering (zero VIEWER/inactive/cross-workspace leakage),
     graceful omission without CMDB/AI/Change/WarRoom, resolved postmortem CTA, backtick sanitization.
  2. Vendor-agnostic `dispatcher.py` auto-receipt recording (`IncidentMessageReceipt`) for chat & DM
     cards + end-to-end `sync_incident_cards_impl` in-place `PATCH` refresh & unchanged-hash skip.
  3. `PATCH` expired/withdrawn stop-loss (`230011` / HTTP 404 -> `EXPIRED`) and secret scrubbing on error.
  4. War Room chat REST capabilities: `sync_warroom_members` (`open_id` / `user_id` grouping +
     `invalid_id_list` deduction), `rename_warroom_group`, `archive_warroom_group` with explicit timeouts.
  5. Inbound `handle_inbound_event`: `select_static` pickers (`snooze`, `severity`, `reassign`),
     `create_warroom` & `ai_triage` buttons + `VIEWER` denial.
  6. Explicit War Room evidence capture: `im.message.reaction.created_v1` (configurable
     `capture_emoji_types`, default `PIN`, empty-string disable, idempotent dedup, bot/VIEWER guard)
     and quoted-reply explicit capture (`timeline` + `action_item`, normal chat ignored).
"""
from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
import requests
from django.contrib.auth import get_user_model
from django.utils import timezone

from apps.incidents.models import (
    Incident,
    IncidentPostmortem,
    IncidentStatus,
    IncidentTimeline,
    TimelineEventType,
    IncidentWarRoom,
    PostmortemActionItem,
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
    IncidentMessageReceipt,
    CardSyncStatus,
    NotificationChannel,
    NotificationChannelType,
    UserExternalIdentity,
)
from apps.notifications.plugins.feishu_card import (
    build_feishu_card_from_spec,
    parse_feishu_capture_emoji_types,
    sanitize_feishu_card_markdown,
)
from apps.notifications.plugins.feishu_ws import FeishuWsPlugin
from apps.workspace.models import Workspace, WorkspaceMember, WorkspaceRole

User = get_user_model()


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


def _create_feishu_channel(ws: Workspace, *, name: str = "Feishu WS", extra_cfg: dict | None = None):
    cfg = {
        "app_id": "cli_test_s1903",
        "app_secret": "fs_super_secret_1903",
        "chat_id": "oc_ops_default",
        "receive_id_type": "chat_id",
        "api_base": "https://open.feishu.cn",
        **(extra_cfg or {}),
    }
    return NotificationChannel.objects.create(
        workspace=ws,
        name=name,
        channel_type=NotificationChannelType.FEISHU_WS,
        config=encrypt_channel_config(cfg),
        is_active=True,
    )


_INC_SEQ = 0


def _create_incident(ws: Workspace, *, title: str, severity: str = "P1", status: str = IncidentStatus.TRIGGERED, assignee=None):
    global _INC_SEQ
    _INC_SEQ += 1
    return Incident.objects.create(
        workspace=ws,
        incident_no=f"INC-S1903-{_INC_SEQ:04d}",
        group_key=f"gk-s1903-{_INC_SEQ}",
        title=title,
        severity=severity,
        status=status,
        assignee=assignee,
        triggered_at=timezone.now(),
    )


@pytest.mark.django_db
def test_feishu_card_from_spec_buttons_pickers_and_rbac_candidates():
    ws_a = Workspace.objects.create(name="S1903 WS A", slug="s1903-ws-a")
    ws_b = Workspace.objects.create(name="S1903 WS B", slug="s1903-ws-b")

    member_a = User.objects.create(username="s1903_mem_a", name="Alice Member", is_active=True)
    admin_a = User.objects.create(username="s1903_adm_a", name="Bob Admin", is_active=True)
    viewer_a = User.objects.create(username="s1903_view_a", name="Charlie Viewer", is_active=True)
    inactive_a = User.objects.create(username="s1903_inact_a", name="Dave Inactive", is_active=False)
    member_b = User.objects.create(username="s1903_mem_b", name="Eve OtherWS", is_active=True)

    WorkspaceMember.objects.create(workspace=ws_a, user=member_a, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws_a, user=admin_a, role_code=WorkspaceRole.ADMIN)
    WorkspaceMember.objects.create(workspace=ws_a, user=viewer_a, role_code=WorkspaceRole.VIEWER)
    WorkspaceMember.objects.create(workspace=ws_a, user=inactive_a, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws_b, user=member_b, role_code=WorkspaceRole.MEMBER)

    inc = _create_incident(
        ws_a,
        title="Redis `conn_pool` exhausted",
        severity="P1",
        status=IncidentStatus.TRIGGERED,
        assignee=member_a,
    )
    plugin = FeishuWsPlugin()
    spec = build_incident_card_spec(inc, capabilities=plugin.manifest.capabilities)
    card = build_feishu_card_from_spec(spec)

    assert card["header"]["template"] == "red"
    assert "[P1]" in card["header"]["title"]["content"]

    action_blocks = [el for el in card["elements"] if el.get("tag") == "action"]
    assert len(action_blocks) == 2

    buttons = [a for a in action_blocks[0]["actions"] if a.get("tag") == "button"]
    btn_actions = {b["value"]["action"] for b in buttons if "value" in b}
    assert {"ack", "resolve", "create_warroom", "ai_triage"}.issubset(btn_actions)

    pickers = [a for a in action_blocks[1]["actions"] if a.get("tag") == "select_static"]
    picker_types = {p["value"]["action_type"]: p for p in pickers}
    assert {"snooze", "severity", "reassign"} == set(picker_types.keys())

    # Reassign options strictly enforce MEMBER+ active users inside WS A only
    reassign_vals = {opt["value"] for opt in picker_types["reassign"]["options"]}
    assert f"reassign:{inc.id}:user:{member_a.id}" in reassign_vals
    assert f"reassign:{inc.id}:user:{admin_a.id}" in reassign_vals
    assert f"reassign:{inc.id}:user:{viewer_a.id}" not in reassign_vals
    assert f"reassign:{inc.id}:user:{inactive_a.id}" not in reassign_vals
    assert f"reassign:{inc.id}:user:{member_b.id}" not in reassign_vals

    # Without CMDB/Change/AI/WarRoom, card markdown cleanly omits optional sections
    body_md = card["elements"][0]["content"]
    assert "归属与影响面" not in body_md
    assert "近期关联变更" not in body_md
    assert "活跃作战室" not in body_md
    assert sanitize_feishu_card_markdown("Check `promql_metric` now") == "Check promql_metric now"

    # Resolved incident switches header to green, strips active pickers, and links postmortem
    inc.status = IncidentStatus.RESOLVED
    inc.save(update_fields=["status"])
    pm = IncidentPostmortem.objects.create(workspace=ws_a, incident=inc, title="PM Redis")
    res_spec = build_incident_card_spec(inc, capabilities=plugin.manifest.capabilities)
    res_card = build_feishu_card_from_spec(res_spec)
    assert res_card["header"]["template"] == "green"
    res_actions = [el for el in res_card["elements"] if el.get("tag") == "action"]
    assert len(res_actions) == 1
    assert any(f"/bubusentry/postmortems?incident_id={inc.id}" in b.get("url", "") for b in res_actions[0]["actions"])


@pytest.mark.django_db
def test_dispatcher_auto_records_receipt_and_sync_patches_feishu_card_in_place():
    ws = Workspace.objects.create(name="S1903 Sync WS", slug="s1903-sync-ws")
    actor = User.objects.create(username="s1903_sync_u", name="Sync User", is_active=True)
    WorkspaceMember.objects.create(workspace=ws, user=actor, role_code=WorkspaceRole.MEMBER)
    UserExternalIdentity.objects.create(user=actor, provider="feishu", external_user_id="ou_dm_actor")

    ch_chat = _create_feishu_channel(ws, name="Feishu Ops Group", extra_cfg={"chat_id": "oc_ops_sync"})
    ch_dm = _create_feishu_channel(ws, name="Feishu DM", extra_cfg={"chat_id": ""})
    inc = _create_incident(
        ws,
        title="Checkout API 5xx spike",
        severity="P1",
        status=IncidentStatus.TRIGGERED,
        assignee=actor,
    )
    ctx = build_incident_notification_context(inc, event_type="incident_triggered")

    with patch("apps.notifications.plugins.feishu_ws.get_feishu_tenant_access_token", return_value=("tok_sync", "")), patch(
        "apps.notifications.plugins.feishu_card.requests.post",
        side_effect=[
            _mk_response(200, {"code": 0, "data": {"message_id": "om_chat_001"}}),
            _mk_response(200, {"code": 0, "data": {"message_id": "om_dm_002"}}),
        ],
    ):
        log_chat = dispatch_channel_notification(ch_chat, ctx, incident=inc, recipients=[actor], schedule_retry=False)
        log_dm = dispatch_channel_notification(ch_dm, ctx, incident=inc, recipients=[actor], schedule_retry=False)

    assert log_chat.external_message_id == "om_chat_001"
    assert log_dm.external_message_id == "om_dm_002"

    r_chat = IncidentMessageReceipt.objects.get(channel=ch_chat, external_message_id="om_chat_001")
    assert r_chat.target_kind == "chat"
    assert r_chat.chat_id == "oc_ops_sync"
    assert r_chat.recipient_external_id == ""
    assert r_chat.platform == "feishu"

    r_dm = IncidentMessageReceipt.objects.get(channel=ch_dm, external_message_id="om_dm_002")
    assert r_dm.target_kind == "user"
    assert r_dm.chat_id == ""
    assert r_dm.recipient_external_id == "ou_dm_actor"

    # Acknowledge incident -> sync engine patches both delivered Feishu cards in place
    inc.status = IncidentStatus.ACKNOWLEDGED
    inc.save(update_fields=["status"])

    with patch("apps.notifications.plugins.feishu_ws.get_feishu_tenant_access_token", return_value=("tok_sync", "")), patch(
        "apps.notifications.plugins.feishu_card.requests.patch",
        return_value=_mk_response(200, {"code": 0}),
    ) as mock_patch:
        summary1 = sync_incident_cards_impl(inc.id)
        assert summary1["synced"] == 2
        assert summary1["failed"] == 0
        assert mock_patch.call_count == 2
        patched_body = json.loads(mock_patch.call_args_list[0].kwargs["json"]["content"])
        assert patched_body["header"]["template"] == "turquoise"

        # Second sync with identical state skips remote PATCH via content_hash
        summary2 = sync_incident_cards_impl(inc.id)
        assert summary2["skipped"] == 2
        assert mock_patch.call_count == 2


@pytest.mark.django_db
def test_feishu_card_patch_expired_stop_loss_and_secret_scrubbing():
    ws = Workspace.objects.create(name="S1903 Exp WS", slug="s1903-exp-ws")
    ch = _create_feishu_channel(ws, name="Feishu Exp")
    inc = _create_incident(ws, title="Disk full", severity="P2", status=IncidentStatus.TRIGGERED)
    receipt = IncidentMessageReceipt.objects.create(
        workspace=ws,
        incident=inc,
        channel=ch,
        platform="feishu",
        external_message_id="om_withdrawn_1",
        chat_id="oc_ops_default",
    )

    # 1) Connection error scrubs BOTH app_secret and tenant token
    with patch("apps.notifications.plugins.feishu_ws.get_feishu_tenant_access_token", return_value=("t-secret-999", "")), patch(
        "apps.notifications.plugins.feishu_card.requests.patch",
        side_effect=requests.ConnectionError("leak t-secret-999 and fs_super_secret_1903"),
    ):
        res_err = sync_incident_cards_impl(inc.id)
    assert res_err["failed"] == 1
    receipt.refresh_from_db()
    assert receipt.sync_status == CardSyncStatus.FAILED
    assert "t-secret-999" not in receipt.last_sync_error
    assert "fs_super_secret_1903" not in receipt.last_sync_error

    # 2) Feishu withdrawn/expired code 230011 transitions receipt to terminal EXPIRED
    with patch("apps.notifications.plugins.feishu_ws.get_feishu_tenant_access_token", return_value=("t-secret-999", "")), patch(
        "apps.notifications.plugins.feishu_card.requests.patch",
        return_value=_mk_response(200, {"code": 230011, "msg": "message withdrawn"}),
    ) as mock_patch:
        res_exp = sync_incident_cards_impl(inc.id)
        assert res_exp["expired"] == 1
        receipt.refresh_from_db()
        assert receipt.sync_status == CardSyncStatus.EXPIRED

        # Subsequent sync skips EXPIRED receipts with zero outbound calls
        res_after = sync_incident_cards_impl(inc.id)
        assert res_after["synced"] == 0
        assert mock_patch.call_count == 1


@pytest.mark.django_db
def test_feishu_warroom_sync_members_rename_and_archive_api():
    ws = Workspace.objects.create(name="S1903 WR API WS", slug="s1903-wr-api-ws")
    ch = _create_feishu_channel(ws, name="Feishu WR")
    u_open = User.objects.create(username="s1903_ou", name="OU User", is_active=True)
    u_uid = User.objects.create(username="s1903_uid", name="UID User", is_active=True)
    u_unbound = User.objects.create(username="s1903_unb", name="Unbound User", is_active=True)
    UserExternalIdentity.objects.create(user=u_open, provider="feishu", external_user_id="ou_member_01")
    UserExternalIdentity.objects.create(user=u_uid, provider="feishu", external_user_id="emp_002")

    plugin = FeishuWsPlugin()
    cfg = ch.get_decrypted_config()

    with patch("apps.notifications.plugins.feishu_ws.get_feishu_tenant_access_token", return_value=("tok_wr", "")), patch(
        "apps.notifications.plugins.feishu_chat.requests.post",
        side_effect=[
            _mk_response(200, {"code": 0, "data": {"invalid_id_list": []}}),
            _mk_response(200, {"code": 0, "data": {"invalid_id_list": []}}),
        ],
    ) as mock_post, patch(
        "apps.notifications.plugins.feishu_chat.requests.put",
        return_value=_mk_response(200, {"code": 0}),
    ) as mock_put, patch(
        "apps.notifications.plugins.feishu_chat.requests.delete",
        return_value=_mk_response(200, {"code": 0}),
    ) as mock_delete:
        sync_res = plugin.sync_warroom_members(ch, cfg, chat_id="oc_wr_1", members=[u_open, u_uid, u_unbound])
        assert sync_res.ok is True
        assert sync_res.status == "synced"
        assert sync_res.added_count == 2
        assert sync_res.skipped_count == 1
        assert mock_post.call_count == 2
        by_type = {c.kwargs["params"]["member_id_type"]: c for c in mock_post.call_args_list}
        assert by_type["open_id"].kwargs["json"] == {"id_list": ["ou_member_01"]}
        assert by_type["user_id"].kwargs["json"] == {"id_list": ["emp_002"]}
        assert isinstance(by_type["open_id"].kwargs["timeout"], tuple)

        ren_res = plugin.rename_warroom_group(ch, cfg, chat_id="oc_wr_1", new_name="[已恢复] P1 Checkout")
        assert ren_res.ok is True
        assert ren_res.status == "applied"
        assert mock_put.call_args.kwargs["json"] == {"name": "[已恢复] P1 Checkout"}
        assert isinstance(mock_put.call_args.kwargs["timeout"], tuple)

        arc_res = plugin.archive_warroom_group(ch, cfg, chat_id="oc_wr_1")
        assert arc_res.ok is True
        assert arc_res.status == "applied"
        assert mock_delete.call_args.args[0].endswith("/open-apis/im/v1/chats/oc_wr_1")
        assert isinstance(mock_delete.call_args.kwargs["timeout"], tuple)


@pytest.mark.django_db
def test_feishu_inbound_select_static_pickers_and_card_buttons_rbac():
    ws = Workspace.objects.create(name="S1903 CardAct WS", slug="s1903-cardact-ws")
    ch = _create_feishu_channel(ws, name="Feishu CardAct")
    member = User.objects.create(username="s1903_act_mem", name="Act Member", is_active=True)
    peer = User.objects.create(username="s1903_act_peer", name="Peer Member", is_active=True)
    viewer = User.objects.create(username="s1903_act_view", name="Act Viewer", is_active=True)
    WorkspaceMember.objects.create(workspace=ws, user=member, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws, user=peer, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws, user=viewer, role_code=WorkspaceRole.VIEWER)
    UserExternalIdentity.objects.create(user=member, provider="feishu", external_user_id="ou_act_mem")
    UserExternalIdentity.objects.create(user=viewer, provider="feishu", external_user_id="ou_act_view")

    inc = _create_incident(
        ws,
        title="Payment latency high",
        severity="P2",
        status=IncidentStatus.TRIGGERED,
        assignee=member,
    )
    plugin = FeishuWsPlugin()

    # 1) VIEWER denied on snooze picker and ai_triage button
    res_view_snooze = plugin.handle_inbound_event(
        ch.id,
        {
            "event": {
                "operator": {"open_id": "ou_act_view"},
                "action": {"option": f"snooze:{inc.id}:60", "value": {"action_type": "snooze"}},
            }
        },
    )
    assert res_view_snooze["handled"] is False
    inc.refresh_from_db()
    assert inc.snoozed_until is None

    res_view_ai = plugin.handle_inbound_event(
        ch.id,
        {
            "event": {
                "operator": {"open_id": "ou_act_view"},
                "action": {"value": {"action_key": f"ai_triage:{inc.id}", "action": "ai_triage", "incident_id": inc.id}},
            }
        },
    )
    assert res_view_ai["handled"] is False

    # 2) MEMBER uses select_static pickers: snooze -> severity -> reassign
    res_snooze = plugin.handle_inbound_event(
        ch.id,
        {
            "event": {
                "operator": {"open_id": "ou_act_mem"},
                "action": {"option": f"snooze:{inc.id}:60", "value": {"action_type": "snooze"}},
            }
        },
    )
    assert res_snooze["handled"] is True
    assert res_snooze["card_response"]["card"]["type"] == "raw"
    inc.refresh_from_db()
    assert inc.snoozed_until is not None

    res_sev = plugin.handle_inbound_event(
        ch.id,
        {
            "event": {
                "operator": {"open_id": "ou_act_mem"},
                "action": {"option": f"severity:{inc.id}:P0", "value": {"action_type": "severity"}},
            }
        },
    )
    assert res_sev["handled"] is True
    inc.refresh_from_db()
    assert inc.severity == "P0"

    res_reassign = plugin.handle_inbound_event(
        ch.id,
        {
            "event": {
                "operator": {"open_id": "ou_act_mem"},
                "action": {"option": f"reassign:{inc.id}:user:{peer.id}", "value": {"action_type": "reassign"}},
            }
        },
    )
    assert res_reassign["handled"] is True
    inc.refresh_from_db()
    assert inc.assignee_id == peer.id

    # 3) MEMBER clicks create_warroom button
    with patch("apps.notifications.plugins.feishu_ws.get_feishu_tenant_access_token", return_value=("tok_wr", "")), patch(
        "apps.notifications.plugins.feishu_chat.requests.post",
        return_value=_mk_response(200, {"code": 0, "data": {"chat_id": "oc_card_wr_1"}}),
    ):
        res_wr = plugin.handle_inbound_event(
            ch.id,
            {
                "event": {
                    "operator": {"open_id": "ou_act_mem"},
                    "action": {
                        "value": {
                            "action_key": f"create_warroom:{inc.id}",
                            "action": "create_warroom",
                            "incident_id": inc.id,
                        }
                    },
                }
            },
        )
    assert res_wr["handled"] is True
    assert IncidentWarRoom.objects.filter(incident=inc, chat_id="oc_card_wr_1").exists()


@pytest.mark.django_db
def test_feishu_inbound_reaction_emoji_capture_and_config_toggle():
    ws = Workspace.objects.create(name="S1903 React WS", slug="s1903-react-ws")
    ch = _create_feishu_channel(ws, name="Feishu React")
    member = User.objects.create(username="s1903_rc_mem", name="React Member", is_active=True)
    viewer = User.objects.create(username="s1903_rc_view", name="React Viewer", is_active=True)
    WorkspaceMember.objects.create(workspace=ws, user=member, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws, user=viewer, role_code=WorkspaceRole.VIEWER)
    UserExternalIdentity.objects.create(user=member, provider="feishu", external_user_id="ou_rc_mem")
    UserExternalIdentity.objects.create(user=viewer, provider="feishu", external_user_id="ou_rc_view")

    inc = _create_incident(ws, title="DB CPU 100%", severity="P1", status=IncidentStatus.ACKNOWLEDGED)
    IncidentWarRoom.objects.create(
        workspace=ws,
        incident=inc,
        channel=ch,
        platform="feishu",
        chat_name="WR DB",
        chat_id="oc_wr_react",
        status=WarRoomStatus.ACTIVE,
    )
    plugin = FeishuWsPlugin()

    def _reaction_evt(emoji: str, open_id: str, msg_id: str = "om_ev_1", operator_type: str = "user"):
        return {
            "header": {"event_type": "im.message.reaction.created_v1"},
            "event": {
                "message_id": msg_id,
                "operator_type": operator_type,
                "user_id": {"open_id": open_id},
                "reaction_type": {"emoji_type": emoji},
            },
        }

    msg_fetch_body = {
        "code": 0,
        "data": {
            "items": [
                {
                    "chat_id": "oc_wr_react",
                    "msg_type": "text",
                    "body": {"content": json.dumps({"text": "数据库连接池打满，慢查询飙升"}, ensure_ascii=False)},
                }
            ]
        },
    }

    with patch("apps.notifications.plugins.feishu_ws.get_feishu_tenant_access_token", return_value=("tok_rc", "")), patch(
        "apps.notifications.plugins.feishu_card.requests.get",
        return_value=_mk_response(200, msg_fetch_body),
    ) as mock_get:
        # Non-configured emoji & bot reaction make ZERO remote HTTP calls
        r_other = plugin.handle_inbound_event(ch.id, _reaction_evt("THUMBSUP", "ou_rc_mem"))
        assert r_other["kind"] == "reaction_not_configured"
        r_bot = plugin.handle_inbound_event(ch.id, _reaction_evt("PIN", "ou_rc_mem", operator_type="app"))
        assert r_bot["kind"] == "reaction_ignored_bot"
        assert mock_get.call_count == 0

        # VIEWER reacting PIN is denied (zero timeline written)
        r_view = plugin.handle_inbound_event(ch.id, _reaction_evt("PIN", "ou_rc_view"))
        assert r_view["handled"] is False
        assert IncidentTimeline.objects.filter(incident=inc, event_type=TimelineEventType.COMMENTED).count() == 0

        # MEMBER reacting PIN captures into timeline
        r_ok1 = plugin.handle_inbound_event(ch.id, _reaction_evt("PIN", "ou_rc_mem"))
        assert r_ok1["handled"] is True
        assert IncidentTimeline.objects.filter(incident=inc, event_type=TimelineEventType.COMMENTED).count() == 1

        # Second PIN on same message is idempotent
        r_ok2 = plugin.handle_inbound_event(ch.id, _reaction_evt("PIN", "ou_rc_mem"))
        assert r_ok2["handled"] is True
        assert r_ok2["capture_result"]["idempotent_replay"] is True
        assert IncidentTimeline.objects.filter(incident=inc, event_type=TimelineEventType.COMMENTED).count() == 1

    # Explicit empty capture_emoji_types disables emoji capture completely (Configuration-First)
    assert parse_feishu_capture_emoji_types({}) == {"PIN"}
    assert parse_feishu_capture_emoji_types({"capture_emoji_types": ""}) == set()
    ch_disabled = _create_feishu_channel(ws, name="Feishu No Emoji", extra_cfg={"capture_emoji_types": ""})
    r_dis = plugin.handle_inbound_event(ch_disabled.id, _reaction_evt("PIN", "ou_rc_mem"))
    assert r_dis["kind"] == "reaction_not_configured"


@pytest.mark.django_db
def test_feishu_inbound_quoted_reply_capture_timeline_and_action_item():
    ws = Workspace.objects.create(name="S1903 Quote WS", slug="s1903-quote-ws")
    ch = _create_feishu_channel(ws, name="Feishu Quote")
    member = User.objects.create(username="s1903_q_mem", name="Quote Member", is_active=True)
    WorkspaceMember.objects.create(workspace=ws, user=member, role_code=WorkspaceRole.MEMBER)
    UserExternalIdentity.objects.create(user=member, provider="feishu", external_user_id="ou_q_mem")

    inc = _create_incident(ws, title="Order queue lag", severity="P1", status=IncidentStatus.ACKNOWLEDGED)
    pm = IncidentPostmortem.objects.create(workspace=ws, incident=inc, title="PM Queue Lag")
    IncidentWarRoom.objects.create(
        workspace=ws,
        incident=inc,
        channel=ch,
        platform="feishu",
        chat_name="WR Queue",
        chat_id="oc_wr_quote",
        status=WarRoomStatus.ACTIVE,
    )
    plugin = FeishuWsPlugin()

    def _msg_evt(text: str, parent_id: str):
        return {
            "header": {"event_type": "im.message.receive_v1"},
            "event": {
                "sender": {"sender_id": {"open_id": "ou_q_mem"}},
                "message": {
                    "chat_id": "oc_wr_quote",
                    "chat_type": "group",
                    "parent_id": parent_id,
                    "content": json.dumps({"text": text}, ensure_ascii=False),
                },
            },
        }

    with patch("apps.notifications.plugins.feishu_ws.get_feishu_tenant_access_token", return_value=("tok_q", "")), patch(
        "apps.notifications.plugins.feishu_card.requests.get",
        side_effect=[
            _mk_response(
                200,
                {
                    "code": 0,
                    "data": {
                        "items": [
                            {
                                "chat_id": "oc_wr_quote",
                                "msg_type": "text",
                                "body": {"content": json.dumps({"text": "消费者组 rebalance 耗时 180s"}, ensure_ascii=False)},
                            }
                        ]
                    },
                },
            ),
            _mk_response(
                200,
                {
                    "code": 0,
                    "data": {
                        "items": [
                            {
                                "chat_id": "oc_wr_quote",
                                "msg_type": "text",
                                "body": {"content": json.dumps({"text": "补齐消费延迟告警与自动扩容阈值"}, ensure_ascii=False)},
                            }
                        ]
                    },
                },
            ),
        ],
    ) as mock_get:
        # 1) Normal quoted chat reply is NOT captured (zero message fetch, zero timeline pollution)
        r_normal = plugin.handle_inbound_event(ch.id, _msg_evt("好的收到，我来查一下", "om_q_normal"))
        assert r_normal["kind"] == "message"
        assert mock_get.call_count == 0
        assert IncidentTimeline.objects.filter(incident=inc, event_type=TimelineEventType.COMMENTED).count() == 0

        # 2) Explicit quoted reply "收录" writes timeline
        r_tl = plugin.handle_inbound_event(ch.id, _msg_evt("@布布哨兵 收录", "om_q_1"))
        assert r_tl["handled"] is True
        assert r_tl["kind"] == "evidence_capture"
        assert IncidentTimeline.objects.filter(incident=inc, event_type=TimelineEventType.COMMENTED).count() == 1

        # 3) Explicit quoted reply "记入改进项" writes PostmortemActionItem
        r_ai = plugin.handle_inbound_event(ch.id, _msg_evt("@布布哨兵 记入改进项", "om_q_2"))
        assert r_ai["handled"] is True
        assert r_ai["kind"] == "evidence_capture"
        assert PostmortemActionItem.objects.filter(postmortem=pm).count() == 1
        assert "自动扩容阈值" in PostmortemActionItem.objects.get(postmortem=pm).title
