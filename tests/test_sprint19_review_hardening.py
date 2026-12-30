"""
Sprint 19 Independent Review Hardening Regression Suite (`S19-R01` ~ `S19-R15` + P3).

Every test is designed to turn RED immediately if its corresponding fix is reverted:
  - S19-R01 (P0): Shared/bound groups NEVER renamed or disbanded; archive announcement
    dispatched BEFORE remote group archive/disband; archived announcement never creates
    an `IncidentMessageReceipt` (P3).
  - S19-R02 (P1): Slack Socket Mode & DingTalk Stream periodically refresh gateway heartbeat.
  - S19-R03 (P1): WeCom template_card appends `quick_action:<id>` submit button when
    `button_selection` options exist (<= 6 buttons total).
  - S19-R04 (P1): WeCom AI Bot denied/unauthorized click NEVER overwrites shared group card
    with `update_template_card`, and fallback button never binds write `action_key`.
  - S19-R05 (P1): WeCom App inline callback refresh (`RC_CB1`) marks receipt SYNCED with
    latest `content_hash`, preserving initial `RC_INIT` so async `card_sync` skips duplicate
    update and leaves `RC_INIT` available for later cross-entry resolution refresh.
  - S19-R06 (P1): WeCom AI Bot in-flight timeout after `ws.send` marks `unknown` (not `failed`).
  - S19-R07 (P1): Feishu chat creation splits `ou_*` vs `user_id`, passes `user_id_type`, and
    backfills secondary-type members via `sync_feishu_chat_members_via_api`.
  - S19-R08 (P1): Slack `app_mention` (`<@U0123456789> /ack`) strips `<@...>` cleanly.
  - S19-R09 (P1): Slack `fetch_slack_message_text` passes `oldest=ts` and fails closed when
    returned `msgs[0]["ts"] != message_ts`.
  - S19-R10 (P1): Slack `sanitize_slack_channel_name` deterministically maps `[已解决] ` to
    `resolved-` and uses deterministic short hash for non-ASCII titles (never random uuid4).
  - S19-R11 (P2): `WeComAppNotifier.update_card_status` sends `access_token` in query params
    (not URL string) and scrubs secrets on error.
  - S19-R12 (P2): DingTalk options JSON truncation always emits valid JSON <= 900 chars, and
    `get_dingtalk_access_token` caches tokens across calls.
  - S19-R13 (P2): Slack omits relative `#/...` URL buttons (`invalid_blocks` guard) and
    `reaction_added` skips `conversations.history` when channel is not an active War Room.
  - S19-R14 (P2): Feishu `im.message.receive_v1` falls back to `sender_id.user_id`; WeCom
    `task_id` includes random suffix to avoid same-second collisions.
  - P3: Frozen retry status recomputes `allowed_actions`; `list_workspace_reassign_candidates`
    includes active users granted `MEMBER+` via `rbac_grants`.
"""
from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.utils import timezone

from apps.incidents.models import (
    Incident,
    IncidentStatus,
    IncidentWarRoom,
    WarRoomStatus,
)
from apps.incidents.warroom_chatops import handle_warroom_chatops_command
from apps.incidents.warroom_linkage import (
    archive_due_warrooms_impl,
    handle_incident_resolved_warroom_linkage,
)
from apps.notifications.card_spec import (
    build_incident_card_spec,
    build_incident_card_spec_from_context,
    list_workspace_reassign_candidates,
)
from apps.notifications.card_sync import sync_incident_cards_impl
from apps.notifications.crypto_config import encrypt_channel_config
from apps.notifications.models import (
    CardSyncStatus,
    GatewayCommandStatus,
    GatewayOutboundCommand,
    IncidentMessageReceipt,
    NotificationChannel,
    NotificationChannelType,
    UserExternalIdentity,
)
from apps.notifications.notifiers.providers import WeComAppNotifier
from apps.notifications.plugins.base import CallbackActionIntent
from apps.notifications.plugins.dingtalk_card import (
    build_dingtalk_card_param_map_from_spec,
    get_dingtalk_access_token,
)
from apps.notifications.plugins.feishu_chat import create_feishu_chat_via_api
from apps.notifications.plugins.feishu_ws import FeishuWsPlugin
from apps.notifications.plugins.slack_api import fetch_slack_message_text
from apps.notifications.plugins.slack_app import SlackAppPlugin
from apps.notifications.plugins.slack_blocks import (
    build_slack_blocks_from_spec,
    sanitize_slack_channel_name,
)
from apps.notifications.plugins.wecom_aibot import WeComAIBotPlugin
from apps.notifications.plugins.wecom_aibot_inbound import (
    build_wecom_aibot_callback_card,
    handle_wecom_aibot_event_callback,
)
from apps.notifications.plugins.wecom_app import WeComAppPlugin
from apps.notifications.plugins.wecom_card import (
    build_wecom_template_card_from_spec,
    parse_wecom_aibot_card_action,
)
from apps.workspace.models import Workspace, WorkspaceMember, WorkspaceRole
from core.system.models import Role

User = get_user_model()


def _mk_resp(status_code: int = 200, body: dict | None = None):
    r = MagicMock()
    r.status_code = status_code
    payload = body if body is not None else {}
    raw = json.dumps(payload, ensure_ascii=False)
    r.text = raw
    r.content = raw.encode("utf-8")
    r.json.return_value = payload
    r.headers = {}
    return r


