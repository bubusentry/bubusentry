"""
Sprint 19 Batch 2 (`S19-02`) Regression Suite:
  1. Card-First inbound actions (`snooze`, `severity`, `reassign` user/team + cross-workspace block,
     `create_warroom` idempotency, `ai_triage` read-only VIEWER allowed + no-provider graceful decline)
  2. Cross-entry async card sync (`card_sync.py`):
     - monotonic `card_version` rejects out-of-order stale updates
     - `content_hash` skips redundant remote calls
     - single-channel failure isolation + secret scrubbing
     - `EXPIRED` stops future refreshes
  3. War Room dynamic linkage (`warroom_linkage.py`):
     - reassign & escalation incremental add-only member sync (never kicks prior members, idempotent)
     - resolve rename (idempotent prefix) & delayed archive scheduling
     - reopen cancels pending delayed archive and restores original name (Beat in-lock re-verify prevents race)
  4. Explicit War Room evidence capture (`ingest_warroom_evidence`):
     - strict tenant / active warroom / MEMBER RBAC enforcement
     - `(incident_id, source_message_id)` idempotency
     - `action_item` target attaches to existing Postmortem or gracefully falls back to timeline without auto-creating PM
"""
from __future__ import annotations

from datetime import timedelta
import uuid

from django.contrib.auth import get_user_model
from django.utils import timezone
import pytest

from apps.alerts.models import Alert
from apps.aiops.models import AiDiagnosisRun, AiProvider, AiRunStatus
from apps.incidents.commands import (
    ack_incident,
    attach_alerts_to_incident,
    merge_incidents,
    reassign_incident,
    reopen_incident,
    resolve_incident,
)
from apps.incidents.models import (
    ChangeEvent,
    ChangeEventType,
    Incident,
    IncidentPostmortem,
    IncidentStatus,
    IncidentTimeline,
    IncidentWarRoom,
    PostmortemActionItem,
    TimelineEventType,
    WarRoomStatus,
)
from apps.incidents.serializers import IncidentReassignSerializer
from apps.incidents.warroom_linkage import (
    archive_due_warrooms_impl,
    handle_incident_reopened_warroom_linkage,
    handle_incident_resolved_warroom_linkage,
    sync_warroom_members_for_incident,
)
from apps.notifications.card_spec import build_incident_card_spec
from apps.notifications.card_sync import (
    next_monotonic_card_version,
    record_incident_message_receipt,
    sync_incident_cards_impl,
)
from apps.notifications.crypto_config import encrypt_channel_config
from apps.notifications.models import (
    CardSyncStatus,
    IncidentMessageReceipt,
    NotificationChannel,
    UserNotificationProfile,
)
from apps.notifications.notifiers.base import NotificationResult
from apps.notifications.plugins import channel_plugin_registry
from apps.notifications.plugins.base import (
    BaseChannelPlugin,
    CallbackActionIntent,
    CardUpdateResult,
    ChannelPluginManifest,
    ConfigFieldSpec,
    WarRoomGroupResult,
    WarRoomLifecycleResult,
    WarRoomMemberSyncResult,
)
from apps.notifications.plugins.inbound import execute_inbound_intent
from apps.workspace.models import Team, TeamMember, Workspace, WorkspaceMember, WorkspaceRole

User = get_user_model()


