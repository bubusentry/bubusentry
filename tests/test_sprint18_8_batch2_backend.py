"""Sprint 18.8 Batch 2 (S18.8-02) regression tests:
- alerts/views.py -> edit_alert_action_log (commands) & apply_silence_rule_to_existing_alerts (silence)
- incidents/views.py -> edit_incident_timeline (commands)
- incidents/sprint6_views.py -> publish_postmortem & bulk_create_postmortem_action_items (postmortem_service)
- identity/auth_views.py -> resolve_or_provision_sso_user (sso_service)
- aiops/views.py -> build_ai_eval_stats (eval_selectors)
"""
from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.utils import timezone

from apps.aiops.eval_selectors import build_ai_eval_stats
from apps.aiops.models import AiDiagnosisRun, AiRunStatus, AiScenario, AiTargetType
from apps.alerts.commands import handle_alert
from apps.alerts.models import Alert, AlertActionLog, AlertActionType, AlertHandlingStatus
from apps.identity.models import ExternalUserMapping, IdentityProvider
from apps.identity.sso_service import SsoLoginError, resolve_or_provision_sso_user
from apps.incidents.commands import add_incident_comment
from apps.incidents.models import (
    Incident,
    IncidentPostmortem,
    IncidentStatus,
    IncidentTimeline,
    PostmortemActionItem,
    PostmortemStatus,
    TimelineEventType,
)
from apps.integrations.models import Integration
from apps.notifications.models import UserNotificationProfile
from core.system.models import Role
from test_sprint18_5_permission_contract import _make_identity_matrix


@pytest.mark.django_db
def test_s188_02_alert_action_log_edit_and_silence_retroactive_apply(db):
    m = _make_identity_matrix(db)
    ws, admin, viewer = m["ws_a"], m["ws_admin"], m["ws_viewer"]
    admin_client = m["client_for_user"](admin, ws.pk)
    viewer_client = m["client_for_user"](viewer, ws.pk)
    now = timezone.now()

    integ = Integration.objects.create(workspace=ws, name="S188-02 Prom", adapter_type="prometheus")
    closed_alert = Alert.objects.create(
        workspace=ws,
        integration=integ,
        fingerprint="fp-s188-02-close",
        title="Disk Full",
        severity="P1",
        first_fired_at=now,
        last_fired_at=now,
        labels_json={"service": "db-main"},
    )
    open_alert = Alert.objects.create(
        workspace=ws,
        integration=integ,
        fingerprint="fp-s188-02-open",
        title="High Latency",
        severity="P2",
        first_fired_at=now,
        last_fired_at=now,
        labels_json={"service": "cache-edge"},
    )

    # Close alert and edit the close log -> closed_reason stays in sync & edit_history appended
    handle_alert(closed_alert, actor=admin, action="close", comment="初始关闭原因说明文字", enforce_policy=False)
    close_log = AlertActionLog.objects.filter(alert=closed_alert, action_type=AlertActionType.CLOSE).first()
    assert close_log is not None

    res_forbid = viewer_client.patch(
        f"/api/v1/alerts/{closed_alert.id}/action-logs/{close_log.id}/",
        {"comment": "无权限改写"},
        format="json",
    )
    assert res_forbid.status_code == 403

    res_edit = admin_client.patch(
        f"/api/v1/alerts/{closed_alert.id}/action-logs/{close_log.id}/",
        {"comment": "已扩容磁盘并确认恢复正常"},
        format="json",
    )
    assert res_edit.status_code == 200
    closed_alert.refresh_from_db()
    close_log.refresh_from_db()
    assert closed_alert.closed_reason == "已扩容磁盘并确认恢复正常"
    assert close_log.meta["edited"] is True and len(close_log.meta["edit_history"]) == 1

    # Creating active SilenceRule with apply_existing=True retroactively silences matching open alerts
    sse_events = []
    with patch("apps.alerts.silence.publish_alert_event", side_effect=lambda *a: sse_events.append(a)):
        res_sil = admin_client.post(
            "/api/v1/silences/",
            {
                "name": "Cache maintenance",
                "mode": "eternal",
                "matchers": [{"key": "service", "op": "=", "value": "cache-edge"}],
                "reason": "planned maintenance",
                "is_active": True,
                "apply_existing": True,
            },
            format="json",
        )
        assert res_sil.status_code == 201
    open_alert.refresh_from_db()
    closed_alert.refresh_from_db()
    assert open_alert.is_silenced is True
    assert closed_alert.is_silenced is False
    assert AlertActionLog.objects.filter(alert=open_alert, action_type=AlertActionType.SILENCED).exists()


