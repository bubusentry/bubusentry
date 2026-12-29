"""Sprint 5 Module 3 tests: Request-Id middleware, Scoped API Keys (AK), Pluggable Outbound Connectors & Replay."""
import hashlib
import hmac
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.incidents.models import IncidentTimeline
from apps.incidents.service import create_manual_incident, resolve_incident
from apps.openplatform.models import OutboundDelivery, OutboundDeliveryStatus, WorkspaceApiKey


@pytest.mark.django_db
class TestRequestIdAndScopedApiKeys:
    def test_request_id_middleware_propagates_and_generates(self, client_for, alice):
        c = client_for(alice)
        r1 = c.get("/api/v1/openplatform/catalog/")
        assert r1.status_code == 200
        assert r1["X-Request-Id"].startswith("req_")

        r2 = c.get("/api/v1/openplatform/catalog/", HTTP_X_REQUEST_ID="trace-custom-123")
        assert r2.status_code == 200
        assert r2["X-Request-Id"] == "trace-custom-123"

    def test_scoped_api_key_lifecycle_scope_and_workspace_isolation(
        self, client_for, alice, workspace_a, workspace_b
    ):
        admin_c = client_for(alice, workspace_a.id)

        # 1. Issue an AK with only `silences:write` and `alerts:read`
        r_create = admin_c.post(
            "/api/v1/openplatform/api-keys/",
            {
                "name": "CI/CD 发布静默密钥",
                "workspace_role": "member",
                "scopes": ["silences:write", "alerts:read"],
            },
            format="json",
        )
        assert r_create.status_code == 201
        raw_key = r_create.data["raw_key"]
        ak_id = r_create.data["id"]
        assert raw_key and raw_key.startswith("bs_live_")

        # Subsequent GET never exposes plaintext raw_key
        r_get = admin_c.get(f"/api/v1/openplatform/api-keys/{ak_id}/")
        assert r_get.status_code == 200
        assert r_get.data["raw_key"] is None

        # 2. Authenticate via X-BubuSentry-Api-Key and Authorization: Bearer bs_live_*
        ak_client = APIClient()
        ak_client.credentials(HTTP_X_BUBUSENTRY_API_KEY=raw_key)
        assert ak_client.get("/api/v1/alerts/").status_code == 200

        bearer_client = APIClient()
        bearer_client.credentials(HTTP_AUTHORIZATION=f"Bearer {raw_key}")
        assert bearer_client.get("/api/v1/alerts/").status_code == 200

        # 2b. Backward compatibility: legacy ah_live_* key MUST still authenticate via Bearer & header
        from apps.openplatform.models import WorkspaceApiKey, hash_api_key

        legacy_raw = "ah_live_legacyCompatKey1234567890"
        WorkspaceApiKey.objects.create(
            workspace=workspace_a,
            name="Legacy Compat AK",
            key_prefix=legacy_raw[:16],
            key_hash=hash_api_key(legacy_raw),
            scopes=["alerts:read"],
            workspace_role="member",
            created_by=alice,
        )
        legacy_bearer = APIClient()
        legacy_bearer.credentials(HTTP_AUTHORIZATION=f"Bearer {legacy_raw}")
        assert legacy_bearer.get("/api/v1/alerts/").status_code == 200

        # 2c. Dual-prefix secret redaction (AIOps default regex & common sanitize_secret_text)
        import re
        from apps.aiops.models import default_redaction_rules
        from apps.common.secrets import sanitize_secret_text

        token_pattern = re.compile(default_redaction_rules()[0]["pattern"])
        sample_text = (
            f"keys: {raw_key} {legacy_raw} "
            "bs_sec_newSecretToken123456 ah_sec_oldSecretToken123456"
        )
        redacted_ai = token_pattern.sub("[REDACTED_TOKEN]", sample_text)
        scrubbed_common = sanitize_secret_text(sample_text)
        for leak in (raw_key, legacy_raw, "bs_sec_newSecretToken123456", "ah_sec_oldSecretToken123456"):
            assert leak not in redacted_ai, f"AIOps redaction leaked {leak}"
            assert leak not in scrubbed_common, f"sanitize_secret_text leaked {leak}"

        # Allowed: create silence rule
        r_silence = ak_client.post(
            "/api/v1/silences/",
            {
                "name": "发版自动静默",
                "mode": "eternal",
                "matchers": [{"key": "env", "op": "=", "value": "prod"}],
                "reason": "GitLab CI 发布窗口",
            },
            format="json",
        )
        assert r_silence.status_code == 201

        # Forbidden: lacks `incidents:read` scope -> 403
        assert ak_client.get("/api/v1/incidents/").status_code == 403

        # Forbidden: workspace AK cannot access /api/system/ (bubusentry wraps PermissionDenied in code=4000 ErrorResponse)
        r_sys = ak_client.get("/api/system/user/")
        assert r_sys.status_code == 403 or (
            r_sys.data.get("code") == 4000 and "无权访问系统管理接口" in str(r_sys.data.get("msg"))
        )

        # Forbidden: cross-workspace header tampering -> 403
        cross_client = APIClient()
        cross_client.credentials(
            HTTP_X_BUBUSENTRY_API_KEY=raw_key,
            HTTP_X_WORKSPACE_ID=str(workspace_b.id),
        )
        assert cross_client.get("/api/v1/alerts/").status_code == 403

        # 3. Rotate AK: old key immediately rejected (401), new key works via Bearer
        r_rot = admin_c.post(f"/api/v1/openplatform/api-keys/{ak_id}/rotate/")
        assert r_rot.status_code == 200
        new_key = r_rot.data["raw_key"]
        assert new_key and new_key != raw_key

        assert ak_client.get("/api/v1/alerts/").status_code == 401

        bearer_client = APIClient()
        bearer_client.credentials(HTTP_AUTHORIZATION=f"Bearer {new_key}")
        assert bearer_client.get("/api/v1/alerts/").status_code == 200

        # 4. Expired AK rejected (401)
        WorkspaceApiKey.objects.filter(pk=ak_id).update(expires_at=timezone.now() - timedelta(minutes=1))
        assert bearer_client.get("/api/v1/alerts/").status_code == 401


