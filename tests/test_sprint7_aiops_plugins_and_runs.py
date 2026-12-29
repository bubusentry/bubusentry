"""Sprint 7 tests: Pluggable Multi-Model AI Ops, 5-Layer Context, Redaction, Failover, Runbooks & Auto-Triage."""
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.utils import timezone

from apps.aiops.engine import maybe_trigger_auto_diagnosis_for_alert
from apps.aiops.models import (
    AiDiagnosisRun,
    AiProvider,
    AiRunStatus,
    AiScenario,
    AiTargetType,
    AiTriggerMode,
    Runbook,
    WorkspaceAiSettings,
)
from apps.alerts.models import Alert, AlertActionLog, RawEvent
from apps.incidents.models import ChangeEvent, ChangeEventStatus, ChangeEventType, IncidentTimeline
from apps.incidents.service import create_manual_incident
from apps.integrations.models import AdapterType, AuthMode, Integration
from apps.workspace.models import WorkspaceMember, WorkspaceRole


@pytest.mark.django_db
class TestSprint7AiOpsPluginsAndRuns:
    def test_catalog_multi_provider_crud_encryption_and_permissions(
        self, client_for, alice, bob, workspace_a
    ):
        WorkspaceMember.objects.create(
            workspace=workspace_a, user=bob, role_code=WorkspaceRole.MEMBER
        )
        admin_c = client_for(alice, workspace_a.id)
        member_c = client_for(bob, workspace_a.id)

        # 1. Catalog exposes all 4 built-in plugins
        r_cat = admin_c.get("/api/v1/aiops/catalog/")
        assert r_cat.status_code == 200
        ptypes = {p["plugin_type"] for p in r_cat.data["plugins"]}
        assert {"openai_compatible", "anthropic", "dify_workflow", "custom_http_agent"}.issubset(ptypes)

        # 2. Admin creates multiple providers (OpenAI-compatible + Dify + Anthropic)
        r_p1 = admin_c.post(
            "/api/v1/aiops/providers/",
            {
                "name": "DeepSeek 生产模型",
                "plugin_type": "openai_compatible",
                "config": {
                    "base_url": "https://api.deepseek.com/v1",
                    "model": "deepseek-chat",
                    "api_key": "sk-deepseek-secret-8888",
                },
                "enable_redaction": True,
                "is_default": True,
            },
            format="json",
        )
        assert r_p1.status_code == 201, r_p1.data
        assert "****" in r_p1.data["config"]["api_key"]
        assert "deepseek-secret" not in r_p1.data["config"]["api_key"]
        p1_id = r_p1.data["id"]

        # Encrypted at rest in DB
        p1_db = AiProvider.objects.get(pk=p1_id)
        assert p1_db.config["api_key"].startswith("enc::")

        # Non-admin cannot create provider
        r_forbid = member_c.post(
            "/api/v1/aiops/providers/",
            {"name": "Unauthorized", "plugin_type": "openai_compatible", "config": {"base_url": "x", "model": "y"}},
            format="json",
        )
        assert r_forbid.status_code == 403

        # 3. Live connectivity test (mocked)
        fake_resp = MagicMock(status_code=200)
        fake_resp.json.return_value = {
            "model": "deepseek-chat",
            "choices": [{"message": {"content": "OK"}}],
            "usage": {"total_tokens": 10},
        }
        with patch("apps.aiops.plugins.openai_compatible.requests.post", return_value=fake_resp):
            r_test = admin_c.post(f"/api/v1/aiops/providers/{p1_id}/test/")
            assert r_test.status_code == 200
            assert r_test.data["ok"] is True

    def test_alert_diagnosis_5layer_context_redaction_failover_persistence_and_adopt(
        self, client_for, alice, bob, workspace_a
    ):
        WorkspaceMember.objects.create(
            workspace=workspace_a, user=bob, role_code=WorkspaceRole.MEMBER
        )
        admin_c = client_for(alice, workspace_a.id)
        member_c = client_for(bob, workspace_a.id)
        now = timezone.now()

        # 1. Create Primary (OpenAI) & Fallback (Dify Workflow) providers
        r_p1 = admin_c.post(
            "/api/v1/aiops/providers/",
            {
                "name": "主模型 OpenAI",
                "plugin_type": "openai_compatible",
                "config": {"base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini", "api_key": "sk-primary-123456"},
                "enable_redaction": True,
            },
            format="json",
        )
        r_p2 = admin_c.post(
            "/api/v1/aiops/providers/",
            {
                "name": "备用 Dify SRE Workflow",
                "plugin_type": "dify_workflow",
                "config": {
                    "base_url": "https://dify.internal.local/v1",
                    "api_key": "app-dify-secret-999",
                    "app_mode": "workflow",
                },
                "enable_redaction": True,
            },
            format="json",
        )
        p1_id, p2_id = r_p1.data["id"], r_p2.data["id"]

        # Bind primary + fallback for alert_triage in WorkspaceAiSettings
        r_set = admin_c.patch(
            "/api/v1/aiops/settings/",
            {
                "alert_primary_provider": p1_id,
                "alert_fallback_provider": p2_id,
                "include_raw_events": True,
                "include_related_alerts": True,
                "include_correlated_changes": True,
                "include_runbooks": True,
            },
            format="json",
        )
        assert r_set.status_code == 200

        # 2. Seed rich L1~L4 context for an Alert
        integ = Integration.objects.create(
            workspace=workspace_a,
            name="Prod Prometheus",
            adapter_type=AdapterType.PROMETHEUS,
            auth_mode=AuthMode.NONE,
        )
        raw = RawEvent.objects.create(
            workspace=workspace_a,
            integration=integ,
            payload={"msg": "DB auth failed with password=SuperSecret999 and bearer sk-leakedtoken123456"},
        )
        alert = Alert.objects.create(
            workspace=workspace_a,
            integration=integ,
            fingerprint="fp-ai-alert-1",
            title="order-service 数据库连接失败",
            description="连接池超时，联系电话 13812345678",
            severity="P0",
            host="10.0.1.20",
            labels_json={"service": "order-service", "env": "prod"},
            first_fired_at=now - timedelta(minutes=5),
            last_fired_at=now,
        )
        alert.raw_events.add(raw)

        # L2: Concurrent related alert on same host
        Alert.objects.create(
            workspace=workspace_a,
            integration=integ,
            fingerprint="fp-ai-alert-2",
            title="10.0.1.20 磁盘 IO 飙高",
            severity="P1",
            host="10.0.1.20",
            labels_json={"service": "mysql-node", "env": "prod"},
            first_fired_at=now - timedelta(minutes=3),
            last_fired_at=now - timedelta(minutes=1),
        )

        # L3: Recent correlated ChangeEvent
        ChangeEvent.objects.create(
            workspace=workspace_a,
            title="order-service v3.1.0 发布",
            change_type=ChangeEventType.DEPLOY,
            status=ChangeEventStatus.SUCCEEDED,
            service="order-service",
            env="prod",
            version="v3.1.0",
            occurred_at=now - timedelta(minutes=7),
        )

        # L4: Matched Runbook
        r_rb = member_c.post(
            "/api/v1/aiops/runbooks/",
            {
                "title": "订单服务数据库连接异常 SOP",
                "category": "数据库/缓存",
                "matchers": [{"key": "service", "op": "=", "value": "order-service"}],
                "content_markdown": "1. 检查 HikariCP 连接池监控\n2. 排查最近 15 分钟发布变更并回滚",
            },
            format="json",
        )
        assert r_rb.status_code == 201

        # Verify Runbook target lookup API
        r_rb_match = member_c.get(f"/api/v1/aiops/runbooks/for-target/?target_type=alert&target_id={alert.id}")
        assert r_rb_match.status_code == 200
        assert len(r_rb_match.data["results"]) == 1
        assert r_rb_match.data["results"][0]["title"] == "订单服务数据库连接异常 SOP"

        # 3. Trigger Alert AI Diagnosis: Primary fails (500) -> Automatically falls back to Dify (200)!
        fail_primary = MagicMock(status_code=500, text="upstream rate limited")
        ok_dify = MagicMock(status_code=200)
        ok_dify.json.return_value = {
            "data": {
                "status": "succeeded",
                "outputs": {"text": "【Dify 研判】与 7 分钟前 order-service v3.1.0 发布及同机磁盘 IO 异常强相关，建议优先回滚。"},
                "total_tokens": 320,
            }
        }
        with patch("requests.post", side_effect=[fail_primary, ok_dify]) as mock_post:
            r_run = member_c.post(
                "/api/v1/aiops/runs/run/",
                {"target_type": "alert", "target_id": alert.id},
                format="json",
            )
            assert r_run.status_code == 201, r_run.data
            run_data = r_run.data
            assert run_data["status"] == AiRunStatus.SUCCEEDED
            assert run_data["used_fallback"] is True
            assert run_data["provider"] == p2_id
            assert run_data["redacted_count"] >= 3
            assert run_data["context_stats"]["raw_events_count"] == 1
            assert run_data["context_stats"]["related_alerts_count"] == 1
            assert run_data["context_stats"]["correlated_changes_count"] == 1
            assert run_data["context_stats"]["runbooks_count"] == 1

            # Verify sensitive data was REDACTED before reaching Dify and in stored context_snapshot
            assert mock_post.call_count == 2
            sent_prompt = mock_post.call_args_list[1].kwargs["json"]["inputs"]["prompt"]
            assert "SuperSecret999" not in sent_prompt
            assert "sk-leakedtoken123456" not in sent_prompt
            assert "13812345678" not in sent_prompt
            assert "order-service v3.1.0 发布" in sent_prompt
            assert "订单服务数据库连接异常 SOP" in sent_prompt
            assert "SuperSecret999" not in str(run_data["context_snapshot"])

        run_id = run_data["id"]

        # 4. Persistence: History list returns saved run for re-viewing anytime
        r_hist = member_c.get(f"/api/v1/aiops/runs/?target_type=alert&alert={alert.id}")
        assert r_hist.status_code == 200
        assert r_hist.data["count"] == 1
        assert r_hist.data["results"][0]["id"] == run_id

        # 5. Feedback & 1-Click Adopt into AlertActionLog
        r_fb = member_c.post(
            f"/api/v1/aiops/runs/{run_id}/feedback/",
            {"feedback": "up", "feedback_note": "命中发布根因很准确"},
            format="json",
        )
        assert r_fb.status_code == 200
        assert r_fb.data["feedback"] == "up"

        r_adopt = member_c.post(f"/api/v1/aiops/runs/{run_id}/adopt/")
        assert r_adopt.status_code == 200
        assert r_adopt.data["adopted"] is True
        assert AlertActionLog.objects.filter(alert=alert, comment__icontains="Dify 研判").exists()

    def test_incident_diagnosis_backward_compat_and_auto_triage_quota(
        self, client_for, alice, workspace_a
    ):
        admin_c = client_for(alice, workspace_a.id)

        # Create Custom HTTP Agent provider
        r_prov = admin_c.post(
            "/api/v1/aiops/providers/",
            {
                "name": "内网 FastGPT Agent",
                "plugin_type": "custom_http_agent",
                "config": {
                    "endpoint_url": "https://fastgpt.internal/api/diagnose",
                    "output_path": "data.answer",
                },
                "is_default": True,
            },
            format="json",
        )
        assert r_prov.status_code == 201

        # Create a historical similar incident (contains datetime fields in find_similar_incidents)
        # to verify JSON-safe serialization of context_snapshot!
        create_manual_incident(
            workspace_id=workspace_a.id,
            actor=alice,
            title="核心网关 502 错误率突增（历史记录）",
            severity="P0",
            labels={"service": "api-gateway", "env": "prod"},
        )
        inc = create_manual_incident(
            workspace_id=workspace_a.id,
            actor=alice,
            title="核心网关 502 错误率突增",
            severity="P0",
            labels={"service": "api-gateway", "env": "prod"},
        )

        # Legacy Sprint 6 endpoint `/api/v1/incidents/{id}/ai-analyze/` transparently persists AiDiagnosisRun!
        fake_agent = MagicMock(status_code=200)
        fake_agent.json.return_value = {"data": {"answer": "FastGPT 根因建议：检查上游网关超时与节点健康。"}}
        with patch("apps.aiops.plugins.custom_http_agent.requests.post", return_value=fake_agent):
            r_legacy = admin_c.post(f"/api/v1/incidents/{inc.id}/ai-analyze/", {"mode": "triage"}, format="json")
            assert r_legacy.status_code == 200, r_legacy.data
            assert "FastGPT 根因建议" in r_legacy.data["content"]
            assert r_legacy.data["run_id"] > 0

        # Adopt incident run into IncidentTimeline
        run_id = r_legacy.data["run_id"]
        r_adopt = admin_c.post(f"/api/v1/aiops/runs/{run_id}/adopt/")
        assert r_adopt.status_code == 200
        assert IncidentTimeline.objects.filter(incident=inc, content__icontains="FastGPT 根因建议").exists()

        # Auto-triage policy: disabled by default -> no run; enabled with matcher + daily quota=1 -> throttled!
        integ = Integration.objects.create(
            workspace=workspace_a,
            name="Zabbix",
            adapter_type=AdapterType.ZABBIX,
            auth_mode=AuthMode.NONE,
        )
        now = timezone.now()
        a_p2 = Alert.objects.create(
            workspace=workspace_a, integration=integ, fingerprint="fp-auto-p2",
            title="P2 alert", severity="P2", first_fired_at=now, last_fired_at=now,
        )
        a_p0_1 = Alert.objects.create(
            workspace=workspace_a, integration=integ, fingerprint="fp-auto-p0-1",
            title="P0 alert 1", severity="P0", first_fired_at=now, last_fired_at=now,
        )
        a_p0_2 = Alert.objects.create(
            workspace=workspace_a, integration=integ, fingerprint="fp-auto-p0-2",
            title="P0 alert 2", severity="P0", first_fired_at=now, last_fired_at=now,
        )

        # Default disabled
        assert maybe_trigger_auto_diagnosis_for_alert(a_p0_1) is None

        # Enable auto_alert_enabled for severity=P0 with daily_quota=1
        WorkspaceAiSettings.objects.update_or_create(
            workspace=workspace_a,
            defaults={
                "auto_alert_enabled": True,
                "auto_alert_matchers": [{"key": "severity", "op": "=", "value": "P0"}],
                "auto_daily_quota": 1,
                "auto_cooldown_minutes": 30,
            },
        )
        with patch("apps.aiops.tasks.run_ai_diagnosis_task.delay"):
            # P2 does not match matcher
            assert maybe_trigger_auto_diagnosis_for_alert(a_p2) is None
            # First P0 creates auto run
            auto_run = maybe_trigger_auto_diagnosis_for_alert(a_p0_1)
            assert auto_run is not None
            assert auto_run.trigger_mode == AiTriggerMode.AUTO_POLICY
            # Second P0 blocked by auto_daily_quota=1 -> recorded as SKIPPED audit entry (never executes)
            skipped_run = maybe_trigger_auto_diagnosis_for_alert(a_p0_2)
            assert skipped_run is not None
            assert skipped_run.status == "skipped"
            assert "配额" in skipped_run.skip_reason

    def test_shared_alert_incident_runs_cross_adopt_postmortem_and_badges(
        self, client_for, alice, bob, workspace_a
    ):
        WorkspaceMember.objects.create(
            workspace=workspace_a, user=bob, role_code=WorkspaceRole.MEMBER
        )
        admin_c = client_for(alice, workspace_a.id)
        member_c = client_for(bob, workspace_a.id)

        r_prov = admin_c.post(
            "/api/v1/aiops/providers/",
            {
                "name": "DeepSeek 生产模型",
                "plugin_type": "openai_compatible",
                "config": {
                    "base_url": "https://api.deepseek.com/v1",
                    "api_key": "sk-shared-test",
                    "model": "deepseek-chat",
                },
                "is_default": True,
            },
            format="json",
        )
        assert r_prov.status_code == 201

        integ = Integration.objects.create(
            workspace=workspace_a,
            name="Prometheus Prod",
            adapter_type=AdapterType.PROMETHEUS,
            auth_mode=AuthMode.NONE,
        )
        now = timezone.now()
        inc = create_manual_incident(
            workspace_id=workspace_a.id,
            actor=alice,
            title="支付网关数据库连接池打满",
            severity="P0",
            labels={"service": "pay-gateway", "env": "prod"},
        )
        linked_alert = Alert.objects.create(
            workspace=workspace_a,
            integration=integ,
            incident=inc,
            fingerprint="fp-shared-linked",
            title="pay-gateway DB pool exhausted",
            severity="P0",
            host="pay-node-01",
            labels_json={"service": "pay-gateway", "env": "prod"},
            first_fired_at=now,
            last_fired_at=now,
        )
        other_alert = Alert.objects.create(
            workspace=workspace_a,
            integration=integ,
            fingerprint="fp-shared-other",
            title="unrelated disk alert",
            severity="P2",
            host="misc-01",
            labels_json={"service": "misc"},
            first_fired_at=now,
            last_fired_at=now,
        )

        # 1. Run AI diagnosis on Alert (linked to Incident) -> links incident_id automatically
        ok_alert_llm = MagicMock(status_code=200)
        ok_alert_llm.json.return_value = {
            "choices": [{"message": {"content": "### 根因判断\n连接池 max_connections 过低叠加慢 SQL 阻塞。"}}],
            "usage": {"total_tokens": 180},
        }
        with patch("requests.post", return_value=ok_alert_llm):
            r_alert_run = member_c.post(
                "/api/v1/aiops/runs/run/",
                {"target_type": "alert", "target_id": linked_alert.id},
                format="json",
            )
        assert r_alert_run.status_code == 201, r_alert_run.data
        alert_run_id = r_alert_run.data["id"]
        assert r_alert_run.data["target_type"] == "alert"
        assert r_alert_run.data["alert"] == linked_alert.id
        assert r_alert_run.data["incident"] == inc.id

        # 2. Run AI diagnosis on Incident
        ok_inc_llm = MagicMock(status_code=200)
        ok_inc_llm.json.return_value = {
            "choices": [{"message": {"content": "### 故障全局收敛结论\n建议先限流降级并扩容连接池至 500。"}}],
            "usage": {"total_tokens": 210},
        }
        with patch("requests.post", return_value=ok_inc_llm):
            r_inc_run = member_c.post(
                "/api/v1/aiops/runs/run/",
                {"target_type": "incident", "target_id": inc.id},
                format="json",
            )
        assert r_inc_run.status_code == 201, r_inc_run.data
        inc_run_id = r_inc_run.data["id"]

        # 3. Bidirectional shared history with include_linked=1
        r_from_alert = member_c.get(f"/api/v1/aiops/runs/?alert={linked_alert.id}&include_linked=1")
        assert r_from_alert.status_code == 200
        assert {item["id"] for item in r_from_alert.data["results"]} == {alert_run_id, inc_run_id}

        r_from_inc = member_c.get(f"/api/v1/aiops/runs/?incident={inc.id}&include_linked=1")
        assert r_from_inc.status_code == 200
        assert {item["id"] for item in r_from_inc.data["results"]} == {alert_run_id, inc_run_id}

        # 4. List card AI badges before adoption
        r_alerts = member_c.get("/api/v1/alerts/")
        assert r_alerts.status_code == 200
        alert_map = {a["id"]: a for a in r_alerts.data["results"]}
        assert alert_map[linked_alert.id]["has_ai_diagnosis"] is True
        assert alert_map[linked_alert.id]["has_ai_adopted"] is False
        assert alert_map[other_alert.id]["has_ai_diagnosis"] is False
        assert alert_map[other_alert.id]["has_ai_adopted"] is False

        # Precision alert_id & incident filters for cross-workbench deep linking
        r_one = member_c.get(f"/api/v1/alerts/?alert_id={linked_alert.id}")
        assert r_one.status_code == 200
        assert [a["id"] for a in r_one.data["results"]] == [linked_alert.id]

        r_by_inc = member_c.get(f"/api/v1/alerts/?incident={inc.id}")
        assert r_by_inc.status_code == 200
        assert [a["id"] for a in r_by_inc.data["results"]] == [linked_alert.id]

        r_incs = member_c.get("/api/v1/incidents/")
        assert r_incs.status_code == 200
        inc_map = {i["id"]: i for i in r_incs.data["results"]}
        assert inc_map[inc.id]["has_ai_diagnosis"] is True
        assert inc_map[inc.id]["has_ai_adopted"] is False

        # 5. Cross-synced adopt on Alert run writes BOTH AlertActionLog AND IncidentTimeline
        r_adopt = member_c.post(f"/api/v1/aiops/runs/{alert_run_id}/adopt/")
        assert r_adopt.status_code == 200, r_adopt.data
        assert r_adopt.data["adopted"] is True
        assert AlertActionLog.objects.filter(alert=linked_alert, comment__icontains="连接池 max_connections").exists()
        assert IncidentTimeline.objects.filter(incident=inc, content__icontains="连接池 max_connections").exists()

        # Badges now reflect adopted=True on BOTH Alert and Incident
        r_alerts_after = member_c.get("/api/v1/alerts/")
        alert_map_after = {a["id"]: a for a in r_alerts_after.data["results"]}
        assert alert_map_after[linked_alert.id]["has_ai_adopted"] is True

        r_incs_after = member_c.get("/api/v1/incidents/")
        inc_map_after = {i["id"]: i for i in r_incs_after.data["results"]}
        assert inc_map_after[inc.id]["has_ai_adopted"] is True

        # 6. Global Adopted Library filter + Summary API
        r_adopted_only = member_c.get("/api/v1/aiops/runs/?adopted=1")
        assert r_adopted_only.status_code == 200
        assert [item["id"] for item in r_adopted_only.data["results"]] == [alert_run_id]

        r_summary = member_c.get("/api/v1/aiops/runs/summary/")
        assert r_summary.status_code == 200
        assert r_summary.data["total"] == 2
        assert r_summary.data["succeeded"] == 2
        assert r_summary.data["adopted"] == 1
        assert r_summary.data["failed"] == 0

        # 7. Post-mortem draft automatically pulls adopted AI conclusion into root_cause (without duplicating it)
        r_pm = admin_c.post(f"/api/v1/incidents/{inc.id}/postmortem/generate/", {}, format="json")
        assert r_pm.status_code in (200, 201), r_pm.data
        assert "连接池 max_connections" in r_pm.data["root_cause"]
        assert "已采纳的 AI 研判结论" in r_pm.data["root_cause"]
        assert r_pm.data["root_cause"].count("连接池 max_connections") == 1

        # 8. Unified Outbound API Audit combines Connector Deliveries + AI Model Calls (excluding human Notifications)
        from apps.notifications.models import NotificationChannel, NotificationLog, NotificationLogStatus
        from apps.openplatform.models import OutboundConnector, OutboundDelivery, OutboundDeliveryStatus

        conn = OutboundConnector.objects.create(
            workspace=workspace_a,
            name="生产 Jira 工单同步",
            plugin_type="jira",
            subscribed_events=["incident.created"],
        )
        OutboundDelivery.objects.create(
            workspace=workspace_a,
            connector=conn,
            event_id="evt-audit-1",
            event_type="incident.created",
            resource_type="incident",
            resource_id=inc.id,
            status=OutboundDeliveryStatus.FAILED,
            http_status=502,
            target_url="https://jira.internal/rest/api/2/issue",
            error_msg="bad gateway",
            latency_ms=85,
            attempt_count=1,
        )
        ch = NotificationChannel.objects.create(
            workspace=workspace_a,
            name="SRE 企微群",
            channel_type="wecom_webhook",
            config={"webhook_url": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=demo"},
        )
        # Human IM NotificationLog stays in Notifications module and MUST NOT clutter Outbound API Audit
        NotificationLog.objects.create(
            workspace=workspace_a,
            incident=inc,
            channel=ch,
            channel_type="wecom_webhook",
            recipient="SRE 值班群",
            status=NotificationLogStatus.FAILED,
            response_body="timeout calling wecom",
        )

        r_audit_all = member_c.get("/api/v1/openplatform/outbound-audit/")
        assert r_audit_all.status_code == 200, r_audit_all.data
        assert r_audit_all.data["counts"]["connector"] == 1
        assert r_audit_all.data["counts"]["ai_model"] == 2
        assert r_audit_all.data["counts"]["total"] == 3
        assert r_audit_all.data["counts"]["failed"] == 1
        assert {x["category"] for x in r_audit_all.data["results"]} == {"connector", "ai_model"}

        r_audit_ai = member_c.get("/api/v1/openplatform/outbound-audit/?category=ai_model")
        assert r_audit_ai.status_code == 200
        assert r_audit_ai.data["count"] == 2
        assert all(x["category"] == "ai_model" for x in r_audit_ai.data["results"])

        r_audit_failed = member_c.get("/api/v1/openplatform/outbound-audit/?status=failed")
        assert r_audit_failed.status_code == 200
        assert r_audit_failed.data["count"] == 1
        assert r_audit_failed.data["results"][0]["category"] == "connector"

    def test_ai_suggested_title_consistent_style_and_manual_edits(
        self, client_for, alice, bob, workspace_a
    ):
        WorkspaceMember.objects.create(
            workspace=workspace_a, user=bob, role_code=WorkspaceRole.MEMBER
        )
        admin_c = client_for(alice, workspace_a.id)
        member_c = client_for(bob, workspace_a.id)

        r_prov = admin_c.post(
            "/api/v1/aiops/providers/",
            {
                "name": "DeepSeek Title Model",
                "plugin_type": "openai_compatible",
                "config": {
                    "base_url": "https://api.deepseek.com/v1",
                    "api_key": "sk-title-test",
                    "model": "deepseek-chat",
                },
                "is_default": True,
            },
            format="json",
        )
        assert r_prov.status_code == 201

        # 1. Configure custom workspace naming style (auto_apply default False)
        r_set = admin_c.patch(
            "/api/v1/aiops/settings/",
            {
                "incident_title_style": "[服务名] 核心故障一句话概括",
                "auto_apply_suggested_title": False,
            },
            format="json",
        )
        assert r_set.status_code == 200
        assert r_set.data["incident_title_style"] == "[服务名] 核心故障一句话概括"
        assert r_set.data["auto_apply_suggested_title"] is False

        inc = create_manual_incident(
            workspace_id=workspace_a.id,
            actor=alice,
            title="raw_metric_db_conn_pct > 95% on host-09",
            severity="P1",
            labels={"service": "order-api", "env": "prod"},
        )

        # 2. Run AI diagnosis -> extracts SUGGESTED_TITLE cleanly, leaves Incident title untouched (auto_apply=False)
        llm_resp = MagicMock(status_code=200)
        llm_resp.json.return_value = {
            "choices": [
                {
                    "message": {
                        "content": (
                            "SUGGESTED_TITLE: [order-api] 生产主库连接池耗尽导致下单超时\n\n"
                            "### 根因判断\n连接泄漏叠加慢查询引发池满。"
                        )
                    }
                }
            ],
            "usage": {"total_tokens": 120},
        }
        with patch("requests.post", return_value=llm_resp) as mock_post:
            r_run = member_c.post(
                "/api/v1/aiops/runs/run/",
                {"target_type": "incident", "target_id": inc.id},
                format="json",
            )
            assert r_run.status_code == 201, r_run.data
            sent_sys = mock_post.call_args.kwargs["json"]["messages"][0]["content"]
            assert "[服务名] 核心故障一句话概括" in sent_sys
            assert "SUGGESTED_TITLE:" in sent_sys

        assert r_run.data["suggested_title"] == "[order-api] 生产主库连接池耗尽导致下单超时"
        assert "SUGGESTED_TITLE" not in r_run.data["output_markdown"]
        assert "连接泄漏叠加慢查询引发池满" in r_run.data["output_markdown"]
        inc.refresh_from_db()
        assert inc.title == "raw_metric_db_conn_pct > 95% on host-09"

        run_id = r_run.data["id"]

        # 3. Manual edit AI diagnosis report & suggested title (records edited_by & edited_at)
        r_edit_run = member_c.patch(
            f"/api/v1/aiops/runs/{run_id}/",
            {
                "suggested_title": "[order-api] 生产订单库连接池耗尽（已人工核实）",
                "output_markdown": "### 根因判断（修订）\n已确认是 10:20 上线的慢 SQL 导致连接池打满。",
            },
            format="json",
        )
        assert r_edit_run.status_code == 200, r_edit_run.data
        assert r_edit_run.data["suggested_title"] == "[order-api] 生产订单库连接池耗尽（已人工核实）"
        assert "已确认是 10:20 上线的慢 SQL" in r_edit_run.data["output_markdown"]
        assert r_edit_run.data["edited_at"] is not None
        assert r_edit_run.data["edited_by_name"]

        # 4. 1-click apply suggested title to Incident + timeline audit
        r_apply = member_c.post(f"/api/v1/aiops/runs/{run_id}/apply-title/", {}, format="json")
        assert r_apply.status_code == 200, r_apply.data
        assert r_apply.data["incident_title"] == "[order-api] 生产订单库连接池耗尽（已人工核实）"
        inc.refresh_from_db()
        assert inc.title == "[order-api] 生产订单库连接池耗尽（已人工核实）"
        assert IncidentTimeline.objects.filter(incident=inc, content__icontains="采纳 AI 建议标题").exists()

        # 5. Manual PATCH Incident title/description/severity + timeline audit
        r_patch_inc = member_c.patch(
            f"/api/v1/incidents/{inc.id}/",
            {
                "title": "[order-api] 生产订单库连接池打满（P0 升级）",
                "severity": "P0",
                "description": "影响华东区下单接口约 15 分钟",
            },
            format="json",
        )
        assert r_patch_inc.status_code == 200, r_patch_inc.data
        assert r_patch_inc.data["title"] == "[order-api] 生产订单库连接池打满（P0 升级）"
        assert r_patch_inc.data["severity"] == "P0"
        assert IncidentTimeline.objects.filter(incident=inc, content__icontains="修改故障标题").exists()

        # 6. Opt-in auto_apply_suggested_title=True automatically renames Incident after AI diagnosis
        admin_c.patch("/api/v1/aiops/settings/", {"auto_apply_suggested_title": True}, format="json")
        llm_auto = MagicMock(status_code=200)
        llm_auto.json.return_value = {
            "choices": [
                {
                    "message": {
                        "content": "SUGGESTED_TITLE: [order-api] 自动归纳统一风格标题\n\n### 复核\n已自动命名。"
                    }
                }
            ],
        }
        with patch("requests.post", return_value=llm_auto):
            r_auto = member_c.post(
                "/api/v1/aiops/runs/run/",
                {"target_type": "incident", "target_id": inc.id},
                format="json",
            )
            assert r_auto.status_code == 201
        inc.refresh_from_db()
        assert inc.title == "[order-api] 自动归纳统一风格标题"
        assert IncidentTimeline.objects.filter(incident=inc, content__icontains="AI 研判自动优化故障标题").exists()
