"""Sprint 10 tests: /healthz readiness probe, /metrics Prometheus exporter & bootstrap_bubusentry CLI."""
import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client, override_settings

from apps.workspace.models import Workspace, WorkspaceMember, WorkspaceRole
from core.system.models import Role, SystemConfig

User = get_user_model()


@pytest.mark.django_db
class TestSprint10OpsHealthMetricsAndBootstrap:
    def test_healthz_and_readiness_endpoints(self):
        client = Client()
        r1 = client.get("/healthz")
        assert r1.status_code == 200
        body = r1.json()
        assert body["status"] == "ok"
        assert body["service"] == "bubusentry"
        assert body["database"]["ok"] is True
        assert body["database"]["vendor"] in ("sqlite", "postgresql", "mysql")
        assert body["redis"]["ok"] is True

        r2 = client.get("/readiness")
        assert r2.status_code == 200
        assert r2.json()["status"] == "ok"

    def test_prometheus_metrics_open_and_token_protected(self):
        client = Client()
        with override_settings(BUBUSENTRY_METRICS_TOKEN=""):
            r_open = client.get("/metrics")
            assert r_open.status_code == 200
            text = r_open.content.decode("utf-8")
            assert "bubusentry_up 1" in text
            assert "bubusentry_db_up{" in text
            assert "bubusentry_raw_events_backlog{" in text
            assert "bubusentry_alerts_total" in text
            assert "bubusentry_incidents_total" in text

        with override_settings(BUBUSENTRY_METRICS_TOKEN="secret-scrape-token-123"):
            assert client.get("/metrics").status_code == 401
            assert client.get("/metrics", HTTP_AUTHORIZATION="Bearer wrong").status_code == 401
            r_bearer = client.get("/metrics", HTTP_AUTHORIZATION="Bearer secret-scrape-token-123")
            assert r_bearer.status_code == 200
            assert "bubusentry_up 1" in r_bearer.content.decode("utf-8")
            r_query = client.get("/metrics?token=secret-scrape-token-123")
            assert r_query.status_code == 200

    def test_bootstrap_bubusentry_command_is_idempotent(self):
        call_command(
            "bootstrap_bubusentry",
            superuser="boot_admin",
            password="BootPassword123!",
            workspace_slug="prod-default",
            workspace_name="生产默认空间",
        )
        # Second invocation must be completely idempotent
        call_command(
            "bootstrap_bubusentry",
            superuser="boot_admin",
            password="BootPassword123!",
            workspace_slug="prod-default",
            workspace_name="生产默认空间",
        )

        admin_u = User.objects.get(username="boot_admin")
        assert admin_u.is_superuser is True
        ws = Workspace.objects.get(slug="prod-default")
        assert WorkspaceMember.objects.filter(
            workspace=ws, user=admin_u, role_code=WorkspaceRole.OWNER
        ).exists()
        # Built-in organization roles & base SystemConfig definitions seeded without preset default password
        assert Role.objects.filter(key="admin", status=True).exists()
        assert Role.objects.filter(key="public", status=True).exists()
        assert SystemConfig.objects.filter(parent__key="base", key="web_title").exists()
        default_pwd_cfg = SystemConfig.objects.get(parent__key="base", key="default_password")
        assert default_pwd_cfg.value == ""
        assert default_pwd_cfg.status is False
