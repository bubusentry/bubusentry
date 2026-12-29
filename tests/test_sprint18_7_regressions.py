"""Permanent backend regression suite for Codex Sprint 18.7 re-audit (S187-R1, R3, R4)."""
from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.utils import timezone

from apps.incidents.commands import (
    IncidentMergeConflictError,
    merge_incidents,
    reopen_incident,
    resolve_incident,
    snooze_incident,
    unack_incident,
    wake_incident,
)
from apps.incidents.models import Incident, IncidentStatus, IncidentTimeline, TimelineEventType
from apps.notifications.models import normalize_identity_provider
from apps.pipeline.maintenance_service import wake_expired_snoozed_incidents_impl
from apps.workspace.grants import resolve_user_workspace_role
from apps.workspace.models import WorkspaceMember, WorkspaceRole
from test_sprint18_5_permission_contract import _make_identity_matrix


def _make_incident(db, status: str, suffix: str = "1"):
    m = _make_identity_matrix(db)
    now = timezone.now()
    inc = Incident.objects.create(
        workspace=m["ws_a"],
        incident_no=f"INC-187-{suffix}",
        group_key=f"g-187-{suffix}",
        title=f"Sprint 18.7 regression {suffix}",
        severity="P2",
        triggered_at=now,
        acknowledged_at=now if status in (IncidentStatus.ACKNOWLEDGED, IncidentStatus.RESOLVED) else None,
        status=status,
    )
    return inc, m["ws_admin"], m


