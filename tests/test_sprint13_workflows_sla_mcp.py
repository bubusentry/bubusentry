"""Sprint 13 end-to-end tests: Vue Flow Event Workflows, SLA/Governance Reports, AK Rate Limit/Audit & BubuSentry MCP Server."""
from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APIClient

from apps.alerts.models import Alert, AlertStatus
from apps.incidents.models import Incident, IncidentStatus, IncidentWarRoom
from apps.integrations.models import AdapterType, Integration
from apps.notifications.models import NotificationChannel, NotificationChannelType
from apps.openplatform.models import ApiKeyAccessLog, WorkspaceApiKey, generate_api_key
from apps.statuspage.models import StatusNotice, StatusPage
from apps.workflows.engine import dispatch_event_workflows
from apps.workflows.models import WorkflowExecutionLog
from apps.workspace.models import Team, Workspace, WorkspaceMember, WorkspaceRole

User = get_user_model()


@pytest.fixture
def s13_env(db):
    cache.clear()
    admin = User.objects.create_user(username="s13_admin", password="Password123!", name="S13管理员")
    member = User.objects.create_user(username="s13_member", password="Password123!", name="S13值班员")
    viewer = User.objects.create_user(username="s13_viewer", password="Password123!", name="S13只读")
    ws = Workspace.objects.create(name="Sprint13 测试空间", slug="s13-ws")
    WorkspaceMember.objects.create(workspace=ws, user=admin, role_code=WorkspaceRole.OWNER)
    WorkspaceMember.objects.create(workspace=ws, user=member, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws, user=viewer, role_code=WorkspaceRole.VIEWER)
    team = Team.objects.create(workspace=ws, name="核心支付SRE", description="支付团队")
    integ = Integration.objects.create(
        workspace=ws,
        name="Prom-S13",
        adapter_type=AdapterType.PROMETHEUS,
    )
    page = StatusPage.objects.create(
        workspace=ws,
        name="支付业务公开状态页",
        slug="s13-pay-status",
        title="支付服务状态",
        created_by=admin,
    )
    ch = NotificationChannel.objects.create(
        workspace=ws,
        name="企微测试群",
        channel_type=NotificationChannelType.WECOM_BOT,
        config={"webhook_url": "https://example.invalid/hook"},
    )

    admin_client = APIClient()
    admin_client.force_authenticate(user=admin)
    admin_client.credentials(HTTP_X_WORKSPACE_ID=str(ws.id))

    viewer_client = APIClient()
    viewer_client.force_authenticate(user=viewer)
    viewer_client.credentials(HTTP_X_WORKSPACE_ID=str(ws.id))

    return {
        "admin": admin,
        "member": member,
        "viewer": viewer,
        "ws": ws,
        "team": team,
        "integ": integ,
        "page": page,
        "channel": ch,
        "admin_client": admin_client,
        "viewer_client": viewer_client,
    }


