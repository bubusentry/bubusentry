"""Sprint 18.8 Batch 1 (S18.8-01) regression tests:
- Enrichments delegate all 5 alert label write paths to `apps.alerts.commands.batch_mutate_alert_labels`
- StatusPage commands own notice revision, draft->publish gating, retract invalidation, and delivery resolution
- Workspace commands own row-locked settings updates (alert_policy + rbac_grants), org member writes, and batch import
"""
from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.utils import timezone

from apps.alerts.models import Alert, AlertActionLog, AlertActionType, AlertLabel
from apps.enrichments.models import EnrichmentSource, EnrichmentSourceType, TagRule
from apps.integrations.models import Integration
from apps.statuspage.commands import (
    NoticeRevisionConflictError,
    StatusDeliveryResolutionError,
    add_status_notice_update,
    resolve_status_delivery,
)
from apps.statuspage.models import (
    NoticeStatus,
    StatusComponent,
    StatusNotice,
    StatusPage,
    StatusSubscriber,
    StatusSubscriberDelivery,
    SubscriberDeliveryStatus,
)
from apps.workspace.commands import (
    WorkspaceCommandError,
    add_org_subject_members,
    batch_import_workspace_members,
    remove_org_subject_member,
    update_workspace_alert_policy,
    update_workspace_rbac_grants,
)
from apps.workspace.models import Workspace, WorkspaceMember, WorkspaceRole
from core.system.models import Dept, Role
from test_sprint18_5_permission_contract import _make_identity_matrix


@pytest.mark.django_db
def test_s188_01_enrichments_delegate_label_writes_to_alert_commands(db):
    m = _make_identity_matrix(db)
    ws, admin = m["ws_a"], m["ws_admin"]
    client = m["client_for_user"](admin, ws.pk)
    now = timezone.now()

    integ = Integration.objects.create(workspace=ws, name="S188 Prom", adapter_type="prometheus")
    alert = Alert.objects.create(
        workspace=ws,
        integration=integ,
        fingerprint="fp-s188-enrich",
        title="CPU High",
        severity="P1",
        host="node-s188-01",
        first_fired_at=now,
        last_fired_at=now,
        labels_json={"host": "node-s188-01", "service": "legacy-api"},
    )
    AlertLabel.objects.create(workspace=ws, alert=alert, label_key="host", label_value="node-s188-01")
    AlertLabel.objects.create(workspace=ws, alert=alert, label_key="service", label_value="legacy-api")

    src = EnrichmentSource.objects.create(
        workspace=ws,
        name="Static CMDB",
        source_type=EnrichmentSourceType.STATIC_TABLE,
        match_label_key="host",
        is_active=True,
    )

    events: list[tuple[int, str, dict]] = []
    with patch("apps.alerts.commands.publish_alert_event", side_effect=lambda wid, ev, data: events.append((wid, ev, data))):
        # 1) Static entry sync
        res_entry = client.post(
            f"/api/v1/enrichments/sources/{src.id}/entries/",
            {"lookup_key": "node-s188-01", "extra_labels": {"owner_team": "sre-core"}},
            format="json",
        )
        assert res_entry.status_code == 201
        alert.refresh_from_db()
        assert alert.labels_json["owner_team"] == "sre-core"
        assert AlertLabel.objects.filter(alert=alert, label_key="owner_team", label_value="sre-core").exists()

        # 2) Dynamic TagRule sync
        res_rule = client.post(
            "/api/v1/enrichments/tag-rules/",
            {
                "name": "Tag prod tier",
                "matchers": [{"key": "owner_team", "op": "=", "value": "sre-core"}],
                "add_labels": {"tier": "t1"},
                "remove_keys": [],
                "is_active": True,
            },
            format="json",
        )
        assert res_rule.status_code == 201
        alert.refresh_from_db()
        assert alert.labels_json["tier"] == "t1"
        assert AlertLabel.objects.filter(alert=alert, label_key="tier", label_value="t1").exists()

        # 3) Bind -> Rename -> Unbind via TagDefinitionViewSet
        res_bind = client.post(
            "/api/v1/enrichments/tags/bind-alerts/",
            {"alert_ids": [alert.id], "labels": {"env": "prod"}, "ensure_definition": True},
            format="json",
        )
        assert res_bind.status_code == 200 and res_bind.json()["updated_count"] == 1
        assert AlertActionLog.objects.filter(alert=alert, action_type=AlertActionType.LABEL_ADDED).exists()

        res_rename = client.post(
            "/api/v1/enrichments/tags/rename/",
            {
                "old_key": "service",
                "old_value": "legacy-api",
                "new_key": "service",
                "new_value": "core-api",
                "include_closed": False,
                "update_definition": True,
                "create_mapping_rule": False,
            },
            format="json",
        )
        assert res_rename.status_code == 200 and res_rename.json()["updated_alert_count"] == 1
        alert.refresh_from_db()
        assert alert.labels_json["service"] == "core-api"
        assert AlertActionLog.objects.filter(alert=alert, action_type=AlertActionType.LABEL_UPDATED).exists()

        res_unbind = client.post(
            "/api/v1/enrichments/tags/unbind-alerts/",
            {"label_key": "env", "label_value": "prod", "alert_ids": [alert.id]},
            format="json",
        )
        assert res_unbind.status_code == 200 and res_unbind.json()["updated_count"] == 1
        alert.refresh_from_db()
        assert "env" not in alert.labels_json
        assert not AlertLabel.objects.filter(alert=alert, label_key="env").exists()
        assert AlertActionLog.objects.filter(alert=alert, action_type=AlertActionType.LABEL_REMOVED).exists()