class TestSprint187ReauditBackendRegressions:
    def test_s187_r4_normalize_identity_provider_handles_registry_error_and_valid_and_unknown(self):
        # Registry failure falls back to prefix normalization without NameError
        with patch(
            "apps.notifications.plugins.registry.channel_plugin_registry.get_or_none",
            side_effect=RuntimeError("registry temporarily unavailable"),
        ):
            assert normalize_identity_provider("wecom_aibot") == "wecom"
            assert normalize_identity_provider("feishu_ws") == "feishu"
            assert normalize_identity_provider("dingtalk_stream") == "dingtalk"
            assert normalize_identity_provider("custom_unknown") == "custom_unknown"

        # Normal registered plugin & unknown provider paths
        assert normalize_identity_provider("wecom_aibot") == "wecom"
        assert normalize_identity_provider("unknown_vendor") == "unknown_vendor"
        assert normalize_identity_provider("") == ""

    @pytest.mark.django_db
    def test_s187_r3_stale_unack_cannot_undo_resolution(self, db):
        stale, actor, _ = _make_incident(db, IncidentStatus.ACKNOWLEDGED, suffix="unack")
        resolve_incident(Incident.objects.get(pk=stale.pk), actor)
        unack_incident(stale, actor)
        stale.refresh_from_db()
        unack_count = IncidentTimeline.objects.filter(
            incident=stale, event_type=TimelineEventType.UNACKED
        ).count()
        assert stale.status == IncidentStatus.RESOLVED
        assert stale.resolved_at is not None
        assert unack_count == 0

    @pytest.mark.django_db
    def test_s187_r3_duplicate_reopen_snapshots_do_not_duplicate_timeline_or_epoch(self, db):
        row, actor, _ = _make_incident(db, IncidentStatus.ACKNOWLEDGED, suffix="reopen")
        resolve_incident(row, actor)
        stale_resolved = Incident.objects.get(pk=row.pk)
        first = reopen_incident(row, actor)
        second = reopen_incident(stale_resolved, actor)
        row.refresh_from_db()
        reopen_count = IncidentTimeline.objects.filter(
            incident=row, event_type=TimelineEventType.REOPENED
        ).count()
        assert reopen_count == 1
        assert row.status == IncidentStatus.TRIGGERED
        assert first.escalation_epoch == second.escalation_epoch == row.escalation_epoch

    @pytest.mark.django_db
    def test_s187_r3_sibling_commands_snooze_wake_merge_respect_locked_state(self, db):
        # 1) Stale snooze after resolve is a no-op
        stale_for_snooze, actor, m = _make_incident(db, IncidentStatus.ACKNOWLEDGED, suffix="snooze")
        resolve_incident(Incident.objects.get(pk=stale_for_snooze.pk), actor)
        snooze_incident(stale_for_snooze, actor, minutes=30)
        stale_for_snooze.refresh_from_db()
        assert stale_for_snooze.status == IncidentStatus.RESOLVED
        assert stale_for_snooze.snoozed_until is None
        assert (
            IncidentTimeline.objects.filter(
                incident=stale_for_snooze, event_type=TimelineEventType.SNOOZED
            ).count()
            == 0
        )

        # 2) Duplicate wake snapshots write at most 1 WOKEN timeline
        now = timezone.now()
        inc_wake = Incident.objects.create(
            workspace=m["ws_a"],
            incident_no="INC-187-WAKE",
            group_key="g-187-wake",
            title="Wake idempotency",
            severity="P2",
            triggered_at=now,
            status=IncidentStatus.TRIGGERED,
        )
        snooze_incident(inc_wake, actor, minutes=30)
        stale_snoozed = Incident.objects.get(pk=inc_wake.pk)
        wake_incident(inc_wake, actor)
        wake_incident(stale_snoozed, actor)
        assert (
            IncidentTimeline.objects.filter(
                incident=inc_wake, event_type=TimelineEventType.WOKEN
            ).count()
            == 1
        )

        # 3) Duplicate merge snapshots do not duplicate MERGED timelines
        target = Incident.objects.create(
            workspace=m["ws_a"],
            incident_no="INC-187-TARGET",
            group_key="g-187-target",
            title="Merge target",
            severity="P2",
            triggered_at=now,
            status=IncidentStatus.TRIGGERED,
        )
        source = Incident.objects.create(
            workspace=m["ws_a"],
            incident_no="INC-187-SOURCE",
            group_key="g-187-source",
            title="Merge source",
            severity="P1",
            triggered_at=now,
            status=IncidentStatus.TRIGGERED,
        )
        stale_source = Incident.objects.get(pk=source.pk)
        merge_incidents(target, [source], actor)
        merge_incidents(target, [stale_source], actor)
        assert (
            IncidentTimeline.objects.filter(
                incident=target, event_type=TimelineEventType.MERGED
            ).count()
            == 1
        )
        assert (
            IncidentTimeline.objects.filter(
                incident=source, event_type=TimelineEventType.MERGED
            ).count()
            == 1
        )

    @pytest.mark.django_db
    def test_s187_r1_authorized_admin_full_replacement_contract_preserved(self, db):
        """Ensure legitimate workspace admin full replacement of RBAC grants continues to work."""
        m = _make_identity_matrix(db)
        ws_b = m["ws_b"]
        actor = m["ws_admin"]
        WorkspaceMember.objects.create(workspace=ws_b, user=actor, role_code=WorkspaceRole.ADMIN)
        ws_b.settings = {
            "rbac_grants": [{"subject_type": "dept", "subject_id": m["dept_ops"].pk, "role_code": "viewer"}]
        }
        ws_b.save(update_fields=["settings"])
        new_grants = [{"subject_type": "role", "subject_id": m["role_dev"].pk, "role_code": "admin"}]
        resp = m["client_for_user"](actor, ws_b.pk).put(
            f"/api/v1/workspaces/{ws_b.pk}/rbac-grants/",
            {"grants": new_grants},
            format="json",
        )
        assert resp.status_code == 200
        ws_b.refresh_from_db()
        assert len(ws_b.settings["rbac_grants"]) == 1
        assert resolve_user_workspace_role(m["auth_no_ws"], ws_b.pk) == WorkspaceRole.ADMIN

    @pytest.mark.django_db
    def test_s187_r3_chained_merge_partial_duplicate_and_conflicting_remigrate(self, db):
        """A->B then resolved B->C succeeds; duplicate A->B is idempotent; partial [A,D]->B merges D; A->C returns 409."""
        m = _make_identity_matrix(db)
        ws, actor = m["ws_a"], m["ws_admin"]
        now = timezone.now()
        a = Incident.objects.create(
            workspace=ws, incident_no="INC-CHAIN-A", group_key="chain-a", title="A",
            severity="P2", triggered_at=now, status=IncidentStatus.TRIGGERED, labels_json={"source": "A"},
        )
        b = Incident.objects.create(
            workspace=ws, incident_no="INC-CHAIN-B", group_key="chain-b", title="B",
            severity="P2", triggered_at=now, status=IncidentStatus.TRIGGERED,
        )
        c = Incident.objects.create(
            workspace=ws, incident_no="INC-CHAIN-C", group_key="chain-c", title="C",
            severity="P2", triggered_at=now, status=IncidentStatus.TRIGGERED,
        )
        d = Incident.objects.create(
            workspace=ws, incident_no="INC-CHAIN-D", group_key="chain-d", title="D",
            severity="P1", triggered_at=now, status=IncidentStatus.TRIGGERED, labels_json={"source": "D"},
        )
        client = m["client_for_user"](actor, ws.pk)

        def post_merge(src_list, tgt):
            return client.post(
                "/api/v1/incidents/merge/",
                {"target_incident_id": tgt.id, "source_incident_ids": [s.id for s in src_list]},
                format="json",
            )

        # 1) A -> B
        assert post_merge([a], b).status_code == 200
        b.refresh_from_db()
        assert b.labels_json.get("source") == "A"

        # 2) Duplicate A -> B is idempotent (no duplicate MERGED timeline on A or B)
        assert post_merge([a], b).status_code == 200
        assert IncidentTimeline.objects.filter(incident=a, event_type=TimelineEventType.MERGED).count() == 1
        assert IncidentTimeline.objects.filter(incident=b, event_type=TimelineEventType.MERGED).count() == 1

        # 3) Partial duplicate [A, D] -> B merges only D
        assert post_merge([a, d], b).status_code == 200
        b.refresh_from_db()
        assert b.labels_json.get("source") == "D"
        assert b.severity == "P1"
        assert IncidentTimeline.objects.filter(incident=a, event_type=TimelineEventType.MERGED).count() == 1
        assert IncidentTimeline.objects.filter(incident=d, event_type=TimelineEventType.MERGED).count() == 1

        # 4) Conflicting re-merge of already-migrated-out A -> C returns 409 Conflict (no false 200)
        conflict_resp = post_merge([a], c)
        assert conflict_resp.status_code == 409
        with pytest.raises(IncidentMergeConflictError):
            merge_incidents(c, [a], actor)

        # 5) Resolve B (with 0 alerts) then chained merge B -> C MUST succeed
        resolve_incident(b, actor)
        b.refresh_from_db()
        assert b.alert_count == 0
        resp_bc = post_merge([b], c)
        assert resp_bc.status_code == 200
        c.refresh_from_db()
        assert c.labels_json.get("source") == "D"
        assert c.severity == "P1"
        b_metas = list(
            IncidentTimeline.objects.filter(incident=b, event_type=TimelineEventType.MERGED)
            .values_list("meta", flat=True)
        )
        assert any(isinstance(meta, dict) and meta.get("merged_into_id") == c.pk for meta in b_metas)

    @pytest.mark.django_db
    def test_s187_r3_auto_wake_rechecks_deadline_under_lock_and_keeps_manual_wake(self, db):
        m = _make_identity_matrix(db)
        ws, actor = m["ws_a"], m["ws_admin"]
        now = timezone.now()

        # 1) Renewed snooze between scan and lock must NOT be cleared or counted
        inc_renewed = Incident.objects.create(
            workspace=ws, incident_no="INC-WAKE-RENEW", group_key="wake-renew", title="Renewed",
            severity="P2", triggered_at=now, status=IncidentStatus.TRIGGERED,
            snoozed_until=now - timedelta(minutes=1),
        )
        renewed_until = []

        def renew_before_lock(callback):
            snooze_incident(Incident.objects.get(pk=inc_renewed.pk), actor, minutes=30)
            renewed_until.append(Incident.objects.get(pk=inc_renewed.pk).snoozed_until)
            return callback()

        with patch("apps.pipeline.maintenance_service._run_with_sqlite_lock_retry", new=renew_before_lock):
            stats = wake_expired_snoozed_incidents_impl()
        inc_renewed.refresh_from_db()
        assert inc_renewed.snoozed_until == renewed_until[0]
        assert stats["woken_count"] == 0
        assert IncidentTimeline.objects.filter(incident=inc_renewed, event_type=TimelineEventType.WOKEN).count() == 0

        # 2) Manual early wake still clears an active future snooze immediately
        wake_incident(inc_renewed, actor=actor, comment="manual early wake")
        inc_renewed.refresh_from_db()
        assert inc_renewed.snoozed_until is None
        assert IncidentTimeline.objects.filter(incident=inc_renewed, event_type=TimelineEventType.WOKEN).count() == 1

        # 3) Truly expired snooze wakes once; duplicate run counts 0
        inc_due = Incident.objects.create(
            workspace=ws, incident_no="INC-WAKE-DUE", group_key="wake-due", title="Due",
            severity="P2", triggered_at=now, status=IncidentStatus.TRIGGERED,
            snoozed_until=now - timedelta(minutes=2),
        )
        assert wake_expired_snoozed_incidents_impl()["woken_count"] == 1
        assert wake_expired_snoozed_incidents_impl()["woken_count"] == 0
        inc_due.refresh_from_db()
        assert inc_due.snoozed_until is None
        assert IncidentTimeline.objects.filter(incident=inc_due, event_type=TimelineEventType.WOKEN).count() == 1

    @pytest.mark.django_db
    def test_s187_r3_reopened_source_merges_in_new_lifecycle_and_mixed_conflict_rolls_back(self, db):
        m = _make_identity_matrix(db)
        ws, actor = m["ws_a"], m["ws_admin"]
        now = timezone.now()
        # Create non-conflicting C BEFORE A so C has a smaller primary key than A:
        # `ordered_src_ids = sorted(...)` processes & mutates C FIRST, then conflicts on A
        # and must atomically roll back C's status, labels, and timeline writes.
        c, a, b, d = [
            Incident.objects.create(
                workspace=ws,
                incident_no=f"INC-REOPEN-M-{k}",
                group_key=f"reopen-m-{k}",
                title=k,
                severity="P2",
                triggered_at=now,
                status=IncidentStatus.TRIGGERED,
                labels_json={k: k},
            )
            for k in ("C", "A", "B", "D")
        ]
        assert c.id < a.id
        client = m["client_for_user"](actor, ws.pk)

        def post_merge(src_list, tgt):
            return client.post(
                "/api/v1/incidents/merge/",
                {"target_incident_id": tgt.id, "source_incident_ids": [s.id for s in src_list]},
                format="json",
            )

        # 1) Merge A -> B, retry A -> B is idempotent, reopen A -> new lifecycle MUST merge into B again
        assert post_merge([a], b).status_code == 200
        assert post_merge([a], b).status_code == 200
        tl_a = IncidentTimeline.objects.filter(incident=a, event_type=TimelineEventType.MERGED)
        assert tl_a.count() == 1

        assert client.post(f"/api/v1/incidents/{a.id}/reopen/", {}, format="json").status_code == 200
        a.refresh_from_db()
        assert a.status == IncidentStatus.TRIGGERED
        assert post_merge([a], b).status_code == 200
        a.refresh_from_db()
        assert a.status == IncidentStatus.RESOLVED
        assert tl_a.count() == 2

        # 2) Mixed conflict batch [C, A] -> D (c.id < a.id) mutates C first then rolls back C atomically
        assert post_merge([c, a], d).status_code == 409
        c.refresh_from_db()
        d.refresh_from_db()
        assert c.status == IncidentStatus.TRIGGERED
        assert d.labels_json == {"D": "D"}
        assert not IncidentTimeline.objects.filter(
            incident__in=[c, d], event_type=TimelineEventType.MERGED
        ).exists()

        # 3) Partial duplicate [C, A] -> B still succeeds cleanly (C merges, A stays idempotent)
        assert post_merge([c, a], b).status_code == 200
        b.refresh_from_db()
        assert b.labels_json == {"A": "A", "B": "B", "C": "C"}
        assert tl_a.count() == 2

    @pytest.mark.django_db
    def test_s187_r3_migrated_out_incident_rejects_new_links_and_reopen_restores(self, db):
        from apps.alerts.models import Alert
        from apps.integrations.models import Integration

        m = _make_identity_matrix(db)
        ws, actor = m["ws_a"], m["ws_admin"]
        now = timezone.now()
        a, b, c = [
            Incident.objects.create(
                workspace=ws,
                incident_no=f"INC-MIGLINK-{k}",
                group_key=f"miglink-{k}",
                title=k,
                severity="P2",
                triggered_at=now,
                status=IncidentStatus.TRIGGERED,
                labels_json={k: k},
            )
            for k in ("A", "B", "C")
        ]
        integration = Integration.objects.create(workspace=ws, name="prom-mig", adapter_type="prometheus")
        alert = Alert.objects.create(
            workspace=ws,
            integration=integration,
            fingerprint="fp-mig-new",
            title="New alert after merge",
            severity="P1",
            first_fired_at=now,
            last_fired_at=now,
            labels_json={"new": "1"},
        )
        client = m["client_for_user"](actor, ws.pk)

        def post_merge(src_list, tgt):
            return client.post(
                "/api/v1/incidents/merge/",
                {"target_incident_id": tgt.id, "source_incident_ids": [s.id for s in src_list]},
                format="json",
            )

        # 1) A -> B (and idempotent repeat A -> B)
        assert post_merge([a], b).status_code == 200
        assert post_merge([a], b).status_code == 200

        # 2) Directly attaching an alert to migrated-out A MUST be rejected with 409
        res_attach = client.post(
            f"/api/v1/incidents/{a.id}/attach-alerts/", {"alert_ids": [alert.id]}, format="json"
        )
        assert res_attach.status_code == 409
        alert.refresh_from_db()
        a.refresh_from_db()
        assert alert.incident_id is None and a.alert_count == 0

        # 3) Attaching alert to active C succeeds, then merging C -> migrated-out A MUST return 409
        assert (
            client.post(f"/api/v1/incidents/{c.id}/attach-alerts/", {"alert_ids": [alert.id]}, format="json").status_code
            == 200
        )
        res_merge_into_a = post_merge([c], a)
        assert res_merge_into_a.status_code == 409
        c.refresh_from_db()
        a.refresh_from_db()
        alert.refresh_from_db()
        assert c.status == IncidentStatus.TRIGGERED
        assert alert.incident_id == c.id and a.alert_count == 0

        # 4) Defense-in-depth: if an alert were linked directly to migrated-out A at DB level,
        # retrying A -> B must migrate it to B instead of silently skipping.
        stray = Alert.objects.create(
            workspace=ws,
            integration=integration,
            incident=a,
            fingerprint="fp-stray-db",
            title="Stray DB alert",
            severity="P0",
            first_fired_at=now,
            last_fired_at=now,
            labels_json={"stray": "yes"},
        )
        Incident.objects.filter(pk=a.id).update(alert_count=1)
        assert post_merge([a], b).status_code == 200
        stray.refresh_from_db()
        a.refresh_from_db()
        b.refresh_from_db()
        assert stray.incident_id == b.id
        assert a.alert_count == 0 and b.alert_count == 1
        assert b.severity == "P0" and b.labels_json.get("stray") == "yes"

        # 5) Reopening A starts a new lifecycle and restores attach-alerts + merge-target capability
        assert client.post(f"/api/v1/incidents/{a.id}/reopen/", {}, format="json").status_code == 200
        assert post_merge([c], a).status_code == 200
        a.refresh_from_db()
        alert.refresh_from_db()
        assert alert.incident_id == a.id and a.alert_count == 1

    @pytest.mark.django_db
    def test_s187_r3_regular_merge_preserves_reviewed_incident_severity(self, db):
        from apps.alerts.models import Alert
        from apps.integrations.models import Integration

        m = _make_identity_matrix(db)
        ws, actor = m["ws_a"], m["ws_admin"]
        now = timezone.now()
        integration = Integration.objects.create(workspace=ws, name="prom-sev", adapter_type="prometheus")
        alert = Alert.objects.create(
            workspace=ws,
            integration=integration,
            fingerprint="fp-sev-review",
            title="P0 raw alert downgraded to P2",
            severity="P0",
            first_fired_at=now,
            last_fired_at=now,
        )
        a, b = [
            Incident.objects.create(
                workspace=ws,
                incident_no=f"INC-SEV-{k}",
                group_key=f"sev-{k}",
                title=k,
                severity="P2",
                triggered_at=now,
                status=IncidentStatus.TRIGGERED,
            )
            for k in ("A", "B")
        ]
        client = m["client_for_user"](actor, ws.pk)
        assert (
            client.post(f"/api/v1/incidents/{a.id}/attach-alerts/", {"alert_ids": [alert.id]}, format="json").status_code
            == 200
        )
        a.refresh_from_db()
        assert a.severity == "P0"
        assert client.patch(f"/api/v1/incidents/{a.id}/", {"severity": "P2"}, format="json").status_code == 200
        a.refresh_from_db()
        assert a.severity == "P2"

        res = client.post(
            "/api/v1/incidents/merge/",
            {"target_incident_id": b.id, "source_incident_ids": [a.id]},
            format="json",
        )
        assert res.status_code == 200
        b.refresh_from_db()
        alert.refresh_from_db()
        assert alert.incident_id == b.id and b.alert_count == 1
        assert b.severity == "P2"

    @pytest.mark.django_db
    def test_s187_r3_routing_rechecks_stale_open_target_across_group_topology_and_reopen(self, db):
        from unittest.mock import patch
        from apps.alerts.models import Alert
        from apps.incidents import service
        from apps.incidents.models import RoutingRule
        from apps.integrations.models import Integration

        m = _make_identity_matrix(db)
        ws, actor = m["ws_a"], m["ws_admin"]
        now = timezone.now()
        integration = Integration.objects.create(workspace=ws, name="prom-route-lock", adapter_type="prometheus")
        rule = RoutingRule.objects.create(
            workspace=ws,
            name="default-no-reopen",
            is_default=True,
            is_active=True,
            group_interval_seconds=0,
            reopen_window_minutes=0,
        )

        # 1) Same-group open target migrated out after selection -> re-decides under lock, never writes to resolved A
        alert1 = Alert.objects.create(
            workspace=ws,
            integration=integration,
            fingerprint="fp-route-grp",
            title="Group race alert",
            severity="P1",
            first_fired_at=now,
            last_fired_at=now,
        )
        gk1 = service.compute_group_key(ws.id, rule, {"fingerprint": alert1.fingerprint})
        a1 = Incident.objects.create(
            workspace=ws,
            incident_no="INC-RACE-A1",
            group_key=gk1,
            routing_rule=rule,
            title="A1",
            severity="P2",
            triggered_at=now,
            status=IncidentStatus.TRIGGERED,
        )
        b1 = Incident.objects.create(
            workspace=ws,
            incident_no="INC-RACE-B1",
            group_key="other-b1",
            title="B1",
            severity="P2",
            triggered_at=now,
            status=IncidentStatus.TRIGGERED,
        )
        orig_select = service.resolve_incident_grouping_target
        triggered_once = []

        def interleave_merge_a1(*args, **kwargs):
            dec = orig_select(*args, **kwargs)
            if not triggered_once:
                assert dec["target_incident"].id == a1.id
                merge_incidents(b1, [a1], actor)
                triggered_once.append(True)
            return dec

        with patch.object(service, "resolve_incident_grouping_target", new=interleave_merge_a1):
            inc1, created1 = service.route_and_group_alert(alert1)
        assert triggered_once and created1 is True and inc1 is not None and inc1.id != a1.id
        a1.refresh_from_db()
        alert1.refresh_from_db()
        assert alert1.incident_id == inc1.id
        assert a1.status == IncidentStatus.RESOLVED and a1.alert_count == 0
        assert list(IncidentTimeline.objects.filter(incident=a1).values_list("event_type", flat=True)) == [
            TimelineEventType.MERGED
        ]

        # 2) Topology-selected open target migrated out after selection -> re-decides, never writes to resolved A2
        alert2 = Alert.objects.create(
            workspace=ws,
            integration=integration,
            fingerprint="fp-route-topo",
            title="Topo race alert",
            severity="P1",
            first_fired_at=now,
            last_fired_at=now,
        )
        a2 = Incident.objects.create(
            workspace=ws,
            incident_no="INC-RACE-A2",
            group_key="topo-src-a2",
            title="A2",
            severity="P2",
            triggered_at=now,
            status=IncidentStatus.TRIGGERED,
        )
        b2 = Incident.objects.create(
            workspace=ws,
            incident_no="INC-RACE-B2",
            group_key="topo-tgt-b2",
            title="B2",
            severity="P2",
            triggered_at=now,
            status=IncidentStatus.TRIGGERED,
        )
        topo_once = []

        def interleave_topo_merge(*args, **kwargs):
            if not topo_once:
                merge_incidents(b2, [a2], actor)
                topo_once.append(True)
                return {
                    "decision": "merge_by_topology",
                    "target_incident": a2,
                    "linked_incident": a2,
                    "topo_match": {"incident": a2, "path": "api -> db", "hops": 1},
                    "topo_diag": {},
                    "cross_team_detected": False,
                    "cross_team_reason": "",
                    "topology_cross_team_policy": "merge_keep_owner",
                    "notify_both_teams": False,
                    "merge_reason": "topo",
                }
            return orig_select(*args, **kwargs)

        with patch.object(service, "resolve_incident_grouping_target", new=interleave_topo_merge):
            inc2, created2 = service.route_and_group_alert(alert2)
        assert topo_once and created2 is True and inc2 is not None and inc2.id != a2.id
        a2.refresh_from_db()
        alert2.refresh_from_db()
        assert alert2.incident_id == inc2.id
        assert a2.status == IncidentStatus.RESOLVED and a2.alert_count == 0
        assert list(IncidentTimeline.objects.filter(incident=a2).values_list("event_type", flat=True)) == [
            TimelineEventType.MERGED
        ]

        # 3) Legitimate recent_resolved reopen within reopen_window_minutes still reopens cleanly
        rule.reopen_window_minutes = 30
        rule.save(update_fields=["reopen_window_minutes"])
        alert3 = Alert.objects.create(
            workspace=ws,
            integration=integration,
            fingerprint="fp-route-reopen",
            title="Reopen alert",
            severity="P1",
            first_fired_at=now,
            last_fired_at=now,
        )
        gk3 = service.compute_group_key(ws.id, rule, {"fingerprint": alert3.fingerprint})
        r3 = Incident.objects.create(
            workspace=ws,
            incident_no="INC-RACE-R3",
            group_key=gk3,
            routing_rule=rule,
            title="R3",
            severity="P2",
            triggered_at=now,
            resolved_at=now,
            status=IncidentStatus.RESOLVED,
        )
        inc3, created3 = service.route_and_group_alert(alert3)
        assert created3 is False and inc3 is not None and inc3.id == r3.id
        r3.refresh_from_db()
        alert3.refresh_from_db()
        assert r3.status == IncidentStatus.TRIGGERED and alert3.incident_id == r3.id
        assert IncidentTimeline.objects.filter(incident=r3, event_type=TimelineEventType.REOPENED).exists()