@pytest.mark.django_db
class TestSprint13EventWorkflows:
    def test_vue_flow_graph_compile_dry_run_and_real_execution(self, s13_env):
        client = s13_env["admin_client"]
        ws = s13_env["ws"]
        page = s13_env["page"]

        # 1. Catalog exposes triggers & 8 executable actions
        cat = client.get("/api/v1/workflows/catalog/")
        assert cat.status_code == 200
        assert len(cat.data["triggers"]) == 5
        assert len(cat.data["actions"]) >= 8

        # 2. Create workflow using Vue Flow nodes_json + edges_json
        nodes = [
            {"id": "trigger", "position": {"x": 0, "y": 0}, "data": {"kind": "trigger", "label": "故障创建"}},
            {"id": "condition", "position": {"x": 200, "y": 0}, "data": {"kind": "condition", "label": "条件"}},
            {
                "id": "act_sev",
                "position": {"x": 400, "y": 0},
                "data": {"kind": "action", "action_type": "set_severity", "label": "升级P0", "config": {"severity": "P0"}},
            },
            {
                "id": "act_lbl",
                "position": {"x": 600, "y": 0},
                "data": {
                    "kind": "action",
                    "action_type": "set_labels",
                    "label": "打上核心标记",
                    "config": {"labels": {"tier": "core-payment", "auto_wf": "yes"}},
                },
            },
            {
                "id": "act_wr",
                "position": {"x": 800, "y": 0},
                "data": {"kind": "action", "action_type": "launch_warroom", "label": "拉起站内作战室", "config": {}},
            },
            {
                "id": "act_sp",
                "position": {"x": 1000, "y": 0},
                "data": {
                    "kind": "action",
                    "action_type": "create_status_draft",
                    "label": "生成状态页草稿",
                    "config": {
                        "status_page_id": page.id,
                        "use_ai_polish": False,
                        "title_template": "支付核心服务异常通报（{severity}）",
                        "message_template": "我们监测到支付服务出现异常（{incident_no}），团队正在紧急排查中。",
                        "impact": "major",
                    },
                },
            },
        ]
        edges = [
            {"id": "e1", "source": "trigger", "target": "condition"},
            {"id": "e2", "source": "condition", "target": "act_sev"},
            {"id": "e3", "source": "act_sev", "target": "act_lbl"},
            {"id": "e4", "source": "act_lbl", "target": "act_wr"},
            {"id": "e5", "source": "act_wr", "target": "act_sp"},
        ]

        wf_res = client.post(
            "/api/v1/workflows/",
            {
                "name": "支付服务自动升级与协同工作流",
                "trigger_event": "incident.created",
                "priority": 10,
                "matchers": [{"key": "service", "op": "=", "value": "payment-api"}],
                "nodes_json": nodes,
                "edges_json": edges,
                "is_active": True,
            },
            format="json",
        )
        assert wf_res.status_code == 201
        wf_id = wf_res.data["id"]
        assert wf_res.data["step_count"] == 4
        assert [s["type"] for s in wf_res.data["steps_json"]] == [
            "set_severity",
            "set_labels",
            "launch_warroom",
            "create_status_draft",
        ]

        # 3. Online Dry-Run simulates without mutating DB
        dr = client.post(
            f"/api/v1/workflows/{wf_id}/dry-run/",
            {"sample": {"severity": "P2", "title": "支付延迟", "labels": {"service": "payment-api"}}},
            format="json",
        )
        assert dr.status_code == 200
        assert dr.data["is_dry_run"] is True
        assert dr.data["matched"] is True
        assert dr.data["status"] == "succeeded"
        assert len(dr.data["step_results_json"]) == 4
        assert all(s["status"] == "simulated" for s in dr.data["step_results_json"])
        assert StatusNotice.objects.filter(workspace=ws).count() == 0

        # 4. Real execution against matching incident mutates severity, labels, warroom & creates unpublished draft
        inc = Incident.objects.create(
            workspace=ws,
            incident_no="INC-S13-0001",
            group_key="gk-s13-1",
            title="支付网关错误率飙升",
            severity="P2",
            status=IncidentStatus.TRIGGERED,
            labels_json={"service": "payment-api"},
            triggered_at=timezone.now(),
        )
        logs = dispatch_event_workflows(ws.id, "incident.created", incident=inc, actor=s13_env["admin"])
        assert len(logs) == 1
        assert logs[0].status == "succeeded"

        inc.refresh_from_db()
        assert inc.severity == "P0"
        assert inc.labels_json.get("tier") == "core-payment"
        assert IncidentWarRoom.objects.filter(incident=inc).exists()
        draft = StatusNotice.objects.filter(status_page=page, linked_incident=inc).first()
        assert draft is not None and draft.is_published is False

        # 5. Execution audit list strips step_results_json; detail returns full trace
        list_r = client.get("/api/v1/workflows/executions/")
        assert list_r.status_code == 200 and list_r.data["count"] >= 2
        assert "step_results_json" not in list_r.data["results"][0]
        detail_r = client.get(f"/api/v1/workflows/executions/{logs[0].id}/")
        assert detail_r.status_code == 200 and len(detail_r.data["step_results_json"]) == 4


