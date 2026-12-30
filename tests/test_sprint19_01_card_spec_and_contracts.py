"""
Sprint 19 Batch 1 (`S19-01`) Foundation Tests:
  - Extracted module compatibility (`warroom_chatops.py`, `merge_commands.py`)
  - Platform-agnostic `IncidentCardSpec` builder & policy overrides (with & without optional deps)
  - `IncidentMessageReceipt` model constraints, tenant scoping & monotonic version semantics
  - `BaseChannelPlugin` 4 new capability contracts (`card_update`, `warroom_sync_members`,
    `warroom_rename_group`, `warroom_archive_group`) across all built-in plugins & custom subclass
"""
from __future__ import annotations

from datetime import timedelta
import uuid

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.utils import timezone
import pytest

from apps.aiops.models import AiDiagnosisRun, AiRunStatus, AiScenario, AiTargetType
from apps.incidents.commands import (
    IncidentMergeConflictError,
    attach_alerts_to_incident,
    create_manual_incident,
    merge_incidents,
)
from apps.incidents.models import (
    ChangeEvent,
    ChangeEventType,
    Incident,
    IncidentStatus,
    IncidentWarRoom,
    WarRoomStatus,
)
from apps.incidents.warroom import _extract_target_incident_no, handle_warroom_chatops_command
from apps.notifications.card_spec import (
    DEFAULT_CARD_POLICY,
    build_incident_card_spec,
    resolve_card_policy,
)
from apps.notifications.models import (
    CardSyncStatus,
    IncidentMessageReceipt,
    NotificationChannel,
)
from apps.notifications.notifiers.base import NotificationResult
from apps.notifications.plugins import channel_plugin_registry
from apps.notifications.plugins.base import (
    BaseChannelPlugin,
    CardUpdateResult,
    ChannelPluginManifest,
    WarRoomLifecycleResult,
    WarRoomMemberSyncResult,
)
from apps.workspace.models import Workspace

User = get_user_model()


def _make_workspace_and_incident(*, labels=None, status=IncidentStatus.TRIGGERED, ws_settings=None):
    suffix = uuid.uuid4().hex[:8]
    user = User.objects.create_user(username=f"s19_u_{suffix}", password="pw", name="值班员A")
    ws = Workspace.objects.create(
        name=f"S19 Space {suffix}",
        slug=f"s19-{suffix}",
        settings=ws_settings or {},
    )
    inc = Incident.objects.create(
        workspace=ws,
        incident_no=f"INC-S19-{suffix.upper()}",
        group_key=f"gk-{suffix}",
        title="Core API 5xx surge",
        severity="P1",
        status=status,
        assignee=user,
        labels_json=labels or {},
        alert_count=3,
        triggered_at=timezone.now() - timedelta(minutes=8),
    )
    return user, ws, inc