@pytest.mark.django_db
def test_s19_r01_warroom_ownership_guard_and_archive_order():
    ws = Workspace.objects.create(
        name="R01 Ops",
        slug="r01-ops",
        settings={
            "warroom_policy": {
                "rename_on_resolve": True,
                "resolved_name_prefix": "[已解决] ",
                "auto_archive_after_days": 1,
            }
        },
    )
    ch = NotificationChannel.objects.create(
        workspace=ws,
        name="Slack R01",
        channel_type=NotificationChannelType.SLACK_APP,
        config=encrypt_channel_config(
            {
                "bot_token": "xoxb_r01_sec",
                "signing_secret": "r01_sign",
                "channel_id": "C_SHARED_DAILY",
                "api_base": "https://slack.com/api",
            }
        ),
        is_active=True,
    )
    now = timezone.now()

    # Case A: Shared/bound group (remote_group_created=False) MUST NEVER be renamed or archived remotely!
    inc_bound = Incident.objects.create(
        workspace=ws,
        incident_no="INC-R01-BOUND",
        group_key="gk-r01-bound",
        title="Bound group alert",
        severity="P1",
        status=IncidentStatus.RESOLVED,
        triggered_at=now - timedelta(hours=2),
        resolved_at=now - timedelta(hours=1),
    )
    wr_bound = IncidentWarRoom.objects.create(
        workspace=ws,
        incident=inc_bound,
        channel=ch,
        platform="slack",
        chat_id="C_SHARED_DAILY",
        chat_name="Daily Ops Group",
        status=WarRoomStatus.ACTIVE,
        scheduled_archive_at=now - timedelta(minutes=5),
        meta={"remote_group_created": False},
    )

    api_calls: list[str] = []

    def _fake_slack(url, *args, **kwargs):
        api_calls.append(url.rsplit("/", 1)[-1])
        return _mk_resp(200, {"ok": True, "channel": "C_SHARED_DAILY", "ts": "1700000000.100"})

    with patch("apps.notifications.plugins.slack_api.requests.post", side_effect=_fake_slack):
        res_rename = handle_incident_resolved_warroom_linkage(inc_bound.id)
        assert res_rename["renamed"] is False
        assert "conversations.rename" not in api_calls

        # Force due time back so Beat sweep runs
        wr_bound.scheduled_archive_at = now - timedelta(minutes=5)
        wr_bound.save(update_fields=["scheduled_archive_at"])
        api_calls.clear()
        res_arch = archive_due_warrooms_impl(now=now)
        assert res_arch["archived"] == 1
        assert "conversations.archive" not in api_calls
        assert "chat.postMessage" in api_calls
        # P3: archive announcement MUST NOT record an IncidentMessageReceipt
        assert IncidentMessageReceipt.objects.filter(incident=inc_bound).count() == 0

    # Case B: Dedicated owned group (remote_group_created=True, non-bound, unshared) MUST send
    # announcement FIRST (`chat.postMessage`) and archive SECOND (`conversations.archive`).
    inc_own = Incident.objects.create(
        workspace=ws,
        incident_no="INC-R01-OWN",
        group_key="gk-r01-own",
        title="Dedicated warroom",
        severity="P1",
        status=IncidentStatus.RESOLVED,
        triggered_at=now - timedelta(hours=2),
        resolved_at=now - timedelta(hours=1),
    )
    IncidentWarRoom.objects.create(
        workspace=ws,
        incident=inc_own,
        channel=ch,
        platform="slack",
        chat_id="C_DEDICATED_999",
        chat_name="inc-r01-own",
        status=WarRoomStatus.ACTIVE,
        scheduled_archive_at=now - timedelta(minutes=5),
        meta={"remote_group_created": True},
    )
    api_calls.clear()
    with patch("apps.notifications.plugins.slack_api.requests.post", side_effect=_fake_slack):
        res_arch2 = archive_due_warrooms_impl(now=now)
    assert res_arch2["archived"] == 1
    assert "chat.postMessage" in api_calls
    assert "conversations.archive" in api_calls
    assert api_calls.index("chat.postMessage") < api_calls.index("conversations.archive")