class _S19MockPlugin(BaseChannelPlugin):
    manifest = ChannelPluginManifest(
        channel_type="s19_mock_im",
        name="S19 Mock IM",
        platform="s19mock",
        identity_provider="s19mock",
        capabilities=[
            "push_card",
            "warroom",
            "warroom_create_group",
            "card_update",
            "warroom_sync_members",
            "warroom_rename_group",
            "warroom_archive_group",
        ],
        config_schema=[
            ConfigFieldSpec(key="api_token", label="Token", field_type="password", sensitive=True),
        ],
    )

    def __init__(self):
        self.updated_cards: list[tuple[str, int, str]] = []
        self.synced_members: list[tuple[str, list[int]]] = []
        self.renamed_groups: list[tuple[str, str]] = []
        self.archived_groups: list[str] = []
        self.next_card_mode = "synced"  # synced | expired | raise | fail

    def send(self, channel, config, context, recipients=None, template_override=""):
        return NotificationResult(ok=True, response_body="ok")

    def create_warroom_group(self, channel, config, *, chat_name, members):
        return WarRoomGroupResult(
            chat_id=f"mock_chat_{uuid.uuid4().hex[:8]}",
            join_url="https://mock.im/join/room",
            note="mock remote group created",
            remote_created=True,
        )

    def update_incident_card(self, channel, config, *, receipt, card_spec):
        if self.next_card_mode == "raise":
            raise RuntimeError(f"upstream failed with token {config.get('api_token', '')}")
        if self.next_card_mode == "expired":
            return CardUpdateResult(ok=False, status="expired", reason="response_code expired")
        if self.next_card_mode == "fail":
            return CardUpdateResult(ok=False, status="failed", reason="HTTP 502")
        self.updated_cards.append((receipt.external_message_id, card_spec.card_version, card_spec.status))
        return CardUpdateResult(ok=True, status="synced", external_message_id=receipt.external_message_id)

    def sync_warroom_members(self, channel, config, *, chat_id, members):
        self.synced_members.append((chat_id, [u.id for u in members]))
        return WarRoomMemberSyncResult(ok=True, status="synced", added_count=len(members))

    def rename_warroom_group(self, channel, config, *, chat_id, new_name):
        self.renamed_groups.append((chat_id, new_name))
        return WarRoomLifecycleResult(ok=True, status="applied")

    def archive_warroom_group(self, channel, config, *, chat_id):
        self.archived_groups.append(chat_id)
        return WarRoomLifecycleResult(ok=True, status="applied")


@pytest.fixture
def mock_s19_plugin():
    plugin = _S19MockPlugin()
    channel_plugin_registry.register(plugin)
    try:
        yield plugin
    finally:
        channel_plugin_registry.unregister("s19_mock_im")


def _setup_workspace_fixture(*, ws_settings=None):
    sfx = uuid.uuid4().hex[:8]
    member = User.objects.create_user(username=f"s19_mem_{sfx}", password="pw", name="成员甲")
    peer = User.objects.create_user(username=f"s19_peer_{sfx}", password="pw", name="成员乙")
    viewer = User.objects.create_user(username=f"s19_view_{sfx}", password="pw", name="只读丙")
    outsider = User.objects.create_user(username=f"s19_out_{sfx}", password="pw", name="外部丁")

    ws = Workspace.objects.create(name=f"WS {sfx}", slug=f"ws-{sfx}", settings=ws_settings or {})
    other_ws = Workspace.objects.create(name=f"Other {sfx}", slug=f"other-{sfx}")

    WorkspaceMember.objects.create(workspace=ws, user=member, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws, user=peer, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws, user=viewer, role_code=WorkspaceRole.VIEWER)
    WorkspaceMember.objects.create(workspace=other_ws, user=outsider, role_code=WorkspaceRole.MEMBER)

    team_a = Team.objects.create(workspace=ws, name="SRE Team")
    TeamMember.objects.create(team=team_a, user=peer)
    team_other = Team.objects.create(workspace=other_ws, name="Other Team")

    UserNotificationProfile.objects.create(user=member, external_identities={"s19mock": f"ext_mem_{sfx}"})
    UserNotificationProfile.objects.create(user=viewer, external_identities={"s19mock": f"ext_view_{sfx}"})

    ch = NotificationChannel.objects.create(
        workspace=ws,
        name="Mock IM",
        channel_type="s19_mock_im",
        config=encrypt_channel_config({"api_token": "secret_s19_tok_98765"}),
        is_active=True,
    )

    inc = Incident.objects.create(
        workspace=ws,
        incident_no=f"INC-S192-{sfx.upper()}",
        group_key=f"gk-{sfx}",
        title="Payment gateway timeout",
        severity="P2",
        status=IncidentStatus.TRIGGERED,
        assignee=member,
        triggered_at=timezone.now() - timedelta(minutes=5),
    )
    return {
        "sfx": sfx,
        "ws": ws,
        "other_ws": other_ws,
        "member": member,
        "peer": peer,
        "viewer": viewer,
        "outsider": outsider,
        "team_a": team_a,
        "team_other": team_other,
        "ch": ch,
        "inc": inc,
        "ext_member": f"ext_mem_{sfx}",
        "ext_viewer": f"ext_view_{sfx}",
    }