@pytest.mark.django_db
def test_s188_02_incident_timeline_edit_enforces_policy_and_history(db):
    m = _make_identity_matrix(db)
    ws, admin, member = m["ws_a"], m["ws_admin"], m["ws_member"]
    admin_client = m["client_for_user"](admin, ws.pk)
    member_client = m["client_for_user"](member, ws.pk)
    now = timezone.now()

    inc = Incident.objects.create(
        workspace=ws,
        incident_no="INC-S188-02-TL",
        group_key="gk-s188-02-tl",
        title="Gateway 502",
        severity="P1",
        triggered_at=now,
        status=IncidentStatus.TRIGGERED,
    )
    entry = add_incident_comment(inc, actor=admin, content="初步怀疑上游超时")

    res_forbid = member_client.patch(
        f"/api/v1/incidents/{inc.id}/timelines/{entry.id}/",
        {"content": "无权限修改他人备注"},
        format="json",
    )
    assert res_forbid.status_code == 403

    res_ok = admin_client.patch(
        f"/api/v1/incidents/{inc.id}/timelines/{entry.id}/",
        {"content": "已确认为连接池耗尽并完成回滚"},
        format="json",
    )
    assert res_ok.status_code == 200
    entry.refresh_from_db()
    assert entry.content == "已确认为连接池耗尽并完成回滚"
    assert entry.meta["edited"] is True and len(entry.meta["edit_history"]) == 1
    assert entry.meta["edit_history"][0]["old_content"] == "初步怀疑上游超时"


@pytest.mark.django_db
def test_s188_02_postmortem_publish_and_atomic_bulk_action_items(db):
    m = _make_identity_matrix(db)
    ws, admin = m["ws_a"], m["ws_admin"]
    client = m["client_for_user"](admin, ws.pk)
    now = timezone.now()

    inc = Incident.objects.create(
        workspace=ws,
        incident_no="INC-S188-02-PM",
        group_key="gk-s188-02-pm",
        title="Redis OOM",
        severity="P1",
        triggered_at=now,
        status=IncidentStatus.RESOLVED,
        resolved_at=now,
    )
    pm = IncidentPostmortem.objects.create(
        workspace=ws,
        incident=inc,
        title="Redis OOM 复盘",
        severity="P1",
        status=PostmortemStatus.DRAFT,
        created_by=admin,
        updated_by=admin,
    )

    res_pub = client.post(f"/api/v1/postmortems/{pm.id}/publish/", {}, format="json")
    assert res_pub.status_code == 200
    pm.refresh_from_db()
    assert pm.status == PostmortemStatus.PUBLISHED and pm.published_at is not None
    assert IncidentTimeline.objects.filter(
        incident=inc, event_type=TimelineEventType.POSTMORTEM_PUBLISHED
    ).exists()

    # Up-front validation prevents partial commit when one item in the batch is invalid
    res_bad = client.post(
        f"/api/v1/postmortems/{pm.id}/bulk-create-actions/",
        {"items": [{"title": "Valid item 1", "priority": "P1"}, {"title": "", "priority": "P1"}]},
        format="json",
    )
    assert res_bad.status_code == 400
    assert PostmortemActionItem.objects.filter(postmortem=pm).count() == 0

    res_good = client.post(
        f"/api/v1/postmortems/{pm.id}/bulk-create-actions/",
        {"items": [{"title": "Add maxmemory alert", "priority": "P1"}, {"title": "Tune eviction", "priority": "P2"}]},
        format="json",
    )
    assert res_good.status_code == 201 and res_good.json()["created_count"] == 2
    assert PostmortemActionItem.objects.filter(postmortem=pm).count() == 2


