import hashlib
import hmac
import json

import pytest
from rest_framework.test import APIClient

from apps.alerts.models import RawEvent, RawEventStatus
from apps.integrations.adapters import adapter_registry, get_adapter
from apps.integrations.models import AuthMode, Integration
from core.system.models import OperationLog


@pytest.mark.django_db(transaction=True)
class TestIntegrationsIngestAndDryRun:
    def _create_integration(self, client_for, user, workspace, **overrides):
        payload = {
            "name": "Prod Prometheus",
            "adapter_type": "prometheus",
            "auth_mode": AuthMode.TOKEN_HEADER,
            "rate_limit_rpm": 60,
        }
        payload.update(overrides)
        resp = client_for(user, workspace.id).post(
            "/api/v1/integrations/",
            payload,
            format="json",
        )
        assert resp.status_code == 201, resp.data
        return resp.data

    def test_integration_crud_secret_lifecycle_and_workspace_isolation(
        self, client_for, alice, bob, workspace_a, workspace_b
    ):
        created = self._create_integration(client_for, alice, workspace_a)
        assert created["plain_secret"].startswith("bs_sec_")
        assert created["secret_preview"] != created["plain_secret"]
        assert "/api/v1/ingest/" in created["webhook_url"]

        # Subsequent GET must NOT leak plaintext secret
        detail = client_for(alice, workspace_a.id).get(f"/api/v1/integrations/{created['id']}/")
        assert detail.status_code == 200
        assert "plain_secret" not in detail.data or detail.data.get("plain_secret") is None

        # Rotate secret returns a fresh bs_sec_ plaintext secret
        rotated = client_for(alice, workspace_a.id).post(
            f"/api/v1/integrations/{created['id']}/rotate-secret/"
        )
        assert rotated.status_code == 200
        assert rotated.data["plain_secret"].startswith("bs_sec_")
        assert rotated.data["plain_secret"] != created["plain_secret"]

        # Legacy ah_sec_ secret stored on an existing integration MUST remain accepted on ingest
        from apps.integrations.crypto import encrypt_secret, hash_secret
        from apps.integrations.models import Integration

        legacy_secret = "ah_sec_legacyTokenKeepWorking123456"
        legacy_created = self._create_integration(
            client_for,
            alice,
            workspace_a,
            name="Legacy Secret Source",
        )
        Integration.objects.filter(pk=legacy_created["id"]).update(
            secret_hash=hash_secret(legacy_secret),
            secret_encrypted=encrypt_secret(legacy_secret),
        )
        ingest_resp = APIClient().post(
            f"/api/v1/ingest/{legacy_created['integration_key']}/",
            get_adapter("prometheus").sample_payload(),
            format="json",
            HTTP_X_BUBUSENTRY_TOKEN=legacy_secret,
        )
        assert ingest_resp.status_code == 202, ingest_resp.data

        # Bob in workspace_b cannot see or touch Alice's integration
        bob_list = client_for(bob, workspace_b.id).get("/api/v1/integrations/")
        assert bob_list.status_code == 200
        assert bob_list.data["count"] == 0

        bob_detail = client_for(bob, workspace_b.id).get(f"/api/v1/integrations/{created['id']}/")
        assert bob_detail.status_code == 404

    def test_invalid_mapping_config_rejected_on_save(self, client_for, alice, workspace_a):
        resp = client_for(alice, workspace_a.id).post(
            "/api/v1/integrations/",
            {
                "name": "Broken Mapping",
                "adapter_type": "webhook",
                "mapping_config": {"fields": {"title": "a[invalid"}},
            },
            format="json",
        )
        assert resp.status_code == 400
        assert "mapping_config" in resp.data

    def test_adapters_metadata_endpoint(self, client_for, alice):
        resp = client_for(alice).get("/api/v1/integrations/adapters/")
        assert resp.status_code == 200
        expected_types = {a.adapter_type for a in adapter_registry.list_all()}
        types = {item["adapter_type"] for item in resp.data["adapters"]}
        assert types == expected_types
        assert len(types) >= 1
        for item in resp.data["adapters"]:
            assert item["display_name"]
            assert item["default_auth_mode"]
            assert isinstance(item["auth_modes"], list) and len(item["auth_modes"]) >= 1
            assert isinstance(item["config_schema"], list)

    def test_dry_run_debugger_executes_without_persisting(self, client_for, alice, workspace_a):
        created = self._create_integration(client_for, alice, workspace_a, adapter_type="prometheus")
        sample = get_adapter("prometheus").sample_payload()

        resp = client_for(alice, workspace_a.id).post(
            f"/api/v1/integrations/{created['id']}/dry-run/",
            {
                "payload": sample,
                "mapping_config_override": {
                    "static_labels": {"source": "prometheus", "team": "sre-core"}
                },
            },
            format="json",
        )
        assert resp.status_code == 200
        assert resp.data["dry_run"] is True
        assert resp.data["persisted"] is False
        assert resp.data["split_count"] == 2
        assert resp.data["events"][0]["normalized"]["labels"]["team"] == "sre-core"
        assert RawEvent.objects.count() == 0

    def test_ingest_token_header_and_celery_pipeline_and_middleware_bypass(
        self, client_for, alice, workspace_a
    ):
        created = self._create_integration(
            client_for,
            alice,
            workspace_a,
            adapter_type="prometheus",
            auth_mode=AuthMode.TOKEN_HEADER,
        )
        ingest_url = f"/api/v1/ingest/{created['integration_key']}/"
        sample = get_adapter("prometheus").sample_payload()
        anon = APIClient()

        # Missing/invalid token -> 401
        bad = anon.post(ingest_url, sample, format="json")
        assert bad.status_code == 401

        # Valid token -> 202 Accepted + Celery task processes RawEvent -> done
        OperationLog.objects.all().delete()
        ok = anon.post(
            ingest_url,
            sample,
            format="json",
            HTTP_X_BUBUSENTRY_TOKEN=created["plain_secret"],
        )
        assert ok.status_code == 202
        assert ok.data["status"] == "accepted"

        # ApiLoggingMiddleware must be completely bypassed on /api/v1/ingest/
        assert OperationLog.objects.count() == 0

        raw_event = RawEvent.objects.get(pk=ok.data["event_id"])
        assert raw_event.process_status == RawEventStatus.DONE
        assert raw_event.event_count == 2
        assert len(raw_event.normalized_events) == 2
        assert raw_event.normalized_events[0]["severity"] == "P0"
        assert raw_event.headers.get("X-Bubusentry-Token", "***") == "***"

        # Verify raw-events inspection API
        re_resp = client_for(alice, workspace_a.id).get(
            f"/api/v1/integrations/{created['id']}/raw-events/"
        )
        assert re_resp.status_code == 200
        assert re_resp.data["count"] == 1

    def test_ingest_hmac_sha256_and_token_query(self, client_for, alice, workspace_a):
        # 1. HMAC-SHA256
        hmac_int = self._create_integration(
            client_for,
            alice,
            workspace_a,
            name="HMAC Webhook",
            adapter_type="webhook",
            auth_mode=AuthMode.HMAC_SHA256,
        )
        url = f"/api/v1/ingest/{hmac_int['integration_key']}/"
        body_bytes = json.dumps(get_adapter("webhook").sample_payload()).encode("utf-8")
        sig = hmac.new(hmac_int["plain_secret"].encode("utf-8"), body_bytes, hashlib.sha256).hexdigest()

        anon = APIClient()
        bad = anon.post(url, data=body_bytes, content_type="application/json", HTTP_X_BUBUSENTRY_SIGNATURE="sha256=deadbeef")
        assert bad.status_code == 401

        ok = anon.post(
            url,
            data=body_bytes,
            content_type="application/json",
            HTTP_X_BUBUSENTRY_SIGNATURE=f"sha256={sig}",
        )
        assert ok.status_code == 202

        # 2. Token Query
        q_int = self._create_integration(
            client_for,
            alice,
            workspace_a,
            name="Aliyun CMS",
            adapter_type="aliyun",
            auth_mode=AuthMode.TOKEN_QUERY,
        )
        q_url = f"/api/v1/ingest/{q_int['integration_key']}/?token={q_int['plain_secret']}"
        q_ok = anon.post(q_url, get_adapter("aliyun").sample_payload(), format="json")
        assert q_ok.status_code == 202

        # 3. Real Aliyun CMS 1.0 x-www-form-urlencoded form payload
        form_resp = anon.post(
            q_url,
            data=(
                "alertName=SWAS+CPU&alertState=ALERT&triggerLevel=CRITICAL"
                "&curValue=99.97&expression=%24Average+%3E%3D+20"
                "&instanceName=null&regionId=null&namespace=acs_swas&rawMetricName=CPUUtilization"
                "&dimensions=%7BinstanceId%3D2fda6d19814247b8ba77db522e92b01a%2C+regionId%3Dcn-beijing%7D"
                "&ruleId=bubusentry_lab_swas_cpu"
            ),
            content_type="application/x-www-form-urlencoded; charset=UTF-8",
        )
        assert form_resp.status_code == 202, form_resp.data
        raw_ev = RawEvent.objects.get(pk=form_resp.data["event_id"])
        assert isinstance(raw_ev.payload, dict)
        assert raw_ev.payload["alertState"] == "ALERT"
        assert raw_ev.payload["curValue"] == "99.97"

    def test_ingest_rate_limiting_and_disabled_integration(self, client_for, alice, workspace_a):
        created = self._create_integration(
            client_for,
            alice,
            workspace_a,
            name="Rate Limited Zabbix",
            adapter_type="zabbix",
            auth_mode=AuthMode.NONE,
            rate_limit_rpm=2,
        )
        url = f"/api/v1/ingest/{created['integration_key']}/"
        sample = get_adapter("zabbix").sample_payload()
        anon = APIClient()

        assert anon.post(url, sample, format="json").status_code == 202
        assert anon.post(url, sample, format="json").status_code == 202
        limited = anon.post(url, sample, format="json")
        assert limited.status_code == 429
        assert "Retry-After" in limited

        # Disable integration -> 403
        Integration.objects.filter(pk=created["id"]).update(is_active=False)
        disabled = anon.post(url, sample, format="json")
        assert disabled.status_code == 403

    def test_custom_webhook_url_and_secret_editing(self, client_for, alice, bob, workspace_a):
        created = self._create_integration(
            client_for,
            alice,
            workspace_a,
            name="Editable Prometheus",
            adapter_type="prometheus",
            auth_mode=AuthMode.TOKEN_HEADER,
        )
        client = client_for(alice, workspace_a.id)

        # Reveal secret (Admin OK, non-member forbidden)
        reveal = client.get(f"/api/v1/integrations/{created['id']}/reveal-secret/")
        assert reveal.status_code == 200
        assert reveal.data["plain_secret"] == created["plain_secret"]

        # Update via PATCH with custom webhook_url (extracts custom integration_key) & custom secret
        patched = client.patch(
            f"/api/v1/integrations/{created['id']}/",
            {
                "name": "Prod Prom Renamed",
                "webhook_url": "https://alert.corp.local/api/v1/ingest/prod-k8s-prom/",
                "secret": "my_custom_token_2026",
            },
            format="json",
        )
        assert patched.status_code == 200, patched.data
        assert patched.data["name"] == "Prod Prom Renamed"
        assert patched.data["integration_key"] == "prod-k8s-prom"
        assert patched.data["webhook_url"] == "https://alert.corp.local/api/v1/ingest/prod-k8s-prom/"
        assert patched.data["plain_secret"] == "my_custom_token_2026"

        # Ingest works immediately with new custom integration_key & new custom secret
        anon = APIClient()
        sample = get_adapter("prometheus").sample_payload()
        bad = anon.post(
            "/api/v1/ingest/prod-k8s-prom/",
            sample,
            format="json",
            HTTP_X_BUBUSENTRY_TOKEN=created["plain_secret"],
        )
        assert bad.status_code == 401
        ok = anon.post(
            "/api/v1/ingest/prod-k8s-prom/",
            sample,
            format="json",
            HTTP_X_BUBUSENTRY_TOKEN="my_custom_token_2026",
        )
        assert ok.status_code == 202

        # Rotate-secret also supports custom secret + custom webhook_url
        rot = client.post(
            f"/api/v1/integrations/{created['id']}/rotate-secret/",
            {
                "webhook_url": "http://localhost:8000/api/v1/ingest/prod-k8s-prom-v2/",
                "secret": "rotated_custom_secret_999",
            },
            format="json",
        )
        assert rot.status_code == 200
        assert rot.data["integration_key"] == "prod-k8s-prom-v2"
        assert rot.data["plain_secret"] == "rotated_custom_secret_999"

    def test_openapi_schema_endpoint(self, client_for, alice):
        resp = client_for(alice).get("/api/schema/")
        assert resp.status_code == 200