@pytest.mark.django_db
class TestS1902CardFirstActions:
    def test_card_actions_snooze_severity_reassign_warroom_and_rbac(self, mock_s19_plugin):
        ctx = _setup_workspace_fixture()
        ch, inc = ctx["ch"], ctx["inc"]

        # 1. VIEWER blocked on write action (`snooze`)
        r_view = execute_inbound_intent(
            ch,
            mock_s19_plugin,
            CallbackActionIntent(
                kind="card_action",
                action_key=f"snooze:{inc.id}:30",
                external_user_id=ctx["ext_viewer"],
            ),
        )
        assert r_view["ok"] is False

        # 2. MEMBER snoozes 30m
        r_snz = execute_inbound_intent(
            ch,
            mock_s19_plugin,
            CallbackActionIntent(
                kind="card_action",
                action_key=f"snooze:{inc.id}:30",
                external_user_id=ctx["ext_member"],
            ),
        )
        assert r_snz["ok"] is True and r_snz["applied"] is True
        inc.refresh_from_db()
        assert inc.snoozed_until is not None

        # 3. Severity change + idempotent replay
        r_sev = execute_inbound_intent(
            ch,
            mock_s19_plugin,
            CallbackActionIntent(
                kind="card_action",
                action_key=f"severity:{inc.id}:P0",
                external_user_id=ctx["ext_member"],
            ),
        )
        assert r_sev["ok"] is True and r_sev["applied"] is True
        inc.refresh_from_db()
        assert inc.severity == "P0"

        r_sev_dup = execute_inbound_intent(
            ch,
            mock_s19_plugin,
            CallbackActionIntent(
                kind="card_action",
                action_key=f"severity:{inc.id}:P0",
                external_user_id=ctx["ext_member"],
            ),
        )
        assert r_sev_dup["ok"] is True and r_sev_dup["idempotent_replay"] is True

        # 4. Reassign cross-workspace user & team MUST be rejected
        r_out_u = execute_inbound_intent(
            ch,
            mock_s19_plugin,
            CallbackActionIntent(
                kind="card_action",
                action_key=f"reassign:{inc.id}:user:{ctx['outsider'].id}",
                external_user_id=ctx["ext_member"],
            ),
        )
        assert r_out_u["ok"] is False

        r_out_t = execute_inbound_intent(
            ch,
            mock_s19_plugin,
            CallbackActionIntent(
                kind="card_action",
                action_key=f"reassign:{inc.id}:team:{ctx['team_other'].id}",
                external_user_id=ctx["ext_member"],
            ),
        )
        assert r_out_t["ok"] is False

        # Reassign to read-only VIEWER MUST be rejected (P2-4) — both IM card and Web serializer
        r_view_u = execute_inbound_intent(
            ch,
            mock_s19_plugin,
            CallbackActionIntent(
                kind="card_action",
                action_key=f"reassign:{inc.id}:user:{ctx['viewer'].id}",
                external_user_id=ctx["ext_member"],
            ),
        )
        assert r_view_u["ok"] is False

        web_ser_viewer = IncidentReassignSerializer(
            data={"assignee_id": ctx["viewer"].id},
            context={"workspace_id": ctx["ws"].id},
        )
        assert web_ser_viewer.is_valid() is False
        web_ser_outsider = IncidentReassignSerializer(
            data={"assignee_id": ctx["outsider"].id},
            context={"workspace_id": ctx["ws"].id},
        )
        assert web_ser_outsider.is_valid() is False
        web_ser_member = IncidentReassignSerializer(
            data={"assignee_id": ctx["peer"].id},
            context={"workspace_id": ctx["ws"].id},
        )
        assert web_ser_member.is_valid() is True

        # Valid same-workspace user reassign + team reassign idempotency (P2-4)
        r_re = execute_inbound_intent(
            ch,
            mock_s19_plugin,
            CallbackActionIntent(
                kind="card_action",
                action_key=f"reassign:{inc.id}:user:{ctx['peer'].id}",
                external_user_id=ctx["ext_member"],
            ),
        )
        assert r_re["ok"] is True and r_re["applied"] is True
        inc.refresh_from_db()
        assert inc.assignee_id == ctx["peer"].id

        r_tm1 = execute_inbound_intent(
            ch,
            mock_s19_plugin,
            CallbackActionIntent(
                kind="card_action",
                action_key=f"reassign:{inc.id}:team:{ctx['team_a'].id}",
                external_user_id=ctx["ext_member"],
            ),
        )
        assert r_tm1["ok"] is True and r_tm1["applied"] is True
        r_tm2 = execute_inbound_intent(
            ch,
            mock_s19_plugin,
            CallbackActionIntent(
                kind="card_action",
                action_key=f"reassign:{inc.id}:team:{ctx['team_a'].id}",
                external_user_id=ctx["ext_member"],
            ),
        )
        assert r_tm2["ok"] is True and r_tm2["idempotent_replay"] is True

        # 5. One-click create_warroom + idempotent reuse
        r_wr1 = execute_inbound_intent(
            ch,
            mock_s19_plugin,
            CallbackActionIntent(
                kind="card_action",
                action_key=f"create_warroom:{inc.id}",
                external_user_id=ctx["ext_member"],
            ),
        )
        assert r_wr1["ok"] is True and r_wr1["applied"] is True and r_wr1["warroom_id"]
        r_wr2 = execute_inbound_intent(
            ch,
            mock_s19_plugin,
            CallbackActionIntent(
                kind="card_action",
                action_key=f"create_warroom:{inc.id}",
                external_user_id=ctx["ext_member"],
            ),
        )
        assert r_wr2["ok"] is True and r_wr2["idempotent_replay"] is True
        assert r_wr2["warroom_id"] == r_wr1["warroom_id"]

    def test_card_action_ai_triage_requires_member_and_handles_missing_provider(self, mock_s19_plugin, monkeypatch):
        ctx = _setup_workspace_fixture()
        ch, inc = ctx["ch"], ctx["inc"]

        # P1-2: VIEWER is rejected on IM `ai_triage` just like Web `POST /api/v1/aiops/runs/run/`
        r_view = execute_inbound_intent(
            ch,
            mock_s19_plugin,
            CallbackActionIntent(
                kind="card_action",
                action_key=f"ai_triage:{inc.id}",
                external_user_id=ctx["ext_viewer"],
            ),
        )
        assert r_view["ok"] is False
        assert AiDiagnosisRun.objects.filter(incident=inc).count() == 0

        # Without AI provider configured: MEMBER gets clean non-500 guidance
        r_none = execute_inbound_intent(
            ch,
            mock_s19_plugin,
            CallbackActionIntent(
                kind="card_action",
                action_key=f"ai_triage:{inc.id}",
                external_user_id=ctx["ext_member"],
            ),
        )
        assert r_none["ok"] is False
        assert "AI" in r_none["status_text"]

        # With active AI provider: MEMBER triggers async read-only diagnosis; second click is idempotent in-flight
        AiProvider.objects.create(
            workspace=ctx["ws"],
            name="Test OpenAI",
            plugin_type="openai_compatible",
            is_active=True,
            is_default=True,
        )
        monkeypatch.setattr("apps.aiops.tasks.run_ai_diagnosis_task.delay", lambda *a, **kw: None)
        r_ai1 = execute_inbound_intent(
            ch,
            mock_s19_plugin,
            CallbackActionIntent(
                kind="card_action",
                action_key=f"ai_triage:{inc.id}",
                external_user_id=ctx["ext_member"],
            ),
        )
        assert r_ai1["ok"] is True and r_ai1["applied"] is True and r_ai1["ai_run_id"]
        run = AiDiagnosisRun.objects.get(pk=r_ai1["ai_run_id"])
        assert run.trigger_source == "im_card"
        assert run.status == AiRunStatus.PENDING

        r_ai2 = execute_inbound_intent(
            ch,
            mock_s19_plugin,
            CallbackActionIntent(
                kind="card_action",
                action_key=f"ai_triage:{inc.id}",
                external_user_id=ctx["ext_member"],
            ),
        )
        assert r_ai2["ok"] is True and r_ai2["idempotent_replay"] is True