@pytest.mark.django_db
def test_s188_02_identity_sso_service_jit_provision_backfill_and_disabled_guard(db):
    active_role = Role.objects.create(name="SSO Active", key="sso_active_s188", status=True)
    disabled_role = Role.objects.create(name="SSO Disabled", key="sso_disabled_s188", status=False)
    provider = IdentityProvider.objects.create(
        name="Corp WeCom",
        plugin_type="wecom",
        is_active=True,
        sso_enabled=True,
        sso_auto_create_user=False,
        default_role_ids=[active_role.id, disabled_role.id],
    )
    ext_new = SimpleNamespace(
        external_id="wx_jit_001",
        name="Zhang San",
        username="zhangsan",
        mobile="13800138999",
        email="zs@example.com",
        avatar="https://example.invalid/a.png",
        union_id="u_jit_001",
    )

    # Auto-provision disabled -> 403
    with pytest.raises(SsoLoginError) as denied:
        resolve_or_provision_sso_user(provider, ext_new, im_field="wecom")
    assert denied.value.status_code == 403

    # Auto-provision enabled -> creates user with ONLY active default roles, mapping & IM profile
    provider.sso_auto_create_user = True
    provider.save(update_fields=["sso_auto_create_user"])
    user = resolve_or_provision_sso_user(provider, ext_new, im_field="wecom")
    assert user.is_active is True
    assert list(user.role.values_list("id", flat=True)) == [active_role.id]
    assert ExternalUserMapping.objects.filter(provider=provider, external_user_id="wx_jit_001", user=user).exists()
    profile = UserNotificationProfile.objects.get(user=user)
    assert profile.external_identities.get("wecom") == "wx_jit_001"

    # Existing user backfill fills empty attributes without overwriting populated ones
    user.avatar = ""
    user.save(update_fields=["avatar"])
    ext_backfill = SimpleNamespace(
        external_id="wx_jit_001",
        name="Zhang San",
        username="zhangsan",
        mobile="13999999999",
        email="other@example.com",
        avatar="https://example.invalid/b.png",
        union_id="u_jit_001",
    )
    resolved = resolve_or_provision_sso_user(provider, ext_backfill, im_field="wecom")
    resolved.refresh_from_db()
    assert resolved.id == user.id
    assert resolved.mobile == "13800138999"  # existing preserved
    assert resolved.avatar == "https://example.invalid/b.png"  # empty backfilled

    # Disabled user rejected with 403
    user.is_active = False
    user.save(update_fields=["is_active"])
    with pytest.raises(SsoLoginError) as inactive:
        resolve_or_provision_sso_user(provider, ext_backfill, im_field="wecom")
    assert inactive.value.status_code == 403


@pytest.mark.django_db
def test_s188_02_aiops_eval_selectors_aggregation_and_endpoint_parity(db):
    m = _make_identity_matrix(db)
    ws, admin = m["ws_a"], m["ws_admin"]
    client = m["client_for_user"](admin, ws.pk)
    now = timezone.now()

    r1 = AiDiagnosisRun.objects.create(
        workspace=ws,
        target_type=AiTargetType.ALERT,
        scenario=AiScenario.ALERT_TRIAGE,
        provider_name="OpenAI",
        model_name="gpt-4o",
        status=AiRunStatus.SUCCEEDED,
        adopted_at=now,
        feedback="up",
        latency_ms=1200,
        usage_json={"total_tokens": 500},
        agent_mode=True,
        tool_steps_count=3,
        context_snapshot={"evidence_report": {"stats": {"total_refs": 4, "verified_refs": 3, "invalid_refs": 1}}},
    )
    AiDiagnosisRun.objects.create(
        workspace=ws,
        target_type=AiTargetType.INCIDENT,
        scenario=AiScenario.INCIDENT_TRIAGE,
        provider_name="Claude",
        model_name="sonnet",
        status=AiRunStatus.FAILED,
        feedback="down",
        latency_ms=600,
        usage_json={"prompt_tokens": 100, "completion_tokens": 50},
        agent_mode=False,
    )
    # Create an older run 20 days ago to test `days=7` filter
    r_old = AiDiagnosisRun.objects.create(
        workspace=ws,
        target_type=AiTargetType.ALERT,
        scenario=AiScenario.ALERT_TRIAGE,
        provider_name="OpenAI",
        model_name="gpt-4o",
        status=AiRunStatus.SKIPPED,
        usage_json={},
    )
    AiDiagnosisRun.objects.filter(pk=r_old.pk).update(created_at=now - timedelta(days=20))

    direct = build_ai_eval_stats(AiDiagnosisRun.objects.filter(workspace=ws), days=7)
    res = client.get("/api/v1/aiops/runs/eval-stats/?days=7")
    assert res.status_code == 200
    body = res.json()
    assert body == direct
    assert body["total"] == 2 and body["succeeded"] == 1 and body["failed"] == 1
    assert body["adoption_rate"] == 100.0 and body["positive_rate"] == 50.0
    assert body["total_tokens"] == 650 and body["avg_latency_ms"] == 900
    assert body["evidence_runs"] == 1 and body["evidence_ref_accuracy_rate"] == 75.0
    assert body["degraded_runs"] == 2  # r1 had invalid_refs=1, r2 failed
    assert r1.id > 0


