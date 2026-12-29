"""Tests for Sprint 5 Module 1.5: Tag Asset Management, Manual Alert Binding, Batch Rename & Auto-Mapping."""
import pytest
from django.utils import timezone

from apps.alerts.models import Alert, AlertActionLog, AlertActionType, AlertLabel
from apps.alerts.views import sync_alert_labels
from apps.enrichments.engine import run_tag_rules
from apps.enrichments.models import TagDefinition, TagRule
from apps.integrations.models import AdapterType, Integration


def _make_alert(workspace, integration, title: str, labels: dict[str, str], fp: str) -> Alert:
    now = timezone.now()
    alert = Alert.objects.create(
        workspace=workspace,
        integration=integration,
        fingerprint=fp,
        title=title,
        severity="P1",
        host="node-01",
        status="firing",
        handling_status="unhandled",
        labels_json=dict(labels),
        first_fired_at=now,
        last_fired_at=now,
    )
    sync_alert_labels(alert, labels)
    return alert


@pytest.mark.django_db(transaction=True)
def test_tag_catalog_bind_unbind_and_single_alert_delete(workspace_a, alice, client_for):
    client = client_for(alice, workspace_a.id)
    integ = Integration.objects.create(
        workspace=workspace_a,
        name="Prom Tag Test",
        adapter_type=AdapterType.PROMETHEUS,
    )
    a1 = _make_alert(workspace_a, integ, "High CPU", {"env": "prod", "region": "cn-hz"}, "fp-tag-1")
    a2 = _make_alert(workspace_a, integ, "Disk Full", {"region": "cn-hz"}, "fp-tag-2")

    # 1. Create a managed TagDefinition with custom color & category
    create_resp = client.post(
        "/api/v1/enrichments/tags/",
        {
            "label_key": "env",
            "label_value": "prod",
            "display_name": "生产环境",
            "color": "#EF4444",
            "category": "环境",
            "description": "线上核心生产集群",
        },
        format="json",
    )
    assert create_resp.status_code == 201
    tag_id = create_resp.data["id"]

    # 2. Merged catalog includes both managed (env:prod) and discovered (region:cn-hz)
    cat_resp = client.get("/api/v1/enrichments/tags/catalog/")
    assert cat_resp.status_code == 200
    assert cat_resp.data["summary"]["managed"] == 1
    assert cat_resp.data["summary"]["discovered"] == 1
    by_label = {item["label"]: item for item in cat_resp.data["results"]}
    assert by_label["env:prod"]["managed"] is True
    assert by_label["env:prod"]["color"] == "#EF4444"
    assert by_label["env:prod"]["active_alert_count"] == 1
    assert by_label["region:cn-hz"]["managed"] is False
    assert by_label["region:cn-hz"]["active_alert_count"] == 2

    # 2b. Verify server-side pagination on catalog
    paged_resp = client.get("/api/v1/enrichments/tags/catalog/?page=1&page_size=1")
    assert paged_resp.status_code == 200
    assert paged_resp.data["count"] == 2
    assert len(paged_resp.data["results"]) == 1

    # 3. Alert label-facets returns enriched color & managed flag
    facets_resp = client.get("/api/v1/alerts/label-facets/")
    assert facets_resp.status_code == 200
    f_by_label = {f["label"]: f for f in facets_resp.data["facets"]}
    assert f_by_label["env:prod"]["color"] == "#EF4444"
    assert f_by_label["env:prod"]["managed"] is True
    assert f_by_label["env:prod"]["display_name"] == "生产环境"

    # 4. Manually bind env:prod to alert a2
    bind_resp = client.post(
        "/api/v1/enrichments/tags/bind-alerts/",
        {"alert_ids": [a2.id], "labels": {"env": "prod"}},
        format="json",
    )
    assert bind_resp.status_code == 200
    assert bind_resp.data["updated_count"] == 1
    a2.refresh_from_db()
    assert a2.labels_json["env"] == "prod"
    assert AlertLabel.objects.filter(alert=a2, label_key="env", label_value="prod").exists()

    # 5. Unbind env:prod from alert a2
    unbind_resp = client.post(
        "/api/v1/enrichments/tags/unbind-alerts/",
        {"label_key": "env", "label_value": "prod", "alert_ids": [a2.id]},
        format="json",
    )
    assert unbind_resp.status_code == 200
    assert unbind_resp.data["updated_count"] == 1
    a2.refresh_from_db()
    assert "env" not in a2.labels_json
    assert AlertActionLog.objects.filter(alert=a2, action_type=AlertActionType.LABEL_REMOVED).exists()

    # 6. Single-alert DELETE /api/v1/alerts/{id}/labels/
    del_single = client.delete(
        f"/api/v1/alerts/{a1.id}/labels/",
        {"keys": ["region"]},
        format="json",
    )
    assert del_single.status_code == 200
    a1.refresh_from_db()
    assert "region" not in a1.labels_json
    assert not AlertLabel.objects.filter(alert=a1, label_key="region").exists()

    # 7. Delete TagDefinition with purge_alerts=true removes tag from a1 as well
    del_tag = client.delete(f"/api/v1/enrichments/tags/{tag_id}/?purge_alerts=true")
    assert del_tag.status_code == 200
    assert del_tag.data["purged_alert_count"] == 1
    a1.refresh_from_db()
    assert "env" not in a1.labels_json
    assert not TagDefinition.objects.filter(pk=tag_id).exists()


@pytest.mark.django_db(transaction=True)
def test_tag_batch_rename_and_auto_mapping_rule(workspace_a, alice, client_for):
    client = client_for(alice, workspace_a.id)
    integ = Integration.objects.create(
        workspace=workspace_a,
        name="Prom Rename Test",
        adapter_type=AdapterType.PROMETHEUS,
    )
    a1 = _make_alert(workspace_a, integ, "Payment Timeout", {"env_old": "production", "app": "pay"}, "fp-rn-1")
    a2 = _make_alert(workspace_a, integ, "Order Timeout", {"env_old": "production", "app": "ord"}, "fp-rn-2")

    # Rename env_old:production -> env:prod and auto-create mapping TagRule
    resp = client.post(
        "/api/v1/enrichments/tags/rename/",
        {
            "old_key": "env_old",
            "old_value": "production",
            "new_key": "env",
            "new_value": "prod",
            "update_definition": True,
            "create_mapping_rule": True,
        },
        format="json",
    )
    assert resp.status_code == 200
    assert resp.data["updated_alert_count"] == 2
    assert resp.data["mapping_rule_id"] is not None
    assert resp.data["definition_id"] is not None

    for alert in (a1, a2):
        alert.refresh_from_db()
        assert "env_old" not in alert.labels_json
        assert alert.labels_json["env"] == "prod"
        assert AlertLabel.objects.filter(alert=alert, label_key="env", label_value="prod").exists()
        assert not AlertLabel.objects.filter(alert=alert, label_key="env_old").exists()

    # Verify the generated TagRule normalizes future incoming events (removes env_old and sets env=prod)
    rule = TagRule.objects.get(pk=resp.data["mapping_rule_id"])
    assert rule.remove_keys == ["env_old"]
    assert rule.add_labels == {"env": "prod"}

    incoming_event = {
        "title": "New Alert",
        "severity": "P1",
        "host": "pay-02",
        "labels": {"env_old": "production", "app": "pay"},
    }
    trace = run_tag_rules(workspace_a.id, incoming_event)
    assert incoming_event["labels"]["env"] == "prod"
    assert "env_old" not in incoming_event["labels"]
    assert "env_old" in trace["removed_keys"]