@pytest.mark.django_db
def test_s188_01_statuspage_commands_revision_retract_and_delivery_resolution(db):
    m = _make_identity_matrix(db)
    ws, admin = m["ws_a"], m["ws_admin"]
    client = m["client_for_user"](admin, ws.pk)

    page = StatusPage.objects.create(workspace=ws, name="Core Status", slug="s188-core", title="Core Status")
    comp = StatusComponent.objects.create(workspace=ws, status_page=page, name="API")
    sub = StatusSubscriber.objects.create(
        workspace=ws,
        status_page=page,
        channel_type="webhook",
        target="https://example.invalid/hook",
        is_active=True,
    )

    # Create draft notice via HTTP API (delegates to commands.create_status_notice)
    res_create = client.post(
        "/api/v1/status-pages/notices/",
        {
            "status_page": page.id,
            "title": "Latency spike",
            "status": NoticeStatus.INVESTIGATING,
            "impact": "minor",
            "affected_component_ids": [comp.id],
            "is_published": False,
            "initial_message": "Internal draft note",
        },
        format="json",
    )
    assert res_create.status_code == 201
    notice_id = res_create.json()["id"]
    notice = StatusNotice.objects.get(pk=notice_id)
    assert notice.revision == 1

    # Draft->publish without explicit initial_message / publish_update_id fails cleanly (400)
    res_bad_pub = client.patch(f"/api/v1/status-pages/notices/{notice.id}/", {"is_published": True}, format="json")
    assert res_bad_pub.status_code == 400

    # Publish with explicit initial_message succeeds and bumps revision
    with patch("apps.statuspage.commands.notify_status_subscribers", return_value={"queued": 1, "task_enqueued": True, "enqueue_error": "", "sent": 0, "failed": 0}) as mock_notify:
        res_pub = client.patch(
            f"/api/v1/status-pages/notices/{notice.id}/",
            {"is_published": True, "initial_message": "We are investigating latency.", "expected_revision": 1},
            format="json",
        )
        assert res_pub.status_code == 200
        assert mock_notify.call_count == 1
    notice.refresh_from_db()
    assert notice.revision == 2 and notice.is_published is True

    # Stale expected_revision raises NoticeRevisionConflictError (HTTP 409) without creating update
    with pytest.raises(NoticeRevisionConflictError):
        add_status_notice_update(
            notice,
            requested_status=NoticeStatus.IDENTIFIED,
            message="stale",
            sync_comp=True,
            do_notify=False,
            expected_revision=1,
            actor=admin,
        )
    assert notice.updates.count() == 2

    # Active lease delivery cannot be manually resolved (409); expired/unknown can retry and enqueue post-commit
    notice.publish_version = 1
    notice.min_valid_publish_version = 1
    notice.save(update_fields=["publish_version", "min_valid_publish_version"])
    d_lease = StatusSubscriberDelivery.objects.create(
        workspace=ws,
        status_page=page,
        notice=notice,
        subscriber=sub,
        publish_version=1,
        status=SubscriberDeliveryStatus.SENDING,
        lease_expires_at=timezone.now() + timedelta(minutes=5),
    )
    with pytest.raises(StatusDeliveryResolutionError) as exc_info:
        resolve_status_delivery(notice, delivery_id=d_lease.id, resolution="retry")
    assert exc_info.value.status_code == 409

    d_lease.status = SubscriberDeliveryStatus.UNKNOWN
    d_lease.lease_expires_at = None
    d_lease.save(update_fields=["status", "lease_expires_at"])
    with patch("apps.statuspage.commands.schedule_status_delivery_task", return_value=(True, "")) as mock_sched:
        res_retry = client.post(
            f"/api/v1/status-pages/notices/{notice.id}/resolve-delivery/",
            {"delivery_id": d_lease.id, "action": "retry", "expected_revision": 1},
            format="json",
        )
        assert res_retry.status_code == 200
        assert res_retry.json()["status"] == SubscriberDeliveryStatus.PENDING
        assert res_retry.json()["enqueued"] is True
        mock_sched.assert_called_once_with(notice.id, 1, delivery_id=d_lease.id)