@pytest.mark.django_db
class TestS1902CrossEntryCardSync:
    def test_monotonic_version_noop_hash_secret_scrub_and_expired_stop(self, mock_s19_plugin):
        ctx = _setup_workspace_fixture()
        ch, inc = ctx["ch"], ctx["inc"]

        rcpt = record_incident_message_receipt(
            incident=inc,
            channel=ch,
            external_message_id="msg-card-01",
            chat_id="chat-01",
            card_version=1000,
        )
        assert rcpt is not None

        # 1. Sync v2000 succeeds
        res1 = sync_incident_cards_impl(inc.id, workspace_id=inc.workspace_id, target_version=2000)
        assert res1["synced"] == 1
        rcpt.refresh_from_db()
        assert rcpt.sync_status == CardSyncStatus.SYNCED
        assert rcpt.card_version >= 2000

        # 2. Out-of-order stale task (v1500 < current) AND same-version task (v2000 == current) are strictly dropped (P2-3)
        calls_before = len(mock_s19_plugin.updated_cards)
        res_stale = sync_incident_cards_impl(inc.id, workspace_id=inc.workspace_id, target_version=1500)
        assert res_stale["stale_dropped"] == 1
        res_same_ver = sync_incident_cards_impl(inc.id, workspace_id=inc.workspace_id, target_version=rcpt.card_version)
        assert res_same_ver["stale_dropped"] == 1
        assert len(mock_s19_plugin.updated_cards) == calls_before

        # Monotonic microsecond version generator never collides even on rapid consecutive calls
        v_a = next_monotonic_card_version()
        v_b = next_monotonic_card_version()
        assert v_b > v_a

        # 3. Same semantic content at newer version skips redundant remote call
        res_same = sync_incident_cards_impl(inc.id, workspace_id=inc.workspace_id, target_version=rcpt.card_version + 5000)
        assert res_same["skipped"] == 1
        assert len(mock_s19_plugin.updated_cards) == calls_before

        # 4. Change incident state -> triggers real update; exception scrubs secret token
        ack_incident(inc, actor=ctx["member"], comment="acking")
        mock_s19_plugin.next_card_mode = "raise"
        res_err = sync_incident_cards_impl(inc.id, workspace_id=inc.workspace_id, target_version=rcpt.card_version + 10000)
        assert res_err["failed"] == 1
        rcpt.refresh_from_db()
        assert rcpt.sync_status == CardSyncStatus.FAILED
        assert "secret_s19_tok_98765" not in rcpt.last_sync_error

        # 5. EXPIRED marks terminal and future syncs do not retry it
        mock_s19_plugin.next_card_mode = "expired"
        res_exp = sync_incident_cards_impl(inc.id, workspace_id=inc.workspace_id, target_version=rcpt.card_version + 20000)
        assert res_exp["expired"] == 1
        rcpt.refresh_from_db()
        assert rcpt.sync_status == CardSyncStatus.EXPIRED

        mock_s19_plugin.next_card_mode = "synced"
        res_after_exp = sync_incident_cards_impl(inc.id, workspace_id=inc.workspace_id, target_version=rcpt.card_version + 30000)
        assert res_after_exp["synced"] == 0 and res_after_exp["expired"] == 0