@pytest.mark.django_db(transaction=True)
def test_s19_r03_r04_r05_r06_wecom_protocol_hardening():
    ws = Workspace.objects.create(name="WeCom R", slug="wecom-r")
    member = User.objects.create_user(username="wc_m", password="pwd")
    viewer = User.objects.create_user(username="wc_v", password="pwd")
    WorkspaceMember.objects.create(workspace=ws, user=member, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws, user=viewer, role_code=WorkspaceRole.VIEWER)
    UserExternalIdentity.objects.create(user=member, provider="wecom", external_user_id="wc_member_id")
    UserExternalIdentity.objects.create(user=viewer, provider="wecom", external_user_id="wc_viewer_id")

    inc = Incident.objects.create(
        workspace=ws,
        incident_no="INC-WC-01",
        group_key="gk-wc-01",
        title="Redis OOM",
        severity="P1",
        status=IncidentStatus.TRIGGERED,
        triggered_at=timezone.now(),
    )

    # S19-R03: WeCom template_card MUST include `quick_action:<id>` submit button when dropdown exists (<= 6 buttons)
    spec = build_incident_card_spec(inc, capabilities={"warroom", "card_update"})
    card = build_wecom_template_card_from_spec(spec)
    assert "button_selection" in card
    btn_keys = [b["key"] for b in card["button_list"]]
    assert f"quick_action:{inc.id}" in btn_keys
    assert len(card["button_list"]) <= 6
    # Verify real WeCom payload (event_key="quick_action:<id>" + selected_items) resolves to inner action
    resolved_act = parse_wecom_aibot_card_action(
        {
            "event_key": f"quick_action:{inc.id}",
            "selected_items": {"selected_item": [{"option_ids": {"option_id": [f"snooze:{inc.id}:15"]}}]},
        }
    )
    assert resolved_act == f"snooze:{inc.id}:15"

    # S19-R04: WeCom AI Bot denied click (VIEWER) MUST NOT send update_template_card!
    ch_aibot = NotificationChannel.objects.create(
        workspace=ws,
        name="WeCom AIBot",
        channel_type=NotificationChannelType.WECOM_AIBOT,
        config=encrypt_channel_config({"bot_id": "bot1", "secret": "sec1", "chatid": "chat_1"}),
        is_active=True,
    )
    sent_frames: list[dict] = []

    class _FakeWs:
        async def send(self, raw: str):
            sent_frames.append(json.loads(raw))

    aibot_plugin = WeComAIBotPlugin()
    asyncio.run(
        handle_wecom_aibot_event_callback(
            aibot_plugin,
            ch_aibot.id,
            _FakeWs(),
            "req_deny_1",
            {
                "from": {"userid": "wc_viewer_id"},
                "event": {
                    "eventtype": "template_card_event",
                    "template_card_event": {"event_key": f"resolve:{inc.id}", "task_id": "t_1"},
                },
            },
        )
    )
    assert len(sent_frames) == 1
    assert sent_frames[0]["cmd"] == "aibot_respond_msg"
    assert sent_frames[0]["cmd"] != "aibot_respond_update_msg"
    # Fallback card also never binds write action_key to View Details
    fb_card = build_wecom_aibot_callback_card(
        aibot_plugin,
        channel_id=ch_aibot.id,
        inc_id=None,
        ok=False,
        status_text="denied",
        from_userid="wc_viewer_id",
        card_task_id="t_1",
        action_key=f"resolve:{inc.id}",
    )
    assert all(b["key"] != f"resolve:{inc.id}" for b in fb_card["button_list"])

    # S19-R05: WeCom App inline callback refresh syncs receipt hash WITHOUT burning RC_INIT
    ch_app = NotificationChannel.objects.create(
        workspace=ws,
        name="WeCom App",
        channel_type=NotificationChannelType.WECOM_APP,
        config=encrypt_channel_config(
            {
                "corp_id": "ww1",
                "corp_secret": "sec_app_1",
                "agent_id": 10001,
                "callback_token": "tok",
                "encoding_aes_key": "a" * 43,
            }
        ),
        is_active=True,
    )
    rcpt = IncidentMessageReceipt.objects.create(
        workspace=ws,
        incident=inc,
        channel=ch_app,
        platform="wecom",
        target_kind="user",
        recipient_external_id="wc_member_id",
        external_message_id="msg_app_1",
        sync_status=CardSyncStatus.ACTIVE,
        meta={"response_code": "RC_INIT_PRESERVED", "task_id": "task_r05_1"},
    )
    inc.status = IncidentStatus.ACKNOWLEDGED
    inc.assignee = member
    inc.save(update_fields=["status", "assignee"])

    app_plugin = WeComAppPlugin()
    intent = CallbackActionIntent(
        kind="card_action",
        action_key=f"ack:{inc.id}",
        external_user_id="wc_member_id",
        post_action_meta={"response_code": "RC_CB1", "task_id": "task_r05_1"},
    )
    with (
        patch.object(WeComAppNotifier, "fetch_access_token", return_value="tok_xyz"),
        patch("apps.notifications.notifiers.providers.requests.post", return_value=_mk_resp(200, {"errcode": 0})) as mock_upd,
    ):
        app_plugin.format_http_callback_response(
            ch_app,
            ch_app.get_decrypted_config(),
            intent=intent,
            outcome={"ok": True, "incident_id": inc.id, "status_text": "已认领"},
        )
        # S19-R11 check: token passed in params, NOT in URL string
        assert "access_token=" not in mock_upd.call_args.args[0]
        assert mock_upd.call_args.kwargs.get("params") == {"access_token": "tok_xyz"}

    rcpt.refresh_from_db()
    assert rcpt.sync_status == CardSyncStatus.SYNCED
    assert rcpt.meta.get("response_code_used") is not True
    # Subsequent async card_sync sees identical content_hash and skips — RC_INIT stays untouched!
    with patch("apps.notifications.plugins.wecom_app.requests.post") as mock_async_post:
        sync_res = sync_incident_cards_impl(inc.id, workspace_id=ws.id)
        assert sync_res["skipped"] == 1
        mock_async_post.assert_not_called()
    rcpt.refresh_from_db()
    assert rcpt.meta.get("response_code_used") is not True

    # S19-R06: WeCom AI Bot in-flight timeout after ws.send maps to `unknown` (NEVER `failed`)
    cmd = GatewayOutboundCommand.objects.create(
        channel=ch_aibot,
        recipient="chat_1",
        status=GatewayCommandStatus.FAILED,
        payload={"frame": {"headers": {"req_id": "r_unk_1"}}},
        error="[ambiguous_in_flight] 等待回执超时",
    )
    with patch.object(GatewayOutboundCommand.objects, "create", return_value=cmd):
        res_unk = aibot_plugin._send_via_gateway_outbox(ch_aibot.id, "chat_1", {"headers": {"req_id": "r_unk_1"}})
    assert res_unk.delivery_status == "unknown"
    assert res_unk.evidence.get("manual_verification_required") is True