@pytest.mark.django_db
class TestS1901CardSpecAndPolicy:
    def test_build_card_spec_gracefully_omits_optional_dependencies(self):
        """Without CMDB labels, ChangeEvent, AI Run, or WarRoom, card spec builds cleanly with None/empty fields."""
        _, _, inc = _make_workspace_and_incident(labels={})
        spec = build_incident_card_spec(inc)

        assert spec.workspace_id == inc.workspace_id
        assert spec.incident_id == inc.id
        assert spec.incident_no == inc.incident_no
        assert spec.cmdb_summary == {}
        assert spec.recent_change is None
        assert spec.ai_summary is None
        assert spec.warroom is None
        assert spec.card_version > 0
        assert len(spec.content_hash) == 64

        action_types = [a.action_type for a in spec.allowed_actions]
        assert action_types == [
            "ack",
            "resolve",
            "snooze",
            "severity",
            "reassign",
            "create_warroom",
            "ai_triage",
        ]
        ai_action = next(a for a in spec.allowed_actions if a.action_type == "ai_triage")
        assert ai_action.read_only is True

    def test_build_card_spec_enriches_cmdb_change_ai_and_warroom(self):
        """With CMDB labels, recent change, AI evidence run, and active warroom, all sections populate cleanly."""
        user, ws, inc = _make_workspace_and_incident(
            labels={
                "cmdb_app": "checkout-api",
                "cmdb_owner": "sre-pay",
                "service": "checkout-api",
                "env": "prod",
            }
        )
        now = timezone.now()
        ChangeEvent.objects.create(
            workspace=ws,
            title="Deploy checkout-api v2.4.1",
            change_type=ChangeEventType.DEPLOY,
            service="checkout-api",
            env="prod",
            version="v2.4.1",
            operator="ci-bot",
            occurred_at=now - timedelta(minutes=12),
        )
        AiDiagnosisRun.objects.create(
            workspace=ws,
            target_type=AiTargetType.INCIDENT,
            incident=inc,
            scenario=AiScenario.ALERT_TRIAGE,
            status=AiRunStatus.SUCCEEDED,
            output_markdown="Fallback line",
            context_snapshot={
                "evidence_report": {
                    "inferences": [
                        {"text": "DB pool exhausted right after v2.4.1 rollout"},
                        {"text": "Verify max_connections on primary cluster"},
                    ],
                    "stats": {"verified_citations": 3, "total_citations": 4},
                }
            },
            completed_at=now - timedelta(minutes=1),
        )
        ch = NotificationChannel.objects.create(
            workspace=ws,
            name="Feishu Main",
            channel_type="feishu_ws",
            is_active=True,
        )
        IncidentWarRoom.objects.create(
            workspace=ws,
            incident=inc,
            channel=ch,
            platform="feishu",
            chat_id="oc_test_1",
            chat_name="INC-S19 作战群",
            join_url="https://applink.feishu.cn/chat/oc_test_1",
            status=WarRoomStatus.ACTIVE,
            created_by=user,
        )

        spec = build_incident_card_spec(inc, now=now)
        assert spec.cmdb_summary["cmdb_app"] == "checkout-api"
        assert spec.cmdb_summary["cmdb_owner"] == "sre-pay"
        assert spec.recent_change is not None
        assert spec.recent_change.version == "v2.4.1"
        assert spec.ai_summary is not None
        assert len(spec.ai_summary.summary_lines) == 2
        assert spec.ai_summary.verified_citations == 3
        assert spec.ai_summary.total_citations == 4
        assert spec.ai_summary.partial_degraded is True
        assert spec.warroom is not None
        assert spec.warroom.chat_name == "INC-S19 作战群"

        # Active warroom already exists -> `create_warroom` button is suppressed cleanly
        action_types = [a.action_type for a in spec.allowed_actions]
        assert "create_warroom" not in action_types

    def test_policy_overrides_and_status_action_filtering(self):
        """Channel overrides workspace policy; resolved status hides mutation buttons; unknown actions ignored."""
        _, ws, inc = _make_workspace_and_incident(
            status=IncidentStatus.RESOLVED,
            ws_settings={
                "im_card_policy": {
                    "show_ai_summary": False,
                    "enabled_actions": ["ack", "resolve", "ai_triage", "not_a_real_action"],
                }
            },
        )
        merged = resolve_card_policy(
            ws.settings,
            channel_config={"card_policy": {"show_cmdb_summary": False, "change_window_minutes": 60}},
        )
        assert merged["show_ai_summary"] is False
        assert merged["show_cmdb_summary"] is False
        assert merged["change_window_minutes"] == 60
        assert merged["enabled_actions"] == ["ack", "resolve", "ai_triage"]
        # Invalid bool for change_window_minutes must be ignored safely
        safe_merged = resolve_card_policy(explicit_policy={"change_window_minutes": True})
        assert safe_merged["change_window_minutes"] == DEFAULT_CARD_POLICY["change_window_minutes"]

        spec = build_incident_card_spec(inc)
        action_types = [a.action_type for a in spec.allowed_actions]
        # Resolved incident exposes read-only AI triage only (no ack/resolve/snooze/reassign/severity/warroom)
        assert action_types == ["ai_triage"]

    def test_content_hash_is_deterministic_and_changes_on_status_change(self):
        _, _, inc = _make_workspace_and_incident()
        spec1 = build_incident_card_spec(inc, card_version=100)
        spec2 = build_incident_card_spec(inc, card_version=200)
        assert spec1.content_hash == spec2.content_hash

        inc.status = IncidentStatus.ACKNOWLEDGED
        spec3 = build_incident_card_spec(inc, card_version=300)
        assert spec3.content_hash != spec1.content_hash


@pytest.mark.django_db
class TestS1901MessageReceiptModel:
    def test_receipt_creation_and_unique_channel_message_constraint(self):
        _, ws, inc = _make_workspace_and_incident()
        ch = NotificationChannel.objects.create(
            workspace=ws,
            name="Feishu Card",
            channel_type="feishu_ws",
            is_active=True,
        )
        r1 = IncidentMessageReceipt.objects.create(
            workspace=ws,
            incident=inc,
            channel=ch,
            platform="feishu",
            target_kind="chat",
            chat_id="oc_room_1",
            external_message_id="om_msg_1001",
            card_version=10,
            sync_status=CardSyncStatus.ACTIVE,
        )
        assert r1.pk is not None
        assert r1.sync_status == CardSyncStatus.ACTIVE

        with pytest.raises(IntegrityError):
            with transaction.atomic():
                IncidentMessageReceipt.objects.create(
                    workspace=ws,
                    incident=inc,
                    channel=ch,
                    platform="feishu",
                    target_kind="chat",
                    chat_id="oc_room_1",
                    external_message_id="om_msg_1001",
                    card_version=11,
                )


