"""Tests for Sprint 5 Module 1: DropRule (pre-persistence noise exclusion) & NotificationTemplate Center + Live Preview."""
from unittest.mock import MagicMock, patch

import pytest
from django.utils import timezone

from apps.alerts.models import Alert, DropRule, RawEvent
from apps.incidents.models import Incident, RoutingRule
from apps.integrations.models import AdapterType, Integration
from apps.notifications.crypto_config import encrypt_channel_config
from apps.notifications.models import (
    NotificationChannel,
    NotificationChannelType,
    NotificationLog,
    NotificationLogStatus,
    NotificationTemplate,
)
from apps.pipeline.tasks import process_raw_event


def _mock_http_ok():
    resp = MagicMock()
    resp.status_code = 200
    resp.content = b'{"errcode": 0}'
    resp.text = '{"errcode": 0}'
    resp.json.return_value = {"errcode": 0}
    return resp


@pytest.mark.django_db(transaction=True)
def test_drop_rule_crud_dry_run_and_pipeline_discard(workspace_a, alice, client_for):
    client = client_for(alice, workspace_a.id)
    integration = Integration.objects.create(
        workspace=workspace_a,
        name="Prom Test",
        adapter_type=AdapterType.PROMETHEUS,
    )
    RoutingRule.objects.create(
        workspace=workspace_a,
        name="Default Rule",
        priority=100,
        is_default=True,
        matchers=[],
        group_by_keys=["service"],
        group_wait_seconds=0,
        target_type="users",
        target_user_ids=[alice.id],
    )

    # 1. Create DropRule discarding env=test noise
    create_resp = client.post(
        "/api/v1/drop-rules/",
        {
            "name": "丢弃测试环境噪音",
            "description": "test 环境探针无需建告警",
            "priority": 10,
            "matchers": [{"key": "env", "op": "=", "value": "test"}],
        },
        format="json",
    )
    assert create_resp.status_code == 201
    rule_id = create_resp.data["id"]

    payload = {
        "status": "firing",
        "alerts": [
            {
                "status": "firing",
                "labels": {
                    "alertname": "SyntheticProbe",
                    "severity": "warning",
                    "env": "test",
                    "service": "demo",
                    "instance": "test-01",
                },
                "annotations": {"summary": "Synthetic test alert"},
            }
        ],
    }

    # 2. Dry-Run Debugger reports drop_match and skips routing_preview
    dry_resp = client.post(
        f"/api/v1/integrations/{integration.id}/dry-run/",
        {"payload": payload},
        format="json",
    )
    assert dry_resp.status_code == 200
    ev0 = dry_resp.data["events"][0]
    assert ev0["drop_match"]["rule_id"] == rule_id
    assert ev0["routing_preview"] is None

    # 3. Actual ingestion pipeline discards event -> 0 Alert, 0 Incident, dropped_count incremented
    raw = RawEvent.objects.create(workspace=workspace_a, integration=integration, payload=payload)
    res = process_raw_event(raw.id)
    assert res["dropped_count"] == 1
    assert Alert.objects.filter(workspace=workspace_a).count() == 0
    assert Incident.objects.filter(workspace=workspace_a).count() == 0

    rule = DropRule.objects.get(pk=rule_id)
    assert rule.dropped_count == 1
    assert rule.last_dropped_at is not None


@pytest.mark.django_db
@patch("apps.notifications.notifiers.providers.requests.post")
def test_notification_template_center_preview_and_channel_binding(mock_post, workspace_a, alice, client_for):
    mock_post.return_value = _mock_http_ok()
    client = client_for(alice, workspace_a.id)

    # 1. Invalid Jinja2 syntax rejected cleanly
    bad_resp = client.post(
        "/api/v1/notifications/templates/",
        {"name": "Bad Tpl", "content": "{{ incident.title"},
        format="json",
    )
    assert bad_resp.status_code == 400

    # 2. Create reusable NotificationTemplate
    tpl_resp = client.post(
        "/api/v1/notifications/templates/",
        {
            "name": "P0 极简战报模板",
            "description": "群聊极简格式",
            "event_type": "all",
            "channel_type": "all",
            "content": "【战报 {{ incident.severity }}】{{ incident.title }} | 单号={{ incident.incident_no }} | 负责人={{ assignee_name }}",
        },
        format="json",
    )
    assert tpl_resp.status_code == 201
    tpl_id = tpl_resp.data["id"]

    # 3. Online live preview with sample data AND real Incident
    sample_prev = client.post(
        "/api/v1/notifications/templates/preview/",
        {"content": "【战报 {{ incident.severity }}】{{ incident.title }}", "event_type": "incident.triggered"},
        format="json",
    )
    assert sample_prev.status_code == 200
    assert sample_prev.data["ok"] is True
    assert "【战报 P0】" in sample_prev.data["rendered"]

    inc = Incident.objects.create(
        workspace=workspace_a,
        incident_no="INC-20261130-8888",
        group_key="grp-tpl",
        title="Payment Gateway Timeout",
        severity="P0",
        assignee=alice,
        alert_count=2,
        triggered_at=timezone.now(),
    )
    real_prev = client.post(
        "/api/v1/notifications/templates/preview/",
        {
            "content": tpl_resp.data["content"],
            "event_type": "incident.triggered",
            "incident_id": inc.id,
        },
        format="json",
    )
    assert real_prev.status_code == 200
    assert real_prev.data["ok"] is True
    assert "INC-20261130-8888" in real_prev.data["rendered"]
    assert "Payment Gateway Timeout" in real_prev.data["rendered"]

    # 4. Bind template to NotificationChannel and verify test send renders with bound template
    ch_resp = client.post(
        "/api/v1/notifications/channels/",
        {
            "name": "企微测试群",
            "channel_type": NotificationChannelType.WECOM_BOT,
            "template": tpl_id,
            "config": {"webhook_url": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=tpltest"},
        },
        format="json",
    )
    assert ch_resp.status_code == 201
    assert ch_resp.data["template"] == tpl_id
    assert ch_resp.data["template_name"] == "P0 极简战报模板"

    test_resp = client.post(f"/api/v1/notifications/channels/{ch_resp.data['id']}/test/")
    assert test_resp.status_code == 200
    assert test_resp.data["status"] == NotificationLogStatus.SUCCESS
    sent_payload = test_resp.data["payload"]
    assert "【战报 P2】" in sent_payload["markdown"]["content"]
    assert "INC-TEST-0001" in sent_payload["markdown"]["content"]