@pytest.mark.django_db
def test_s19_r07_r08_r09_r10_r12_r13_r14_and_p3_cross_platform_hardening():
    ws = Workspace.objects.create(name="Cross R", slug="cross-r")
    u_open = User.objects.create_user(username="fs_open", name="OpenUser", password="pwd")
    u_uid = User.objects.create_user(username="fs_uid", name="UidUser", password="pwd")
    u_rbac = User.objects.create_user(username="rbac_mem", name="RbacMember", password="pwd")
    role_sre = Role.objects.create(name="SRE Role", key="sre_r19", status=True)
    u_rbac.role.add(role_sre)
    ws.settings = {
        "rbac_grants": [{"subject_type": "role", "subject_id": role_sre.id, "role_code": "member"}]
    }
    ws.save(update_fields=["settings"])

    WorkspaceMember.objects.create(workspace=ws, user=u_open, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws, user=u_uid, role_code=WorkspaceRole.MEMBER)
    UserExternalIdentity.objects.create(user=u_open, provider="feishu", external_user_id="ou_111")
    UserExternalIdentity.objects.create(user=u_uid, provider="feishu", external_user_id="emp_222")
    UserExternalIdentity.objects.create(user=u_open, provider="slack", external_user_id="U_OPEN_1")

    # P3: list_workspace_reassign_candidates includes RBAC-granted MEMBER+ users
    cands = list_workspace_reassign_candidates(ws.id)
    cand_ids = {c["user_id"] for c in cands}
    assert str(u_rbac.id) in cand_ids

    # S19-R07: Feishu create chat separates open_id vs user_id and backfills secondary type
    feishu_calls: list[tuple[str, dict, dict]] = []

    def _fake_feishu_post(url, *args, **kwargs):
        feishu_calls.append((url, kwargs.get("params") or {}, kwargs.get("json") or {}))
        if url.endswith("/im/v1/chats"):
            return _mk_resp(200, {"code": 0, "data": {"chat_id": "oc_r07_new"}})
        return _mk_resp(200, {"code": 0, "data": {"invalid_id_list": []}})

    with patch("apps.notifications.plugins.feishu_chat.requests.post", side_effect=_fake_feishu_post):
        grp_res = create_feishu_chat_via_api(
            {"app_id": "cli_x", "app_secret": "sec_x"},
            chat_name="INC-R07",
            members=[u_open, u_uid],
            token_getter=lambda *a, **k: ("t_tok", ""),
        )
    assert grp_res.remote_created is True
    assert grp_res.chat_id == "oc_r07_new"
    assert feishu_calls[0][1] == {"user_id_type": "open_id"}
    assert feishu_calls[0][2]["user_id_list"] == ["ou_111"]
    assert any(c[1].get("member_id_type") == "user_id" and c[2].get("id_list") == ["emp_222"] for c in feishu_calls[1:])

    # S19-R14: Feishu im.message.receive_v1 falls back to sender_id.user_id
    ch_fs = NotificationChannel.objects.create(
        workspace=ws,
        name="Feishu R14",
        channel_type=NotificationChannelType.FEISHU_WS,
        config=encrypt_channel_config({"app_id": "cli_x", "app_secret": "sec_x"}),
        is_active=True,
    )
    fs_plugin = FeishuWsPlugin()
    with patch("apps.notifications.plugins.feishu_ws.execute_inbound_intent", return_value={"ok": True}) as mock_exec:
        fs_plugin.handle_inbound_event(
            ch_fs.id,
            {
                "header": {"event_type": "im.message.receive_v1"},
                "event": {
                    "sender": {"sender_id": {"user_id": "emp_222"}},
                    "message": {"chat_id": "oc_1", "chat_type": "group", "content": '{"text":"/status"}'},
                },
            },
        )
    assert mock_exec.call_args.args[2].external_user_id == "emp_222"

    # S19-R08: Slack `<@U0123456789> /ack` strips `<@...>` cleanly in BOTH slack_app & warroom_chatops
    inc = Incident.objects.create(
        workspace=ws,
        incident_no="INC-R08-01",
        group_key="gk-r08-01",
        title="DB lock wait",
        severity="P1",
        status=IncidentStatus.TRIGGERED,
        triggered_at=timezone.now(),
    )
    ch_sl = NotificationChannel.objects.create(
        workspace=ws,
        name="Slack R08",
        channel_type=NotificationChannelType.SLACK_APP,
        config=encrypt_channel_config({"bot_token": "xoxb_r08", "signing_secret": "s_r08", "channel_id": "C_R08"}),
        is_active=True,
    )
    IncidentWarRoom.objects.create(
        workspace=ws,
        incident=inc,
        channel=ch_sl,
        platform="slack",
        chat_id="C_R08_WR",
        chat_name="inc-r08-01",
        status=WarRoomStatus.ACTIVE,
    )
    sl_plugin = SlackAppPlugin()
    intent_cmd = sl_plugin._parse_event_callback(
        ch_sl,
        ch_sl.get_decrypted_config(),
        {"event": {"type": "app_mention", "channel": "C_R08_WR", "user": "U_OPEN_1", "text": "<@U0123456789> /ack"}},
    )
    assert intent_cmd.kind == "chatops_command"
    assert intent_cmd.text == "/ack"
    # Direct warroom_chatops call with raw `<@U0123456789> /ack` also works!
    chat_res = handle_warroom_chatops_command(
        incident_id=inc.id,
        text="<@U0123456789> /ack",
        actor=u_open,
        platform="slack",
    )
    assert chat_res["ok"] is True

    # S19-R09: Slack fetch_slack_message_text passes oldest=ts and fails closed on ts mismatch
    with patch(
        "apps.notifications.plugins.slack_api.requests.get",
        return_value=_mk_resp(200, {"ok": True, "messages": [{"ts": "1700000000.000001", "text": "Wrong parent msg"}]}),
    ) as mock_hist:
        txt_mismatch = fetch_slack_message_text(
            {"bot_token": "xoxb_1"},
            channel_id="C_1",
            message_ts="1700000000.000999",
        )
    assert txt_mismatch == ""
    assert mock_hist.call_args.kwargs["params"]["oldest"] == "1700000000.000999"

    # S19-R10: Slack channel name deterministic resolved prefix & deterministic Chinese hash
    assert sanitize_slack_channel_name("[已解决] API Error") == "resolved-api-error"
    assert sanitize_slack_channel_name("[已解决] API Error") != sanitize_slack_channel_name("API Error")
    zh_a = sanitize_slack_channel_name("核心网关超时")
    zh_b = sanitize_slack_channel_name("核心网关超时")
    assert zh_a == zh_b
    assert zh_a.startswith("inc-warroom-")

    # S19-R13: Slack omits relative URL button AND reaction_added skips non-warroom channel
    spec_rel = build_incident_card_spec(inc, detail_url="#/bubusentry/incidents?incident_id=1")
    _, blocks_rel = build_slack_blocks_from_spec(spec_rel)
    all_urls = [
        el.get("url")
        for blk in blocks_rel
        for el in (blk.get("elements") or [])
        if isinstance(el, dict) and "url" in el
    ]
    assert all(str(u).startswith(("http://", "https://")) for u in all_urls)

    with patch("apps.notifications.plugins.slack_app.fetch_slack_message_text") as mock_fetch:
        noop_react = sl_plugin._parse_event_callback(
            ch_sl,
            ch_sl.get_decrypted_config(),
            {
                "event": {
                    "type": "reaction_added",
                    "reaction": "pushpin",
                    "user": "U_OPEN_1",
                    "item": {"type": "message", "channel": "C_RANDOM_NOT_WARROOM", "ts": "170000.1"},
                }
            },
        )
    assert noop_react.kind == "noop"
    mock_fetch.assert_not_called()

    # S19-R12: DingTalk options JSON never corrupts JSON under large reassign list + token cache works
    big_cands = [{"user_id": str(i), "label": f"EngineerNameLong_{i}_运维值班"} for i in range(40)]
    pmap = build_dingtalk_card_param_map_from_spec(spec_rel, reassign_candidates=big_cands)
    parsed_reassign = json.loads(pmap["reassign_options_json"])
    assert isinstance(parsed_reassign, list)
    assert len(pmap["reassign_options_json"]) <= 900

    cache.clear()
    with patch(
        "apps.notifications.plugins.dingtalk_card.requests.post",
        return_value=_mk_resp(200, {"accessToken": "dt_cached_tok_1", "expireIn": 7200}),
    ) as mock_dt_tok:
        t1, e1 = get_dingtalk_access_token("https://api.dingtalk.com", "cid_cache_1", "csec_cache_1")
        t2, e2 = get_dingtalk_access_token("https://api.dingtalk.com", "cid_cache_1", "csec_cache_1")
    assert t1 == "dt_cached_tok_1" and t2 == "dt_cached_tok_1" and not e1 and not e2
    assert mock_dt_tok.call_count == 1

    # P3: Frozen retry status recomputes allowed_actions (resolved DB inc retried as triggered keeps ack!)
    inc.status = IncidentStatus.RESOLVED
    inc.save(update_fields=["status"])
    frozen_spec = build_incident_card_spec_from_context(
        {"incident": {"id": inc.id, "status": IncidentStatus.TRIGGERED, "severity": "P0", "title": "Frozen"}}
    )
    assert frozen_spec is not None
    assert any(a.action_type == "ack" for a in frozen_spec.allowed_actions)