@pytest.mark.django_db(transaction=True)
class TestOutboundConnectorPluginsAndDelivery:
    def test_catalog_lists_four_builtin_plugins(self, client_for, alice):
        res = client_for(alice).get("/api/v1/openplatform/catalog/")
        assert res.status_code == 200
        types = {p["plugin_type"] for p in res.data["plugins"]}
        assert {"generic_webhook", "jira", "jenkins_job", "gitlab_pipeline"}.issubset(types)
        assert len(res.data["event_types"]) >= 10
        assert len(res.data["api_key_scopes"]) >= 8

    @patch("apps.openplatform.dispatcher.requests.request")
    def test_generic_webhook_hmac_matcher_test_and_replay(
        self, mock_request, client_for, alice, workspace_a
    ):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = '{"ok": true}'
        mock_request.return_value = mock_resp

        c = client_for(alice, workspace_a.id)
        r_conn = c.post(
            "/api/v1/openplatform/connectors/",
            {
                "name": "P0 故障事件总线",
                "plugin_type": "generic_webhook",
                "config": {
                    "url": "https://hooks.example.com/bubusentry",
                    "method": "POST",
                    "secret": "super-secret-hmac-key",
                    "custom_headers": {"X-Custom-Source": "BubuSentry"},
                },
                "subscribed_events": ["incident.created"],
                "matchers": [{"key": "severity", "op": "=", "value": "P0"}],
            },
            format="json",
        )
        assert r_conn.status_code == 201
        conn_id = r_conn.data["id"]
        # Secret must be masked in response
        assert "super-secret" not in str(r_conn.data["config"].get("secret", ""))

        # Trigger P2 incident -> filtered out by matcher (0 deliveries)
        create_manual_incident(workspace_id=workspace_a.id, actor=alice, title="Minor P2", severity="P2")
        assert OutboundDelivery.objects.filter(connector_id=conn_id).count() == 0

        # Trigger P0 incident -> matched & delivered with valid HMAC-SHA256 signature
        create_manual_incident(workspace_id=workspace_a.id, actor=alice, title="Core Outage", severity="P0")
        deliveries = list(OutboundDelivery.objects.filter(connector_id=conn_id))
        assert len(deliveries) == 1
        assert deliveries[0].status == OutboundDeliveryStatus.SUCCESS
        assert deliveries[0].http_status == 200

        call_kwargs = mock_request.call_args.kwargs
        sent_headers = call_kwargs["headers"]
        sent_body = call_kwargs["data"]
        expected_sig = hmac.new(b"super-secret-hmac-key", sent_body, hashlib.sha256).hexdigest()
        assert sent_headers["X-BubuSentry-Signature"] == f"sha256={expected_sig}"
        assert sent_headers["X-Custom-Source"] == "BubuSentry"

        # Live test ping & Replay endpoints
        r_test = c.post(f"/api/v1/openplatform/connectors/{conn_id}/test/")
        assert r_test.status_code == 200
        assert r_test.data["event_type"] == "connector.ping"
        assert r_test.data["status"] == OutboundDeliveryStatus.SUCCESS

        r_replay = c.post(f"/api/v1/openplatform/deliveries/{deliveries[0].id}/replay/")
        assert r_replay.status_code == 200
        assert r_replay.data["status"] == OutboundDeliveryStatus.SUCCESS
        assert r_replay.data["event_type"] == "incident.created"

    @patch("apps.openplatform.dispatcher.requests.request")
    def test_jira_connector_creates_issue_and_comments_same_issue_on_resolve(
        self, mock_request, client_for, alice, workspace_a
    ):
        resp_create = MagicMock(status_code=201, text='{"id":"10001","key":"OPS-1024"}')
        resp_comment = MagicMock(status_code=201, text='{"id":"20001"}')
        mock_request.side_effect = [resp_create, resp_comment]

        c = client_for(alice, workspace_a.id)
        r_conn = c.post(
            "/api/v1/openplatform/connectors/",
            {
                "name": "Jira 核心工单",
                "plugin_type": "jira",
                "config": {
                    "base_url": "https://demo.atlassian.net",
                    "email": "sre@demo.com",
                    "api_token": "jira-secret-token",
                    "project_key": "OPS",
                    "issue_type": "Incident",
                },
                "subscribed_events": ["incident.created", "incident.resolved"],
            },
            format="json",
        )
        assert r_conn.status_code == 201
        conn_id = r_conn.data["id"]

        # 1. Create incident -> Jira POST /rest/api/3/issue -> extracts OPS-1024 into delivery & timeline
        inc = create_manual_incident(workspace_id=workspace_a.id, actor=alice, title="Payment Timeout", severity="P1")
        d1 = OutboundDelivery.objects.filter(connector_id=conn_id, event_type="incident.created").first()
        assert d1 is not None
        assert d1.status == OutboundDeliveryStatus.SUCCESS
        assert d1.external_ref == "OPS-1024"
        assert d1.external_url == "https://demo.atlassian.net/browse/OPS-1024"
        assert IncidentTimeline.objects.filter(incident=inc, content__contains="OPS-1024").exists()

        # 2. Resolve incident -> Jira automatically posts comment to /rest/api/3/issue/OPS-1024/comment
        resolve_incident(inc, actor=alice, comment="已扩容恢复")
        d2 = OutboundDelivery.objects.filter(connector_id=conn_id, event_type="incident.resolved").first()
        assert d2 is not None
        assert d2.status == OutboundDeliveryStatus.SUCCESS
        assert d2.target_url == "https://demo.atlassian.net/rest/api/3/issue/OPS-1024/comment"
        assert d2.external_ref == "OPS-1024"
