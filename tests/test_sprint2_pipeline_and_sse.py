import asyncio
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
import requests
from django.utils import timezone
from rest_framework.test import APIClient

from apps.alerts.broadcaster import publish_alert_event, subscribe_workspace_events
from apps.alerts.models import (
    Alert,
    AlertActionLog,
    AlertHandlingStatus,
    AlertLabel,
    AlertStatus,
    SilenceMode,
    SilenceRule,
)
from apps.enrichments.engine import run_enrichment
from apps.enrichments.models import EnrichmentSource, EnrichmentSourceType, TagRule
from apps.integrations.adapters import get_adapter
from apps.integrations.models import AdapterType, AuthMode, Integration
from apps.pipeline.tasks import auto_resolve_stale_alerts


@pytest.mark.django_db(transaction=True)
class TestSprint2PipelineAndConsole:
    def _create_webhook_integration(self, client_for, user, workspace, **kwargs):
        payload = {
            "name": "Sprint2 Webhook",
            "adapter_type": "webhook",
            "auth_mode": AuthMode.NONE,
            "rate_limit_rpm": 0,
        }
        payload.update(kwargs)
        resp = client_for(user, workspace.id).post("/api/v1/integrations/", payload, format="json")
        assert resp.status_code == 201, resp.data
        return resp.data

    def test_static_enrichment_csv_tag_rules_and_dry_run_preview(self, client_for, alice, workspace_a):
        c = client_for(alice, workspace_a.id)
        integration = self._create_webhook_integration(client_for, alice, workspace_a)

        # 1. Create static enrichment source + bulk CSV import
        src_resp = c.post(
            "/api/v1/enrichments/sources/",
            {
                "name": "Core CMDB Table",
                "source_type": EnrichmentSourceType.STATIC_TABLE,
                "match_label_key": "host",
                "priority": 10,
            },
            format="json",
        )
        assert src_resp.status_code == 201
        src_id = src_resp.data["id"]

        csv_resp = c.post(
            f"/api/v1/enrichments/sources/{src_id}/import-csv/",
            {
                "csv_text": "lookup_key,app,owner,env\n10.182.10.5,posp-gateway,zhangsan,prod\n10.182.10.6,clearing,lisi,prod"
            },
            format="json",
        )
        assert csv_resp.status_code == 200
        assert csv_resp.data["created"] == 2

        # 2. Create two TagRules with stop_on_match
        r1 = c.post(
            "/api/v1/enrichments/tag-rules/",
            {
                "name": "Tag POSP Payment",
                "priority": 10,
                "matchers": [
                    {"key": "app", "op": "=", "value": "posp-gateway"},
                    {"key": "title", "op": "=~", "value": r"timeout|5xx"},
                ],
                "add_labels": {"tier": "core", "biz_line": "payment"},
                "stop_on_match": True,
            },
            format="json",
        )
        assert r1.status_code == 201

        r2 = c.post(
            "/api/v1/enrichments/tag-rules/",
            {
                "name": "Should Be Skipped By stop_on_match",
                "priority": 20,
                "matchers": [{"key": "env", "op": "=", "value": "prod"}],
                "add_labels": {"should_not_exist": "yes"},
            },
            format="json",
        )
        assert r2.status_code == 201

        # 3. Create eternal silence rule for dry-run prediction check
        s_resp = c.post(
            "/api/v1/silences/",
            {
                "name": "Silence Payment Maintenance",
                "mode": SilenceMode.ETERNAL,
                "matchers": [{"key": "biz_line", "op": "=", "value": "payment"}],
                "reason": "演练静默测试",
                "apply_existing": False,
            },
            format="json",
        )
        assert s_resp.status_code == 201

        # 4. Dry-run previews enrichment + tag rules + silence prediction with ZERO DB Alert writes
        sample = get_adapter("webhook").sample_payload()
        dry = c.post(
            f"/api/v1/integrations/{integration['id']}/dry-run/",
            {"payload": sample},
            format="json",
        )
        assert dry.status_code == 200
        ev = dry.data["events"][0]
        assert ev["enrichment"]["added_labels"]["app"] == "posp-gateway"
        assert ev["enrichment"]["added_labels"]["owner"] == "zhangsan"
        assert ev["labels"]["tier"] == "core"
        assert ev["labels"]["biz_line"] == "payment"
        assert "should_not_exist" not in ev["labels"]
        assert ev["silence_match"]["name"] == "Silence Payment Maintenance"
        assert Alert.objects.count() == 0

    def test_http_cmdb_enrichment_caching_and_circuit_breaker_degradation(self, workspace_a):
        source = EnrichmentSource.objects.create(
            workspace=workspace_a,
            name="External CMDB",
            source_type=EnrichmentSourceType.HTTP_API,
            match_label_key="host",
            config={
                "url_template": "https://cmdb.example.local/api/hosts/{key}",
                "timeout_connect": 1,
                "timeout_read": 2,
                "cache_ttl": 300,
                "response_mappings": {"app": "data.app", "owner": "data.owner"},
            },
        )
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"data": {"app": "ledger", "owner": "wangwu"}}

        with patch("apps.enrichments.engine.requests.request", return_value=mock_resp) as mocked:
            ev1 = {"host": "10.0.0.1", "labels": {"host": "10.0.0.1"}}
            res1 = run_enrichment(workspace_a.id, ev1)
            assert res1["added_labels"] == {"app": "ledger", "owner": "wangwu"}
            assert mocked.call_count == 1

            # Second call hits cache -> no second HTTP request
            ev2 = {"host": "10.0.0.1", "labels": {"host": "10.0.0.1"}}
            res2 = run_enrichment(workspace_a.id, ev2)
            assert res2["added_labels"] == {"app": "ledger", "owner": "wangwu"}
            assert res2["traces"][0]["status"] == "cache_hit"
            assert mocked.call_count == 1

        # Timeout degradation + circuit breaker opens after 5 consecutive failures
        with patch(
            "apps.enrichments.engine.requests.request",
            side_effect=requests.Timeout("CMDB timed out"),
        ) as mocked_fail:
            for idx in range(6):
                ev_fail = {"host": f"10.0.1.{idx}", "labels": {"host": f"10.0.1.{idx}"}}
                res = run_enrichment(workspace_a.id, ev_fail)
                assert res["added_labels"] == {}
            # 6th call should short-circuit without calling requests.request
            assert mocked_fail.call_count == 5
            assert res["traces"][0]["status"] == "circuit_open"

    def test_cron_silence_window_evaluation(self, workspace_a):
        rule = SilenceRule.objects.create(
            workspace=workspace_a,
            name="Nightly Backup Window",
            mode=SilenceMode.CRON,
            cron_expr="0 2 * * *",
            cron_duration_minutes=60,
            matchers=[{"key": "env", "op": "=", "value": "prod"}],
            reason="每日凌晨2点备份静默1小时",
        )
        tz = timezone.get_current_timezone()
        inside = timezone.make_aware(datetime(2026, 11, 26, 2, 30, 0), tz)
        outside = timezone.make_aware(datetime(2026, 11, 26, 3, 15, 0), tz)
        assert rule.is_effective_at(inside) is True
        assert rule.is_effective_at(outside) is False

    def test_dedup_label_index_manual_handling_and_batch_close(
        self, client_for, alice, make_user, workspace_a
    ):
        from apps.workspace.models import WorkspaceMember, WorkspaceRole

        c = client_for(alice, workspace_a.id)
        member = make_user("duty_member_s2")
        WorkspaceMember.objects.create(workspace=workspace_a, user=member, role_code=WorkspaceRole.MEMBER)
        member_c = client_for(member, workspace_a.id)
        integration = self._create_webhook_integration(client_for, alice, workspace_a)
        ingest_url = f"/api/v1/ingest/{integration['integration_key']}/"
        anon = APIClient()

        sample = get_adapter("webhook").sample_payload()
        # Ingest same alert twice -> deduplicated into 1 Alert with trigger_count == 2
        assert anon.post(ingest_url, sample, format="json").status_code == 202
        assert anon.post(ingest_url, sample, format="json").status_code == 202

        assert Alert.objects.filter(workspace=workspace_a).count() == 1
        alert = Alert.objects.get(workspace=workspace_a)
        assert alert.trigger_count == 2
        assert alert.status == AlertStatus.FIRING
        assert alert.handling_status == AlertHandlingStatus.UNHANDLED
        assert alert.raw_events.count() == 2
        assert AlertLabel.objects.filter(alert=alert, label_key="env", label_value="prod").exists()

        # Multi-label filtering & facets
        list_resp = c.get("/api/v1/alerts/?label=env:prod&label=component:gateway")
        assert list_resp.status_code == 200
        assert list_resp.data["count"] == 1

        miss_resp = c.get("/api/v1/alerts/?label=env:staging")
        assert miss_resp.data["count"] == 0

        facets_resp = c.get("/api/v1/alerts/label-facets/")
        assert facets_resp.status_code == 200
        assert facets_resp.data["summary"]["total"] == 1
        assert any(f["label"] == "env:prod" for f in facets_resp.data["facets"])

        # Add manual label
        lbl_resp = c.post(f"/api/v1/alerts/{alert.id}/labels/", {"labels": {"owner": "alice"}}, format="json")
        assert lbl_resp.status_code == 200
        assert AlertLabel.objects.filter(alert=alert, label_key="owner", label_value="alice").exists()

        # Manual handling: member requires comment under default policy; owner can proceed with comment
        bad_proc = member_c.post(
            f"/api/v1/alerts/{alert.id}/handle/", {"action": "process", "comment": ""}, format="json"
        )
        assert bad_proc.status_code == 400

        proc = c.post(
            f"/api/v1/alerts/{alert.id}/handle/",
            {"action": "process", "comment": "正在扩容 upstream"},
            format="json",
        )
        assert proc.status_code == 200
        assert proc.data["handling_status"] == AlertHandlingStatus.PROCESSING

        # Source reports resolved -> status becomes resolved while handling_status stays processing!
        resolved_sample = dict(sample, status="resolved")
        assert anon.post(ingest_url, resolved_sample, format="json").status_code == 202
        alert.refresh_from_db()
        assert alert.status == AlertStatus.RESOLVED
        assert alert.handling_status == AlertHandlingStatus.PROCESSING

        # Manual close
        closed = c.post(
            f"/api/v1/alerts/{alert.id}/handle/",
            {"action": "close", "comment": "已确认恢复闭环"},
            format="json",
        )
        assert closed.status_code == 200
        assert closed.data["handling_status"] == AlertHandlingStatus.CLOSED

        # Check action logs
        logs_resp = c.get(f"/api/v1/alerts/{alert.id}/action-logs/")
        assert logs_resp.status_code == 200
        assert logs_resp.data["count"] >= 4

        # Firing again after manual close creates a brand new unhandled Alert
        assert anon.post(ingest_url, sample, format="json").status_code == 202
        assert Alert.objects.filter(workspace=workspace_a).count() == 2

        # Batch close requires filter
        assert c.post("/api/v1/alerts/batch-close/", {}, format="json").status_code == 400
        bc = c.post(
            "/api/v1/alerts/batch-close/",
            {"host": "10.182.10.5", "comment": "批量确认关闭"},
            format="json",
        )
        assert bc.status_code == 200
        assert bc.data["closed_count"] == 1

    def test_auto_resolve_stale_alerts_task(self, client_for, alice, workspace_a):
        integration = self._create_webhook_integration(
            client_for, alice, workspace_a, auto_resolve_minutes=15
        )
        ingest_url = f"/api/v1/ingest/{integration['integration_key']}/"
        APIClient().post(ingest_url, get_adapter("webhook").sample_payload(), format="json")

        alert = Alert.objects.get(workspace=workspace_a)
        Alert.objects.filter(pk=alert.pk).update(last_fired_at=timezone.now() - timedelta(minutes=30))

        res = auto_resolve_stale_alerts()
        assert res["auto_resolved"] == 1
        alert.refresh_from_db()
        assert alert.status == AlertStatus.RESOLVED

    def test_sse_stream_auth_and_realtime_event_delivery(self, alice, bob, workspace_a):
        from rest_framework_simplejwt.tokens import RefreshToken

        # 1. Unauthenticated rejected with 401
        anon = APIClient()
        assert anon.get(f"/api/v1/alerts/stream/?workspace_id={workspace_a.id}").status_code == 401

        # 2. Non-member rejected with 403
        bob_token = str(RefreshToken.for_user(bob).access_token)
        assert (
            anon.get(
                f"/api/v1/alerts/stream/?workspace_id={workspace_a.id}",
                HTTP_AUTHORIZATION=f"JWT {bob_token}",
            ).status_code
            == 403
        )

        # 3. Real-time async pub/sub delivery via subscribe_workspace_events
        async def _verify_stream():
            gen = subscribe_workspace_events(workspace_a.id, heartbeat_seconds=2)
            first_frame = await anext(gen)
            assert "event: connected" in first_frame

            publish_alert_event(workspace_a.id, "alert.created", {"alert": {"id": 999, "title": "SSE Ping"}})
            second_frame = await asyncio.wait_for(anext(gen), timeout=2.0)
            assert "event: alert.created" in second_frame
            assert "SSE Ping" in second_frame
            await gen.aclose()

        asyncio.run(_verify_stream())

    def test_alert_filter_by_source_and_time_range(self, client_for, alice, workspace_a):
        c = client_for(alice, workspace_a.id)
        now = timezone.now()

        integ_prom = Integration.objects.create(
            workspace=workspace_a,
            name="Prod Prometheus",
            adapter_type=AdapterType.PROMETHEUS,
            auth_mode=AuthMode.NONE,
        )
        integ_zbx = Integration.objects.create(
            workspace=workspace_a,
            name="Core Zabbix",
            adapter_type=AdapterType.ZABBIX,
            auth_mode=AuthMode.NONE,
        )

        a1 = Alert.objects.create(
            workspace=workspace_a,
            integration=integ_prom,
            fingerprint="fp-src-1",
            title="Prom Recent CPU High",
            severity="P1",
            first_fired_at=now - timedelta(hours=4),
            last_fired_at=now - timedelta(minutes=10),
        )
        a2 = Alert.objects.create(
            workspace=workspace_a,
            integration=integ_zbx,
            fingerprint="fp-src-2",
            title="Zabbix Old Disk Full",
            severity="P2",
            first_fired_at=now - timedelta(hours=30),
            last_fired_at=now - timedelta(hours=25),
        )

        # 1. Filter by integration ID
        r_src = c.get(f"/api/v1/alerts/?integration={integ_prom.id}")
        assert r_src.status_code == 200
        assert [row["id"] for row in r_src.data["results"]] == [a1.id]

        # 2. Filter by adapter_type
        r_adp = c.get("/api/v1/alerts/?adapter_type=zabbix")
        assert r_adp.status_code == 200
        assert [row["id"] for row in r_adp.data["results"]] == [a2.id]

        # 3. Filter by last_fired_at (default) within last 1 hour -> only a1
        t_start = (now - timedelta(hours=1)).isoformat()
        t_end = now.isoformat()
        r_last = c.get("/api/v1/alerts/", {"starts_from": t_start, "ends_at": t_end})
        assert r_last.status_code == 200
        assert [row["id"] for row in r_last.data["results"]] == [a1.id]

        # 4. Filter by first_fired_at within last 1 hour -> neither (a1 first_fired_at was 4h ago)
        r_first = c.get(
            "/api/v1/alerts/",
            {"starts_from": t_start, "ends_at": t_end, "time_field": "first_fired_at"},
        )
        assert r_first.status_code == 200
        assert r_first.data["count"] == 0

        # 5. label-facets summary syncs with source filter
        r_facets = c.get(f"/api/v1/alerts/label-facets/?integration={integ_zbx.id}")
        assert r_facets.status_code == 200
        assert r_facets.data["summary"]["total"] == 1

        # 6. batch-close scoped by integration_ids only closes matching source
        r_bc = c.post(
            "/api/v1/alerts/batch-close/",
            {"integration_ids": [integ_zbx.id], "comment": "关闭 Zabbix 历史告警"},
            format="json",
        )
        assert r_bc.status_code == 200
        assert r_bc.data["closed_count"] == 1
        assert r_bc.data["alert_ids"] == [a2.id]
        a1.refresh_from_db()
        assert a1.handling_status != AlertHandlingStatus.CLOSED