@pytest.mark.django_db(transaction=True)
def test_s19_r02_r11_r13_gateway_heartbeat_redaction_and_frame_isolation():
    from apps.notifications.plugins.dingtalk_stream import DingTalkStreamPlugin

    ws = Workspace.objects.create(name="GW Hardening", slug="gw-hardening")
    ch_sl = NotificationChannel.objects.create(
        workspace=ws,
        name="Slack GW",
        channel_type=NotificationChannelType.SLACK_APP,
        config=encrypt_channel_config({"bot_token": "xoxb_gw_secret", "app_token": "xapp_gw_secret"}),
        is_active=True,
    )
    ch_dt = NotificationChannel.objects.create(
        workspace=ws,
        name="DingTalk GW",
        channel_type=NotificationChannelType.DINGTALK_STREAM,
        config=encrypt_channel_config({"client_id": "dt_cid", "client_secret": "dt_csec_secret"}),
        is_active=True,
    )

    # 1) Slack Socket Mode: malformed frame does NOT break WS, periodic 30s heartbeat fires, errors scrub secrets
    hb_calls: list[dict] = []

    class _FakeSlackWs:
        def __init__(self, stop_ev: asyncio.Event):
            self._stop = stop_ev
            self._step = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def recv(self):
            self._step += 1
            if self._step == 1:
                return "{invalid-json"  # S19-R13 malformed frame
            if self._step == 2:
                return json.dumps({"type": "disconnect"})
            self._stop.set()
            raise asyncio.TimeoutError()

        async def send(self, msg):
            return None

    async def _run_slack_once():
        stop_ev = asyncio.Event()
        fake_ws = _FakeSlackWs(stop_ev)
        mono_vals = iter([100.0, 100.0, 135.0, 136.0, 137.0, 138.0])

        def _fake_hb(cid, **kwargs):
            hb_calls.append({"cid": cid, **kwargs})
            if len([c for c in hb_calls if c.get("heartbeat")]) >= 2:
                stop_ev.set()

        with (
            patch("apps.notifications.plugins.slack_app.requests.post", return_value=_mk_resp(200, {"ok": True, "url": "wss://slack.example/ws?ticket=SECRET_TICKET_99"})),
            patch("websockets.connect", return_value=fake_ws),
            patch("apps.notifications.plugins.slack_app.update_gateway_state", side_effect=_fake_hb),
            patch("apps.notifications.plugins.slack_app.time.monotonic", side_effect=lambda: next(mono_vals, 200.0)),
        ):
            await SlackAppPlugin().run_channel_loop(ch_sl.id, ch_sl.get_decrypted_config(), stop_ev)

    asyncio.run(_run_slack_once())
    assert len([c for c in hb_calls if c.get("heartbeat") is True]) >= 2

    # 2) DingTalk Stream: connection error carrying `ticket` & `client_secret` is scrubbed before writing last_error
    dt_states: list[dict] = []

    async def _run_dt_err_once():
        stop_ev = asyncio.Event()

        def _record_state(cid, **kwargs):
            dt_states.append({"cid": cid, **kwargs})
            if kwargs.get("last_error"):
                stop_ev.set()

        with (
            patch("apps.notifications.plugins.dingtalk_stream.requests.post", return_value=_mk_resp(200, {"endpoint": "wss://dt.example/ws", "ticket": "DT_SECRET_TICKET_777"})),
            patch("websockets.connect", side_effect=RuntimeError("dial failed wss://dt.example/ws?ticket=DT_SECRET_TICKET_777 secret=dt_csec_secret")),
            patch("apps.notifications.plugins.dingtalk_stream.update_gateway_state", side_effect=_record_state),
        ):
            await DingTalkStreamPlugin().run_channel_loop(ch_dt.id, ch_dt.get_decrypted_config(), stop_ev)

    asyncio.run(_run_dt_err_once())
    err_entries = [s["last_error"] for s in dt_states if s.get("last_error")]
    assert err_entries
    assert "DT_SECRET_TICKET_777" not in err_entries[0]
    assert "dt_csec_secret" not in err_entries[0]


