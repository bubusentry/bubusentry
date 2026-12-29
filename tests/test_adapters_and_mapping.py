import pytest

from apps.integrations.adapters import adapter_registry, get_adapter
from apps.integrations.mapping import (
    MappingValidationError,
    execute_mapping,
    merge_mapping_config,
    validate_mapping_config,
)


class TestAdaptersAndMappingEngine:
    def test_all_registered_adapters_split_and_map_sample_payloads(self):
        adapters = adapter_registry.list_all()
        assert len(adapters) >= 1
        for adapter in adapters:
            sample = adapter.sample_payload()
            sample_headers = adapter.sample_headers()
            default_cfg = adapter.default_mapping()

            # Default mapping itself must pass static validation
            validate_mapping_config(default_cfg)

            events = adapter.split_events(sample, sample_headers)
            assert len(events) >= 1, adapter.adapter_type

            for raw_ev in events:
                trace = execute_mapping(raw_ev, default_cfg, workspace_id=1, integration_id=10)
                norm = trace["normalized"]
                assert norm["title"], adapter.adapter_type
                assert norm["severity"] in {"P0", "P1", "P2", "P3", "P4"}, adapter.adapter_type
                assert norm["status"] in {"firing", "resolved"}, adapter.adapter_type
                assert len(norm["fingerprint"]) == 64, adapter.adapter_type
                assert isinstance(norm["labels"], dict), adapter.adapter_type

    def test_prometheus_batch_split_and_common_labels_merge(self):
        adapter = get_adapter("prometheus")
        events = adapter.split_events(adapter.sample_payload())
        assert len(events) == 2

        first = execute_mapping(events[0], adapter.default_mapping(), workspace_id=1, integration_id=2)
        second = execute_mapping(events[1], adapter.default_mapping(), workspace_id=1, integration_id=2)

        assert first["normalized"]["status"] == "firing"
        assert first["normalized"]["severity"] == "P0"
        assert first["normalized"]["labels"]["env"] == "prod"
        assert first["normalized"]["labels"]["cluster"] == "cn-shanghai-k8s-01"
        assert first["normalized"]["labels"]["service"] == "order-gateway"

        assert second["normalized"]["status"] == "resolved"
        assert second["normalized"]["severity"] == "P2"
        assert first["fingerprint"] != second["fingerprint"]

    def test_aliyun_dimensions_json_and_kv_string_parsing(self):
        adapter = get_adapter("aliyun")
        payload = adapter.sample_payload()
        ev1 = adapter.split_events(payload)[0]
        assert ev1["_dimensions"]["instanceId"] == "rm-bp1prodmysql01"

        payload_kv = dict(payload, dimensions="{instanceId=i-kv999, userId=42}", alertState="OK")
        ev2 = adapter.split_events(payload_kv)[0]
        mapped = execute_mapping(ev2, adapter.default_mapping(), workspace_id=1, integration_id=3)
        assert mapped["normalized"]["status"] == "resolved"
        assert mapped["normalized"]["labels"]["instanceId"] == "i-kv999"

    def test_aliyun_real_captured_cms1_metric_and_system_event_and_cms2(self):
        adapter = get_adapter("aliyun")
        cfg = adapter.default_mapping()

        # 1. Real captured CMS 1.0 SWAS metric webhook (literal "null" fields + dimensionsOriginal)
        cms1_real = {
            "alertName": "BubuSentry测试-轻量服务器CPU偏高",
            "alertState": "ALERT",
            "triggerLevel": "CRITICAL",
            "curValue": "99.97",
            "expression": "$Average >= 20",
            "metricName": "CPU使用率",
            "rawMetricName": "CPUUtilization",
            "namespace": "acs_swas",
            "instanceName": "null",
            "regionId": "null",
            "ruleId": "bubusentry_lab_swas_cpu",
            "dimensions": "{instanceId=2fda6d19814247b8ba77db522e92b01a, regionId=cn-beijing, userId=1637730056424026}",
            "dimensionsOriginal": '{"instanceId":"2fda6d19814247b8ba77db522e92b01a","regionId":"cn-beijing","userId":"1637730056424026"}',
            "timestamp": "1796136361248",
        }
        ev_m = adapter.split_events(cms1_real)[0]
        m = execute_mapping(ev_m, cfg, workspace_id=1, integration_id=3)["normalized"]
        assert m["severity"] == "P0"
        assert m["status"] == "firing"
        assert m["host"] == "2fda6d19814247b8ba77db522e92b01a"
        assert m["labels"]["region"] == "cn-beijing"
        assert m["labels"]["metric"] == "CPUUtilization"
        assert m["labels"]["aliyun_mode"] == "cms1_metric"
        assert "99.97" in m["description"]

        # 2. Real captured CMS 1.0 System Event (RDS Instance_Failover)
        cms1_sys_real = {
            "resourceId": "acs:rds:cn-beijing:1637730056424026:instance/<resource-id>",
            "product": "RDS",
            "ver": "1.0",
            "instanceName": "instanceName",
            "level": "WARN",
            "eventType": "Maintenance",
            "content": {
                "InstanceName": "rm-2ze0testd17",
                "instanceId": "rm-2ze0testd17",
                "publishTime": "2026-12-01T16:47:42+08:00",
                "extra": {
                    "reasonZh": "实例异常（主实例不可用）",
                    "impactZh": "实例发生闪断",
                },
            },
            "regionId": "cn-beijing",
            "eventTime": "20261201T224737.927+0800",
            "name": "Instance_Failover",
            "ruleName": "bubusentry_lab_sys_event",
            "id": "25e28491-480f-4207-8498-a8729c8dac3a",
            "status": "Executed",
        }
        ev_s = adapter.split_events(cms1_sys_real)[0]
        s = execute_mapping(ev_s, cfg, workspace_id=1, integration_id=3)["normalized"]
        assert s["title"] == "[RDS] Instance_Failover"
        assert s["severity"] == "P2"
        assert s["status"] == "firing"
        assert s["host"] == "rm-2ze0testd17"
        assert "主实例不可用" in s["description"]
        assert s["labels"]["product"] == "RDS"
        assert s["labels"]["aliyun_mode"] == "cms1_system_event"

        # 3. CloudMonitor 2.0 + SLS unified Incident webhook
        cms2_sls = {
            "incidentId": "inc-cms2-88991",
            "title": "SLS 支付服务 ERROR 日志突增",
            "state": "firing",
            "severity": "P1",
            "labels": {"env": "prod", "service": "payment-api", "project": "prod-sls", "logstore": "app-error"},
            "annotations": {"message": "5分钟内捕获 142 条 NullPointerException"},
            "events": [
                {
                    "alertName": "payment-error-burst",
                    "labels": {"instance": "172.24.21.183"},
                    "annotations": {"message": "5分钟内捕获 142 条 NullPointerException"},
                }
            ],
        }
        ev_2 = adapter.split_events(cms2_sls)[0]
        c2 = execute_mapping(ev_2, cfg, workspace_id=1, integration_id=3)["normalized"]
        assert c2["title"] == "SLS 支付服务 ERROR 日志突增"
        assert c2["severity"] == "P1"
        assert c2["status"] == "firing"
        assert c2["host"] == "172.24.21.183"
        assert c2["labels"]["project"] == "prod-sls"
        assert c2["labels"]["logstore"] == "app-error"
        assert c2["labels"]["aliyun_mode"] == "cms2"

        # 4. Multi-dimension CMS 1.0 metrics on SAME host (disk device=/dev/vda3 vs /dev/vdb1, ip, memory w/o regionId)
        disk_a = dict(
            cms1_real,
            ruleId="bubusentry_lab_swas_disk_use",
            rawMetricName="diskusage_utilization",
            curValue="12",
            dimensions="{instanceId=2fda6d19814247b8ba77db522e92b01a, regionId=cn-beijing, device=/dev/vda3}",
            dimensionsOriginal='{"instanceId":"2fda6d19814247b8ba77db522e92b01a","regionId":"cn-beijing","device":"/dev/vda3"}',
        )
        disk_b = dict(
            disk_a,
            dimensions="{instanceId=2fda6d19814247b8ba77db522e92b01a, regionId=cn-beijing, device=/dev/vdb1}",
            dimensionsOriginal='{"instanceId":"2fda6d19814247b8ba77db522e92b01a","regionId":"cn-beijing","device":"/dev/vdb1"}',
        )
        da = execute_mapping(adapter.split_events(disk_a)[0], cfg, workspace_id=1, integration_id=3)
        db = execute_mapping(adapter.split_events(disk_b)[0], cfg, workspace_id=1, integration_id=3)
        assert da["fingerprint"] != db["fingerprint"]  # Must NOT collide across devices
        assert da["normalized"]["labels"]["device"] == "/dev/vda3"
        assert "/dev/vda3" in da["normalized"]["description"]

        # 5. Real captured multi-product System Events: SLB (string content.content), ECS (ecsInstanceId+diskId), Redis (cloudEvent)
        slb_ev = {
            "product": "SLB",
            "name": "CertKeyExpired_1",
            "level": "WARN",
            "status": "normal",
            "instanceName": "instanceName",
            "resourceId": "cert-2ze9988",
            "content": {"content": "尊敬的用户，您的证书 cert-2ze9988 还有 1 天到期"},
        }
        slb_m = execute_mapping(adapter.split_events(slb_ev)[0], cfg, workspace_id=1, integration_id=3)["normalized"]
        assert slb_m["host"] == "cert-2ze9988"
        assert "1 天到期" in slb_m["description"]

        ecs_ev = {
            "product": "ECS",
            "name": "Disk:ErrorDetected:Executing",
            "level": "CRITICAL",
            "status": "Executing",
            "instanceName": "instanceName",
            "resourceId": "acs:ecs:cn-hangzhou:1637730056424026:instance/i-bp1abc",
            "content": {
                "eventId": "e-123",
                "ecsInstanceId": "i-bp1abc",
                "ecsInstanceName": "web-01",
                "diskId": "d-bp1disk99",
                "eventType": "ErrorDetected",
                "executeStartTime": "2026-12-01T05:55:36Z",
            },
        }
        ecs_m = execute_mapping(adapter.split_events(ecs_ev)[0], cfg, workspace_id=1, integration_id=3)["normalized"]
        assert ecs_m["host"] == "i-bp1abc"
        assert ecs_m["severity"] == "P0"
        assert ecs_m["labels"]["diskId"] == "d-bp1disk99"
        assert ecs_m["labels"]["region"] == "cn-hangzhou"

        redis_ev = {
            "product": "Redis",
            "name": "Instance:Exception.ProxyRespDecodeFail",
            "level": "WARN",
            "status": "Executed",
            "instanceName": "instanceName",
            "resourceId": "acs:redis:cn-shenzhen:1637730056424026:instance/r-w123",
            "content": {
                "instanceId": "r-w123",
                "reason": "redis proxy decode failed",
                "extra": {
                    "cloudEvent": {
                        "region": "cn-shenzhen",
                        "data": {"dbType": "redis", "detailReason": "ProxyRespDecodeFail"},
                    }
                },
            },
        }
        redis_m = execute_mapping(adapter.split_events(redis_ev)[0], cfg, workspace_id=1, integration_id=3)["normalized"]
        assert redis_m["host"] == "r-w123"
        assert "redis proxy decode failed" in redis_m["description"]
        assert redis_m["labels"]["db_type"] == "redis"
        assert redis_m["labels"]["region"] == "cn-shenzhen"

        # 6. Real captured SLS sls.builtin.cn default webhook (Chinese JSON keys + 2/4/6/8/10 severity + stable dedup)
        sls_cn_1 = {
            "阿里云账号": "1637730056424026",
            "告警规则名称": "BubuSentry测试-SLS支付错误日志告警",
            "告警严重度": 8,
            "告警标题": "SLS 支付服务 ERROR 日志告警 (payment-api)",
            "告警内容": "实例 172.24.21.183:8080 最近 2 分钟发现 3 条 ERROR 日志",
            "告警首次触发时间": "2026-12-02 23:22:13",
            "此次评估的触发时间": "2026-12-02 23:26:13",
            "触发告警的实例ID": "1c7aed3b50eb78b9-661a843601728-41e3cbe",
            "告警规则所在Project": "bubusentry-sls-lab-1637730056424026",
            "告警状态": "firing",
        }
        sls_cn_2 = dict(sls_cn_1, **{"触发告警的实例ID": "1c7aed3b50eb78b9-661a846f3cd94-44da53b"})
        s1 = execute_mapping(adapter.split_events(sls_cn_1)[0], cfg, workspace_id=1, integration_id=3)
        s2 = execute_mapping(adapter.split_events(sls_cn_2)[0], cfg, workspace_id=1, integration_id=3)
        assert s1["normalized"]["severity"] == "P1"  # SLS 8 -> P1
        assert s1["normalized"]["status"] == "firing"
        assert s1["normalized"]["title"] == "SLS 支付服务 ERROR 日志告警 (payment-api)"
        assert s1["normalized"]["labels"]["project"] == "bubusentry-sls-lab-1637730056424026"
        assert s1["normalized"]["labels"]["aliyun_mode"] == "sls_builtin"
        assert s1["fingerprint"] == s2["fingerprint"]  # Must dedup across per-evaluation alert_instance_id

        # 7. Real SLS raw alert JSON (`alert_type="sls_alert"`)
        sls_raw = {
            "alert_type": "sls_alert",
            "alert_id": "bubusentry-sls-error-alert",
            "alert_name": "BubuSentry测试-SLS支付错误日志告警",
            "project": "bubusentry-sls-lab-1637730056424026",
            "region": "cn-beijing",
            "severity": 10,
            "status": "firing",
            "labels": {"env": "prod", "team": "payments"},
            "annotations": {
                "title": "SLS 支付服务 ERROR 日志告警 (payment-api)",
                "desc": "实例 172.24.21.183:8080 发现 3 条 ERROR 日志",
            },
            "fire_results": [{"err_cnt": "3", "instance": "172.24.21.183:8080", "service": "payment-api"}],
            "results": [{"store": "app-logs"}],
        }
        sr = execute_mapping(adapter.split_events(sls_raw)[0], cfg, workspace_id=1, integration_id=3)["normalized"]
        assert sr["severity"] == "P0"  # SLS 10 -> P0
        assert sr["host"] == "172.24.21.183:8080"
        assert sr["labels"]["logstore"] == "app-logs"
        assert sr["labels"]["team"] == "payments"
        assert sr["labels"]["aliyun_mode"] == "sls_raw"

    def test_regex_named_group_label_extraction(self):
        adapter = get_adapter("zabbix")
        merged = merge_mapping_config(
            adapter.default_mapping(),
            {
                "regex_extractors": [
                    {
                        "source_field": "title",
                        "pattern": r"^\[(?P<extracted_env>\w+)\]\s+(?P<extracted_svc>[\w-]+)",
                    }
                ]
            },
        )
        validate_mapping_config(merged)
        ev = adapter.split_events(adapter.sample_payload())[0]
        trace = execute_mapping(ev, merged, workspace_id=1, integration_id=4)
        assert trace["labels"]["extracted_env"] == "prod"
        assert trace["labels"]["extracted_svc"] == "payment-api"
        assert trace["regex_matches"][0]["matched"] is True

    def test_static_validation_rejects_bad_jmespath_and_regex(self):
        with pytest.raises(MappingValidationError) as exc_jmes:
            validate_mapping_config({"fields": {"title": "foo..bar["}})
        assert "fields.title" in exc_jmes.value.errors

        with pytest.raises(MappingValidationError) as exc_re:
            validate_mapping_config(
                {"regex_extractors": [{"source_field": "title", "pattern": "(unclosed"}]}
            )
        assert "regex_extractors[0].pattern" in exc_re.value.errors

        with pytest.raises(MappingValidationError) as exc_unnamed:
            validate_mapping_config(
                {"regex_extractors": [{"source_field": "title", "pattern": r"\d+"}]}
            )
        assert "regex_extractors[0].pattern" in exc_unnamed.value.errors

        with pytest.raises(MappingValidationError) as exc_sev:
            validate_mapping_config({"severity_map": {"high": "CRITICAL_INVALID"}})
        assert "severity_map.high" in exc_sev.value.errors

    def test_fingerprint_isolated_per_workspace(self):
        adapter = get_adapter("webhook")
        ev = adapter.split_events(adapter.sample_payload())[0]
        m1 = execute_mapping(ev, adapter.default_mapping(), workspace_id=1, integration_id=1)
        m2 = execute_mapping(ev, adapter.default_mapping(), workspace_id=2, integration_id=1)
        assert m1["dedup_key"] == m2["dedup_key"]
        assert m1["fingerprint"] != m2["fingerprint"]

    def test_adapter_registry_metadata_contract_for_all_registered_adapters(self):
        metas = adapter_registry.list_metadata()
        assert len(metas) >= 1
        seen_types = set()
        for meta in metas:
            atype = meta["adapter_type"]
            assert atype and atype not in seen_types
            seen_types.add(atype)
            assert meta["display_name"]
            assert meta["icon_key"]
            assert isinstance(meta["capabilities"], list)
            assert isinstance(meta["auth_modes"], list) and len(meta["auth_modes"]) >= 1
            assert any(m["key"] == meta["default_auth_mode"] for m in meta["auth_modes"])
            assert isinstance(meta["config_schema"], list)
            assert isinstance(meta["default_mapping"], dict)
            assert meta["sample_payload"] is not None

    def test_four_dedicated_aliyun_plugins_end_to_end(self):
        # 1. aliyun_sls (real sls.builtin.cn payload + dedup across per-eval alert_instance_id)
        sls = get_adapter("aliyun_sls")
        sls_ev = sls.split_events(sls.sample_payload())[0]
        sls_n = execute_mapping(sls_ev, sls.default_mapping(), workspace_id=1, integration_id=11)["normalized"]
        assert sls_n["severity"] == "P1"
        assert sls_n["labels"]["source"] == "aliyun_sls"
        assert sls_n["labels"]["project"] == "prod-payment-logs-cn-beijing"

        # 2. aliyun_arms (Alertmanager-compatible with _aliyun_arms_involvedObject_name)
        arms = get_adapter("aliyun_arms")
        arms_ev = arms.split_events(arms.sample_payload())[0]
        arms_n = execute_mapping(arms_ev, arms.default_mapping(), workspace_id=1, integration_id=12)["normalized"]
        assert arms_n["severity"] == "P0"
        assert arms_n["host"] == "order-service-7d9f8b6c4-x2k9p"
        assert arms_n["labels"]["source"] == "aliyun_arms"
        assert arms_n["labels"]["service"] == "order-service"

        # 3. aliyun_cms2 (CloudMonitor 2.0 unified Incident + events[])
        cms2 = get_adapter("aliyun_cms2")
        cms2_ev = cms2.split_events(cms2.sample_payload())[0]
        cms2_n = execute_mapping(cms2_ev, cms2.default_mapping(), workspace_id=1, integration_id=13)["normalized"]
        assert cms2_n["severity"] == "P1"
        assert cms2_n["host"] == "172.24.21.183"
        assert cms2_n["labels"]["source"] == "aliyun_cms2"
        assert cms2_n["labels"]["incident_id"] == "inc-cms2-20261202-001"
        assert cms2_n["labels"]["logstore"] == "app-error"