@pytest.mark.django_db
class TestSprint13SlaAndGovernanceReports:
    def test_sla_config_metrics_csv_export_and_governance_report_subscriptions(self, s13_env):
        client = s13_env["admin_client"]
        ws = s13_env["ws"]
        team = s13_env["team"]

        # 1. Default SLA config is cleanly disabled (zero hardcoded targets)
        cfg0 = client.get("/api/v1/analytics/sla-config/")
        assert cfg0.status_code == 200 and cfg0.data["enabled"] is False

        # 2. Configure P0 & P1 MTTA/MTTR targets
        save_r = client.put(
            "/api/v1/analytics/sla-config/",
            {
                "enabled": True,
                "targets_json": {
                    "P0": {"mtta_seconds": 300, "mttr_seconds": 1800},
                    "P1": {"mtta_seconds": 600, "mttr_seconds": 3600},
                },
            },
            format="json",
        )
        assert save_r.status_code == 200 and save_r.data["enabled"] is True

        # Create 2 P0 incidents: 1 meets SLA, 1 breaches MTTR
        now = timezone.now()
        Incident.objects.create(
            workspace=ws,
            incident_no="INC-SLA-1",
            group_key="gk-sla-1",
            title="核心库抖动",
            severity="P0",
            status=IncidentStatus.RESOLVED,
            team=team,
            labels_json={"service": "clearing"},
            triggered_at=now,
            mtta_seconds=120,
            mttr_seconds=900,
        )
        Incident.objects.create(
            workspace=ws,
            incident_no="INC-SLA-2",
            group_key="gk-sla-2",
            title="主备切换超时",
            severity="P0",
            status=IncidentStatus.RESOLVED,
            team=team,
            labels_json={"service": "clearing"},
            triggered_at=now,
            mtta_seconds=180,
            mttr_seconds=3600,
        )

        # 3. Verify SLA metrics calculation & leaderboards
        m_r = client.get("/api/v1/analytics/sla-metrics/?days=30")
        assert m_r.status_code == 200
        ov = m_r.data["overall"]
        assert ov["mtta_rate"] == 100.0
        assert ov["mttr_rate"] == 50.0
        assert ov["mttr_breached"] == 1
        assert m_r.data["by_team"][0]["name"] == "核心支付SRE"
        assert m_r.data["by_service"][0]["name"] == "clearing"

        # 4. Verify CSV export (UTF-8 BOM)
        csv_r = client.get("/api/v1/analytics/sla-export/?days=30")
        assert csv_r.status_code == 200
        body_text = csv_r.content.decode("utf-8")
        assert body_text.startswith("\ufeff")
        assert "核心支付SRE" in body_text and "clearing" in body_text

        # 5. Governance report subscription CRUD + preview + send-now audit run
        sub_r = client.post(
            "/api/v1/analytics/report-subscriptions/",
            {
                "name": "每周 SRE 治理周报",
                "period": "weekly",
                "schedule_day": 1,
                "schedule_hour": 9,
                "channel": s13_env["channel"].id,
                "include_sla": True,
                "include_noise_top": True,
                "include_open_postmortem_actions": True,
            },
            format="json",
        )
        assert sub_r.status_code == 201
        sub_id = sub_r.data["id"]

        prev = client.post(f"/api/v1/analytics/report-subscriptions/{sub_id}/preview/")
        assert prev.status_code == 200
        assert "SLA 达标度量" in prev.data["markdown"]

        viewer_client = s13_env["viewer_client"]
        assert viewer_client.post(f"/api/v1/analytics/report-subscriptions/{sub_id}/preview/").status_code == 200
        assert viewer_client.post(f"/api/v1/analytics/report-subscriptions/{sub_id}/send-now/").status_code == 403

        send_r = client.post(f"/api/v1/analytics/report-subscriptions/{sub_id}/send-now/")
        assert send_r.status_code == 200
        assert send_r.data["markdown_body"]
        runs_list = client.get("/api/v1/analytics/report-runs/")
        assert runs_list.status_code == 200 and runs_list.data["count"] == 1
        assert "markdown_body" not in runs_list.data["results"][0]