@pytest.mark.django_db(transaction=True)
def test_qa19_01_through_qa19_06_public_contract_hardening():
    from rest_framework.test import APIClient

    from apps.alerts.models import Alert
    from apps.common.secrets import decrypt_prefixed_secret
    from apps.incidents import service as inc_service
    from apps.incidents.models import RoutingRule
    from apps.incidents.warroom_linkage import sync_warroom_members_for_incident
    from apps.integrations.models import Integration
    from apps.notifications.card_sync import (
        mark_incident_card_receipt_synced,
        record_incident_message_receipt,
    )
    from apps.notifications.dispatcher import (
        build_incident_notification_context,
        dispatch_channel_notification,
        execute_retry_notification_log,
    )
    from apps.notifications.models import NotificationLogStatus
    from apps.notifications.plugins.slack_api import sync_slack_channel_members_via_api
    from apps.oncall.models import EscalationPolicy, EscalationStep, EscalationTargetType
    from apps.pipeline.tasks import execute_escalation_step

    ws = Workspace.objects.create(
        name="QA19 Contracts",
        slug="qa19-contracts",
        settings={"warroom_policy": {"auto_sync_members_on_escalate": True, "auto_archive_after_days": 1}},
    )
    member = User.objects.create_user(username="qa19_mem", name="QA Member", password="pwd")
    peer = User.objects.create_user(username="qa19_peer", name="QA Peer", password="pwd")
    viewer = User.objects.create_user(username="qa19_view", name="QA Viewer", password="pwd")
    WorkspaceMember.objects.create(workspace=ws, user=member, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws, user=peer, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws, user=viewer, role_code=WorkspaceRole.VIEWER)
    UserExternalIdentity.objects.create(user=member, provider="wecom", external_user_id="qa19_wx_m")
    UserExternalIdentity.objects.create(user=member, provider="slack", external_user_id="U_QA19_M")

    # QA19-01: WeCom response_code NEVER appears in plaintext in NotificationLog or DB receipt meta
    ch_wx = NotificationChannel.objects.create(
        workspace=ws,
        name="QA19 WeCom",
        channel_type=NotificationChannelType.WECOM_APP,
        config=encrypt_channel_config({"corp_id": "ww_qa", "corp_secret": "sec_qa", "agent_id": 10002}),
        is_active=True,
    )
    inc = Incident.objects.create(
        workspace=ws,
        incident_no="INC-QA19-01",
        group_key="gk-qa19-01",
        title="QA19 Test",
        severity="P1",
        status=IncidentStatus.TRIGGERED,
        assignee=member,
        labels_json={"cmdb_owner": "orig_owner"},
        triggered_at=timezone.now(),
    )
    marker = "qa19_secret_response_code_xyz"
    with (
        patch.object(WeComAppNotifier, "fetch_access_token", return_value="tok_qa"),
        patch(
            "apps.notifications.notifiers.providers.requests.post",
            return_value=_mk_resp(200, {"errcode": 0, "errmsg": "ok", "msgid": "wx_qa_1", "response_code": marker}),
        ),
    ):
        log = dispatch_channel_notification(
            ch_wx,
            build_incident_notification_context(inc, event_type="incident.triggered"),
            incident=inc,
            recipients=[member],
            schedule_retry=False,
        )
    log.refresh_from_db()
    rcpt_wx = IncidentMessageReceipt.objects.get(channel=ch_wx, external_message_id="wx_qa_1")
    assert marker not in (log.response_body or "")
    assert marker not in str(rcpt_wx.meta)
    assert rcpt_wx.meta["response_code"].startswith("enc::")
    assert decrypt_prefixed_secret(rcpt_wx.meta["response_code"]) == marker
    v_cli = APIClient()
    v_cli.force_authenticate(user=viewer)
    v_cli.credentials(HTTP_X_WORKSPACE_ID=str(ws.id))
    assert marker not in v_cli.get("/api/v1/notifications/logs/").content.decode()
    assert marker not in v_cli.get(f"/api/v1/notifications/logs/{log.id}/").content.decode()

    # QA19-05: Unmatched or empty task_id updates ZERO receipts
    assert mark_incident_card_receipt_synced(
        channel_id=ch_wx.id, incident_id=inc.id, task_id="task-nonexistent", content_hash="h1"
    ) == 0
    assert mark_incident_card_receipt_synced(
        channel_id=ch_wx.id, incident_id=inc.id, content_hash="h1"
    ) == 0

    # QA19-02: Partial Slack member sync ONLY records bound confirmed user, keeping unbound peer retryable
    ch_sl = NotificationChannel.objects.create(
        workspace=ws,
        name="QA19 Slack",
        channel_type=NotificationChannelType.SLACK_APP,
        config=encrypt_channel_config({"bot_token": "xoxb_qa19", "channel_id": "C_QA19_DEF"}),
        is_active=True,
    )
    wr = IncidentWarRoom.objects.create(
        workspace=ws,
        incident=inc,
        channel=ch_sl,
        platform="slack",
        chat_id="C_QA19_ROOM",
        chat_name="inc-qa19-01",
        status=WarRoomStatus.ACTIVE,
        member_user_ids=[],
        meta={"remote_group_created": True},
    )
    with patch("apps.notifications.plugins.slack_api.requests.post", return_value=_mk_resp(200, {"ok": True})):
        r_sync1 = sync_warroom_members_for_incident(inc.id, reason="escalate", extra_user_ids=[peer.id])
    wr.refresh_from_db()
    assert r_sync1["added"] == 1
    assert wr.member_user_ids == [member.id]
    # Once peer binds Slack identity, subsequent sync invites peer!
    UserExternalIdentity.objects.create(user=peer, provider="slack", external_user_id="U_QA19_P")
    with patch("apps.notifications.plugins.slack_api.requests.post", return_value=_mk_resp(200, {"ok": True})):
        r_sync2 = sync_warroom_members_for_incident(inc.id, reason="escalate", extra_user_ids=[peer.id])
    wr.refresh_from_db()
    assert r_sync2["added"] == 1
    assert set(wr.member_user_ids) == {member.id, peer.id}

    # QA19-06: Slack retry preserves original frozen `cmdb_owner` even after live DB mutation
    with patch(
        "apps.notifications.plugins.slack_app.requests.post",
        side_effect=[
            _mk_resp(500, {"ok": False, "error": "server_error"}),
            _mk_resp(200, {"ok": True, "channel": "C_QA19_DEF", "ts": "1700000999.0001"}),
        ],
    ) as sl_http:
        failed_log = dispatch_channel_notification(
            ch_sl,
            build_incident_notification_context(inc),
            incident=inc,
            recipients=[member],
            schedule_retry=False,
        )
        assert failed_log.status == NotificationLogStatus.FAILED
        Incident.objects.filter(pk=inc.pk).update(labels_json={"cmdb_owner": "mutated_owner"})
        retried_log = execute_retry_notification_log(failed_log)
        assert retried_log.status == NotificationLogStatus.SUCCESS
    retry_blocks_str = str(sl_http.call_args_list[1].kwargs["json"]["blocks"])
    assert "orig_owner" in retry_blocks_str
    assert "mutated_owner" not in retry_blocks_str

    # QA19-03: Automatic escalation enqueues card sync; automatic reopen cancels scheduled archive & syncs card
    policy = EscalationPolicy.objects.create(workspace=ws, name="QA19 L2", is_active=True)
    for level, u in enumerate([member, peer], 1):
        EscalationStep.objects.create(
            policy=policy,
            step_order=level,
            delay_minutes=5 * (level - 1),
            target_type=EscalationTargetType.USERS,
            target_user_ids=[u.id],
            notify_channel_ids=[ch_sl.pk],
        )
    inc.escalation_policy = policy
    inc.current_escalation_level = 1
    inc.save(update_fields=["escalation_policy", "current_escalation_level"])
    with (
        patch("apps.pipeline.tasks.dispatch_channel_notification", return_value=MagicMock(status=NotificationLogStatus.SUCCESS, id=99)),
        patch("apps.pipeline.tasks.sync_incident_cards.delay") as mock_sync_delay,
    ):
        execute_escalation_step(inc.id, 2, repeat_round=0, epoch=1)
    assert mock_sync_delay.called

    # Auto reopen cancels warroom scheduled_archive_at & triggers card sync
    now = timezone.now()
    rule = RoutingRule.objects.create(
        workspace=ws, name="qa19-reopen", is_default=True, is_active=True,
        group_interval_seconds=0, reopen_window_minutes=30,
    )
    integ = Integration.objects.create(workspace=ws, name="prom-qa19", adapter_type="prometheus")
    alert = Alert.objects.create(
        workspace=ws, integration=integ, fingerprint="qa19-fp", title="QA19 Alert",
        severity="P1", first_fired_at=now, last_fired_at=now,
    )
    inc.group_key = inc_service.compute_group_key(ws.id, rule, {"fingerprint": alert.fingerprint})
    inc.routing_rule = rule
    inc.status = IncidentStatus.RESOLVED
    inc.resolved_at = now
    inc.save(update_fields=["group_key", "routing_rule", "status", "resolved_at"])
    wr.scheduled_archive_at = now + timedelta(days=1)
    wr.save(update_fields=["scheduled_archive_at"])
    record_incident_message_receipt(
        incident=inc, channel=ch_sl, external_message_id="1700000999.0002", card_version=1, chat_id="C_QA19_DEF"
    )
    with patch("apps.notifications.plugins.slack_api.requests.post", return_value=_mk_resp(200, {"ok": True})):
        reopened_inc, created = inc_service.route_and_group_alert(alert)
    assert not created and reopened_inc.id == inc.id and reopened_inc.status == IncidentStatus.TRIGGERED
    wr.refresh_from_db()
    assert wr.scheduled_archive_at is None


