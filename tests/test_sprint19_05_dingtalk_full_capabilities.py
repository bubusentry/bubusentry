"""
Sprint 19-05 Regression Suite: DingTalk Stream Plugin Full Capabilities (`dingtalk_stream`).

Covers:
  1. `build_dingtalk_card_param_map_from_spec`: strict `dict[str, str]` contract, legacy key
     compatibility, S19 Card-First actions & workspace MEMBER+ reassign candidates (zero VIEWER/
     inactive/cross-workspace leakage), frozen-context retry fidelity, and resolved postmortem CTA.
  2. Auto-receipt recording (`out_track_id` in `meta`) + `PUT /v1.0/card/instances` in-place sync,
     ActionCard honest `skipped` (zero duplicate spam), HTTP 404 terminal `EXPIRED` stop-loss,
     and full secret scrubbing on network error.
  3. Scene Group War Room full lifecycle: honest degradation when `scene_group_template_id` is unset
     (zero hardcoded template ID), `create` / `member/add` / `update` (<=30 chars) / `disband` REST APIs.
  4. Stream inbound callbacks: dropdown/button pickers (`snooze`, `severity`, `ai_triage`), RBAC
     denial for `VIEWER`, `messageId` deduplication, fail-closed live card refresh, and explicit
     War Room evidence capture (`timeline` + `action_item`, normal chat ignored).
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
from apps.notifications.plugins.dingtalk_card import (
    build_dingtalk_action_card_message,
    build_dingtalk_card_param_map_from_spec,
    build_dingtalk_interactive_card_payload,
)
from apps.notifications.plugins.dingtalk_chat import detect_dingtalk_evidence_capture
from apps.notifications.plugins.dingtalk_stream import DingTalkStreamPlugin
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
        incident_no=f"INC-S1905-{_INC_SEQ:04d}",
        group_key=f"gk-s1905-{_INC_SEQ}",
        title=title,
        severity=severity,
        status=status,
        assignee=assignee,
        triggered_at=timezone.now(),
    )


def _create_dingtalk_channel(ws: Workspace, *, name: str = "DingTalk Stream", extra_cfg: dict | None = None):
    cfg = {
        "client_id": "ding_s1905_cid",
        "client_secret": "dt_super_secret_1905",
        "robot_code": "ding_s1905_cid",
        "open_conversation_id": "cid_ops_default",
        "card_template_id": "tpl_card_s1905",
        "scene_group_template_id": "",
        "api_base": "https://api.dingtalk.com",
        **(extra_cfg or {}),
    }
    return NotificationChannel.objects.create(
        workspace=ws,
        name=name,
        channel_type=NotificationChannelType.DINGTALK_STREAM,
        config=encrypt_channel_config(cfg),
        is_active=True,
    )


@pytest.mark.django_db
def test_dingtalk_card_param_map_rbac_string_values_and_retry_fidelity():
    ws_a = Workspace.objects.create(name="S1905 WS A", slug="s1905-ws-a")
    ws_b = Workspace.objects.create(name="S1905 WS B", slug="s1905-ws-b")

    member_a = User.objects.create(username="s1905_mem_a", name="Alice Member", is_active=True)
    admin_a = User.objects.create(username="s1905_adm_a", name="Bob Admin", is_active=True)
    viewer_a = User.objects.create(username="s1905_view_a", name="Charlie Viewer", is_active=True)
    inactive_a = User.objects.create(username="s1905_inact_a", name="Dave Inactive", is_active=False)
    member_b = User.objects.create(username="s1905_mem_b", name="Eve OtherWS", is_active=True)

    WorkspaceMember.objects.create(workspace=ws_a, user=member_a, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws_a, user=admin_a, role_code=WorkspaceRole.ADMIN)
    WorkspaceMember.objects.create(workspace=ws_a, user=viewer_a, role_code=WorkspaceRole.VIEWER)
    WorkspaceMember.objects.create(workspace=ws_a, user=inactive_a, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws_b, user=member_b, role_code=WorkspaceRole.MEMBER)

    inc = _create_incident(ws_a, title="API gateway 503 burst", severity="P1", assignee=member_a)
    plugin = DingTalkStreamPlugin()
    spec = build_incident_card_spec(inc, capabilities=plugin.manifest.capabilities)
    pmap = build_dingtalk_card_param_map_from_spec(spec)

    # DingTalk PUT /v1.0/card/instances strictly requires all cardParamMap values to be strings
    assert all(isinstance(v, str) for v in pmap.values())
    assert pmap["can_ack"] == "true"
    assert pmap["can_resolve"] == "true"
    assert pmap["can_create_warroom"] == "true"
    assert pmap["can_ai_triage"] == "true"

    reassign_opts = json.loads(pmap["reassign_options_json"])
    reassign_vals = {o["value"] for o in reassign_opts}
    assert f"reassign:{inc.id}:user:{member_a.id}" in reassign_vals
    assert f"reassign:{inc.id}:user:{admin_a.id}" in reassign_vals
    assert f"reassign:{inc.id}:user:{viewer_a.id}" not in reassign_vals
    assert f"reassign:{inc.id}:user:{inactive_a.id}" not in reassign_vals
    assert f"reassign:{inc.id}:user:{member_b.id}" not in reassign_vals

    # Retry content fidelity: frozen context must never leak mutated live DB title
    frozen_ctx = build_incident_notification_context(inc, event_type="incident.triggered")
    inc.title = "MUTATED_DT_TITLE_NO_LEAK"
    inc.save(update_fields=["title"])

    ic_payload = build_dingtalk_interactive_card_payload(
        card_template_id="tpl_1",
        robot_code="rc_1",
        context=frozen_ctx,
        open_conversation_id="cid_1",
        capabilities=plugin.manifest.capabilities,
    )
    assert "API gateway 503 burst" in ic_payload["cardData"]["cardParamMap"]["title"]
    assert "MUTATED_DT_TITLE_NO_LEAK" not in json.dumps(ic_payload, ensure_ascii=False)

    _, ac_param = build_dingtalk_action_card_message(frozen_ctx, capabilities=plugin.manifest.capabilities)
    assert "API gateway 503 burst" in ac_param["title"]
    assert "MUTATED_DT_TITLE_NO_LEAK" not in json.dumps(ac_param, ensure_ascii=False)

    # Resolved ActionCard links directly to postmortem URL
    inc.status = IncidentStatus.RESOLVED
    inc.save(update_fields=["status"])
    res_ctx = build_incident_notification_context(inc, event_type="incident.resolved")
    msg_key, res_ac = build_dingtalk_action_card_message(res_ctx, capabilities=plugin.manifest.capabilities)
    assert msg_key == "sampleActionCard"
    assert f"/bubusentry/postmortems?incident_id={inc.id}" in res_ac["singleURL"]


@pytest.mark.django_db
def test_dingtalk_auto_receipt_card_update_actioncard_skip_and_expired_stop_loss():
    ws = Workspace.objects.create(name="S1905 Sync WS", slug="s1905-sync-ws")
    ch_ic = _create_dingtalk_channel(ws, name="DT Interactive", extra_cfg={"card_template_id": "tpl_ic_1"})
    ch_ac = _create_dingtalk_channel(ws, name="DT ActionCard", extra_cfg={"card_template_id": ""})

    inc = _create_incident(ws, title="ES cluster red", severity="P1")
    ctx = build_incident_notification_context(inc, event_type="incident.triggered")

    with patch("apps.notifications.plugins.dingtalk_stream.get_dingtalk_access_token", return_value=("tok_dt_99", "")), patch(
        "apps.notifications.plugins.dingtalk_stream.requests.post",
        side_effect=[
            _mk_response(
                200,
                {
                    "success": True,
                    "result": {
                        "outTrackId": "track_s1905_001",
                        "deliverResults": [{"success": True, "carrierId": "carrier_dt_001"}],
                    },
                },
            ),
            _mk_response(200, {"processQueryKey": "pqk_actioncard_001"}),
        ],
    ):
        log_ic = dispatch_channel_notification(ch_ic, ctx, incident=inc, schedule_retry=False)
        log_ac = dispatch_channel_notification(ch_ac, ctx, incident=inc, schedule_retry=False)

    assert log_ic.external_message_id == "carrier_dt_001"
    assert log_ac.external_message_id == "pqk_actioncard_001"

    rcpt_ic = IncidentMessageReceipt.objects.get(channel=ch_ic, external_message_id="carrier_dt_001")
    assert rcpt_ic.meta["out_track_id"] == "track_s1905_001"
    rcpt_ac = IncidentMessageReceipt.objects.get(channel=ch_ac, external_message_id="pqk_actioncard_001")
    assert rcpt_ac.meta["delivery_mode"] == "action_card"

    # Acknowledge incident -> interactive card updates via PUT /v1.0/card/instances; ActionCard explicitly skipped
    inc.status = IncidentStatus.ACKNOWLEDGED
    inc.save(update_fields=["status"])

    with patch("apps.notifications.plugins.dingtalk_stream.get_dingtalk_access_token", return_value=("tok_dt_99", "")), patch(
        "apps.notifications.plugins.dingtalk_stream.requests.put",
        return_value=_mk_response(200, {"success": True}),
    ) as mock_put:
        s1 = sync_incident_cards_impl(inc.id)
        assert s1["synced"] == 1
        assert s1["skipped"] == 1
        assert mock_put.call_count == 1
        put_body = mock_put.call_args.kwargs["json"]
        assert put_body["outTrackId"] == "track_s1905_001"
        assert put_body["cardData"]["cardParamMap"]["can_ack"] == "false"
        assert put_body["cardData"]["cardParamMap"]["status"] == "acknowledged"
        assert isinstance(mock_put.call_args.kwargs["timeout"], tuple)

        # Second sync with unchanged state skips interactive card (ActionCard already permanently SKIPPED)
        s2 = sync_incident_cards_impl(inc.id)
        assert s2["skipped"] == 1
        assert mock_put.call_count == 1

    rcpt_ac.refresh_from_db()
    assert rcpt_ac.sync_status == CardSyncStatus.SKIPPED
    assert "ActionCard" in rcpt_ac.last_sync_error

    # Network error scrubs client_secret & access_token; HTTP 404 marks terminal EXPIRED
    inc.status = IncidentStatus.RESOLVED
    inc.save(update_fields=["status"])
    with patch("apps.notifications.plugins.dingtalk_stream.get_dingtalk_access_token", return_value=("tok_leak_dt", "")), patch(
        "apps.notifications.plugins.dingtalk_stream.requests.put",
        side_effect=requests.ConnectionError("leak tok_leak_dt dt_super_secret_1905"),
    ):
        s_err = sync_incident_cards_impl(inc.id)
        assert s_err["failed"] == 1
    rcpt_ic.refresh_from_db()
    assert "tok_leak_dt" not in rcpt_ic.last_sync_error
    assert "dt_super_secret_1905" not in rcpt_ic.last_sync_error

    with patch("apps.notifications.plugins.dingtalk_stream.get_dingtalk_access_token", return_value=("tok_leak_dt", "")), patch(
        "apps.notifications.plugins.dingtalk_stream.requests.put",
        return_value=_mk_response(404, {"code": "card.instance.notFound", "message": "not found"}),
    ) as mock_put_404:
        s_exp = sync_incident_cards_impl(inc.id)
        assert s_exp["expired"] == 1
        rcpt_ic.refresh_from_db()
        assert rcpt_ic.sync_status == CardSyncStatus.EXPIRED

        # Subsequent sync skips EXPIRED receipt with zero PUT calls
        sync_incident_cards_impl(inc.id)
        assert mock_put_404.call_count == 1


@pytest.mark.django_db
def test_dingtalk_scenegroup_warroom_config_gate_and_full_lifecycle():
    ws = Workspace.objects.create(name="S1905 SG WS", slug="s1905-sg-ws")
    ch_no_tpl = _create_dingtalk_channel(ws, name="DT No SceneTpl", extra_cfg={"scene_group_template_id": ""})
    ch_with_tpl = _create_dingtalk_channel(ws, name="DT SceneGroup", extra_cfg={"scene_group_template_id": "tpl_sg_01"})

    u1 = User.objects.create(username="s1905_sg_u1", name="DT U1", is_active=True)
    u2 = User.objects.create(username="s1905_sg_u2", name="DT U2", is_active=True)
    u3 = User.objects.create(username="s1905_sg_u3", name="DT Unbound", is_active=True)
    UserExternalIdentity.objects.create(user=u1, provider="dingtalk", external_user_id="dt_staff_1")
    UserExternalIdentity.objects.create(user=u2, provider="dingtalk", external_user_id="dt_staff_2")

    plugin = DingTalkStreamPlugin()
    assert plugin.has_capability("warroom_create_group") is True
    assert plugin.has_capability("warroom_sync_members") is True
    assert plugin.has_capability("warroom_rename_group") is True
    assert plugin.has_capability("warroom_archive_group") is True

    # 1) Unconfigured scene_group_template_id -> ZERO HTTP calls; reuses bound open_conversation_id if set, else in-app
    with patch("apps.notifications.plugins.dingtalk_stream.requests.post") as mock_never:
        res_bound = plugin.create_warroom_group(
            ch_no_tpl, ch_no_tpl.get_decrypted_config(), chat_name="WR Test", members=[u1, u2]
        )
        assert res_bound.remote_created is False
        assert res_bound.chat_id == "cid_ops_default"
        assert "scene_group_template_id" in res_bound.note

        cfg_no_conv = {**ch_no_tpl.get_decrypted_config(), "open_conversation_id": ""}
        res_inapp = plugin.create_warroom_group(ch_no_tpl, cfg_no_conv, chat_name="WR Test", members=[u1, u2])
        assert res_inapp.remote_created is False
        assert res_inapp.chat_id == ""
        assert mock_never.call_count == 0

    # 2) Configured scene_group_template_id -> create, sync members, rename (<=30 chars), disband
    cfg = ch_with_tpl.get_decrypted_config()
    with patch("apps.notifications.plugins.dingtalk_stream.get_dingtalk_access_token", return_value=("tok_sg", "")), patch(
        "apps.notifications.plugins.dingtalk_stream.requests.post",
        side_effect=[
            _mk_response(200, {"success": True, "result": {"open_conversation_id": "cid_scene_01"}}),
            _mk_response(200, {"success": True}),
            _mk_response(200, {"success": True}),
            _mk_response(200, {"success": True}),
        ],
    ) as mock_post:
        cr = plugin.create_warroom_group(ch_with_tpl, cfg, chat_name="P1 支付核心集群故障作战室超长标题截断验证1234567890", members=[u1, u2, u3])
        assert cr.remote_created is True
        assert cr.chat_id == "cid_scene_01"
        create_json = mock_post.call_args_list[0].kwargs["json"]
        assert create_json["template_id"] == "tpl_sg_01"
        assert create_json["owner_user_id"] == "dt_staff_1"
        assert create_json["user_ids"] == ["dt_staff_1", "dt_staff_2"]
        assert len(create_json["title"]) <= 30

        sr = plugin.sync_warroom_members(ch_with_tpl, cfg, chat_id="cid_scene_01", members=[u1, u2, u3])
        assert sr.ok is True and sr.added_count == 2 and sr.skipped_count == 1
        assert mock_post.call_args_list[1].args[0].endswith("/v1.0/im/sceneGroup/member/add")

        rr = plugin.rename_warroom_group(ch_with_tpl, cfg, chat_id="cid_scene_01", new_name="[已恢复] P1 支付核心集群故障作战室超长群名验证")
        assert rr.ok is True and rr.status == "applied"
        assert len(mock_post.call_args_list[2].kwargs["json"]["title"]) <= 30

        ar = plugin.archive_warroom_group(ch_with_tpl, cfg, chat_id="cid_scene_01")
        assert ar.ok is True and ar.status == "applied"
        assert mock_post.call_args_list[3].args[0].endswith("/v1.0/im/chat/scenegroup/disband")
        assert mock_post.call_args_list[3].kwargs["json"] == {"openConversationId": "cid_scene_01"}
        for call in mock_post.call_args_list:
            assert isinstance(call.kwargs["timeout"], tuple)


@pytest.mark.django_db
def test_dingtalk_stream_inbound_card_pickers_dedup_rbac_and_evidence_capture():
    ws = Workspace.objects.create(name="S1905 Inb WS", slug="s1905-inb-ws")
    ch = _create_dingtalk_channel(ws, name="DT Inbound")
    member = User.objects.create(username="s1905_inb_mem", name="DT Member", is_active=True)
    viewer = User.objects.create(username="s1905_inb_view", name="DT Viewer", is_active=True)
    WorkspaceMember.objects.create(workspace=ws, user=member, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws, user=viewer, role_code=WorkspaceRole.VIEWER)
    UserExternalIdentity.objects.create(user=member, provider="dingtalk", external_user_id="dt_inb_mem")
    UserExternalIdentity.objects.create(user=viewer, provider="dingtalk", external_user_id="dt_inb_view")

    inc = _create_incident(ws, title="Orders DB slow query", severity="P2", assignee=member)
    pm = IncidentPostmortem.objects.create(workspace=ws, incident=inc, title="PM Orders DB")
    IncidentWarRoom.objects.create(
        workspace=ws,
        incident=inc,
        channel=ch,
        platform="dingtalk",
        chat_name="WR Orders DB",
        chat_id="cid_wr_dt_1",
        status=WarRoomStatus.ACTIVE,
    )
    plugin = DingTalkStreamPlugin()

    def _card_frame(msg_id: str, user_id: str, params: dict):
        return {
            "headers": {"topic": "/v1.0/card/instances/callback", "messageId": msg_id},
            "data": json.dumps(
                {
                    "userId": user_id,
                    "content": json.dumps({"cardPrivateData": {"params": params}}, ensure_ascii=False),
                },
                ensure_ascii=False,
            ),
        }

    # 1) VIEWER denied on snooze picker and ai_triage
    r_v1 = plugin.handle_stream_frame(ch.id, _card_frame("m_v1", "dt_inb_view", {"selected_action": f"snooze:{inc.id}:60"}))
    assert r_v1["handled"] is False
    r_v2 = plugin.handle_stream_frame(ch.id, _card_frame("m_v2", "dt_inb_view", {"action_key": f"ai_triage:{inc.id}"}))
    assert r_v2["handled"] is False

    # 2) MEMBER snooze picker succeeds + returns full cardParamMap + messageId dedup works
    r_m1 = plugin.handle_stream_frame(ch.id, _card_frame("m_s1", "dt_inb_mem", {"selected_action": f"snooze:{inc.id}:60"}))
    assert r_m1["handled"] is True
    assert r_m1["card_update_response"]["cardData"]["cardParamMap"]["snoozed_until"] != ""
    r_m1_dup = plugin.handle_stream_frame(ch.id, _card_frame("m_s1", "dt_inb_mem", {"selected_action": f"snooze:{inc.id}:60"}))
    assert r_m1_dup["deduplicated"] is True and r_m1_dup["applied"] is False

    # 3) MEMBER severity picker via `option` updates severity to P0
    r_m2 = plugin.handle_stream_frame(ch.id, _card_frame("m_sev1", "dt_inb_mem", {"option": f"severity:{inc.id}:P0"}))
    assert r_m2["handled"] is True
    inc.refresh_from_db()
    assert inc.severity == "P0"

    # 4) Explicit War Room evidence capture via group message (ordinary chat ignored!)
    assert detect_dingtalk_evidence_capture("看看数据库连接池") == (None, "")
    before_cnt = IncidentTimeline.objects.filter(incident=inc, event_type=TimelineEventType.COMMENTED).count()

    def _msg_frame(msg_id: str, text: str):
        return {
            "headers": {"topic": "/v1.0/im/bot/messages/get", "messageId": msg_id},
            "data": {
                "conversationId": "cid_wr_dt_1",
                "conversationType": "2",
                "senderStaffId": "dt_inb_mem",
                "msgId": msg_id,
                "text": {"content": text},
            },
        }

    r_norm = plugin.handle_stream_frame(ch.id, _msg_frame("dm_norm_1", "大家看看数据库连接池"))
    assert r_norm["kind"] == "message"
    assert IncidentTimeline.objects.filter(incident=inc, event_type=TimelineEventType.COMMENTED).count() == before_cnt

    r_tl = plugin.handle_stream_frame(ch.id, _msg_frame("dm_cap_1", "@机器人 收录 慢查询集中于 orders 表"))
    assert r_tl["handled"] is True and r_tl["kind"] == "evidence_capture"
    assert IncidentTimeline.objects.filter(incident=inc, event_type=TimelineEventType.COMMENTED).count() == before_cnt + 1

    # Duplicate msgId is idempotent
    r_tl_dup = plugin.handle_stream_frame(ch.id, _msg_frame("dm_cap_1", "@机器人 收录 慢查询集中于 orders 表"))
    assert r_tl_dup["capture_result"]["idempotent_replay"] is True
    assert IncidentTimeline.objects.filter(incident=inc, event_type=TimelineEventType.COMMENTED).count() == before_cnt + 1

    # Explicit action_item capture creates PostmortemActionItem
    r_ai = plugin.handle_stream_frame(ch.id, _msg_frame("dm_cap_2", "@机器人 记入改进项 为 orders 表补联合索引"))
    assert r_ai["handled"] is True and r_ai["kind"] == "evidence_capture"
    assert PostmortemActionItem.objects.filter(postmortem=pm).count() == 1
    assert "联合索引" in PostmortemActionItem.objects.get(postmortem=pm).title