@pytest.mark.django_db
def test_s188_01_workspace_commands_row_lock_settings_and_enforce_hierarchy(db):
    m = _make_identity_matrix(db)
    ws, superuser, ws_admin, outsider = m["ws_a"], m["superuser"], m["ws_admin"], m["auth_no_ws"]

    # 1) Stale ORM instance updating alert_policy must NOT wipe rbac_grants committed in between
    stale_ws_for_policy = Workspace.objects.get(pk=ws.pk)
    role_eng = Role.objects.create(name="S188 Eng", key="s188_eng", status=True)
    update_workspace_rbac_grants(
        ws,
        [{"subject_type": "role", "subject_id": role_eng.id, "role_code": WorkspaceRole.VIEWER}],
        actor=ws_admin,
    )
    update_workspace_alert_policy(
        stale_ws_for_policy,
        {"min_comment_length": 12, "retention": {"enabled": True, "raw_event_days": 30}},
        actor=ws_admin,
    )
    ws.refresh_from_db()
    assert ws.settings["alert_policy"]["min_comment_length"] == 12
    assert len(ws.settings["rbac_grants"]) == 1 and ws.settings["rbac_grants"][0]["subject_id"] == role_eng.id

    # 2) Strict retention validation rejects bool-as-int before entering write
    with pytest.raises(WorkspaceCommandError) as bad_ret:
        update_workspace_alert_policy(ws, {"retention": {"raw_event_days": True}}, actor=ws_admin)
    assert bad_ret.value.status_code == 400

    # 3) Batch import enforces OWNER > ADMIN hierarchy and skips disabled roles
    disabled_role = Role.objects.create(name="S188 Disabled", key="s188_dis", status=False)
    outsider.role.add(disabled_role)
    with pytest.raises(WorkspaceCommandError) as esc:
        batch_import_workspace_members(
            ws,
            dept_ids=[],
            role_ids=[],
            user_ids=[outsider.id],
            role_code=WorkspaceRole.OWNER,
            actor=ws_admin,
        )
    assert esc.value.status_code == 403

    res_imp = batch_import_workspace_members(
        ws,
        dept_ids=[],
        role_ids=[disabled_role.id],
        user_ids=[],
        role_code=WorkspaceRole.MEMBER,
        actor=ws_admin,
    )
    assert res_imp == {"added": 0, "skipped": 0, "total_matched": 0}
    assert not WorkspaceMember.objects.filter(workspace=ws, user=outsider).exists()

    # 4) Org subject member writes strictly require platform superuser
    dept = Dept.objects.create(name="S188 Dept", key="s188_dept", status=True)
    with pytest.raises(WorkspaceCommandError) as non_su:
        add_org_subject_members(subject_type="dept", subject_id=dept.id, raw_user_ids=[outsider.id], actor=ws_admin)
    assert non_su.value.status_code == 403

    added = add_org_subject_members(
        subject_type="dept", subject_id=dept.id, raw_user_ids=[outsider.id], actor=superuser
    )
    assert added["updated_count"] == 1
    outsider.refresh_from_db()
    assert outsider.dept_id == dept.id

    removed = remove_org_subject_member(
        subject_type="dept", subject_id=dept.id, user_id=outsider.id, actor=superuser
    )
    assert removed["removed"] is True
    outsider.refresh_from_db()
    assert outsider.dept_id is None


