"""Sprint 6 tests: B1 Change Events & Correlation, B2 Post-mortems & Action Items, B3 Similar Incidents & Opt-in AI Copilot."""
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.incidents.models import (
    ActionItemStatus,
    ChangeEvent,
    ChangeEventStatus,
    ChangeEventType,
    IncidentPostmortem,
    IncidentTimeline,
    TimelineEventType,
    WorkspaceInsightConfig,
)
from apps.incidents.service import create_manual_incident, resolve_incident
from apps.workspace.models import WorkspaceMember, WorkspaceRole


@pytest.mark.django_db
class TestSprint6ChangeEventsAndCorrelation:
    def test_change_events_scoped_ak_upsert_and_correlation(
        self, client_for, alice, workspace_a, workspace_b
    ):
        admin_c = client_for(alice, workspace_a.id)

        # 1. Issue least-privilege AK with only `changes:write`
        r_ak = admin_c.post(
            "/api/v1/openplatform/api-keys/",
            {
                "name": "GitLab CI 变更上报密钥",
                "workspace_role": "member",
                "scopes": ["changes:write"],
            },
            format="json",
        )
        assert r_ak.status_code == 201
        raw_key = r_ak.data["raw_key"]

        ak_client = APIClient()
        ak_client.credentials(HTTP_X_BUBUSENTRY_API_KEY=raw_key)

        now = timezone.now()
        # Report an in_progress deploy via OpenAPI AK
        r_c1 = ak_client.post(
            "/api/v1/changes/",
            {
                "external_id": "gitlab-pipe-9001",
                "upsert": True,
                "title": "order-service v2.14.0 生产发布",
                "change_type": "deploy",
                "status": "in_progress",
                "service": "order-service",
                "env": "prod",
                "version": "v2.14.0",
                "commit_sha": "a9f31c2",
                "operator": "zhangsan",
                "labels_json": {"cluster": "hz-prod"},
                "occurred_at": (now - timedelta(minutes=8)).isoformat(),
            },
            format="json",
        )
        assert r_c1.status_code == 201
        assert r_c1.data["source"] == "openapi"
        chg_id = r_c1.data["id"]

        # Upsert same external_id -> updates in place instead of duplicating
        r_c1_upd = ak_client.post(
            "/api/v1/changes/",
            {
                "external_id": "gitlab-pipe-9001",
                "upsert": True,
                "title": "order-service v2.14.0 生产发布",
                "change_type": "deploy",
                "status": "succeeded",
                "service": "order-service",
                "env": "prod",
                "version": "v2.14.0",
                "commit_sha": "a9f31c2",
                "operator": "zhangsan",
                "labels_json": {"cluster": "hz-prod"},
                "occurred_at": (now - timedelta(minutes=8)).isoformat(),
            },
            format="json",
        )
        assert r_c1_upd.status_code == 200
        assert r_c1_upd.data["id"] == chg_id
        assert r_c1_upd.data["status"] == "succeeded"

        # AK with changes:write can read changes (implied changes:read) but NOT incidents
        assert ak_client.get("/api/v1/changes/").status_code == 200
        assert ak_client.get("/api/v1/incidents/").status_code == 403

        # Add a second unrelated change within window (different service) and an old change outside 30m window
        ChangeEvent.objects.create(
            workspace=workspace_a,
            title="CDN 节点证书刷新",
            change_type=ChangeEventType.INFRA,
            status=ChangeEventStatus.SUCCEEDED,
            service="cdn-edge",
            env="prod",
            occurred_at=now - timedelta(minutes=12),
        )
        ChangeEvent.objects.create(
            workspace=workspace_a,
            title="order-service 历史旧发布 v2.13.9",
            change_type=ChangeEventType.DEPLOY,
            status=ChangeEventStatus.SUCCEEDED,
            service="order-service",
            env="prod",
            occurred_at=now - timedelta(minutes=90),
        )
        # Cross-workspace change must NEVER leak
        ChangeEvent.objects.create(
            workspace=workspace_b,
            title="workspace_b order-service 变更",
            change_type=ChangeEventType.DEPLOY,
            service="order-service",
            env="prod",
            occurred_at=now - timedelta(minutes=5),
        )

        # Create Incident for order-service prod
        inc = create_manual_incident(
            workspace_id=workspace_a.id,
            actor=alice,
            title="order-service 接口 502 错误率突增",
            severity="P1",
            labels={"service": "order-service", "env": "prod", "cluster": "hz-prod"},
        )

        # Correlate within default 30m window
        r_corr = admin_c.get(f"/api/v1/incidents/{inc.id}/correlated-changes/")
        assert r_corr.status_code == 200
        assert r_corr.data["window_before_minutes"] == 30
        results = r_corr.data["results"]
        assert len(results) == 2
        # Top result must be the high-match order-service deploy (8m before)
        assert results[0]["id"] == chg_id
        assert results[0]["match_level"] == "high"
        assert any(k.startswith("service=order-service") for k in results[0]["matched_keys"])
        assert results[0]["delta_minutes"] < 0
        # Window override (?window_before=120) includes the 90m old deploy
        r_wide = admin_c.get(f"/api/v1/incidents/{inc.id}/correlated-changes/?window_before=120")
        assert r_wide.status_code == 200
        assert len(r_wide.data["results"]) == 3