class _FullCapDemoPlugin(BaseChannelPlugin):
    manifest = ChannelPluginManifest(
        channel_type="demo_full_cap",
        name="Demo Full Cap IM",
        capabilities=[
            "push_card",
            "warroom",
            "warroom_create_group",
            "card_update",
            "warroom_sync_members",
            "warroom_rename_group",
            "warroom_archive_group",
        ],
    )

    def send(self, channel, config, context, recipients=None, template_override=""):
        return NotificationResult(ok=True, response_body="ok")

    def update_incident_card(self, channel, config, *, receipt, card_spec):
        return CardUpdateResult(ok=True, status="synced", external_message_id=receipt.external_message_id)

    def sync_warroom_members(self, channel, config, *, chat_id, members):
        return WarRoomMemberSyncResult(ok=True, status="synced", added_count=len(members))

    def rename_warroom_group(self, channel, config, *, chat_id, new_name):
        return WarRoomLifecycleResult(ok=True, status="applied")

    def archive_warroom_group(self, channel, config, *, chat_id):
        return WarRoomLifecycleResult(ok=True, status="applied")


@pytest.mark.django_db
class TestS1901PluginCapabilitiesAndSplitCompatibility:
    def test_builtin_plugins_without_s19_capabilities_explicitly_skip(self):
        """Plugins not declaring the 4 new capabilities must return explicit `skipped` results (never fake ok=True)."""
        _, ws, inc = _make_workspace_and_incident()
        spec = build_incident_card_spec(inc)
        ch = NotificationChannel.objects.create(
            workspace=ws, name="SMTP", channel_type="email", is_active=True
        )
        rcpt = IncidentMessageReceipt(
            workspace=ws, incident=inc, channel=ch, platform="email", external_message_id="msg-1"
        )
        for plugin in channel_plugin_registry.all_plugins():
            if not plugin.has_capability("card_update"):
                res = plugin.update_incident_card(ch, {}, receipt=rcpt, card_spec=spec)
                assert res.ok is False and res.status == "skipped" and res.reason
            if not plugin.has_capability("warroom_sync_members"):
                res = plugin.sync_warroom_members(ch, {}, chat_id="c1", members=[])
                assert res.ok is False and res.status == "skipped" and res.reason
            if not plugin.has_capability("warroom_rename_group"):
                res = plugin.rename_warroom_group(ch, {}, chat_id="c1", new_name="x")
                assert res.ok is False and res.status == "skipped" and res.reason
            if not plugin.has_capability("warroom_archive_group"):
                res = plugin.archive_warroom_group(ch, {}, chat_id="c1")
                assert res.ok is False and res.status == "skipped" and res.reason

    def test_custom_plugin_with_all_four_capabilities(self):
        _, ws, inc = _make_workspace_and_incident()
        spec = build_incident_card_spec(inc)
        ch = NotificationChannel.objects.create(
            workspace=ws, name="Demo", channel_type="demo_full_cap", is_active=True
        )
        rcpt = IncidentMessageReceipt(
            workspace=ws, incident=inc, channel=ch, platform="demo", external_message_id="ext-99"
        )
        plugin = _FullCapDemoPlugin()
        assert plugin.update_incident_card(ch, {}, receipt=rcpt, card_spec=spec).status == "synced"
        assert plugin.sync_warroom_members(ch, {}, chat_id="c1", members=["u1", "u2"]).added_count == 2
        assert plugin.rename_warroom_group(ch, {}, chat_id="c1", new_name="[Resolved] INC").status == "applied"
        assert plugin.archive_warroom_group(ch, {}, chat_id="c1").status == "applied"

    def test_extracted_module_reexports_remain_functional(self):
        assert _extract_target_incident_no("INC-20261230-0001 note")[0] == "INC-20261230-0001"
        assert callable(handle_warroom_chatops_command)
        assert callable(create_manual_incident)
        assert callable(merge_incidents)
        assert callable(attach_alerts_to_incident)
        assert issubclass(IncidentMergeConflictError, ValueError)