@pytest.mark.django_db
def test_s188_02_c1_c2_c3_postmortem_scope_batch_atomicity_and_publish_audit(db):
    from rest_framework.exceptions import ValidationError

    from apps.incidents.postmortem_service import _resolve_target_users_for_level
    from apps.incidents.serializers import PostmortemActionItemSerializer
    from apps.workspace.models import Team, TeamMember

    m = _make_identity_matrix(db)
    ws_a, ws_b = m["ws_a"], m["ws_b"]
    member_a, outsider_b = m["ws_member"], m["auth_no_ws"]
    client_a = m["client_for_user"](member_a, ws_a.pk)
    now = timezone.now()

    team_b = Team.objects.create(workspace=ws_b, name="WS-B Secret Team")
    TeamMember.objects.create(team=team_b, user=outsider_b)

    inc = Incident.objects.create(
        workspace=ws_a,
        incident_no="INC-S188-C123",
        group_key="gk-s188-c123",
        title="Queue backlog",
        severity="P1",
        triggered_at=now,
        status=IncidentStatus.RESOLVED,
        resolved_at=now,
    )
    pm = IncidentPostmortem.objects.create(
        workspace=ws_a,
        incident=inc,
        title="Queue backlog postmortem",
        severity="P1",
        status=PostmortemStatus.DRAFT,
        created_by=member_a,
        updated_by=member_a,
    )

    # C1: Single & mixed batch referencing foreign workspace team BOTH fail 400 with zero DB writes
    res_single = client_a.post(
        "/api/v1/postmortem-actions/",
        {"postmortem": pm.id, "title": "Cross-WS single", "assignee_team": team_b.id},
        format="json",
    )
    assert res_single.status_code == 400

    res_batch = client_a.post(
        f"/api/v1/postmortems/{pm.id}/bulk-create-actions/",
        {
            "items": [
                {"title": "Valid local item", "priority": "P1"},
                {"title": "Cross-WS batch item", "priority": "P1", "assignee_team": team_b.id},
            ]
        },
        format="json",
    )
    assert res_batch.status_code == 400
    assert PostmortemActionItem.objects.filter(postmortem=pm).count() == 0

    # C1: Fail-closed serializer guard rejects missing workspace context
    ser_no_ctx = PostmortemActionItemSerializer(data={"postmortem": pm.id, "title": "No context"})
    with pytest.raises(ValidationError):
        ser_no_ctx.is_valid(raise_exception=True)

    # C1 defense-in-depth: reminder target resolution excludes cross-workspace team members
    legacy_bad = PostmortemActionItem.objects.create(
        workspace=ws_a,
        postmortem=pm,
        title="Legacy bad team",
        assignee_team=team_b,
        created_by=member_a,
    )
    assert _resolve_target_users_for_level(legacy_bad, 1) == []
    legacy_bad.delete()

    # C3: Mixed null element & >30 rows are strictly rejected with zero partial writes
    res_null = client_a.post(
        f"/api/v1/postmortems/{pm.id}/bulk-create-actions/",
        {"items": [{"title": "Valid row"}, None]},
        format="json",
    )
    assert res_null.status_code == 400
    assert PostmortemActionItem.objects.filter(postmortem=pm).count() == 0

    res_over = client_a.post(
        f"/api/v1/postmortems/{pm.id}/bulk-create-actions/",
        {"items": [{"title": f"Item {i}"} for i in range(31)]},
        format="json",
    )
    assert res_over.status_code == 400
    assert PostmortemActionItem.objects.filter(postmortem=pm).count() == 0

    # C2: PATCH status="published" runs unified publish_postmortem (sets published_at + 1 timeline event)
    res_patch_pub = client_a.patch(
        f"/api/v1/postmortems/{pm.id}/",
        {"status": PostmortemStatus.PUBLISHED, "title": "Queue backlog final"},
        format="json",
    )
    assert res_patch_pub.status_code == 200
    pm.refresh_from_db()
    assert pm.status == PostmortemStatus.PUBLISHED
    assert pm.published_at is not None
    first_pub_at = pm.published_at
    assert IncidentTimeline.objects.filter(
        incident=inc, event_type=TimelineEventType.POSTMORTEM_PUBLISHED
    ).count() == 1

    # Subsequent /publish/ or title edit on already-published PM is idempotent (no duplicate timeline)
    res_repub = client_a.post(f"/api/v1/postmortems/{pm.id}/publish/", {}, format="json")
    assert res_repub.status_code == 200
    pm.refresh_from_db()
    assert pm.published_at == first_pub_at
    assert IncidentTimeline.objects.filter(
        incident=inc, event_type=TimelineEventType.POSTMORTEM_PUBLISHED
    ).count() == 1

    # Reverting to draft clears published_at
    res_revert = client_a.patch(
        f"/api/v1/postmortems/{pm.id}/",
        {"status": PostmortemStatus.DRAFT},
        format="json",
    )
    assert res_revert.status_code == 200
    pm.refresh_from_db()
    assert pm.published_at is None