@pytest.mark.django_db
class TestSprint6PostmortemAndActionItems:
    def test_postmortem_generate_publish_actions_and_markdown_export(
        self, client_for, alice, workspace_a
    ):
        admin_c = client_for(alice, workspace_a.id)
        now = timezone.now()

        ChangeEvent.objects.create(
            workspace=workspace_a,
            title="payment-api 数据库索引变更",
            change_type=ChangeEventType.DB,
            status=ChangeEventStatus.SUCCEEDED,
            service="payment-api",
            env="prod",
            version="db-mig-42",
            operator="dba-li",
            occurred_at=now - timedelta(minutes=6),
        )

        inc = create_manual_incident(
            workspace_id=workspace_a.id,
            actor=alice,
            title="payment-api 支付超时告警风暴",
            severity="P0",
            labels={"service": "payment-api", "env": "prod"},
        )
        resolve_incident(inc, actor=alice, comment="已回滚索引变更并释放锁表连接")

        # 1. Generate draft from incident
        r_gen = admin_c.post(
            "/api/v1/postmortems/generate/",
            {"incident_id": inc.id},
            format="json",
        )
        assert r_gen.status_code == 201
        pm_id = r_gen.data["id"]
        assert r_gen.data["incident"] == inc.id
        assert r_gen.data["status"] == "draft"
        assert "payment-api 数据库索引变更" in r_gen.data["root_cause"]
        assert len(r_gen.data["related_changes"]) == 1
        assert len(r_gen.data["timeline_snapshot"]) >= 2

        # Incident serializer now exposes postmortem_id
        r_inc = admin_c.get(f"/api/v1/incidents/{inc.id}/")
        assert r_inc.status_code == 200
        assert r_inc.data["postmortem_id"] == pm_id
        assert r_inc.data["postmortem_status"] == "draft"

        # 2. Add Action Items (one overdue open, one done)
        yesterday = (timezone.localdate() - timedelta(days=1)).isoformat()
        next_week = (timezone.localdate() + timedelta(days=7)).isoformat()

        r_ai1 = admin_c.post(
            "/api/v1/postmortem-actions/",
            {
                "postmortem": pm_id,
                "title": "增加 DDL 在线变更评审卡点",
                "category": "发布卡点",
                "priority": "P0",
                "status": "open",
                "assignee": alice.id,
                "due_date": yesterday,
            },
            format="json",
        )
        assert r_ai1.status_code == 201
        assert r_ai1.data["is_overdue"] is True
        ai1_id = r_ai1.data["id"]

        r_ai2 = admin_c.post(
            "/api/v1/postmortem-actions/",
            {
                "postmortem": pm_id,
                "title": "补充数据库锁等待时间监控指标",
                "category": "监控补齐",
                "priority": "P1",
                "status": "in_progress",
                "assignee": alice.id,
                "due_date": next_week,
            },
            format="json",
        )
        assert r_ai2.status_code == 201
        ai2_id = r_ai2.data["id"]

        # Mark ai2 as done -> auto stamps completed_at
        r_done = admin_c.patch(
            f"/api/v1/postmortem-actions/{ai2_id}/",
            {"status": ActionItemStatus.DONE},
            format="json",
        )
        assert r_done.status_code == 200
        assert r_done.data["completed_at"] is not None

        # Summary & overdue filter
        r_sum = admin_c.get("/api/v1/postmortem-actions/summary/")
        assert r_sum.status_code == 200
        assert r_sum.data["total"] == 2
        assert r_sum.data["done"] == 1
        assert r_sum.data["overdue"] == 1
        assert r_sum.data["mine_open"] == 1

        r_over = admin_c.get("/api/v1/postmortem-actions/?overdue=1")
        assert r_over.status_code == 200
        assert r_over.data["count"] == 1
        assert r_over.data["results"][0]["id"] == ai1_id

        # 3. Publish postmortem -> records timeline event
        r_pub = admin_c.post(f"/api/v1/postmortems/{pm_id}/publish/")
        assert r_pub.status_code == 200
        assert r_pub.data["status"] == "published"
        assert r_pub.data["published_at"] is not None
        assert IncidentTimeline.objects.filter(
            incident=inc, event_type=TimelineEventType.POSTMORTEM_PUBLISHED
        ).exists()

        # 4. Export Markdown (JSON & downloadable file)
        r_md = admin_c.get(f"/api/v1/postmortems/{pm_id}/export-markdown/")
        assert r_md.status_code == 200
        md = r_md.data["markdown"]
        assert inc.incident_no in md
        assert "payment-api 数据库索引变更" in md
        assert "- [ ] **[P0]** [发布卡点] 增加 DDL 在线变更评审卡点" in md
        assert "- [x] **[P1]** [监控补齐] 补充数据库锁等待时间监控指标" in md

        r_dl = admin_c.get(f"/api/v1/postmortems/{pm_id}/export-markdown/?download=1")
        assert r_dl.status_code == 200
        assert "text/markdown" in r_dl["Content-Type"]