@pytest.mark.django_db
class TestSprint13ApiKeyRateLimitAuditAndMcp:
    def test_ak_rate_limit_access_audit_and_outbound_mcp_server(self, s13_env):
        admin_client = s13_env["admin_client"]
        ws = s13_env["ws"]
        admin = s13_env["admin"]
        page = s13_env["page"]

        inc = Incident.objects.create(
            workspace=ws,
            incident_no="INC-MCP-001",
            group_key="gk-mcp-1",
            title="清结算队列积压",
            severity="P0",
            status=IncidentStatus.TRIGGERED,
            triggered_at=timezone.now(),
        )
        Alert.objects.create(
            workspace=ws,
            integration=s13_env["integ"],
            fingerprint="fp-mcp-1",
            title="Queue lag > 10000",
            severity="P0",
            status=AlertStatus.FIRING,
            incident=inc,
            first_fired_at=timezone.now(),
            last_fired_at=timezone.now(),
        )

        # 1. Create rate-limited AK (2 calls/min) and verify HTTP 429 + access logs + stats
        raw_rl, pref_rl, dig_rl = generate_api_key()
        ak_rl = WorkspaceApiKey.objects.create(
            workspace=ws,
            name="限流测试密钥",
            key_prefix=pref_rl,
            key_hash=dig_rl,
            scopes=["incidents:read"],
            workspace_role=WorkspaceRole.VIEWER,
            rate_limit_per_min=2,
            created_by=admin,
        )
        rl_client = APIClient()
        rl_client.credentials(HTTP_X_BUBUSENTRY_API_KEY=raw_rl)
        assert rl_client.get("/api/v1/incidents/").status_code == 200
        assert rl_client.get("/api/v1/incidents/").status_code == 200
        r_429 = rl_client.get("/api/v1/incidents/")
        assert r_429.status_code == 429

        assert ApiKeyAccessLog.objects.filter(api_key=ak_rl).count() == 3
        stats_r = admin_client.get(f"/api/v1/openplatform/api-keys/{ak_rl.id}/stats/?days=7")
        assert stats_r.status_code == 200
        assert stats_r.data["total_calls"] == 3
        assert stats_r.data["throttled_429"] == 1
        assert len(stats_r.data["top_endpoints"]) >= 1

        # 2. Outbound BubuSentry MCP Server with read-only AK vs full-write AK
        raw_ro, pref_ro, dig_ro = generate_api_key()
        WorkspaceApiKey.objects.create(
            workspace=ws,
            name="MCP 只读密钥",
            key_prefix=pref_ro,
            key_hash=dig_ro,
            scopes=["incidents:read", "alerts:read"],
            workspace_role=WorkspaceRole.VIEWER,
            created_by=admin,
        )
        mcp_ro = APIClient()
        mcp_ro.credentials(HTTP_X_BUBUSENTRY_API_KEY=raw_ro)

        init_r = mcp_ro.post(
            "/api/v1/openplatform/mcp/",
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            format="json",
        )
        assert init_r.status_code == 200
        assert init_r.data["result"]["serverInfo"]["name"] == "bubusentry-mcp"

        tools_ro = mcp_ro.post(
            "/api/v1/openplatform/mcp/",
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            format="json",
        )
        ro_names = {t["name"] for t in tools_ro.data["result"]["tools"]}
        assert "list_active_incidents" in ro_names and "list_active_alerts" in ro_names
        assert "ack_incident" not in ro_names and "create_status_notice_draft" not in ro_names

        # Read-only AK trying to call ack_incident via MCP is denied (-32003)
        denied = mcp_ro.post(
            "/api/v1/openplatform/mcp/",
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "ack_incident", "arguments": {"incident_id": inc.id}}},
            format="json",
        )
        assert denied.status_code == 200 and denied.data["error"]["code"] == -32003

        # Full-scope Admin AK can ack, add note, resolve & create unpublished status draft via MCP
        raw_rw, pref_rw, dig_rw = generate_api_key()
        ak_rw = WorkspaceApiKey.objects.create(
            workspace=ws,
            name="MCP 全能 SRE 密钥",
            key_prefix=pref_rw,
            key_hash=dig_rw,
            scopes=["incidents:write", "alerts:read", "oncall:read", "statuspage:write"],
            workspace_role=WorkspaceRole.ADMIN,
            created_by=admin,
        )
        mcp_rw = APIClient()
        mcp_rw.credentials(HTTP_X_BUBUSENTRY_API_KEY=raw_rw)

        ack_r = mcp_rw.post(
            "/api/v1/openplatform/mcp/",
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "ack_incident", "arguments": {"incident_id": inc.id, "comment": "Cursor MCP 认领"}},
            },
            format="json",
        )
        assert ack_r.status_code == 200 and ack_r.data["result"]["structuredContent"]["status"] == "acknowledged"

        note_r = mcp_rw.post(
            "/api/v1/openplatform/mcp/",
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "add_incident_note", "arguments": {"incident_id": inc.id, "content": "已扩容消费者"}},
            },
            format="json",
        )
        assert note_r.status_code == 200 and note_r.data["result"]["structuredContent"]["ok"] is True

        sp_r = mcp_rw.post(
            "/api/v1/openplatform/mcp/",
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "create_status_notice_draft",
                    "arguments": {"status_page_id": page.id, "incident_id": inc.id, "use_ai_polish": False},
                },
            },
            format="json",
        )
        assert sp_r.status_code == 200
        assert sp_r.data["result"]["structuredContent"]["is_published"] is False

        res_r = mcp_rw.post(
            "/api/v1/openplatform/mcp/",
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {"name": "resolve_incident", "arguments": {"incident_id": inc.id, "comment": "积压清空"}},
            },
            format="json",
        )
        assert res_r.status_code == 200 and res_r.data["result"]["structuredContent"]["status"] == "resolved"

        # Step-by-step MCP tool-calling audit context (GA-ENH-010)
        rw_stats = admin_client.get(f"/api/v1/openplatform/api-keys/{ak_rw.id}/stats/?days=7")
        assert rw_stats.status_code == 200
        ep_paths = {e["path"] for e in rw_stats.data["top_endpoints"]}
        assert "/api/v1/openplatform/mcp/#tools/call:ack_incident" in ep_paths
        assert "/api/v1/openplatform/mcp/#tools/call:resolve_incident" in ep_paths
        ack_log = next(
            l for l in rw_stats.data["recent_logs"] if l["path"].endswith("#tools/call:ack_incident")
        )
        assert ack_log["detail_json"]["protocol"] == "mcp"
        assert ack_log["detail_json"]["arguments"]["comment"] == "Cursor MCP 认领"
        assert ack_log["detail_json"]["result"]["status"] == "acknowledged"

        # List endpoint strips heavy detail_json (Rule 10), retrieve returns it
        logs_list = admin_client.get(f"/api/v1/openplatform/api-key-logs/?api_key={ak_rw.id}")
        assert logs_list.status_code == 200 and logs_list.data["count"] >= 4
        assert "detail_json" not in logs_list.data["results"][0]
        assert logs_list.data["results"][0]["has_detail"] is True
        log_detail = admin_client.get(f"/api/v1/openplatform/api-key-logs/{ack_log['id']}/")
        assert log_detail.status_code == 200 and log_detail.data["detail_json"]["tool_name"] == "ack_incident"