@pytest.mark.django_db
@pytest.mark.parametrize("initially_published", [False, True])
def test_s188_02_c2_title_only_patch_and_refresh_preserve_committed_status(db, initially_published):
    from apps.incidents.insights import generate_postmortem_draft
    from apps.incidents.sprint6_views import PostmortemViewSet

    m = _make_identity_matrix(db)
    ws, member = m["ws_a"], m["ws_member"]
    client = m["client_for_user"](member, ws.pk)
    now = timezone.now()

    inc = Incident.objects.create(
        workspace=ws,
        incident_no=f"INC-S188-C2-{int(initially_published)}",
        group_key=f"gk-s188-c2-{int(initially_published)}",
        title="Concurrent status",
        severity="P1",
        triggered_at=now,
        status=IncidentStatus.RESOLVED,
        resolved_at=now,
    )
    pm = IncidentPostmortem.objects.create(
        workspace=ws,
        incident=inc,
        title="Original title",
        severity="P1",
        status=PostmortemStatus.DRAFT,
        created_by=member,
        updated_by=member,
    )
    url = f"/api/v1/postmortems/{pm.pk}/"
    if initially_published:
        assert client.post(url + "publish/", {}, format="json").status_code == 200

    original_perform_update = PostmortemViewSet.perform_update
    interleaved = []

    def interleave(view, serializer):
        if set(serializer.validated_data) == {"title"} and not interleaved:
            other = m["client_for_user"](member, ws.pk)
            if initially_published:
                r = other.patch(url, {"status": PostmortemStatus.DRAFT}, format="json")
            else:
                r = other.post(url + "publish/", {}, format="json")
            assert r.status_code == 200
            interleaved.append(True)
        return original_perform_update(view, serializer)

    with patch.object(PostmortemViewSet, "perform_update", interleave):
        res = client.patch(url, {"title": "Updated title"}, format="json")

    assert interleaved and res.status_code == 200
    pm.refresh_from_db()
    expected_status = PostmortemStatus.DRAFT if initially_published else PostmortemStatus.PUBLISHED
    assert pm.title == "Updated title"
    assert pm.status == expected_status
    assert bool(pm.published_at) is (not initially_published)
    assert IncidentTimeline.objects.filter(
        incident=inc, event_type=TimelineEventType.POSTMORTEM_PUBLISHED
    ).count() == 1

    # Refreshing draft from incident via generate_postmortem_draft must also preserve committed status & title
    refreshed, created = generate_postmortem_draft(inc, actor=member, refresh=True)
    assert created is False
    refreshed.refresh_from_db()
    assert refreshed.title == "Updated title"
    assert refreshed.status == expected_status
    assert bool(refreshed.published_at) is (not initially_published)


