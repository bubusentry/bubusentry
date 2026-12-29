"""Tests for personal incident focus views (`my-summary`, `scope=mine|my_teams|unclaimed`) and `alerts/?mine=true`."""
import pytest
from django.utils import timezone

from apps.alerts.models import Alert, AlertHandlingStatus
from apps.incidents.models import Incident, IncidentStatus
from apps.integrations.models import AdapterType, AuthMode, Integration
from apps.workspace.models import Team, TeamMember, WorkspaceMember, WorkspaceRole


@pytest.mark.django_db
class TestPersonalIncidentAndAlertFocusViews:
    def test_incident_scopes_my_summary_and_alerts_mine_filter(
        self, client_for, alice, make_user, workspace_a
    ):
        user_b = make_user("engineer_b")
        user_c = make_user("engineer_c")
        WorkspaceMember.objects.create(workspace=workspace_a, user=user_b, role_code=WorkspaceRole.MEMBER)
        WorkspaceMember.objects.create(workspace=workspace_a, user=user_c, role_code=WorkspaceRole.MEMBER)

        team_sre = Team.objects.create(workspace=workspace_a, name="SRE 一组")
        team_dba = Team.objects.create(workspace=workspace_a, name="DBA 组")
        TeamMember.objects.create(team=team_sre, user=user_b, is_leader=False)
        TeamMember.objects.create(team=team_dba, user=user_c, is_leader=True)

        integ = Integration(
            workspace=workspace_a,
            name="Prom Focus",
            adapter_type=AdapterType.PROMETHEUS,
            auth_mode=AuthMode.TOKEN_HEADER,
        )
        integ.rotate_secret(save=False)
        integ.save()

        now = timezone.now()
        # 1. Incident assigned directly to B (triggered, 2 alerts)
        inc_b = Incident.objects.create(
            workspace=workspace_a,
            incident_no="INC-FOCUS-001",
            group_key="gk-b",
            title="Gateway 502 Spike",
            severity="P1",
            status=IncidentStatus.TRIGGERED,
            team=team_sre,
            assignee=user_b,
            alert_count=2,
            triggered_at=now,
        )
        # 2. Incident assigned to B's team (SRE), not yet assigned to B personally
        inc_team = Incident.objects.create(
            workspace=workspace_a,
            incident_no="INC-FOCUS-002",
            group_key="gk-team",
            title="Ingress Latency High",
            severity="P2",
            status=IncidentStatus.TRIGGERED,
            team=team_sre,
            assignee=None,
            alert_count=1,
            triggered_at=now,
        )
        # 3. Incident assigned to C / DBA team (acknowledged)
        inc_c = Incident.objects.create(
            workspace=workspace_a,
            incident_no="INC-FOCUS-003",
            group_key="gk-c",
            title="MySQL Slow Query",
            severity="P2",
            status=IncidentStatus.ACKNOWLEDGED,
            team=team_dba,
            assignee=user_c,
            alert_count=1,
            triggered_at=now,
        )

        # Alerts linked to incidents + standalone handled by B
        a1 = Alert.objects.create(
            workspace=workspace_a,
            integration=integ,
            incident=inc_b,
            fingerprint="fp-focus-a1",
            title="GW 502 Node 1",
            severity="P1",
            status="firing",
            handling_status=AlertHandlingStatus.UNHANDLED,
            first_fired_at=now,
            last_fired_at=now,
        )
        a2 = Alert.objects.create(
            workspace=workspace_a,
            integration=integ,
            incident=None,
            fingerprint="fp-focus-a2",
            title="Standalone Disk Warning",
            severity="P2",
            status="firing",
            handling_status=AlertHandlingStatus.PROCESSING,
            handled_by=user_b,
            first_fired_at=now,
            last_fired_at=now,
        )
        Alert.objects.create(
            workspace=workspace_a,
            integration=integ,
            incident=inc_c,
            fingerprint="fp-focus-a3",
            title="MySQL CPU 95%",
            severity="P2",
            status="firing",
            handling_status=AlertHandlingStatus.UNHANDLED,
            first_fired_at=now,
            last_fired_at=now,
        )

        b_client = client_for(user_b, workspace_a.id)

        # 1. Verify my-summary counts for B
        summary = b_client.get("/api/v1/incidents/my-summary/")
        assert summary.status_code == 200
        assert summary.data["mine_open"] == 1
        assert summary.data["mine_triggered"] == 1
        assert summary.data["mine_alert_count"] == 2
        assert summary.data["my_teams_open"] == 2
        assert summary.data["unclaimed_open"] == 2
        assert summary.data["all_open"] == 3
        assert len(summary.data["top_my_incidents"]) == 1
        assert summary.data["top_my_incidents"][0]["id"] == inc_b.id

        # 2. Verify scope filters on /api/v1/incidents/
        r_mine = b_client.get("/api/v1/incidents/", {"scope": "mine"})
        assert [i["id"] for i in r_mine.data["results"]] == [inc_b.id]

        r_teams = b_client.get("/api/v1/incidents/", {"scope": "my_teams"})
        assert {i["id"] for i in r_teams.data["results"]} == {inc_b.id, inc_team.id}

        r_unclaimed = b_client.get("/api/v1/incidents/", {"scope": "unclaimed"})
        assert {i["id"] for i in r_unclaimed.data["results"]} == {inc_b.id, inc_team.id}

        r_all = b_client.get("/api/v1/incidents/", {"scope": "all"})
        assert {i["id"] for i in r_all.data["results"]} == {inc_b.id, inc_team.id, inc_c.id}

        # 3. Verify alerts/?mine=true returns both incident-assigned-to-B alert AND handled-by-B alert
        r_alerts_mine = b_client.get("/api/v1/alerts/", {"mine": "true"})
        assert r_alerts_mine.status_code == 200
        assert {a["id"] for a in r_alerts_mine.data["results"]} == {a1.id, a2.id}

        r_facets_mine = b_client.get("/api/v1/alerts/label-facets/", {"mine": "true"})
        assert r_facets_mine.status_code == 200
        assert r_facets_mine.data["summary"]["total"] == 2

    def test_silenced_alert_count_and_rule_filter_linkage(self, client_for, alice, workspace_a):
        from apps.alerts.models import SilenceMode, SilenceRule

        integ = Integration(
            workspace=workspace_a,
            name="Prom Silence Link",
            adapter_type=AdapterType.PROMETHEUS,
            auth_mode=AuthMode.TOKEN_HEADER,
        )
        integ.rotate_secret(save=False)
        integ.save()
        now = timezone.now()

        rule = SilenceRule.objects.create(
            workspace=workspace_a,
            name="发布窗口静默",
            mode=SilenceMode.ETERNAL,
            matchers=[{"key": "host", "op": "=", "value": "10.9.9.1"}],
            reason="日常发布",
            is_active=True,
        )
        silenced_alert = Alert.objects.create(
            workspace=workspace_a,
            integration=integ,
            fingerprint="fp-sil-1",
            title="Deploy Restarting",
            severity="P2",
            host="10.9.9.1",
            status="firing",
            handling_status=AlertHandlingStatus.UNHANDLED,
            is_silenced=True,
            silenced_by_rule=rule,
            first_fired_at=now,
            last_fired_at=now,
        )
        Alert.objects.create(
            workspace=workspace_a,
            integration=integ,
            fingerprint="fp-norm-1",
            title="Normal Alert",
            severity="P1",
            host="10.9.9.2",
            status="firing",
            handling_status=AlertHandlingStatus.UNHANDLED,
            is_silenced=False,
            first_fired_at=now,
            last_fired_at=now,
        )

        c = client_for(alice, workspace_a.id)
        # 1. SilenceRule list returns silenced_alert_count
        r_rules = c.get("/api/v1/silences/")
        assert r_rules.status_code == 200
        hit_rule = next(r for r in r_rules.data["results"] if r["id"] == rule.id)
        assert hit_rule["silenced_alert_count"] == 1

        # 2. label-facets summary always reports silenced count even when viewing normal alerts
        r_facets = c.get("/api/v1/alerts/label-facets/", {"only_silenced": "false"})
        assert r_facets.status_code == 200
        assert r_facets.data["summary"]["total"] == 1
        assert r_facets.data["summary"]["silenced"] == 1

        # 3. Filtering alerts by silenced_by_rule returns exact silenced alerts
        r_alerts = c.get("/api/v1/alerts/", {"is_silenced": "true", "silenced_by_rule": rule.id})
        assert r_alerts.status_code == 200
        assert [a["id"] for a in r_alerts.data["results"]] == [silenced_alert.id]

    def test_expired_disabled_and_deleted_silence_rules_auto_unsilence_alerts(
        self, client_for, alice, workspace_a
    ):
        from datetime import timedelta

        from apps.alerts.models import AlertActionLog, AlertActionType, SilenceMode, SilenceRule
        from apps.incidents.models import RoutingRule, RoutingTargetType
        from apps.pipeline.tasks import sync_expired_silences

        integ = Integration(
            workspace=workspace_a,
            name="Prom Expire Silence",
            adapter_type=AdapterType.PROMETHEUS,
            auth_mode=AuthMode.TOKEN_HEADER,
        )
        integ.rotate_secret(save=False)
        integ.save()

        # Configure an explicit routing rule so unsilenced firing alerts route into an Incident
        RoutingRule.objects.create(
            workspace=workspace_a,
            name="P1 自动建单",
            priority=10,
            matchers=[{"key": "severity", "op": "=", "value": "P1"}],
            target_type=RoutingTargetType.USERS,
            target_user_ids=[alice.id],
            is_active=True,
        )

        now = timezone.now()
        expired_rule = SilenceRule.objects.create(
            workspace=workspace_a,
            name="已过期变更窗口",
            mode=SilenceMode.ONCE,
            starts_at=now - timedelta(hours=3),
            ends_at=now - timedelta(hours=1),
            matchers=[{"key": "host", "op": "=", "value": "10.8.8.1"}],
            reason="业务迁移",
            is_active=True,
        )
        alert_expired = Alert.objects.create(
            workspace=workspace_a,
            integration=integ,
            fingerprint="fp-exp-1",
            title="Bandwidth High",
            severity="P1",
            host="10.8.8.1",
            status="firing",
            handling_status=AlertHandlingStatus.UNHANDLED,
            is_silenced=True,
            silenced_by_rule=expired_rule,
            first_fired_at=now - timedelta(hours=2),
            last_fired_at=now - timedelta(hours=2),
        )

        # 1. Periodic sync task unsilences expired alert, records UNSILENCED log, and routes to Incident
        res = sync_expired_silences()
        assert res["unsilenced"] == 1
        alert_expired.refresh_from_db()
        assert alert_expired.is_silenced is False
        assert alert_expired.silenced_by_rule is None
        assert alert_expired.incident_id is not None
        assert AlertActionLog.objects.filter(
            alert=alert_expired, action_type=AlertActionType.UNSILENCED
        ).exists()

        # 2. Disabling an active rule immediately unsilences its alerts
        active_rule = SilenceRule.objects.create(
            workspace=workspace_a,
            name="临时静默",
            mode=SilenceMode.ETERNAL,
            matchers=[{"key": "host", "op": "=", "value": "10.8.8.2"}],
            reason="调试中",
            is_active=True,
        )
        alert_disabled = Alert.objects.create(
            workspace=workspace_a,
            integration=integ,
            fingerprint="fp-dis-1",
            title="Disk High",
            severity="P2",
            host="10.8.8.2",
            status="firing",
            handling_status=AlertHandlingStatus.UNHANDLED,
            is_silenced=True,
            silenced_by_rule=active_rule,
            first_fired_at=now,
            last_fired_at=now,
        )
        c = client_for(alice, workspace_a.id)
        r_patch = c.patch(f"/api/v1/silences/{active_rule.id}/", {"is_active": False}, format="json")
        assert r_patch.status_code == 200
        alert_disabled.refresh_from_db()
        assert alert_disabled.is_silenced is False
        assert alert_disabled.silenced_by_rule is None

        # 3. Deleting a rule unsilences alerts (or falls back to another effective rule if matched)
        rule_primary = SilenceRule.objects.create(
            workspace=workspace_a,
            name="待删规则",
            mode=SilenceMode.ETERNAL,
            matchers=[{"key": "host", "op": "=", "value": "10.8.8.3"}],
            reason="主静默",
            is_active=True,
        )
        alert_del = Alert.objects.create(
            workspace=workspace_a,
            integration=integ,
            fingerprint="fp-del-1",
            title="Mem High",
            severity="P2",
            host="10.8.8.3",
            status="firing",
            handling_status=AlertHandlingStatus.UNHANDLED,
            is_silenced=True,
            silenced_by_rule=rule_primary,
            first_fired_at=now,
            last_fired_at=now,
        )
        r_del = c.delete(f"/api/v1/silences/{rule_primary.id}/")
        assert r_del.status_code == 204
        alert_del.refresh_from_db()
        assert alert_del.is_silenced is False
        assert AlertActionLog.objects.filter(
            alert=alert_del,
            action_type=AlertActionType.UNSILENCED,
            comment__contains="待删规则",
        ).exists()

        # 4. Lazy reconcile on read: expired rule automatically unsilences when viewing /api/v1/alerts/
        alert_lazy = Alert.objects.create(
            workspace=workspace_a,
            integration=integ,
            fingerprint="fp-lazy-1",
            title="Lazy Unsilence Alert",
            severity="P2",
            host="10.8.8.1",
            status="firing",
            handling_status=AlertHandlingStatus.UNHANDLED,
            is_silenced=True,
            silenced_by_rule=expired_rule,
            first_fired_at=now - timedelta(hours=2),
            last_fired_at=now - timedelta(hours=2),
        )
        r_list = c.get("/api/v1/alerts/", {"is_silenced": "false"})
        assert r_list.status_code == 200
        assert alert_lazy.id in {a["id"] for a in r_list.data["results"]}
        alert_lazy.refresh_from_db()
        assert alert_lazy.is_silenced is False
