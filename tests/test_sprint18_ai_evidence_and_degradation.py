"""
Sprint 18 tests (S18-01 & S18-02):
  - Structured 3-section diagnosis evidence report (`facts`, `inferences`, `unverified_gaps`)
    from both fenced `evidence_json` and pure 3-section Markdown + inline `[type:#ID]` citations
  - O(1) batch server-side workspace-isolated reference verification (blocks fabricated & cross-tenant IDs)
  - Surfacing failed/timed-out read-only SRE Agent tool steps into `unverified_gaps`
  - Human manual edit (`PATCH /api/v1/aiops/runs/{id}/`) re-verifying citations & degradation status
  - Enhanced evaluation metrics (`evidence_ref_accuracy_rate`, `degraded_runs`, `daily_trend`)
  - Unified read-only readiness & degradation semantics (`no_provider`, `quota_exhausted`,
    `cooldown_active`, `provider_timeout`, `provider_error`, `partial_degraded`) with zero block
    to core alert/incident response flows.
"""
from unittest.mock import MagicMock, patch

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.aiops.agent_harness import AgentHarnessResult
from apps.aiops.engine import request_auto_diagnosis
from apps.aiops.evidence import parse_and_verify_evidence_report, verify_internal_references_batch
from apps.aiops.models import (
    AiDiagnosisRun,
    AiProvider,
    AiRunStatus,
    AiScenario,
    AiTargetType,
    AiTriggerMode,
    WorkspaceAiSettings,
)
from apps.alerts.models import Alert
from apps.incidents.models import (
    ChangeEvent,
    ChangeEventStatus,
    ChangeEventType,
    Incident,
    IncidentTimeline,
    IncidentPostmortem,
    TopologyEdge,
)
from apps.incidents.service import ack_incident, create_manual_incident, resolve_incident
from apps.integrations.models import AdapterType, AuthMode, Integration


def _seed_workspace_entities(workspace, suffix="a"):
    """Seed one of each citable entity type inside `workspace`."""
    integ = Integration.objects.create(
        workspace=workspace,
        name=f"Prom-{suffix}",
        adapter_type=AdapterType.PROMETHEUS,
        auth_mode=AuthMode.NONE,
    )
    now = timezone.now()
    alert = Alert.objects.create(
        workspace=workspace,
        integration=integ,
        fingerprint=f"fp-s18-{suffix}-1",
        title=f"Secret-{suffix} DB Pool Exhausted",
        severity="P0",
        host=f"10.0.0.{1 if suffix == 'a' else 2}",
        labels_json={"service": f"pay-{suffix}"},
        first_fired_at=now,
        last_fired_at=now,
    )
    inc = create_manual_incident(
        workspace_id=workspace.id,
        title=f"Secret-{suffix} Payment Outage",
        severity="P0",
        description="core incident",
        actor=None,
    )
    alert.incident = inc
    alert.save(update_fields=["incident"])

    tl = IncidentTimeline.objects.create(
        incident=inc,
        event_type="note",
        content=f"Secret-{suffix} DBA checked connection pool",
    )
    chg = ChangeEvent.objects.create(
        workspace=workspace,
        title=f"Secret-{suffix} Deploy v2.1",
        service=f"pay-{suffix}",
        version="v2.1.0",
        change_type=ChangeEventType.DEPLOY,
        status=ChangeEventStatus.SUCCEEDED,
        occurred_at=timezone.now(),
    )
    topo = TopologyEdge.objects.create(
        workspace=workspace,
        upstream_key="service",
        upstream_value=f"db-{suffix}",
        downstream_key="service",
        downstream_value=f"pay-{suffix}",
        relation_type="depends_on",
    )
    pm = IncidentPostmortem.objects.create(
        workspace=workspace,
        incident=inc,
        title=f"Secret-{suffix} Postmortem",
    )
    return {
        "integration": integ,
        "alert": alert,
        "incident": inc,
        "timeline": tl,
        "change": chg,
        "topology": topo,
        "postmortem": pm,
    }