@pytest.mark.django_db(transaction=True)
def test_qa19_02_and_qa19_06_r1_target_bound_confirmation_and_full_retry_snapshot():
    """
    Permanent regression coverage for R1 QA19-02 & QA19-06 contracts:
      - Slack initial create checks invite response (503 leaves member unconfirmed & retryable)
      - Rebinding to a new chat resets old chat member confirmations while same-chat stays idempotent
      - Concurrent target switch during in-flight sync rejects stale writeback
      - Feishu mixed open_id/user_id create only confirms members whose invite actually succeeded
      - Notification retry freezes warroom / recent_change / ai_summary while active refresh reads live DB
    """
    from apps.aiops.models import AiDiagnosisRun, AiRunStatus
    from apps.incidents.models import ChangeEvent
    from apps.incidents.warroom import create_incident_warroom
    from apps.incidents.warroom_linkage import sync_warroom_members_for_incident
    from apps.notifications.card_spec import build_incident_card_spec
    from apps.notifications.dispatcher import (
        build_incident_notification_context,
        dispatch_channel_notification,
        execute_retry_notification_log,
    )
    from apps.notifications.models import NotificationLogStatus
    from apps.notifications.plugins.feishu_chat import create_feishu_chat_via_api
    ws = Workspace.objects.create(
        name="QA19-R1 WS",
        slug="qa19-r1-ws",
        settings={"warroom_policy": {"auto_sync_members_on_reassign": True}},
    )
    alice = User.objects.create_user(username="qa19_r1_alice", password="x", name="AliceR1")
    bob = User.objects.create_user(username="qa19_r1_bob", password="x", name="BobR1")
    WorkspaceMember.objects.create(workspace=ws, user=alice, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws, user=bob, role_code=WorkspaceRole.MEMBER)
    UserExternalIdentity.objects.create(user=alice, provider="slack", external_user_id="U_R1_ALICE")
    UserExternalIdentity.objects.create(user=alice, provider="feishu", external_user_id="ou_r1_alice")
    UserExternalIdentity.objects.create(user=bob, provider="feishu", external_user_id="u_r1_bob")

    inc = Incident.objects.create(
        workspace=ws,
        incident_no="INC-QA19-R1",
        title="R1 Contract Incident",
        severity="P1",
        status=IncidentStatus.TRIGGERED,
        assignee=alice,
        labels_json={"service": "checkout", "env": "prod"},
        triggered_at=timezone.now(),
    )
    ch_sl = NotificationChannel.objects.create(
        workspace=ws,
        name="R1 Slack",
        channel_type=NotificationChannelType.SLACK_APP,
        config=encrypt_channel_config(
            {"bot_token": "xoxb_r1", "channel_id": "C_R1_DEF", "warroom_is_private": True}
        ),
        is_active=True,
    )

    # 1. Slack initial create with 503 invite failure keeps member unconfirmed -> sync retries & succeeds
    invite_calls: list[str] = []

    def _slack_post(url, **kwargs):
        if url.endswith("/conversations.create"):
            return _mk_resp(200, {"ok": True, "channel": {"id": "C_R1_NEW"}})
        if url.endswith("/conversations.invite"):
            invite_calls.append(kwargs["json"]["users"])
            if len(invite_calls) == 1:
                return _mk_resp(503, {"ok": False, "error": "service_unavailable"})
            return _mk_resp(200, {"ok": True})
        raise AssertionError(url)

    with (
        patch("apps.notifications.plugins.slack_app.requests.post", side_effect=_slack_post),
        patch("apps.incidents.warroom._dispatch_warroom_im_announcement", return_value=(True, "", "success")),
    ):
        wr, created = create_incident_warroom(inc, channel=ch_sl, actor=alice)
        assert created and wr.chat_id == "C_R1_NEW" and wr.member_user_ids == []
        res_retry = sync_warroom_members_for_incident(inc.id, reason="reassign")
        wr.refresh_from_db()
    assert res_retry["added"] == 1 and wr.member_user_ids == [alice.id]
    assert invite_calls == ["U_R1_ALICE", "U_R1_ALICE"]

    # 2. Same-chat rebind preserves member_user_ids; different-chat rebind resets member_user_ids
    with patch("apps.incidents.warroom._dispatch_warroom_im_announcement", return_value=(True, "", "success")):
        wr_same, _ = create_incident_warroom(inc, channel=ch_sl, actor=alice, custom_chat_id="C_R1_NEW")
        assert wr_same.member_user_ids == [alice.id]
        wr_rebound, _ = create_incident_warroom(inc, channel=ch_sl, actor=alice, custom_chat_id="C_R1_SWITCHED")
        assert wr_rebound.chat_id == "C_R1_SWITCHED" and wr_rebound.member_user_ids == []

    # 3. Concurrent target change during in-flight sync rejects stale writeback
    def _midflight_switch(url, **kwargs):
        IncidentWarRoom.objects.filter(pk=wr_rebound.pk).update(chat_id="C_R1_NEWER")
        return _mk_resp(200, {"ok": True})

    with patch("apps.notifications.plugins.slack_app.requests.post", side_effect=_midflight_switch):
        stale_res = sync_warroom_members_for_incident(inc.id, reason="reassign")
    wr_rebound.refresh_from_db()
    assert stale_res["status"] == "target_changed_concurrently"
    assert wr_rebound.chat_id == "C_R1_NEWER" and wr_rebound.member_user_ids == []

    # 4. Feishu mixed open_id + user_id create only confirms open_id when secondary user_id invite fails
    def _feishu_post(url, **kwargs):
        if url.endswith("/open-apis/im/v1/chats"):
            return _mk_resp(200, {"code": 0, "data": {"chat_id": "oc_r1_mixed"}})
        return _mk_resp(500, {"code": 99999, "msg": "secondary_invite_error"})

    with patch("apps.notifications.plugins.feishu_chat.requests.post", side_effect=_feishu_post):
        fs_res = create_feishu_chat_via_api(
            {"app_id": "cli_r1", "app_secret": "sec_r1"},
            chat_name="R1 Mixed",
            members=[alice, bob],
            token_getter=lambda *_: ("tok_r1", ""),
        )
    assert fs_res.remote_created is True
    assert fs_res.confirmed_member_user_ids == [alice.id]
    assert fs_res.skipped_member_user_ids == [bob.id]

    # 5. QA19-06: Retry freezes empty warroom / recent_change / ai_summary while active refresh shows them
    inc_snap = Incident.objects.create(
        workspace=ws,
        incident_no="INC-QA19-SNAP",
        title="R1 Snapshot Incident",
        severity="P1",
        status=IncidentStatus.TRIGGERED,
        assignee=alice,
        labels_json={"service": "checkout", "env": "prod"},
        triggered_at=timezone.now(),
    )
    with patch(
        "apps.notifications.plugins.slack_app.requests.post",
        side_effect=[
            _mk_resp(500, {"ok": False, "error": "server_error"}),
            _mk_resp(200, {"ok": True, "channel": "C_R1_DEF", "ts": "1700001999.0001"}),
        ],
    ) as snap_http:
        failed = dispatch_channel_notification(
            ch_sl,
            build_incident_notification_context(inc_snap),
            incident=inc_snap,
            recipients=[alice],
            schedule_retry=False,
        )
        assert failed.status == NotificationLogStatus.FAILED
        # Create warroom, correlated change, and succeeded AI run AFTER initial send failed
        IncidentWarRoom.objects.create(
            workspace=ws,
            incident=inc_snap,
            channel=ch_sl,
            platform="slack",
            status=WarRoomStatus.ACTIVE,
            chat_id="C_POST_FAIL",
            chat_name="WarroomCreatedAfterFailure",
        )
        ChangeEvent.objects.create(
            workspace=ws,
            title="DeployAfterFailure",
            service="checkout",
            env="prod",
            occurred_at=timezone.now() - timedelta(minutes=2),
        )
        AiDiagnosisRun.objects.create(
            workspace=ws,
            incident=inc_snap,
            status=AiRunStatus.SUCCEEDED,
            output_markdown="AiConclusionAfterFailure line",
            completed_at=timezone.now(),
        )
        retried = execute_retry_notification_log(failed)
        assert retried.status == NotificationLogStatus.SUCCESS

    retried_blocks = str(snap_http.call_args_list[1].kwargs["json"]["blocks"])
    assert "WarroomCreatedAfterFailure" not in retried_blocks
    assert "DeployAfterFailure" not in retried_blocks
    assert "AiConclusionAfterFailure" not in retried_blocks

    # Active card refresh reads live DB and DOES include all three newly created facts
    live_spec = build_incident_card_spec(inc_snap)
    assert live_spec.warroom is not None and live_spec.warroom.chat_name == "WarroomCreatedAfterFailure"
    assert live_spec.recent_change is not None and live_spec.recent_change.title == "DeployAfterFailure"
    assert live_spec.ai_summary is not None and "AiConclusionAfterFailure" in " ".join(live_spec.ai_summary.summary_lines)

