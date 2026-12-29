"""Sprint 11 comprehensive tests:
11.1 Recurring Silence & Maintenance Windows (weekly / monthly / overnight wrap / preview-windows)
11.2 Heartbeat / Dead Man's Switch (Fernet token, public ping, missed-beat alert synthesis, auto-resolve)
11.3 Alert Flapping Detection (configurable workspace policy, suppression while flapping, cooldown clear)
11.4 Dependency Topology & Topology Correlation (CRUD, CMDB sync, 2-hop incident grouping, RCA & AI context)
"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient

from apps.aiops.engine import assemble_incident_context, get_or_build_ai_settings
from apps.alerts.flapping import clear_expired_flapping_alerts
from apps.alerts.heartbeat_service import evaluate_missed_heartbeats
from apps.alerts.models import (
    Alert,
    AlertActionLog,
    AlertActionType,
    AlertSeverity,
    AlertStatus,
    HeartbeatMonitor,
    HeartbeatStatus,
    SilenceMode,
    SilenceRule,
)
from apps.enrichments.models import CmdbAsset, CmdbSyncSource
from apps.incidents.models import Incident, IncidentStatus, RoutingRule, RoutingTargetType, TopologyEdge
from apps.incidents.service import route_and_group_alert
from apps.integrations.models import AdapterType, AuthMode, Integration
from apps.pipeline.dedup import upsert_alert_from_event
from apps.workspace.models import Workspace, WorkspaceMember, WorkspaceRole

User = get_user_model()


@pytest.fixture
def s11_env(db):
    admin = User.objects.create_user(username="s11_admin", password="Password123!", name="S11Admin")
    member = User.objects.create_user(username="s11_member", password="Password123!", name="S11Member")
    viewer = User.objects.create_user(username="s11_viewer", password="Password123!", name="S11Viewer")

    ws = Workspace.objects.create(name="Sprint11 Space", slug="s11-space")
    WorkspaceMember.objects.create(workspace=ws, user=admin, role_code=WorkspaceRole.OWNER)
    WorkspaceMember.objects.create(workspace=ws, user=member, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws, user=viewer, role_code=WorkspaceRole.VIEWER)

    integ = Integration.objects.create(
        workspace=ws,
        name="Prom-S11",
        adapter_type=AdapterType.PROMETHEUS,
        auth_mode=AuthMode.NONE,
    )

    def _client(user):
        c = APIClient()
        c.force_authenticate(user=user)
        c.credentials(HTTP_X_WORKSPACE_ID=str(ws.id))
        return c

    return {
        "ws": ws,
        "admin": admin,
        "member": member,
        "viewer": viewer,
        "integration": integ,
        "admin_client": _client(admin),
        "member_client": _client(member),
        "viewer_client": _client(viewer),
    }


@pytest.mark.django_db
class TestSprint11RecurringSilenceAndMaintenance:
    def test_weekly_overnight_monthly_and_preview_windows_api(self, s11_env):
        client = s11_env["admin_client"]
        tz = ZoneInfo("Asia/Shanghai")

        # Create weekly overnight maintenance window: Saturday 23:00 -> Sunday 02:00
        resp = client.post(
            "/api/v1/silences/",
            {
                "name": "周六跨夜数据库维护",
                "mode": SilenceMode.WEEKLY,
                "is_maintenance": True,
                "timezone_name": "Asia/Shanghai",
                "recurrence_days": [6],
                "window_start_time": "23:00",
                "window_end_time": "02:00",
                "matchers": [{"key": "service", "op": "=", "value": "mysql-core"}],
                "reason": "例行主从切换与索引整理",
                "apply_existing": False,
            },
            format="json",
        )
        assert resp.status_code == 201, resp.data
        rule = SilenceRule.objects.get(pk=resp.data["id"])
        assert rule.is_maintenance is True
        assert len(resp.data["next_windows"]) == 3

        # 2026-04-18 is Saturday; check Saturday 23:30 (active), Sunday 01:30 (active via overnight wrap), Sunday 02:05 (inactive)
        sat_2330 = datetime(2026, 4, 18, 23, 30, tzinfo=tz)
        sun_0130 = datetime(2026, 4, 19, 1, 30, tzinfo=tz)
        sun_0205 = datetime(2026, 4, 19, 2, 5, tzinfo=tz)
        assert rule.is_effective_at(sat_2330) is True
        assert rule.is_effective_at(sun_0130) is True
        assert rule.is_effective_at(sun_0205) is False

        # Monthly 31st clamps to Feb 28 in non-leap year (2026-02-28)
        m_rule = SilenceRule.objects.create(
            workspace=s11_env["ws"],
            name="月末批处理静默",
            mode=SilenceMode.MONTHLY,
            is_maintenance=True,
            timezone_name="Asia/Shanghai",
            recurrence_days=[31],
            window_start_time="01:00",
            window_end_time="03:00",
            matchers=[{"key": "env", "op": "=", "value": "prod"}],
            reason="月末账务结算",
        )
        assert m_rule.is_effective_at(datetime(2026, 2, 28, 2, 0, tzinfo=tz)) is True
        assert m_rule.is_effective_at(datetime(2026, 2, 27, 2, 0, tzinfo=tz)) is False

        # Preview windows endpoint + maintenance filter
        prev_resp = client.post(
            "/api/v1/silences/preview-windows/",
            {
                "mode": "weekly",
                "recurrence_days": [6, 7],
                "window_start_time": "02:00",
                "window_end_time": "04:00",
                "timezone_name": "Asia/Shanghai",
                "count": 5,
            },
            format="json",
        )
        assert prev_resp.status_code == 200
        assert prev_resp.data["count"] == 5
        assert prev_resp.data["windows"][0]["duration_minutes"] == 120

        list_resp = client.get("/api/v1/silences/?is_maintenance=true")
        assert list_resp.status_code == 200
        assert list_resp.data["count"] == 2


@pytest.mark.django_db
class TestSprint11HeartbeatDeadMansSwitch:
    def test_heartbeat_full_lifecycle_encryption_ping_overdue_and_recovery(self, s11_env):
        admin_client = s11_env["admin_client"]
        viewer_client = s11_env["viewer_client"]
        ws = s11_env["ws"]

        # Create a default routing rule so heartbeat alert automatically opens an Incident
        RoutingRule.objects.create(
            workspace=ws,
            name="默认心跳兜底路由",
            priority=10,
            is_default=True,
            matchers=[],
            group_by_keys=["heartbeat"],
            target_type=RoutingTargetType.USERS,
            target_user_ids=[s11_env["admin"].id],
            auto_resolve_on_alerts_resolved=True,
        )

        # 1. Create HeartbeatMonitor
        c_resp = admin_client.post(
            "/api/v1/heartbeats/",
            {
                "name": "Prometheus Watchdog",
                "interval_seconds": 60,
                "grace_seconds": 10,
                "require_token": True,
                "alert_severity": AlertSeverity.P0,
                "labels_json": {"service": "prometheus", "cluster": "prod-a"},
            },
            format="json",
        )
        assert c_resp.status_code == 201, c_resp.data
        hb_id = c_resp.data["id"]
        hb_key = c_resp.data["heartbeat_key"]
        raw_token = c_resp.data["initial_token"]
        assert raw_token.startswith("ah_hb_")

        # Secret stored encrypted with enc:: prefix; viewer cannot reveal token
        hb = HeartbeatMonitor.objects.get(pk=hb_id)
        assert hb.token_encrypted.startswith("enc::")
        assert raw_token not in hb.token_encrypted
        assert viewer_client.get(f"/api/v1/heartbeats/{hb_id}/reveal-token/").status_code == 403
        rev_resp = admin_client.get(f"/api/v1/heartbeats/{hb_id}/reveal-token/")
        assert rev_resp.status_code == 200
        assert rev_resp.data["token"] == raw_token

        # 2. Public Ping endpoint enforces token
        pub = APIClient()
        bad_ping = pub.get(f"/api/v1/ingest/heartbeat/{hb_key}/")
        assert bad_ping.status_code == 403
        ok_ping = pub.get(
            f"/api/v1/ingest/heartbeat/{hb_key}/",
            HTTP_X_BUBUSENTRY_TOKEN=raw_token,
        )
        assert ok_ping.status_code == 200
        assert ok_ping.data["status"] == HeartbeatStatus.ALIVE

        # 3. Simulate overdue heartbeat -> check-now synthesizes standard Alert + Incident
        HeartbeatMonitor.objects.filter(pk=hb_id).update(
            last_ping_at=timezone.now() - timedelta(seconds=180)
        )
        chk = admin_client.post("/api/v1/heartbeats/check-now/")
        assert chk.status_code == 200
        assert chk.data["fired"] == 1

        hb.refresh_from_db()
        assert hb.status == HeartbeatStatus.FIRING
        assert hb.active_alert_id is not None
        alert = Alert.objects.get(pk=hb.active_alert_id)
        assert alert.integration is None
        assert alert.severity == AlertSeverity.P0
        assert alert.status == AlertStatus.FIRING
        assert alert.incident_id is not None

        # Repeated Beat / check-now ticks while already firing MUST NOT inflate trigger_count (GA-BUG-010)
        chk_repeat = admin_client.post("/api/v1/heartbeats/check-now/")
        assert chk_repeat.status_code == 200
        assert chk_repeat.data["fired"] == 0
        alert.refresh_from_db()
        assert alert.trigger_count == 1

        # Verify AlertSerializer renders integration_name safely without crash
        al_resp = admin_client.get(f"/api/v1/alerts/{alert.id}/")
        assert al_resp.status_code == 200
        assert al_resp.data["integration_name"] == "心跳监控"
        assert al_resp.data["adapter_type"] == "heartbeat"

        # 4. Recovery ping auto-resolves the alert & linked incident
        rec_ping = pub.post(
            f"/api/v1/ingest/heartbeat/{hb_key}/",
            {"collector": "ok"},
            format="json",
            HTTP_X_BUBUSENTRY_TOKEN=raw_token,
        )
        assert rec_ping.status_code == 200
        assert rec_ping.data["recovered"] is True
        hb.refresh_from_db()
        alert.refresh_from_db()
        inc = Incident.objects.get(pk=alert.incident_id)
        assert hb.status == HeartbeatStatus.ALIVE
        assert hb.active_alert_id is None
        assert alert.status == AlertStatus.RESOLVED
        assert inc.status == IncidentStatus.RESOLVED


@pytest.mark.django_db
class TestSprint11FlappingDetection:
    def test_flapping_disabled_by_default_and_suppresses_when_enabled(self, s11_env):
        admin_client = s11_env["admin_client"]
        ws = s11_env["ws"]
        integ = s11_env["integration"]

        # Create routing rule to verify suppression while flapping
        RoutingRule.objects.create(
            workspace=ws,
            name="抖动测试路由",
            priority=10,
            is_default=True,
            matchers=[],
            group_by_keys=["service"],
            target_type=RoutingTargetType.USERS,
            target_user_ids=[s11_env["admin"].id],
        )

        # Enable flapping policy via API (window=15m, threshold=3 transitions, cooldown=20m, suppress=True)
        p_resp = admin_client.patch(
            f"/api/v1/workspaces/{ws.id}/alert-policy/",
            {
                "policy": {
                    "flapping_enabled": True,
                    "flapping_window_minutes": 15,
                    "flapping_threshold": 3,
                    "flapping_cooldown_minutes": 20,
                    "flapping_suppress_notifications": True,
                }
            },
            format="json",
        )
        assert p_resp.status_code == 200
        assert p_resp.data["policy"]["flapping_enabled"] is True
        assert p_resp.data["policy"]["flapping_threshold"] == 3

        base_ev = {
            "fingerprint": "fp-flapping-test-001",
            "title": "API 延迟抖动",
            "description": "p99 latency spike",
            "severity": "P1",
            "host": "api-01",
            "labels": {"service": "checkout-api"},
        }

        # Initial fire (0 transitions)
        alert, _ = upsert_alert_from_event(integ, None, {**base_ev, "status": AlertStatus.FIRING})
        assert alert.is_flapping is False
        # Transition 1: firing -> resolved
        alert, _ = upsert_alert_from_event(integ, None, {**base_ev, "status": AlertStatus.RESOLVED})
        assert alert.is_flapping is False
        # Transition 2: resolved -> firing
        alert, _ = upsert_alert_from_event(integ, None, {**base_ev, "status": AlertStatus.FIRING})
        assert alert.is_flapping is False
        # Transition 3: firing -> resolved -> hits threshold 3 -> FLAPPING!
        alert, _ = upsert_alert_from_event(integ, None, {**base_ev, "status": AlertStatus.RESOLVED})
        assert alert.is_flapping is True
        assert AlertActionLog.objects.filter(
            alert=alert, action_type=AlertActionType.FLAPPING_DETECTED
        ).exists()

        # Re-fire while flapping: stays flapping and route_and_group_alert suppresses incident creation
        alert, _ = upsert_alert_from_event(integ, None, {**base_ev, "status": AlertStatus.FIRING})
        assert alert.is_flapping is True
        inc, created = route_and_group_alert(alert)
        assert inc is None and created is False

        # Filter API ?is_flapping=true returns this alert
        f_resp = admin_client.get("/api/v1/alerts/?is_flapping=true")
        assert f_resp.status_code == 200
        assert any(item["id"] == alert.id for item in f_resp.data["results"])

        # Simulate cooldown elapsed -> clear_expired_flapping_alerts clears flag
        old_ts = (timezone.now() - timedelta(minutes=30)).isoformat()
        Alert.objects.filter(pk=alert.pk).update(
            flapping_since=timezone.now() - timedelta(minutes=30),
            state_transitions_json=[old_ts],
        )
        cleared = clear_expired_flapping_alerts()
        assert cleared >= 1
        alert.refresh_from_db()
        assert alert.is_flapping is False


@pytest.mark.django_db
class TestSprint11DependencyTopologyAndCorrelation:
    def test_topology_crud_cmdb_sync_2hop_correlation_and_ai_context(self, s11_env):
        admin_client = s11_env["admin_client"]
        ws = s11_env["ws"]
        integ = s11_env["integration"]

        # 1. Self-loop rejected; create 2-hop chain: mysql-primary -> order-api -> checkout-web
        bad_edge = admin_client.post(
            "/api/v1/topology-edges/",
            {
                "upstream_key": "service",
                "upstream_value": "order-api",
                "downstream_key": "service",
                "downstream_value": "order-api",
            },
            format="json",
        )
        assert bad_edge.status_code == 400

        e1 = admin_client.post(
            "/api/v1/topology-edges/",
            {
                "upstream_key": "service",
                "upstream_value": "mysql-primary",
                "downstream_key": "service",
                "downstream_value": "order-api",
                "relation_type": "depends_on",
            },
            format="json",
        )
        assert e1.status_code == 201
        e2 = admin_client.post(
            "/api/v1/topology-edges/",
            {
                "upstream_key": "service",
                "upstream_value": "order-api",
                "downstream_key": "service",
                "downstream_value": "checkout-web",
                "relation_type": "calls",
            },
            format="json",
        )
        assert e2.status_code == 201

        # 2. CMDB sync derives hosted_on + depends_on edges
        cmdb_src = CmdbSyncSource.objects.create(
            workspace=ws, name="NetBox-S11", plugin_type="generic_http"
        )
        CmdbAsset.objects.create(
            workspace=ws,
            source=cmdb_src,
            external_id="asset-1",
            name="db-node-01",
            primary_ip="10.0.1.50",
            attributes={"service": "payment-api", "depends_on": ["redis-cache"]},
            mapped_labels={"cluster": "prod-cn"},
        )
        sync_resp = admin_client.post("/api/v1/topology-edges/sync-from-cmdb/")
        assert sync_resp.status_code == 200
        assert sync_resp.data["created"] >= 2
        assert TopologyEdge.objects.filter(
            workspace=ws,
            upstream_key="service",
            upstream_value="redis-cache",
            downstream_key="service",
            downstream_value="payment-api",
            source="cmdb",
        ).exists()

        # 3. Routing rule with topology_correlate_enabled=True & group_by_keys=["service"]
        RoutingRule.objects.create(
            workspace=ws,
            name="拓扑关联聚合路由",
            priority=10,
            is_default=True,
            matchers=[],
            group_by_keys=["service"],
            topology_correlate_enabled=True,
            topology_max_hops=2,
            topology_window_minutes=15,
            target_type=RoutingTargetType.USERS,
            target_user_ids=[s11_env["admin"].id],
        )

        # Alert 1 on upstream mysql-primary creates Incident #1
        a1, _ = upsert_alert_from_event(
            integ,
            None,
            {
                "fingerprint": "fp-topo-mysql",
                "title": "MySQL 主库连接池耗尽",
                "severity": "P0",
                "status": AlertStatus.FIRING,
                "host": "db-01",
                "labels": {"service": "mysql-primary"},
            },
        )
        inc1, created1 = route_and_group_alert(a1)
        assert inc1 is not None and created1 is True

        # Alert 2 on 2-hop downstream checkout-web (different group_key!) converges into inc1!
        a2, _ = upsert_alert_from_event(
            integ,
            None,
            {
                "fingerprint": "fp-topo-checkout",
                "title": "Checkout 下单接口 502 暴涨",
                "severity": "P1",
                "status": AlertStatus.FIRING,
                "host": "web-09",
                "labels": {"service": "checkout-web"},
            },
        )
        inc2, created2 = route_and_group_alert(a2)
        assert inc2 is not None and created2 is False
        assert inc2.id == inc1.id
        assert inc2.alert_count == 2
        assert inc2.timelines.filter(content__contains="拓扑关联归并告警").exists()

        # 4. Incident topology API highlights ONLY actual graph node mysql-primary as suspected root cause
        #    (unmapped host:db-01 / host:web-09 from CMDB key overlap MUST NOT pollute root_cause_nodes — GA-BUG-011)
        topo_resp = admin_client.get(f"/api/v1/incidents/{inc1.id}/topology/")
        assert topo_resp.status_code == 200
        assert topo_resp.data["has_topology"] is True
        assert topo_resp.data["root_cause_nodes"] == ["service:mysql-primary"]
        node_ids = {n["id"] for n in topo_resp.data["nodes"]}
        assert "host:db-01" not in node_ids and "host:web-09" not in node_ids

        # 4b. Two unrelated alerts sharing an unmapped host MUST NOT false-merge at 0 hops (GA-BUG-011)
        u1, _ = upsert_alert_from_event(
            integ,
            None,
            {
                "fingerprint": "fp-unmapped-host-1",
                "title": "未入拓扑服务 A 异常",
                "severity": "P2",
                "status": AlertStatus.FIRING,
                "host": "shared-unmapped-vm",
                "labels": {"service": "unmapped-svc-a"},
            },
        )
        inc_u1, _ = route_and_group_alert(u1)
        u2, _ = upsert_alert_from_event(
            integ,
            None,
            {
                "fingerprint": "fp-unmapped-host-2",
                "title": "未入拓扑服务 B 异常",
                "severity": "P2",
                "status": AlertStatus.FIRING,
                "host": "shared-unmapped-vm",
                "labels": {"service": "unmapped-svc-b"},
            },
        )
        inc_u2, _ = route_and_group_alert(u2)
        assert inc_u1 is not None and inc_u2 is not None and inc_u1.id != inc_u2.id
        u1_topo = admin_client.get(f"/api/v1/incidents/{inc_u1.id}/topology/")
        assert u1_topo.status_code == 200 and u1_topo.data["has_topology"] is False

        # 5. Workspace graph endpoint returns overlaid firing_alerts count & linked active_incidents
        g_resp = admin_client.get("/api/v1/topology-edges/graph/")
        assert g_resp.status_code == 200
        mysql_node = next(n for n in g_resp.data["nodes"] if n["id"] == "service:mysql-primary")
        assert mysql_node["firing_alerts"] >= 1
        assert any(item["id"] == inc1.id for item in mysql_node["active_incidents"])

        # 6. AI incident context automatically includes L2.5 topology RCA section
        ai_cfg = get_or_build_ai_settings(ws.id)
        ctx, prompt_md, _ = assemble_incident_context(inc1, ai_cfg)
        assert "topology" in ctx
        assert "service:mysql-primary" in prompt_md

    def test_multi_business_topology_views_and_shared_clearing_hub(self, s11_env):
        """
        Real-world enterprise scenario:
          - Business Graph A: 收单核心链路 (clearing-settlement -> acquiring-gateway)
          - Business Graph B: 商户平台链路 (clearing-settlement -> merchant-portal)
          - Verify per-business isolation, shared-hub annotation (`is_shared_hub`),
            and cross-business blast radius (`affected_graphs`) when `clearing-settlement` fails.
        """
        admin_client = s11_env["admin_client"]
        ws = s11_env["ws"]
        integ = s11_env["integration"]

        g_acq = admin_client.post(
            "/api/v1/topology-graphs/",
            {"name": "收单核心链路", "business_domain": "收单业务"},
            format="json",
        )
        assert g_acq.status_code == 201
        acq_id = g_acq.data["id"]

        g_mch = admin_client.post(
            "/api/v1/topology-graphs/",
            {"name": "商户平台链路", "business_domain": "商户服务"},
            format="json",
        )
        assert g_mch.status_code == 201
        mch_id = g_mch.data["id"]

        # Acquiring line edge & Merchant line edge both pass through `service:clearing-settlement`
        r1 = admin_client.post(
            "/api/v1/topology-edges/",
            {
                "graph": acq_id,
                "upstream_key": "service",
                "upstream_value": "clearing-settlement",
                "downstream_key": "service",
                "downstream_value": "acquiring-gateway",
                "relation_type": "depends_on",
            },
            format="json",
        )
        assert r1.status_code == 201
        r2 = admin_client.post(
            "/api/v1/topology-edges/",
            {
                "graph": mch_id,
                "upstream_key": "service",
                "upstream_value": "clearing-settlement",
                "downstream_key": "service",
                "downstream_value": "merchant-portal",
                "relation_type": "depends_on",
            },
            format="json",
        )
        assert r2.status_code == 201

        # 1. Per-business view for 收单核心链路 only contains 收单 nodes, but flags clearing-settlement as shared hub!
        acq_graph = admin_client.get(f"/api/v1/topology-edges/graph/?graph={acq_id}")
        assert acq_graph.status_code == 200
        acq_node_ids = {n["id"] for n in acq_graph.data["nodes"]}
        assert acq_node_ids == {"service:clearing-settlement", "service:acquiring-gateway"}
        hub = next(n for n in acq_graph.data["nodes"] if n["id"] == "service:clearing-settlement")
        assert hub["is_shared_hub"] is True
        assert any(sg["name"] == "商户平台链路" for sg in hub["shared_graphs"])

        # 2. Global merged view unites both business lines via the shared clearing-settlement hub
        global_graph = admin_client.get("/api/v1/topology-edges/graph/")
        assert global_graph.status_code == 200
        assert {n["id"] for n in global_graph.data["nodes"]} == {
            "service:clearing-settlement",
            "service:acquiring-gateway",
            "service:merchant-portal",
        }

        # 3. Cross-business correlation when clearing-settlement fails -> Incident shows BOTH affected business lines
        RoutingRule.objects.create(
            workspace=ws,
            name="全空间跨业务拓扑路由",
            priority=10,
            is_default=True,
            matchers=[],
            group_by_keys=["service"],
            topology_correlate_enabled=True,
            topology_max_hops=2,
            topology_window_minutes=15,
            topology_graph=None,
            target_type=RoutingTargetType.USERS,
            target_user_ids=[s11_env["admin"].id],
        )

        a_clr, _ = upsert_alert_from_event(
            integ,
            None,
            {
                "fingerprint": "fp-clr-down",
                "title": "清结算核心服务超时",
                "severity": "P0",
                "status": AlertStatus.FIRING,
                "labels": {"service": "clearing-settlement"},
            },
        )
        inc, _ = route_and_group_alert(a_clr)
        assert inc is not None

        a_acq, _ = upsert_alert_from_event(
            integ,
            None,
            {
                "fingerprint": "fp-acq-502",
                "title": "收单网关交易失败率飙升",
                "severity": "P1",
                "status": AlertStatus.FIRING,
                "labels": {"service": "acquiring-gateway"},
            },
        )
        inc_acq, _ = route_and_group_alert(a_acq)
        assert inc_acq.id == inc.id

        a_mch, _ = upsert_alert_from_event(
            integ,
            None,
            {
                "fingerprint": "fp-mch-502",
                "title": "商户门户结算查询报错",
                "severity": "P1",
                "status": AlertStatus.FIRING,
                "labels": {"service": "merchant-portal"},
            },
        )
        inc_mch, _ = route_and_group_alert(a_mch)
        assert inc_mch.id == inc.id

        topo_res = admin_client.get(f"/api/v1/incidents/{inc.id}/topology/")
        assert topo_res.status_code == 200
        assert "service:clearing-settlement" in topo_res.data["root_cause_nodes"]
        affected_names = {g["name"] for g in topo_res.data["affected_graphs"]}
        assert affected_names == {"收单核心链路", "商户平台链路"}
        assert "收单核心链路" in topo_res.data["summary_text"]
        assert "商户平台链路" in topo_res.data["summary_text"]