def _create_provider(client, name="DeepSeek-S18"):
    r = client.post(
        "/api/v1/aiops/providers/",
        {
            "name": name,
            "plugin_type": "openai_compatible",
            "config": {
                "base_url": "https://api.example.invalid/v1",
                "model": "gpt-4o-mini",
                "api_key": "sk-s18-offline-test-key",
            },
            "enable_redaction": True,
            "is_default": True,
        },
        format="json",
    )
    assert r.status_code == 201, r.data
    return r.data["id"]


@pytest.mark.django_db
class TestSprint18EvidenceAndDegradation:
    def test_markdown_3section_citation_verification_blocks_fabricated_and_cross_tenant_refs(
        self, client_for, alice, bob, workspace_a, workspace_b
    ):
        """
        S18-01: Markdown 3-section output with valid WS-A refs, fabricated IDs, and WS-B cross-tenant IDs.
        - Valid WS-A refs resolve to `verified=True` with real labels and route info.
        - Fabricated IDs AND WS-B IDs resolve to `verified=False` with ZERO WS-B title leakage.
        - Invalid citations automatically append a `citation_guard` gap and `partial_degraded` banner.
        """
        ent_a = _seed_workspace_entities(workspace_a, "a")
        ent_b = _seed_workspace_entities(workspace_b, "b")

        admin_a = client_for(alice, workspace_a.id)
        _create_provider(admin_a)

        model_md = (
            "SUGGESTED_TITLE: [P0][pay-a] 数据库连接池打满引发支付超时\n\n"
            "### 事实证据\n"
            f"- 实时告警 [alert:#{ent_a['alert'].id}] 与故障 [incident:#{ent_a['incident'].id}] 同步触发，"
            f"时间线 [timeline:#{ent_a['timeline'].id}] 已记录 DBA 排查。\n"
            f"- 上游发布变更 [change:#{ent_a['change'].id}] 命中依赖拓扑 [topology:#{ent_a['topology'].id}]，"
            f"历史复盘 [postmortem:#{ent_a['postmortem'].id}] 有类似根因。\n"
            f"- 疑似错误引用：不存在告警 [alert:#999999] 与跨空间告警 [alert:#{ent_b['alert'].id}] / "
            f"跨空间变更 [change:#{ent_b['change'].id}]。\n\n"
            "### 根因推断与处置建议\n"
            "- 推断 v2.1.0 发布的慢 SQL 占满连接池，建议先只读核查慢查询日志后再决定是否回滚。\n\n"
            "### 缺失信息与未验证项\n"
            "- 尚未采集 MySQL 实例实时 CPU 与 InnoDB 锁等待指标。\n"
        )

        fake_resp = MagicMock(status_code=200)
        fake_resp.json.return_value = {
            "model": "gpt-4o-mini",
            "choices": [{"message": {"content": model_md}}],
            "usage": {"prompt_tokens": 300, "completion_tokens": 180, "total_tokens": 480},
        }

        with patch("apps.aiops.plugins.openai_compatible.requests.post", return_value=fake_resp):
            r = admin_a.post(
                "/api/v1/aiops/runs/run/",
                {
                    "target_type": "incident",
                    "target_id": ent_a["incident"].id,
                    "scenario": "incident_triage",
                    "async_mode": False,
                },
                format="json",
            )

        assert r.status_code == 201, r.data
        data = r.data
        assert data["status"] == AiRunStatus.SUCCEEDED
        assert data["suggested_title"] == "[P0][pay-a] 数据库连接池打满引发支付超时"

        ev = data["evidence_report"]
        assert ev is not None
        assert len(ev["facts"]) == 3
        assert len(ev["inferences"]) == 1
        assert ev["stats"]["total_refs"] == 9
        assert ev["stats"]["verified_refs"] == 6
        assert ev["stats"]["invalid_refs"] == 3
        assert ev["stats"]["ref_accuracy_rate"] == 66.7

        # Verify all 6 WS-A refs are verified with real routes
        all_refs = [rf for f in ev["facts"] for rf in f["refs"]]
        verified_map = {(rf["ref_type"], rf["ref_id"]): rf for rf in all_refs if rf["verified"]}
        assert ("alert", ent_a["alert"].id) in verified_map
        assert verified_map[("alert", ent_a["alert"].id)]["route_path"] == "/bubusentry/alerts"
        assert ("incident", ent_a["incident"].id) in verified_map
        assert ("timeline", ent_a["timeline"].id) in verified_map
        assert ("change", ent_a["change"].id) in verified_map
        assert ("topology", ent_a["topology"].id) in verified_map
        assert ("postmortem", ent_a["postmortem"].id) in verified_map

        # Verify fabricated & WS-B cross-tenant refs are rejected with zero WS-B data leakage
        bad_refs = [rf for rf in all_refs if not rf["verified"]]
        assert len(bad_refs) == 3
        for rf in bad_refs:
            assert rf["route_path"] == ""
            assert "Secret-b" not in rf["label"]
            assert "未核验" in rf["label"]
        assert "Secret-b" not in str(ev)

        # Citation guard gap + partial_degraded banner must be present
        gap_sources = {g["source"] for g in ev["unverified_gaps"]}
        assert "model" in gap_sources
        assert "citation_guard" in gap_sources

        deg = data["degradation_info"]
        assert deg is not None
        assert deg["degraded"] is True
        assert deg["code"] == "partial_degraded"
        assert deg["core_chain_affected"] is False
        assert "3" in deg["detail"]

        # Human manual PATCH edit removes the fabricated citations -> re-verifies cleanly (degradation clears!)
        clean_md = (
            "### 事实证据\n"
            f"- 人工复核确认真实告警 [alert:#{ent_a['alert'].id}] 与变更 [change:#{ent_a['change'].id}]。\n\n"
            "### 根因推断与处置建议\n"
            "- 已定位慢查询，建议在发布系统执行回滚。\n\n"
            "### 缺失信息与未验证项\n"
            "- 回滚后需观察 10 分钟连接池指标。\n"
        )
        r_patch = admin_a.patch(
            f"/api/v1/aiops/runs/{data['id']}/",
            {"output_markdown": clean_md},
            format="json",
        )
        assert r_patch.status_code == 200, r_patch.data
        ev2 = r_patch.data["evidence_report"]
        assert ev2["stats"]["total_refs"] == 2
        assert ev2["stats"]["verified_refs"] == 2
        assert ev2["stats"]["invalid_refs"] == 0
        assert ev2["stats"]["ref_accuracy_rate"] == 100.0
        assert r_patch.data["degradation_info"] is None

    def test_fenced_evidence_json_parsing_and_o1_batch_query_hygiene(self, workspace_a):
        """
        S18-01: Optional fenced `evidence_json` is parsed cleanly and stripped from display Markdown,
        and verifying 1 vs 5 alerts performs strictly O(1) SQL queries (1 query per entity type).
        """
        integ = Integration.objects.create(
            workspace=workspace_a,
            name="Prom-Batch",
            adapter_type=AdapterType.PROMETHEUS,
            auth_mode=AuthMode.NONE,
        )
        now = timezone.now()
        alerts = [
            Alert.objects.create(
                workspace=workspace_a,
                integration=integ,
                fingerprint=f"fp-batch-{i}",
                title=f"Batch Alert #{i}",
                severity="P1",
                first_fired_at=now,
                last_fired_at=now,
            )
            for i in range(5)
        ]

        raw_md = (
            "### 事实证据\n"
            "- 批量告警同时触发。\n\n"
            "```evidence_json\n"
            "{\n"
            '  "facts": [\n'
            '    {"summary": "5 条同域告警并发", "refs": ['
            + ", ".join(f'{{"ref_type": "alert", "ref_id": {a.id}}}' for a in alerts)
            + "]}\n"
            "  ],\n"
            '  "inferences": ["疑似共享下游中间件抖动"],\n'
            '  "unverified_gaps": ["需核查宿主机网络丢包率"]\n'
            "}\n"
            "```\n"
        )

        with CaptureQueriesContext(connection) as ctx_5:
            cleaned, report = parse_and_verify_evidence_report(raw_md, workspace_id=workspace_a.id)

        assert "```evidence_json" not in cleaned
        assert report["stats"]["total_refs"] == 5
        assert report["stats"]["verified_refs"] == 5
        assert report["stats"]["invalid_refs"] == 0
        assert report["stats"]["ref_accuracy_rate"] == 100.0
        assert len(ctx_5) == 1, f"Expected 1 batch SQL query for 5 alerts, got {len(ctx_5)}"

        # Confirm verify_internal_references_batch uses exact 1 query for 1 alert too (O(1))
        with CaptureQueriesContext(connection) as ctx_1:
            res_1 = verify_internal_references_batch(workspace_a.id, [("alert", alerts[0].id)])
        assert ("alert", alerts[0].id) in res_1
        assert len(ctx_1) == 1

    def test_agent_tool_failure_surfaces_into_unverified_gaps_and_partial_degraded(
        self, client_for, alice, workspace_a
    ):
        """
        S18-01 & S18-02: When an SRE Agent read-only tool step fails or times out,
        the failure is surfaced into `unverified_gaps` (`source=tool_degraded`) and `partial_degraded`.
        """
        ent = _seed_workspace_entities(workspace_a, "a")
        admin_c = client_for(alice, workspace_a.id)
        _create_provider(admin_c, name="Agent-LLM")

        fake_agent_res = AgentHarnessResult(
            content=(
                "### 事实证据\n"
                f"- 确认故障 [incident:#{ent['incident'].id}] 与告警 [alert:#{ent['alert'].id}] 活跃。\n\n"
                "### 根因推断与处置建议\n"
                "- 建议人工核查 Prometheus 指标与 Pod 日志。\n\n"
                "### 缺失信息与未验证项\n"
                "- 缺少实时链路追踪数据。\n"
            ),
            model="gpt-4o-mini",
            usage={"prompt_tokens": 500, "completion_tokens": 200, "total_tokens": 700},
            latency_ms=1450,
            tool_trace=[
                {"step": 1, "tool_name": "get_recent_changes", "ok": True, "latency_ms": 22},
                {
                    "step": 2,
                    "tool_name": "mcp_prometheus_query",
                    "ok": False,
                    "error": "Read timed out after 10s",
                    "latency_ms": 10012,
                },
            ],
            redacted_hits=0,
        )

        with patch("apps.aiops.engine.run_agent_harness", return_value=fake_agent_res):
            r = admin_c.post(
                "/api/v1/aiops/runs/run/",
                {
                    "target_type": "incident",
                    "target_id": ent["incident"].id,
                    "scenario": "incident_triage",
                    "agent_mode": True,
                    "async_mode": False,
                },
                format="json",
            )

        assert r.status_code == 201, r.data
        ev = r.data["evidence_report"]
        assert ev["stats"]["has_tool_failures"] is True
        assert ev["stats"]["failed_tools"] == ["mcp_prometheus_query"]
        tool_gaps = [g for g in ev["unverified_gaps"] if g["source"] == "tool_degraded"]
        assert len(tool_gaps) == 1
        assert "mcp_prometheus_query" in tool_gaps[0]["text"]
        assert "Read timed out" in tool_gaps[0]["text"]

        deg = r.data["degradation_info"]
        assert deg is not None
        assert deg["code"] == "partial_degraded"
        assert deg["core_chain_affected"] is False
        assert "mcp_prometheus_query" in deg["detail"]

    def test_readiness_degradation_and_zero_block_to_core_response_chain(
        self, client_for, alice, viewer_user, workspace_a
    ):
        """
        S18-02 (AGENTS.md Rule 4):
        1. No AI provider configured -> `readiness/` reports `no_provider`; manual trigger returns 400
           (never 500); auto trigger records `SKIPPED` (`degradation_info.code=no_provider`);
           meanwhile core incident ack & resolve work with zero blockage.
        2. Quota exhausted -> `readiness/` reports `quota_exhausted`; auto trigger records `SKIPPED`
           with `degradation_info.code=quota_exhausted`.
        3. Provider timeout -> `execute_diagnosis_run` records `FAILED` with `degradation_info.code=provider_timeout`.
        """
        ent = _seed_workspace_entities(workspace_a, "a")
        admin_c = client_for(alice, workspace_a.id)
        viewer_c = client_for(viewer_user, workspace_a.id)

        # 1. No provider configured: readiness accessible to VIEWER+
        r_ready0 = viewer_c.get("/api/v1/aiops/runs/readiness/")
        assert r_ready0.status_code == 200
        assert r_ready0.data["ai_available"] is False
        assert r_ready0.data["degraded_code"] == "no_provider"
        assert r_ready0.data["active_provider_count"] == 0

        # Manual run returns controlled 400 (not 500)
        r_manual_no_prov = admin_c.post(
            "/api/v1/aiops/runs/run/",
            {"target_type": "alert", "target_id": ent["alert"].id, "async_mode": False},
            format="json",
        )
        assert r_manual_no_prov.status_code == 400
        assert r_manual_no_prov.data["ai_configured"] is False

        # Auto trigger gracefully skips with explicit `no_provider` degradation_info
        skip_run_0, meta_0 = request_auto_diagnosis(
            workspace_id=workspace_a.id,
            target_type=AiTargetType.ALERT,
            alert=ent["alert"],
            trigger_mode=AiTriggerMode.AUTO_POLICY,
            async_mode=False,
        )
        assert meta_0["allowed"] is False
        assert meta_0["reason"] == "no_provider"
        assert skip_run_0 is not None
        r_skip_detail = admin_c.get(f"/api/v1/aiops/runs/{skip_run_0.id}/")
        assert r_skip_detail.status_code == 200
        assert r_skip_detail.data["degradation_info"]["code"] == "no_provider"
        assert r_skip_detail.data["degradation_info"]["core_chain_affected"] is False

        # Core incident response chain (ack -> resolve) is completely unaffected without AI!
        inc = ack_incident(ent["incident"], actor=alice)
        assert inc.status == "acknowledged"
        inc = resolve_incident(inc, actor=alice, comment="无 AI 照常人工处置恢复")
        assert inc.status == "resolved"

        # 2. Configure provider + daily auto quota = 1 -> exhaust quota
        _create_provider(admin_c, name="Quota-LLM")
        WorkspaceAiSettings.objects.update_or_create(
            workspace=workspace_a,
            defaults={"auto_daily_quota": 1, "auto_cooldown_minutes": 0},
        )
        r_ready1 = admin_c.get("/api/v1/aiops/runs/readiness/")
        assert r_ready1.status_code == 200
        assert r_ready1.data["ai_available"] is True
        assert r_ready1.data["degraded_code"] == "ready"

        # First auto run uses the single daily quota (simulate timeout to also test `provider_timeout`)
        with patch(
            "apps.aiops.plugins.openai_compatible.requests.post",
            side_effect=TimeoutError("HTTPSConnectionPool: Read timed out (read timeout=45)"),
        ):
            run_1, meta_1 = request_auto_diagnosis(
                workspace_id=workspace_a.id,
                target_type=AiTargetType.ALERT,
                alert=ent["alert"],
                trigger_mode=AiTriggerMode.AUTO_POLICY,
                async_mode=False,
            )
        assert meta_1["allowed"] is True
        assert run_1 is not None
        r_run1 = admin_c.get(f"/api/v1/aiops/runs/{run_1.id}/")
        assert r_run1.data["status"] == AiRunStatus.FAILED
        assert r_run1.data["degradation_info"]["code"] == "provider_timeout"
        assert r_run1.data["degradation_info"]["core_chain_affected"] is False

        # Now readiness reports `quota_exhausted`
        r_ready2 = admin_c.get("/api/v1/aiops/runs/readiness/")
        assert r_ready2.status_code == 200
        assert r_ready2.data["quota_exhausted"] is True
        assert r_ready2.data["degraded_code"] == "quota_exhausted"
        assert r_ready2.data["today_auto_used"] == 1
        assert r_ready2.data["auto_daily_quota"] == 1

        # Second auto run is skipped with `quota_exhausted` degradation_info
        run_2, meta_2 = request_auto_diagnosis(
            workspace_id=workspace_a.id,
            target_type=AiTargetType.ALERT,
            alert=ent["alert"],
            trigger_mode=AiTriggerMode.AUTO_POLICY,
            async_mode=False,
        )
        assert meta_2["allowed"] is False
        assert meta_2["reason"] == "quota_exceeded"
        r_run2 = admin_c.get(f"/api/v1/aiops/runs/{run_2.id}/")
        assert r_run2.data["degradation_info"]["code"] == "quota_exhausted"

    def test_eval_stats_citation_accuracy_degraded_count_and_daily_trend(
        self, client_for, alice, workspace_a
    ):
        """
        S18-02: `GET /api/v1/aiops/runs/eval-stats/` returns evidence citation accuracy,
        per-provider citation accuracy, degraded_runs count, and daily_trend points.
        """
        ent = _seed_workspace_entities(workspace_a, "a")
        admin_c = client_for(alice, workspace_a.id)
        _create_provider(admin_c, name="Eval-LLM")

        # Run 1: 2 valid refs + 1 invalid ref, adopted + thumbs up
        fake_resp = MagicMock(status_code=200)
        fake_resp.json.return_value = {
            "model": "gpt-4o-mini",
            "choices": [
                {
                    "message": {
                        "content": (
                            "### 事实证据\n"
                            f"- [alert:#{ent['alert'].id}] [change:#{ent['change'].id}] [alert:#888888]\n\n"
                            "### 根因推断与处置建议\n- 检查发布变更。\n\n"
                            "### 缺失信息与未验证项\n- 缺少慢日志。\n"
                        )
                    }
                }
            ],
            "usage": {"total_tokens": 600},
        }
        with patch("apps.aiops.plugins.openai_compatible.requests.post", return_value=fake_resp):
            r1 = admin_c.post(
                "/api/v1/aiops/runs/run/",
                {"target_type": "incident", "target_id": ent["incident"].id, "async_mode": False},
                format="json",
            )
        assert r1.status_code == 201
        admin_c.post(f"/api/v1/aiops/runs/{r1.data['id']}/adopt/")
        admin_c.post(f"/api/v1/aiops/runs/{r1.data['id']}/feedback/", {"feedback": "up"}, format="json")

        # Run 2: clean 1 valid ref, no invalid refs
        fake_resp2 = MagicMock(status_code=200)
        fake_resp2.json.return_value = {
            "model": "gpt-4o-mini",
            "choices": [
                {
                    "message": {
                        "content": (
                            "### 事实证据\n"
                            f"- 仅引用真实告警 [alert:#{ent['alert'].id}]。\n\n"
                            "### 根因推断与处置建议\n- 继续观察。\n"
                        )
                    }
                }
            ],
            "usage": {"total_tokens": 400},
        }
        with patch("apps.aiops.plugins.openai_compatible.requests.post", return_value=fake_resp2):
            r2 = admin_c.post(
                "/api/v1/aiops/runs/run/",
                {"target_type": "alert", "target_id": ent["alert"].id, "async_mode": False},
                format="json",
            )
        assert r2.status_code == 201

        r_stats = admin_c.get("/api/v1/aiops/runs/eval-stats/?days=30")
        assert r_stats.status_code == 200, r_stats.data
        st = r_stats.data
        assert st["total"] == 2
        assert st["succeeded"] == 2
        assert st["adopted"] == 1
        assert st["feedback_up"] == 1
        assert st["total_tokens"] == 1000
        assert st["evidence_runs"] == 2
        assert st["total_refs"] == 4
        assert st["verified_refs"] == 3
        assert st["invalid_refs"] == 1
        assert st["evidence_ref_accuracy_rate"] == 75.0
        # Run 1 had 1 invalid ref -> counted as degraded; Run 2 was clean
        assert st["degraded_runs"] == 1

        assert len(st["by_provider"]) == 1
        assert st["by_provider"][0]["evidence_ref_accuracy_rate"] == 75.0

        assert len(st["daily_trend"]) >= 1
        today_pt = st["daily_trend"][-1]
        assert today_pt["total"] == 2
        assert today_pt["total_tokens"] == 1000
        assert today_pt["verified_refs"] == 3
        assert today_pt["invalid_refs"] == 1