@pytest.mark.django_db
def test_s188_01_c1_tag_rename_mapping_rule_enforces_admin_and_configurable_policy(db):
    m = _make_identity_matrix(db)
    ws, admin, member = m["ws_a"], m["ws_admin"], m["ws_member"]
    admin_client = m["client_for_user"](admin, ws.pk)
    member_client = m["client_for_user"](member, ws.pk)
    now = timezone.now()

    integ = Integration.objects.create(workspace=ws, name="S188-C1 Prom", adapter_type="prometheus")
    alert = Alert.objects.create(
        workspace=ws,
        integration=integ,
        fingerprint="fp-s188-c1",
        title="Stage latency",
        severity="P2",
        first_fired_at=now,
        last_fired_at=now,
        labels_json={"env": "staging"},
    )
    AlertLabel.objects.create(workspace=ws, alert=alert, label_key="env", label_value="staging")

    # 1) MEMBER cannot create mapping rule via rename (matches direct POST /tag-rules/ -> 403), zero side effects
    res_direct = member_client.post(
        "/api/v1/enrichments/tag-rules/",
        {
            "name": "Direct rule",
            "matchers": [{"key": "env", "op": "=", "value": "staging"}],
            "add_labels": {"env": "stage"},
        },
        format="json",
    )
    assert res_direct.status_code == 403

    res_combo_denied = member_client.post(
        "/api/v1/enrichments/tags/rename/",
        {
            "old_key": "env",
            "old_value": "staging",
            "new_key": "env",
            "new_value": "stage",
            "create_mapping_rule": True,
        },
        format="json",
    )
    assert res_combo_denied.status_code == 403
    alert.refresh_from_db()
    assert alert.labels_json["env"] == "staging"
    assert TagRule.objects.filter(workspace=ws).count() == 0

    # 2) MEMBER retains standalone rename capability when create_mapping_rule=False
    res_solo = member_client.post(
        "/api/v1/enrichments/tags/rename/",
        {
            "old_key": "env",
            "old_value": "staging",
            "new_key": "env",
            "new_value": "preprod",
            "create_mapping_rule": False,
        },
        format="json",
    )
    assert res_solo.status_code == 200
    alert.refresh_from_db()
    assert alert.labels_json["env"] == "preprod"
    assert TagRule.objects.filter(workspace=ws).count() == 0

    # 3) ADMIN can create mapping rule with explicit user-configured strategy fields
    res_admin = admin_client.post(
        "/api/v1/enrichments/tags/rename/",
        {
            "old_key": "env",
            "old_value": "preprod",
            "new_key": "env",
            "new_value": "stage",
            "create_mapping_rule": True,
            "mapping_rule_name": "Normalize preprod",
            "mapping_rule_priority": 12,
            "mapping_rule_overwrite": False,
            "mapping_rule_is_active": False,
            "mapping_rule_stop_on_match": True,
        },
        format="json",
    )
    assert res_admin.status_code == 200
    rule_id = res_admin.json()["mapping_rule_id"]
    rule = TagRule.objects.get(pk=rule_id, workspace=ws)
    assert rule.name == "Normalize preprod"
    assert rule.priority == 12
    assert rule.overwrite is False
    assert rule.is_active is False
    assert rule.stop_on_match is True


@pytest.mark.django_db
def test_s188_01_c2_status_notice_delete_rechecks_committed_publication(db):
    from apps.statuspage.commands import delete_status_notice, update_status_notice
    from apps.statuspage.models import ComponentStatus

    m = _make_identity_matrix(db)
    ws, admin = m["ws_a"], m["ws_admin"]
    page = StatusPage.objects.create(workspace=ws, name="Delete Recheck", slug="s188-del-recheck", title="Delete Recheck")
    comp = StatusComponent.objects.create(workspace=ws, status_page=page, name="Payments")
    notice = StatusNotice.objects.create(
        workspace=ws,
        status_page=page,
        title="Draft outage",
        status=NoticeStatus.INVESTIGATING,
        impact="major",
        is_published=False,
        created_by=admin,
    )
    notice.affected_components.set([comp])

    # Keep a stale draft ORM instance before publishing via another operation
    stale_draft = StatusNotice.objects.get(pk=notice.pk)
    assert stale_draft.is_published is False

    update_status_notice(
        StatusNotice.objects.get(pk=notice.pk),
        validated_data={"is_published": True},
        init_msg="Published outage notice",
        sync_comp=True,
        do_notify=False,
        actor=admin,
    )
    comp.refresh_from_db()
    assert comp.status == ComponentStatus.PARTIAL_OUTAGE

    # Deleting with the stale draft instance MUST re-read committed state under lock & restore component
    delete_status_notice(stale_draft)
    comp.refresh_from_db()
    assert StatusNotice.objects.filter(pk=notice.pk).count() == 0
    assert comp.status == ComponentStatus.OPERATIONAL