@pytest.mark.django_db
class TestS1902WarRoomLinkageAndEvidenceCapture:
    def test_incremental_member_sync_rename_delayed_archive_and_reopen_cancel(self, mock_s19_plugin):
        ctx = _setup_workspace_fixture(
            ws_settings={
                "warroom_policy": {
                    "auto_sync_members_on_reassign": True,
                    "auto_sync_members_on_escalate": True,
                    "rename_on_resolve": True,
                    "resolved_name_prefix": "[已解决] ",
                    "auto_archive_after_days": 7,
                }
            }
        )
        ch, inc = ctx["ch"], ctx["inc"]
        wr = IncidentWarRoom.objects.create(
            workspace=ctx["ws"],
            incident=inc,
            channel=ch,
            platform="s19mock",
            chat_id="mock_chat_live",
            chat_name="INC-LIVE",
            status=WarRoomStatus.ACTIVE,
            member_user_ids=[ctx["member"].id],
            meta={"remote_group_created": True},
        )

        # 1. Reassign adds ONLY the new member (add-only, retains original member)
        reassign_incident(inc, actor=ctx["member"], assignee=ctx["peer"])
        sync_res = sync_warroom_members_for_incident(inc.id, reason="reassign")
        assert sync_res["status"] == "synced" and sync_res["added"] == 1
        wr.refresh_from_db()
        assert set(wr.member_user_ids) == {ctx["member"].id, ctx["peer"].id}
        assert mock_s19_plugin.synced_members == [("mock_chat_live", [ctx["peer"].id])]

        # 2. Second sync is idempotent noop (no duplicate API call)
        sync_res2 = sync_warroom_members_for_incident(inc.id, reason="reassign")
        assert sync_res2["status"] == "noop_already_present"
        assert len(mock_s19_plugin.synced_members) == 1

        # 3. Resolve -> idempotent rename + schedules delayed archive
        resolve_incident(inc, actor=ctx["peer"], comment="fixed")
        r_res = handle_incident_resolved_warroom_linkage(inc.id)
        assert r_res["renamed"] is True and r_res["scheduled_archive_at"]
        wr.refresh_from_db()
        assert wr.chat_name == "[已解决] INC-LIVE"

        # Calling resolve linkage again does NOT double-prefix
        r_res2 = handle_incident_resolved_warroom_linkage(inc.id)
        assert r_res2["renamed"] is False
        wr.refresh_from_db()
        assert wr.chat_name == "[已解决] INC-LIVE"

        # 4. Reopen cancels delayed archive & restores original name -> Beat sweep must NOT archive it!
        reopen_incident(inc, actor=ctx["peer"], comment="recurred")
        r_reopen = handle_incident_reopened_warroom_linkage(inc.id)
        assert r_reopen["cancelled_archive"] is True and r_reopen["restored_name"] is True
        wr.refresh_from_db()
        assert wr.chat_name == "INC-LIVE"
        assert "scheduled_archive_at" not in (wr.meta or {})

        sweep_reopened = archive_due_warrooms_impl(now=timezone.now() + timedelta(days=30))
        assert sweep_reopened["archived"] == 0
        wr.refresh_from_db()
        assert wr.status == WarRoomStatus.ACTIVE

        # 5. Resolve again and advance clock past 7 days -> Beat archives both remote group & DB record
        resolve_incident(inc, actor=ctx["peer"], comment="fixed permanently")
        handle_incident_resolved_warroom_linkage(inc.id)
        sweep_due = archive_due_warrooms_impl(now=timezone.now() + timedelta(days=8))
        assert sweep_due["archived"] == 1
        wr.refresh_from_db()
        assert wr.status == WarRoomStatus.ARCHIVED
        assert "mock_chat_live" in mock_s19_plugin.archived_groups

    def test_explicit_evidence_capture_rbac_idempotency_and_action_item_target(self, mock_s19_plugin):
        ctx = _setup_workspace_fixture()
        ch, inc = ctx["ch"], ctx["inc"]
        IncidentWarRoom.objects.create(
            workspace=ctx["ws"],
            incident=inc,
            channel=ch,
            platform="s19mock",
            chat_id="mock_chat_ev",
            chat_name="INC-EV",
            status=WarRoomStatus.ACTIVE,
            member_user_ids=[ctx["member"].id],
        )

        # 1. VIEWER denied
        r_deny = execute_inbound_intent(
            ch,
            mock_s19_plugin,
            CallbackActionIntent(
                kind="evidence_capture",
                chat_id="mock_chat_ev",
                text="Root cause confirmed: redis OOM",
                source_message_id="im_msg_888",
                external_user_id=ctx["ext_viewer"],
            ),
        )
        assert r_deny["ok"] is False

        # 2. MEMBER captures message into timeline; duplicate reaction is idempotent
        r_ok1 = execute_inbound_intent(
            ch,
            mock_s19_plugin,
            CallbackActionIntent(
                kind="evidence_capture",
                chat_id="mock_chat_ev",
                text="Root cause confirmed: redis OOM",
                source_message_id="im_msg_888",
                external_user_id=ctx["ext_member"],
            ),
        )
        assert r_ok1["ok"] is True and r_ok1["idempotent_replay"] is False
        r_ok2 = execute_inbound_intent(
            ch,
            mock_s19_plugin,
            CallbackActionIntent(
                kind="evidence_capture",
                chat_id="mock_chat_ev",
                text="Root cause confirmed: redis OOM",
                source_message_id="im_msg_888",
                external_user_id=ctx["ext_member"],
            ),
        )
        assert r_ok2["ok"] is True and r_ok2["idempotent_replay"] is True
        assert (
            IncidentTimeline.objects.filter(incident=inc, event_type=TimelineEventType.COMMENTED).count() == 1
        )

        # 3. `action_item` without Postmortem falls back to timeline without silently creating Postmortem
        r_ai_no_pm = execute_inbound_intent(
            ch,
            mock_s19_plugin,
            CallbackActionIntent(
                kind="evidence_capture",
                chat_id="mock_chat_ev",
                text="Add Redis maxmemory alert",
                source_message_id="im_msg_889",
                capture_target="action_item",
                external_user_id=ctx["ext_member"],
            ),
        )
        assert r_ai_no_pm["ok"] is True
        assert IncidentPostmortem.objects.filter(incident=inc).count() == 0

        # 4. `action_item` WITH existing Postmortem creates PostmortemActionItem cleanly
        pm = IncidentPostmortem.objects.create(workspace=ctx["ws"], incident=inc, title="PM for S19")
        r_ai_with_pm = execute_inbound_intent(
            ch,
            mock_s19_plugin,
            CallbackActionIntent(
                kind="evidence_capture",
                chat_id="mock_chat_ev",
                text="Increase Redis memory limit to 16GB",
                source_message_id="im_msg_890",
                capture_target="action_item",
                external_user_id=ctx["ext_member"],
            ),
        )
        assert r_ai_with_pm["ok"] is True and r_ai_with_pm["action_item_id"]
        assert PostmortemActionItem.objects.filter(postmortem=pm, pk=r_ai_with_pm["action_item_id"]).exists()

    def test_p1_1_cross_workspace_evidence_and_chatops_blocked_even_with_incident_id(self, mock_s19_plugin):
        """P1-1 regression: Space A channel + Space B incident_id MUST be rejected with zero writes in Space B."""
        ctx = _setup_workspace_fixture()
        ch_a = ctx["ch"]
        ws_b = ctx["other_ws"]
        outsider_b = ctx["outsider"]
        ext_b = f"ext_out_{ctx['sfx']}"
        UserNotificationProfile.objects.create(user=outsider_b, external_identities={"s19mock": ext_b})

        ch_b = NotificationChannel.objects.create(
            workspace=ws_b, name="Mock IM B", channel_type="s19_mock_im", is_active=True
        )
        inc_b = Incident.objects.create(
            workspace=ws_b,
            incident_no=f"INC-B-{ctx['sfx'].upper()}",
            group_key=f"gkb-{ctx['sfx']}",
            title="Space B Incident",
            severity="P1",
            status=IncidentStatus.TRIGGERED,
            assignee=outsider_b,
            triggered_at=timezone.now(),
        )
        pm_b = IncidentPostmortem.objects.create(workspace=ws_b, incident=inc_b, title="PM B")
        IncidentWarRoom.objects.create(
            workspace=ws_b,
            incident=inc_b,
            channel=ch_b,
            platform="s19mock",
            chat_id="mock_chat_b",
            chat_name="INC-B-WR",
            status=WarRoomStatus.ACTIVE,
        )

        res_ev = execute_inbound_intent(
            ch_a,
            mock_s19_plugin,
            CallbackActionIntent(
                kind="evidence_capture",
                incident_id=inc_b.id,
                text="Cross-tenant injection attempt",
                source_message_id="cross_msg_1",
                capture_target="action_item",
                external_user_id=ext_b,
            ),
        )
        assert res_ev["ok"] is False
        assert IncidentTimeline.objects.filter(incident=inc_b).count() == 0
        assert PostmortemActionItem.objects.filter(postmortem=pm_b).count() == 0

    def test_p2_1_delayed_archive_sweep_no_starvation_behind_unscheduled_rooms(self, mock_s19_plugin):
        """P2-1 regression: 3 unscheduled active rooms before a 4th due room must not starve limit=3 sweep."""
        ctx = _setup_workspace_fixture()
        ch = ctx["ch"]
        now = timezone.now()
        for idx in range(3):
            inc_x = Incident.objects.create(
                workspace=ctx["ws"],
                incident_no=f"INC-UNSCH-{idx}-{ctx['sfx'].upper()}",
                group_key=f"gku-{idx}-{ctx['sfx']}",
                title=f"Active unscheduled {idx}",
                severity="P2",
                status=IncidentStatus.TRIGGERED,
                triggered_at=now - timedelta(hours=1),
            )
            IncidentWarRoom.objects.create(
                workspace=ctx["ws"],
                incident=inc_x,
                channel=ch,
                platform="s19mock",
                chat_id=f"chat_unsch_{idx}",
                chat_name=f"WR-{idx}",
                status=WarRoomStatus.ACTIVE,
                scheduled_archive_at=None,
            )

        inc_due = Incident.objects.create(
            workspace=ctx["ws"],
            incident_no=f"INC-DUE-{ctx['sfx'].upper()}",
            group_key=f"gkd-{ctx['sfx']}",
            title="Resolved due room",
            severity="P2",
            status=IncidentStatus.RESOLVED,
            triggered_at=now - timedelta(days=11),
            resolved_at=now - timedelta(days=10),
        )
        wr_due = IncidentWarRoom.objects.create(
            workspace=ctx["ws"],
            incident=inc_due,
            channel=ch,
            platform="s19mock",
            chat_id="chat_due_4th",
            chat_name="WR-DUE",
            status=WarRoomStatus.ACTIVE,
            scheduled_archive_at=now - timedelta(minutes=5),
        )

        sweep = archive_due_warrooms_impl(limit=3, now=now)
        assert sweep["archived"] == 1
        wr_due.refresh_from_db()
        assert wr_due.status == WarRoomStatus.ARCHIVED
        assert wr_due.scheduled_archive_at is None

    def test_p2_2_card_spec_never_attaches_unrelated_workspace_change(self):
        """P2-2 regression: host-only alert must NOT attach unrelated billing-service (staging) ChangeEvent."""
        ctx = _setup_workspace_fixture()
        now = timezone.now()
        inc_disk = Incident.objects.create(
            workspace=ctx["ws"],
            incident_no=f"INC-DISK-{ctx['sfx'].upper()}",
            group_key=f"gkdisk-{ctx['sfx']}",
            title="Disk usage 95% on jumpbox-01",
            severity="P2",
            status=IncidentStatus.TRIGGERED,
            labels_json={"host": "jumpbox-01"},
            triggered_at=now - timedelta(minutes=2),
        )
        ChangeEvent.objects.create(
            workspace=ctx["ws"],
            title="Deploy billing-service v9.1",
            change_type=ChangeEventType.DEPLOY,
            service="billing-service",
            env="staging",
            version="v9.1",
            occurred_at=now - timedelta(minutes=10),
        )
        spec = build_incident_card_spec(inc_disk, now=now)
        assert spec.recent_change is None

    def test_p2_3_merge_and_attach_alerts_enqueue_card_sync_and_resolved_warroom_linkage(self, monkeypatch):
        """P2-3 regression: merge_incidents & attach_alerts_to_incident trigger card sync and source warroom linkage."""
        ctx = _setup_workspace_fixture()
        inc_target = ctx["inc"]
        inc_src = Incident.objects.create(
            workspace=ctx["ws"],
            incident_no=f"INC-SRC-{ctx['sfx'].upper()}",
            group_key=f"gksrc-{ctx['sfx']}",
            title="Source incident to merge",
            severity="P1",
            status=IncidentStatus.TRIGGERED,
            triggered_at=timezone.now(),
        )
        now = timezone.now()
        alert = Alert.objects.create(
            workspace=ctx["ws"],
            fingerprint=f"fp-{ctx['sfx']}",
            title="Extra standalone alert",
            severity="P1",
            first_fired_at=now,
            last_fired_at=now,
        )
        synced_ids: list[int] = []
        resolved_wr_ids: list[int] = []
        monkeypatch.setattr(
            "apps.notifications.card_sync.enqueue_incident_card_sync",
            lambda inc_id, ws_id=None, **kw: synced_ids.append(inc_id),
        )
        monkeypatch.setattr(
            "apps.incidents.warroom_linkage.enqueue_incident_resolved_warroom_linkage",
            lambda inc_id: resolved_wr_ids.append(inc_id),
        )

        merge_incidents(inc_target, [inc_src], actor=ctx["member"], comment="dedup")
        assert inc_target.id in synced_ids
        assert inc_src.id in synced_ids
        assert inc_src.id in resolved_wr_ids

        synced_ids.clear()
        attach_alerts_to_incident(inc_target, [alert.id], actor=ctx["member"])
        assert inc_target.id in synced_ids
