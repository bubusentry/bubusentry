"""Sprint 9 End-to-End Tests:
- 9.1 Pluggable CMDB Sync Connectors (bubusentry.cmdb_plugins), Dry-Run Diff, Local Cache Upsert,
      Field Mapping Hot-Path Alert Enrichment & Cross-Source Routing Aggregation by CMDB Tags
- 9.2 Controllable Multi-Step SRE Agent Harness, Built-in Read-Only SRE Toolset,
      External MCP Server (JSON-RPC 2.0) & HTTP Read-Only Tools, Whitelist Guards & Eval Stats
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient

from apps.aiops.models import AgentToolSource, AiProvider, WorkspaceAiSettings
from apps.alerts.models import Alert, AlertSeverity
from apps.enrichments.engine import run_enrichment
from apps.enrichments.models import CmdbAsset, CmdbSyncSource
from apps.incidents.models import ChangeEvent, Incident, RoutingRule, RoutingTargetType
from apps.incidents.service import route_and_group_alert
from apps.integrations.models import Integration
from apps.workspace.models import Workspace, WorkspaceMember, WorkspaceRole

User = get_user_model()


def _make_mock_response(json_data, status_code=200, content_type="application/json"):
    resp = MagicMock()
    resp.status_code = status_code
    resp.headers = {"Content-Type": content_type}
    resp.json.return_value = json_data
    resp.text = str(json_data)
    resp.raise_for_status.return_value = None
    return resp


@pytest.mark.django_db
class TestSprint9CmdbAndAgentHarness:
    def setup_method(self):
        self.user = User.objects.create(
            username="sprint9_admin",
            name="Sprint9 Admin",
            is_superuser=True,
            is_staff=True,
            is_active=True,
        )
        self.user.set_password("Password123!")
        self.user.save()
        self.ws = Workspace.objects.create(name="Sprint9 Space", slug="sprint9-space")
        WorkspaceMember.objects.create(workspace=self.ws, user=self.user, role_code=WorkspaceRole.OWNER)
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.headers = {"HTTP_X_WORKSPACE_ID": str(self.ws.id)}

    def test_cmdb_plugins_sync_dry_run_enrichment_and_routing(self):
        # 1. Catalog lists all 4 built-in CMDB plugins
        cat_resp = self.client.get("/api/v1/enrichments/cmdb-plugins/", **self.headers)
        assert cat_resp.status_code == 200
        plugin_types = {p["plugin_type"] for p in cat_resp.json()["plugins"]}
        assert {"generic_http_cmdb", "blueking_cmdb", "netbox", "veops_cmdb"}.issubset(plugin_types)

        # 2. Create generic_http_cmdb source with secret authorization (encrypted at rest, masked on read)
        create_resp = self.client.post(
            "/api/v1/enrichments/cmdb-sources/",
            data={
                "name": "生产核心 CMDB",
                "plugin_type": "generic_http_cmdb",
                "config": {
                    "assets_url": "https://cmdb.corp.local/api/assets",
                    "authorization": "Bearer super_secret_cmdb_token_9999",
                    "items_path": "data",
                },
                "match_label_keys": ["instance", "host", "ip"],
                "field_mappings": {
                    "cmdb_app": "app",
                    "cmdb_rack": "location.rack",
                    "cmdb_owner": "owner",
                },
                "missing_asset_policy": "mark_stale",
                "is_active": True,
            },
            format="json",
            **self.headers,
        )
        assert create_resp.status_code == 201, create_resp.content
        src_data = create_resp.json()
        src_id = src_data["id"]
        assert "****" in src_data["config"]["authorization"]
        src_obj = CmdbSyncSource.objects.get(pk=src_id)
        assert src_obj.config["authorization"].startswith("enc::")

        # 3. Dry-Run preview does NOT persist assets
        mock_payload = {
            "data": [
                {
                    "id": "srv-001",
                    "hostname": "pay-node-01",
                    "ip": "10.10.1.11",
                    "app": "payment-core",
                    "owner": "alice",
                    "location": {"rack": "RACK-A08"},
                },
                {
                    "id": "srv-002",
                    "hostname": "pay-node-02",
                    "ip": "10.10.1.12",
                    "app": "payment-core",
                    "owner": "alice",
                    "location": {"rack": "RACK-A08"},
                },
            ]
        }
        with patch("apps.enrichments.cmdb_plugins.generic_http.requests.request") as mock_req:
            mock_req.return_value = _make_mock_response(mock_payload)
            dry_resp = self.client.post(
                f"/api/v1/enrichments/cmdb-sources/{src_id}/dry-run/",
                **self.headers,
            )
            assert dry_resp.status_code == 200
            dry_body = dry_resp.json()
            assert dry_body["mode"] == "dry_run"
            assert dry_body["status"] == "succeeded"
            assert dry_body["stats_json"]["created"] == 2
            assert CmdbAsset.objects.filter(source_id=src_id).count() == 0

            # 4. Real sync persists assets with pre-computed mapped_labels
            sync_resp = self.client.post(
                f"/api/v1/enrichments/cmdb-sources/{src_id}/sync-now/",
                **self.headers,
            )
            assert sync_resp.status_code == 200
            assert sync_resp.json()["stats_json"]["created"] == 2
            assert CmdbAsset.objects.filter(source_id=src_id, is_stale=False).count() == 2

            # Verify stale marking when srv-002 disappears on next sync
            mock_req.return_value = _make_mock_response({"data": [mock_payload["data"][0]]})
            sync2 = self.client.post(
                f"/api/v1/enrichments/cmdb-sources/{src_id}/sync-now/",
                **self.headers,
            )
            assert sync2.status_code == 200
            assert sync2.json()["stats_json"]["marked_stale"] == 1
            assert CmdbAsset.objects.get(source_id=src_id, external_id="srv-002").is_stale is True

            # Restore both assets for enrichment + routing test
            mock_req.return_value = _make_mock_response(mock_payload)
            self.client.post(f"/api/v1/enrichments/cmdb-sources/{src_id}/sync-now/", **self.headers)

        # 5. Hot-path enrichment (Prometheus instance with :9100 port stripped, zero external HTTP call!)
        ev1 = {"title": "Node CPU High", "labels": {"instance": "10.10.1.11:9100", "env": "prod"}}
        ev2 = {"title": "Disk IO Wait High", "labels": {"host": "pay-node-02", "env": "prod"}}
        res1 = run_enrichment(self.ws.id, ev1)
        res2 = run_enrichment(self.ws.id, ev2)
        assert res1["added_labels"]["cmdb_rack"] == "RACK-A08"
        assert res1["added_labels"]["cmdb_app"] == "payment-core"
        assert res2["added_labels"]["cmdb_rack"] == "RACK-A08"
        assert ev1["labels"]["cmdb_owner"] == "alice"

        # 6. Cross-source routing aggregates both alerts by enriched CMDB label `cmdb_rack` into ONE Incident
        integ = Integration.objects.create(
            workspace=self.ws,
            name="Prom",
            adapter_type="prometheus",
        )
        RoutingRule.objects.create(
            workspace=self.ws,
            name="按机柜聚合",
            priority=10,
            matchers=[{"key": "cmdb_rack", "op": "=", "value": "RACK-A08"}],
            target_type=RoutingTargetType.USERS,
            target_user_ids=[self.user.id],
            group_by_keys=["cmdb_rack"],
            is_active=True,
        )
        a1 = Alert.objects.create(
            workspace=self.ws,
            integration=integ,
            fingerprint="fp_s9_1",
            title=ev1["title"],
            severity=AlertSeverity.P1,
            labels_json=ev1["labels"],
            first_fired_at=timezone.now(),
            last_fired_at=timezone.now(),
        )
        a2 = Alert.objects.create(
            workspace=self.ws,
            integration=integ,
            fingerprint="fp_s9_2",
            title=ev2["title"],
            severity=AlertSeverity.P1,
            labels_json=ev2["labels"],
            first_fired_at=timezone.now(),
            last_fired_at=timezone.now(),
        )
        inc1, created1 = route_and_group_alert(a1)
        inc2, created2 = route_and_group_alert(a2)
        assert inc1 is not None and inc2 is not None
        assert created1 is True and created2 is False
        assert inc1.id == inc2.id

        # 7. Synced assets browser API
        assets_resp = self.client.get("/api/v1/enrichments/cmdb-assets/?search=pay-node", **self.headers)
        assert assets_resp.status_code == 200
        assert assets_resp.json()["count"] == 2

    def test_mcp_tool_discovery_whitelist_agent_harness_and_eval_stats(self):
        # Seed local CMDB asset + ChangeEvent for built-in SRE tools to find
        cmdb_src = CmdbSyncSource.objects.create(
            workspace=self.ws, name="CMDB", plugin_type="generic_http_cmdb", is_active=True
        )
        CmdbAsset.objects.create(
            workspace=self.ws,
            source=cmdb_src,
            external_id="node-99",
            name="db-master-01",
            primary_ip="10.20.0.9",
            hostname="db-master-01",
            mapped_labels={"cmdb_app": "orders-db", "cmdb_owner": "dba-li"},
            attributes={"rack": "R-09"},
        )
        ChangeEvent.objects.create(
            workspace=self.ws,
            title="升级 orders-db 参数 max_connections",
            service="orders-db",
            env="prod",
            version="v2.4.1",
            operator="bob",
            occurred_at=timezone.now(),
        )

        # 1. Create MCP Server tool source & run tools/list discovery
        mcp_resp = self.client.post(
            "/api/v1/aiops/agent-tools/",
            data={
                "name": "Prometheus MCP",
                "source_type": "mcp_http",
                "endpoint_url": "https://mcp.corp.local/mcp",
                "config": {"authorization": "Bearer mcp_secret_token_xyz"},
                "is_active": True,
            },
            format="json",
            **self.headers,
        )
        assert mcp_resp.status_code == 201
        mcp_id = mcp_resp.json()["id"]
        assert "****" in mcp_resp.json()["config"]["authorization"]

        with patch("apps.aiops.mcp_client.requests.post") as mock_mcp_post:
            mock_mcp_post.return_value = _make_mock_response(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": {
                        "tools": [
                            {
                                "name": "prom_query",
                                "description": "Execute read-only PromQL query",
                                "inputSchema": {
                                    "type": "object",
                                    "properties": {"expr": {"type": "string"}},
                                },
                                "annotations": {"readOnlyHint": True},
                            },
                            {
                                "name": "delete_pod",
                                "description": "Dangerous mutating tool",
                                "inputSchema": {"type": "object", "properties": {}},
                            },
                        ]
                    },
                }
            )
            disc_resp = self.client.post(
                f"/api/v1/aiops/agent-tools/{mcp_id}/discover-tools/",
                **self.headers,
            )
            assert disc_resp.status_code == 200
            tools = disc_resp.json()["tools"]
            assert len(tools) == 2
            by_name = {t["name"]: t for t in tools}
            assert by_name["prom_query"]["risk_flag"] is False
            assert by_name["delete_pod"]["risk_flag"] is True

        # Whitelist ONLY `prom_query` (NOT `delete_pod`)
        upd_resp = self.client.patch(
            f"/api/v1/aiops/agent-tools/{mcp_id}/",
            data={"allowed_tool_names": ["prom_query"]},
            format="json",
            **self.headers,
        )
        assert upd_resp.status_code == 200

        # Test HTTP read-only tool blocks mutating verb DELETE
        bad_http = AgentToolSource.objects.create(
            workspace=self.ws,
            name="Unsafe Tool",
            source_type="http_readonly",
            endpoint_url="https://k8s.corp.local/api",
            config={"method": "DELETE", "tool_name": "bad_delete"},
        )
        test_bad = self.client.post(
            f"/api/v1/aiops/agent-tools/{bad_http.id}/test-tool/",
            data={"tool_name": "bad_delete", "arguments": {}},
            format="json",
            **self.headers,
        )
        assert test_bad.status_code == 400
        assert "仅允许 GET / POST" in test_bad.json()["error"]

        # 2. Configure OpenAI provider + enable Agent Harness mode in WorkspaceAiSettings
        prov = AiProvider.objects.create(
            workspace=self.ws,
            name="DeepSeek Agent",
            plugin_type="openai_compatible",
            config={"base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat", "api_key": "sk-test"},
            is_default=True,
            is_active=True,
        )
        settings_resp = self.client.put(
            "/api/v1/aiops/settings/",
            data={
                "alert_primary_provider": prov.id,
                "agent_mode_enabled": True,
                "agent_max_steps": 4,
                "agent_max_duration_seconds": 30,
                "agent_token_budget": 10000,
                "agent_enabled_builtin_tools": ["query_cmdb_asset", "query_recent_changes"],
            },
            format="json",
            **self.headers,
        )
        assert settings_resp.status_code == 200
        assert settings_resp.json()["agent_mode_enabled"] is True

        # Create target alert
        integ = Integration.objects.create(
            workspace=self.ws, name="Prom2", adapter_type="prometheus"
        )
        alert = Alert.objects.create(
            workspace=self.ws,
            integration=integ,
            fingerprint="fp_agent_1",
            title="MySQL Connections Exhausted on 10.20.0.9",
            severity=AlertSeverity.P0,
            host="10.20.0.9",
            labels_json={"host": "10.20.0.9", "service": "orders-db"},
            first_fired_at=timezone.now(),
            last_fired_at=timezone.now(),
        )

        # 3. Mock 2-step Agent loop:
        #    Turn 1: LLM calls built-in `query_cmdb_asset` + MCP `prom_query` + blocked `delete_pod`
        #    Turn 2: LLM outputs final diagnosis report with SUGGESTED_TITLE
        turn1_llm = _make_mock_response(
            {
                "model": "deepseek-chat",
                "usage": {"prompt_tokens": 300, "completion_tokens": 80, "total_tokens": 380},
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {"name": "query_cmdb_asset", "arguments": '{"query": "10.20.0.9"}'},
                                },
                                {
                                    "id": "call_2",
                                    "type": "function",
                                    "function": {"name": "prom_query", "arguments": '{"expr": "mysql_threads_connected"}'},
                                },
                                {
                                    "id": "call_3",
                                    "type": "function",
                                    "function": {"name": "delete_pod", "arguments": "{}"},
                                },
                            ],
                        }
                    }
                ],
            }
        )
        turn2_llm = _make_mock_response(
            {
                "model": "deepseek-chat",
                "usage": {"prompt_tokens": 500, "completion_tokens": 120, "total_tokens": 620},
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "SUGGESTED_TITLE: 【生产-orders-db】数据库连接数打满\n\n### 根因\nCMDB 资产 `db-master-01` 连接数达 98%，且 10 分钟前执行了 `max_connections` 变更。",
                        }
                    }
                ],
            }
        )
        mcp_call_resp = _make_mock_response(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "content": [{"type": "text", "text": "mysql_threads_connected=980 token=sk-secret1234567890"}],
                    "isError": False,
                },
            }
        )

        llm_turns = iter([turn1_llm, turn2_llm])

        def _fake_post(url, *args, **kwargs):
            if "mcp.corp.local" in str(url):
                return mcp_call_resp
            return next(llm_turns)

        with patch("requests.post", side_effect=_fake_post):
            run_resp = self.client.post(
                "/api/v1/aiops/runs/run/",
                data={"target_type": "alert", "target_id": alert.id},
                format="json",
                **self.headers,
            )
            assert run_resp.status_code == 201, run_resp.content
            run_data = run_resp.json()
            assert run_data["status"] == "succeeded"
            assert run_data["agent_mode"] is True
            assert run_data["tool_steps_count"] == 3
            assert run_data["suggested_title"] == "【生产-orders-db】数据库连接数打满"
            assert run_data["usage_json"]["total_tokens"] == 1000

            traces = run_data["tool_trace_json"]
            assert traces[0]["tool_name"] == "query_cmdb_asset"
            assert traces[0]["ok"] is True
            assert "db-master-01" in traces[0]["result_preview"]
            assert traces[1]["tool_name"] == "prom_query"
            assert traces[1]["ok"] is True
            # Outbound redaction applied to MCP tool result!
            assert "[REDACTED_TOKEN]" in traces[1]["result_preview"]
            # Unapproved tool `delete_pod` was blocked by whitelist!
            assert traces[2]["tool_name"] == "delete_pod"
            assert traces[2]["ok"] is False
            assert traces[2]["source"] == "blocked"

        # 4. Submit positive feedback & adopt, then verify eval-stats dashboard API
        run_id = run_data["id"]
        fb_resp = self.client.post(
            f"/api/v1/aiops/runs/{run_id}/feedback/",
            data={"feedback": "up", "feedback_note": "CMDB 和 PromQL 证据非常准确"},
            format="json",
            **self.headers,
        )
        assert fb_resp.status_code == 200
        adopt_resp = self.client.post(f"/api/v1/aiops/runs/{run_id}/adopt/", **self.headers)
        assert adopt_resp.status_code == 200

        eval_resp = self.client.get("/api/v1/aiops/runs/eval-stats/", **self.headers)
        assert eval_resp.status_code == 200
        ev = eval_resp.json()
        assert ev["total"] == 1
        assert ev["succeeded"] == 1
        assert ev["adopted"] == 1
        assert ev["adoption_rate"] == 100.0
        assert ev["positive_rate"] == 100.0
        assert ev["agent_runs"] == 1
        assert ev["avg_tool_steps"] == 3.0
        assert ev["total_tokens"] == 1000
        assert len(ev["by_provider"]) == 1

    def test_blueking_direct_v3_and_veops_sha1_plugins(self):
        import hashlib
        from apps.enrichments.cmdb_plugins.blueking import BlueKingCmdbPlugin
        from apps.enrichments.cmdb_plugins.veops import VeOpsCmdbPlugin

        # 1. BlueKing ESB mode still requires bk_app_code/bk_app_secret; direct_v3 does not
        bk = BlueKingCmdbPlugin()
        with pytest.raises(ValueError, match="bk_app_code"):
            bk.validate_config({"api_mode": "esb", "api_base": "https://bkapi.corp.local/api/c/compapi/v2/cc"})

        v3_cfg = {
            "api_mode": "direct_v3",
            "api_base": "http://bk-cmdb.local:8080",
            "bk_username": "admin",
            "bk_supplier_account": "0",
            "bk_biz_id": "3",
        }
        bk.validate_config(v3_cfg)

        calls: list[tuple[str, dict, dict]] = []

        def fake_bk_post(url, json=None, headers=None, timeout=None):
            calls.append((url, json or {}, headers or {}))
            if url.endswith("/api/v3/biz/search/0"):
                return _make_mock_response(
                    {
                        "result": True,
                        "bk_error_code": 0,
                        "data": {"count": 1, "info": [{"bk_biz_id": 3, "bk_biz_name": "核心交易平台"}]},
                    }
                )
            if url.endswith("/api/v3/hosts/app/3/list_hosts_topo"):
                return _make_mock_response(
                    {
                        "result": True,
                        "bk_error_code": 0,
                        "data": {
                            "count": 1,
                            "info": [
                                {
                                    "host": {
                                        "bk_host_id": 101,
                                        "bk_host_innerip": "10.182.40.21",
                                        "bk_host_name": "order-gateway-01",
                                        "operator": "sre-alice",
                                        "bk_os_name": "Ubuntu 22.04",
                                        "bk_cloud_id": 0,
                                    },
                                    "topo": [
                                        {
                                            "bk_set_id": 4,
                                            "bk_set_name": "生产集群-华东",
                                            "module": [{"bk_module_id": 10, "bk_module_name": "支付网关"}],
                                        }
                                    ],
                                }
                            ],
                        },
                    }
                )
            raise AssertionError(f"Unexpected BlueKing URL: {url}")

        with patch("apps.enrichments.cmdb_plugins.blueking.requests.post", side_effect=fake_bk_post):
            ok, msg = bk.test_connection(v3_cfg)
            assert ok is True and "CC v3 直连" in msg
            res = bk.pull_assets(v3_cfg)
            assert len(res.assets) == 1
            a = res.assets[0]
            assert a.primary_ip == "10.182.40.21"
            assert a.hostname == "order-gateway-01"
            assert a.attributes["bk_biz_name"] == "核心交易平台"
            assert a.attributes["bk_set_name"] == "生产集群-华东"
            assert a.attributes["bk_module_name"] == "支付网关"
            assert calls[-1][2]["BK_USER"] == "admin"
            assert calls[-1][2]["HTTP_BLUEKING_SUPPLIER_ID"] == "0"

        # 2. VeOps SHA1 key+secret query signature + server_name fallback
        vo = VeOpsCmdbPlugin()
        vo_cfg = {
            "api_base": "http://veops.local:8090",
            "ci_type": "server",
            "api_key": "veops_key_01",
            "api_secret": "veops_sec_01",
        }
        seen_params: list[dict] = []

        def fake_vo_get(url, params=None, headers=None, timeout=None):
            seen_params.append(dict(params or {}))
            return _make_mock_response(
                {
                    "numfound": 1,
                    "total": 1,
                    "result": [
                        {
                            "_id": 5,
                            "server_name": "order-gateway-01",
                            "private_ip": "10.182.40.21",
                            "env": "prod",
                            "idc": "张江",
                            "op_duty": ["sre-alice"],
                        }
                    ],
                }
            )

        with patch("apps.enrichments.cmdb_plugins.veops.requests.get", side_effect=fake_vo_get):
            ok, msg = vo.test_connection(vo_cfg)
            assert ok is True and "1" in msg
            expected_sig = hashlib.sha1(
                "/api/v0.1/ci/sveops_sec_0151_type:server".encode("utf-8")
            ).hexdigest()
            assert seen_params[0]["_key"] == "veops_key_01"
            assert seen_params[0]["_secret"] == expected_sig
            vres = vo.pull_assets(vo_cfg)
            assert len(vres.assets) == 1
            assert vres.assets[0].hostname == "order-gateway-01"
            assert vres.assets[0].primary_ip == "10.182.40.21"

    def test_disabled_cmdb_source_rejects_manual_sync_now(self):
        src = CmdbSyncSource.objects.create(
            workspace=self.ws,
            name="已停用 CMDB 源",
            plugin_type="generic_http_cmdb",
            is_active=False,
        )
        resp = self.client.post(f"/api/v1/enrichments/cmdb-sources/{src.id}/sync-now/", **self.headers)
        assert resp.status_code == 400