@pytest.mark.django_db
@pytest.mark.parametrize("entry", ["patch", "publish", "refresh"])
def test_s188_02_c4_concurrent_delete_before_relock_returns_404_not_500_or_200(db, entry):
    from apps.incidents import postmortem_service, sprint6_views
    from apps.incidents.sprint6_views import PostmortemViewSet

    m = _make_identity_matrix(db)
    ws, member = m["ws_a"], m["ws_member"]
    client = m["client_for_user"](member, ws.pk)
    now = timezone.now()

    inc = Incident.objects.create(
        workspace=ws,
        incident_no=f"INC-S188-C4-{entry}",
        group_key=f"gk-s188-c4-{entry}",
        title="Concurrent delete",
        severity="P1",
        triggered_at=now,
        status=IncidentStatus.RESOLVED,
        resolved_at=now,
    )
    pm = IncidentPostmortem.objects.create(
        workspace=ws,
        incident=inc,
        title="Soon deleted",
        severity="P1",
        status=PostmortemStatus.DRAFT,
        created_by=member,
        updated_by=member,
    )
    url = f"/api/v1/postmortems/{pm.pk}/"
    target_mod, target_attr = {
        "patch": (PostmortemViewSet, "perform_update"),
        "publish": (sprint6_views, "publish_postmortem"),
        "refresh": (postmortem_service, "refresh_postmortem_draft"),
    }[entry]
    original = getattr(target_mod, target_attr)

    def delete_first(*args, **kwargs):
        assert m["client_for_user"](member, ws.pk).delete(url).status_code == 204
        return original(*args, **kwargs)

    client.raise_request_exception = False
    with patch.object(target_mod, target_attr, delete_first):
        if entry == "patch":
            res = client.patch(url, {"title": "Late edit"}, format="json")
        elif entry == "publish":
            res = client.post(url + "publish/", {}, format="json")
        else:
            res = client.post(
                "/api/v1/postmortems/generate/",
                {"incident_id": inc.pk, "refresh": True, "postmortem_id": pm.pk},
                format="json",
            )

    assert res.status_code == 404
    assert not IncidentPostmortem.objects.filter(pk=pm.pk).exists()
    assert IncidentTimeline.objects.filter(
        incident=inc, event_type=TimelineEventType.POSTMORTEM_PUBLISHED
    ).count() == 0


@pytest.mark.django_db
@pytest.mark.parametrize("case", ["deleted", "replaced", "current"])
def test_s188_02_c4_targeted_refresh_requires_matching_postmortem_id(db, case):
    m = _make_identity_matrix(db)
    ws, member = m["ws_a"], m["ws_member"]
    client = m["client_for_user"](member, ws.pk)
    now = timezone.now()

    inc = Incident.objects.create(
        workspace=ws,
        incident_no=f"INC-S188-C4-REF-{case}",
        group_key=f"gk-s188-c4-ref-{case}",
        title="Targeted refresh",
        severity="P1",
        triggered_at=now,
        status=IncidentStatus.RESOLVED,
        resolved_at=now,
    )
    pm = IncidentPostmortem.objects.create(
        workspace=ws,
        incident=inc,
        title="Original",
        root_cause="Original notes",
        severity="P1",
        status=PostmortemStatus.DRAFT,
        created_by=member,
        updated_by=member,
    )
    if case != "current":
        assert client.delete(f"/api/v1/postmortems/{pm.pk}/").status_code == 204
    replacement = None
    if case == "replaced":
        replacement = IncidentPostmortem.objects.create(
            workspace=ws,
            incident=inc,
            title="Replacement",
            root_cause="Manual analysis",
            severity="P1",
            status=PostmortemStatus.DRAFT,
            created_by=member,
            updated_by=member,
        )

    res = client.post(
        "/api/v1/postmortems/generate/",
        {"incident_id": inc.pk, "refresh": True, "postmortem_id": pm.pk},
        format="json",
    )
    # Also test incident-scoped generate endpoint parity
    res_inc = client.post(
        f"/api/v1/incidents/{inc.pk}/postmortem/generate/",
        {"refresh": True, "postmortem_id": pm.pk},
        format="json",
    )
    if case == "current":
        assert res.status_code == 200 and res_inc.status_code == 200
        pm.refresh_from_db()
        assert pm.root_cause != "Original notes"
    elif case == "deleted":
        assert res.status_code == 404 and res_inc.status_code == 404
        assert IncidentPostmortem.objects.filter(incident=inc).count() == 0
    else:
        assert res.status_code == 409 and res_inc.status_code == 409
        replacement.refresh_from_db()
        assert replacement.root_cause == "Manual analysis"