@pytest.mark.django_db
class TestSprint6SimilarIncidentsAndOptInAi:
    def test_local_similar_incidents_and_opt_in_ai_copilot(
        self, client_for, alice, bob, workspace_a, workspace_b
    ):
        WorkspaceMember.objects.create(
            workspace=workspace_a, user=bob, role_code=WorkspaceRole.MEMBER
        )
        admin_c = client_for(alice, workspace_a.id)
        member_c = client_for(bob, workspace_a.id)

        # Historical resolved incident with post-mortem
        hist_inc = create_manual_incident(
            workspace_id=workspace_a.id,
            actor=alice,
            title="order-service 数据库连接池耗尽导致 502",
            severity="P1",
            labels={"service": "order-service", "env": "prod", "alertname": "DbPoolExhausted"},
        )
        resolve_incident(hist_inc, actor=alice, comment="调大 HikariCP 最大连接数并重启 Pod 恢复")
        IncidentPostmortem.objects.create(
            workspace=workspace_a,
            incident=hist_inc,
            title="历史订单服务连接池耗尽复盘",
            status="published",
            severity="P1",
            root_cause_category="容量/资源瓶颈",
            root_cause="慢查询占满数据库连接池",
            resolution_steps="杀掉慢查询并临时扩容连接池上限至 100",
        )

        # Unrelated incident in same workspace
        create_manual_incident(
            workspace_id=workspace_a.id,
            actor=alice,
            title="办公网打印机离线",
            severity="P4",
            labels={"service": "office-printer", "env": "corp"},
        )

        # Cross-workspace identical incident must never appear
        create_manual_incident(
            workspace_id=workspace_b.id,
            actor=alice,
            title="order-service 数据库连接池耗尽导致 502",
            severity="P1",
            labels={"service": "order-service", "env": "prod"},
        )

        # New active incident
        curr_inc = create_manual_incident(
            workspace_id=workspace_a.id,
            actor=alice,
            title="order-service 数据库连接池打满引发 502 异常",
            severity="P1",
            labels={"service": "order-service", "env": "prod", "alertname": "DbPoolExhausted"},
        )

        # 1. Local similarity engine works with zero external LLM config
        r_sim = member_c.get(f"/api/v1/incidents/{curr_inc.id}/similar/")
        assert r_sim.status_code == 200
        sim_list = r_sim.data["results"]
        assert len(sim_list) == 1
        assert sim_list[0]["id"] == hist_inc.id
        assert sim_list[0]["score"] >= 60.0
        assert sim_list[0]["postmortem"] is not None
        assert "慢查询" in sim_list[0]["postmortem"]["root_cause"]

        # 2. Default AI state is opt-in (disabled) -> clean 400 guidance
        r_cfg = member_c.get("/api/v1/incidents/insight-config/")
        assert r_cfg.status_code == 200
        assert r_cfg.data["ai_enabled"] is False
        assert r_cfg.data["ai_configured"] is False

        r_ai_off = member_c.post(f"/api/v1/incidents/{curr_inc.id}/ai-analyze/", {"mode": "triage"}, format="json")
        assert r_ai_off.status_code == 400
        assert r_ai_off.data["ai_configured"] is False

        # Non-admin (bob is member/viewer? Check bob's permission) cannot modify insight-config
        r_forbid = member_c.patch(
            "/api/v1/incidents/insight-config/",
            {"ai_enabled": True},
            format="json",
        )
        assert r_forbid.status_code == 403

        # 3. Admin configures OpenAI-compatible model -> API key encrypted at rest & masked on read
        r_save = admin_c.patch(
            "/api/v1/incidents/insight-config/",
            {
                "change_window_before_minutes": 45,
                "ai_enabled": True,
                "ai_provider_name": "DeepSeek",
                "ai_base_url": "https://api.deepseek.com/v1",
                "ai_model": "deepseek-chat",
                "ai_api_key": "sk-test-secret-key-987654",
            },
            format="json",
        )
        assert r_save.status_code == 200
        assert r_save.data["ai_configured"] is True
        assert r_save.data["has_ai_api_key"] is True
        assert "****" in r_save.data["ai_api_key_masked"]
        assert "987654" not in r_save.data["ai_api_key_masked"]

        cfg_obj = WorkspaceInsightConfig.objects.get(workspace=workspace_a)
        assert cfg_obj.ai_api_key_encrypted != "sk-test-secret-key-987654"

        # 4. Mock OpenAI-compatible HTTP call for test-ai & ai-analyze
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "model": "deepseek-chat",
            "choices": [{"message": {"content": "1. 疑似根因：数据库连接池耗尽，参考历史复盘建议检查慢查询并扩容连接池。"}}],
            "usage": {"prompt_tokens": 120, "completion_tokens": 45},
        }
        with patch("apps.aiops.plugins.openai_compatible.requests.post", return_value=mock_resp) as mocked_post:
            r_test = admin_c.post(
                "/api/v1/incidents/insight-config/test-ai/",
                {"ai_base_url": "https://api.deepseek.com/v1", "ai_model": "deepseek-chat"},
                format="json",
            )
            assert r_test.status_code == 200
            assert r_test.data["ok"] is True

            r_ai = member_c.post(
                f"/api/v1/incidents/{curr_inc.id}/ai-analyze/",
                {"mode": "triage"},
                format="json",
            )
            assert r_ai.status_code == 200
            assert r_ai.data["model"] == "deepseek-chat"
            assert "连接池" in r_ai.data["content"]
            assert r_ai.data["context_stats"]["similar_incidents_count"] == 1
            assert r_ai.data.get("run_id") is not None
            # Verify Bearer token was decrypted and sent to the configured endpoint
            call_kwargs = mocked_post.call_args.kwargs
            assert call_kwargs["headers"]["Authorization"] == "Bearer sk-test-secret-key-987654"