@pytest.mark.django_db
def test_dropin_inbound_adapter_plugin_discovery_and_end_to_end_ingest(
    tmp_path, settings, client_for, alice, workspace_a
):
    from apps.integrations.adapters import adapter_registry

    plugin_file = tmp_path / "huawei_ces.py"
    plugin_file.write_text(
        """
from apps.integrations.adapters.base import BaseAlertAdapter

class HuaweiCESAdapter(BaseAlertAdapter):
    adapter_type = "huawei_ces"
    display_name = "华为云云监控 (CES)"
    description = "现场实施动态挂载的华为云 CES 适配器插件。"
    category = "公有云监控"
    icon_key = "webhook"
    accent_color = "#CF0A2C"
    version = "1.2.0"

    def split_events(self, payload, headers=None):
        return [payload] if isinstance(payload, dict) else []

    def default_mapping(self):
        return {
            "fields": {
                "title": "alarm_name",
                "description": "message",
                "host": "resource_id",
                "severity": "alarm_level",
                "status": "alarm_status",
            },
            "severity_map": {"1": "P0", "2": "P1", "3": "P2"},
            "status_map": {"alarm": "firing", "ok": "resolved"},
        }

    def sample_payload(self):
        return {
            "alarm_name": "ECS CPU 过载",
            "alarm_level": "1",
            "alarm_status": "alarm",
            "resource_id": "ecs-hw-01",
            "message": "CPU 达到 98%",
        }
""",
        encoding="utf-8",
    )

    settings.BUBUSENTRY_ADAPTER_PLUGINS_DIR = str(tmp_path)
    try:
        adapter_registry.reload()
        c = client_for(alice, workspace_a.id)

        # 1. Plugin catalog API automatically exposes the drop-in adapter with self-describing metadata
        r_meta = c.get("/api/v1/integrations/adapters/")
        assert r_meta.status_code == 200
        by_type = {a["adapter_type"]: a for a in r_meta.data["adapters"]}
        assert "huawei_ces" in by_type
        assert by_type["huawei_ces"]["source"] == "dropin"
        assert by_type["huawei_ces"]["accent_color"] == "#CF0A2C"
        assert by_type["huawei_ces"]["display_name"] == "华为云云监控 (CES)"

        # 2. Creating an Integration with the third-party adapter_type succeeds without DB choice errors
        r_create = c.post(
            "/api/v1/integrations/",
            {
                "name": "生产华为云 CES",
                "adapter_type": "huawei_ces",
                "auth_mode": "token_header",
            },
            format="json",
        )
        assert r_create.status_code == 201
        assert r_create.data["adapter_display_name"] == "华为云云监控 (CES)"
        integ_id = r_create.data["id"]

        # 3. Online Dry-Run executes the third-party plugin's split + mapping cleanly
        r_dry = c.post(
            f"/api/v1/integrations/{integ_id}/dry-run/",
            {"payload": by_type["huawei_ces"]["sample_payload"]},
            format="json",
        )
        assert r_dry.status_code == 200
        assert r_dry.data["events"][0]["normalized"]["title"] == "ECS CPU 过载"
        assert r_dry.data["events"][0]["normalized"]["severity"] == "P0"
        assert r_dry.data["events"][0]["normalized"]["host"] == "ecs-hw-01"

        # 4. Unregistered adapter_type is cleanly rejected with 400
        r_bad = c.post(
            "/api/v1/integrations/",
            {"name": "非法适配器", "adapter_type": "nonexistent_vendor"},
            format="json",
        )
        assert r_bad.status_code == 400
    finally:
        settings.BUBUSENTRY_ADAPTER_PLUGINS_DIR = ""
        adapter_registry.reload()