@pytest.mark.django_db
@pytest.mark.parametrize("endpoint", ["reports", "incidents"])
@pytest.mark.parametrize(
    "case",
    [
        "json_false",
        "form_false",
        "fractional_id",
        "bool_id",
        "negative_id",
        "form_blank",
        "json_blank",
        "json_null",
        "missing_id",
        "deleted_blank",
        "big_id",
        "overflow_id",
        "create",
        "valid_refresh",
    ],
)
def test_s188_02_c5_generate_input_serializer_rejects_coerced_params_on_both_endpoints(db, endpoint, case):
    m = _make_identity_matrix(db)
    ws, member = m["ws_a"], m["ws_member"]
    client = m["client_for_user"](member, ws.pk)
    now = timezone.now()

    ep_short = "r" if endpoint == "reports" else "i"
    inc = Incident.objects.create(
        workspace=ws,
        incident_no=f"C5-{ep_short}-{case}"[:32],
        group_key=f"gk-c5-{ep_short}-{case}",
        title="Input validation",
        severity="P1",
        triggered_at=now,
        status=IncidentStatus.RESOLVED,
        resolved_at=now,
    )
    pm = None
    if case not in ("create", "deleted_blank"):
        pk = (2**31 + 17) if case == "big_id" else None
        pm = IncidentPostmortem.objects.create(
            pk=pk,
            workspace=ws,
            incident=inc,
            title="A",
            root_cause="Manual notes",
            severity="P1",
            status=PostmortemStatus.DRAFT,
            created_by=member,
            updated_by=member,
        )
    url = "/api/v1/postmortems/generate/" if endpoint == "reports" else f"/api/v1/incidents/{inc.pk}/postmortem/generate/"
    payload: dict = {"refresh": case not in ("json_false", "form_false", "create")}
    if endpoint == "reports":
        payload["incident_id"] = inc.pk
    if case in ("json_false", "form_false", "valid_refresh", "big_id"):
        payload["postmortem_id"] = pm.pk
    elif case in ("form_blank", "json_blank", "deleted_blank"):
        payload["postmortem_id"] = ""
    elif case == "json_null":
        payload["postmortem_id"] = None
    elif case == "fractional_id":
        payload["postmortem_id"] = pm.pk + 0.5
    elif case == "bool_id":
        payload["postmortem_id"] = True
    elif case == "negative_id":
        payload["postmortem_id"] = -1
    elif case == "overflow_id":
        payload["postmortem_id"] = 2**63
    if case == "form_false":
        payload["refresh"] = "false"

    use_form = case in ("form_false", "form_blank", "deleted_blank")
    res = client.post(url, payload, format="multipart" if use_form else "json")
    if case == "create":
        assert res.status_code == 201 and IncidentPostmortem.objects.filter(incident=inc).count() == 1
    elif case in ("valid_refresh", "big_id"):
        pm.refresh_from_db()
        assert res.status_code == 200 and pm.root_cause != "Manual notes"
    elif case in ("json_false", "form_false"):
        pm.refresh_from_db()
        assert res.status_code == 200 and pm.root_cause == "Manual notes"
    else:
        assert res.status_code == 400
        if pm is not None:
            pm.refresh_from_db()
            assert pm.root_cause == "Manual notes"
        else:
            assert IncidentPostmortem.objects.filter(incident=inc).count() == 0
