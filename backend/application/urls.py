"""BubuSentry root URL configuration."""
import mimetypes
import os

from django.conf import settings
from django.conf.urls.static import static
from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.urls import include, path, re_path
from drf_spectacular.renderers import OpenApiJsonRenderer
from drf_spectacular.views import (
    SpectacularAPIView,
    SpectacularRedocView,
    SpectacularSwaggerView,
)
from rest_framework_simplejwt.views import TokenRefreshView

from application import dispatch
from application.ops_views import HealthzView, LivenessView, PrometheusMetricsView, ReadinessView
from core.system.views.login import (
    ApiLogin,
    CaptchaView,
    LoginTokenView,
    LoginView,
    LogoutView,
)
from core.system.views.system_config import InitSettingsViewSet

# Initialize bubusentry control-plane config safely (skipped before first migration)
dispatch.init_system_config()


def web_view(request):
    return render(request, "web/index.html")


def serve_web_files(request, filename):
    filepath = os.path.join(settings.BASE_DIR, "templates", "web", filename)
    if not os.path.exists(filepath):
        raise Http404("File does not exist")
    mime_type, _ = mimetypes.guess_type(filepath)
    with open(filepath, "rb") as f:
        return HttpResponse(f.read(), content_type=mime_type)


urlpatterns = (
    [
        # Operational Probes & Self-Monitoring
        path("livez", LivenessView.as_view(), name="livez"),
        path("healthz", HealthzView.as_view(), name="healthz"),
        path("readiness", ReadinessView.as_view(), name="readiness"),
        path("readyz", ReadinessView.as_view(), name="readyz"),
        path("metrics", PrometheusMetricsView.as_view(), name="metrics"),
        # OpenAPI 3.0 Schema & Documentation (drf-spectacular)
        path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
        path(
            "swagger.json",
            SpectacularAPIView.as_view(renderer_classes=[OpenApiJsonRenderer]),
            name="swagger-json",
        ),
        path(
            "api/docs/",
            SpectacularSwaggerView.as_view(url_name="schema"),
            name="swagger-ui",
        ),
        path(
            "api/redoc/",
            SpectacularRedocView.as_view(url_name="schema"),
            name="redoc",
        ),
        path(
            "",
            SpectacularSwaggerView.as_view(url_name="schema"),
            name="root-swagger-ui",
        ),
        # =====================================================================
        # BubuSentry Commercial APIs (/api/v1/)
        # =====================================================================
        path("api/v1/workspaces/", include("apps.workspace.urls")),
        path("api/v1/pipeline/", include("apps.pipeline.urls")),
        path("api/v1/integrations/", include("apps.integrations.urls")),
        path("api/v1/ingest/", include("apps.integrations.ingest_urls")),
        path("api/v1/enrichments/", include("apps.enrichments.urls")),
        path("api/v1/alerts/", include("apps.alerts.urls")),
        path("api/v1/silences/", include("apps.alerts.silence_urls")),
        path("api/v1/inhibits/", include("apps.alerts.inhibit_urls")),
        path("api/v1/drop-rules/", include("apps.alerts.drop_urls")),
        path("api/v1/heartbeats/", include("apps.alerts.heartbeat_urls")),
        path("api/v1/oncall/", include("apps.oncall.urls")),
        path("api/v1/notifications/", include("apps.notifications.urls")),
        path("api/v1/callbacks/", include("apps.notifications.callback_urls")),
        path("api/v1/incidents/", include("apps.incidents.urls")),
        path("api/v1/topology-graphs/", include("apps.incidents.topology_graph_urls")),
        path("api/v1/topology-edges/", include("apps.incidents.topology_urls")),
        path("api/v1/changes/", include("apps.incidents.changes_urls")),
        path("api/v1/postmortems/", include("apps.incidents.postmortems_urls")),
        path("api/v1/postmortem-actions/", include("apps.incidents.postmortem_actions_urls")),
        path("api/v1/routing-rules/", include("apps.incidents.routing_urls")),
        path("api/v1/analytics/", include("apps.analytics.urls")),
        path("api/v1/openplatform/", include("apps.openplatform.urls")),
        path("api/v1/aiops/", include("apps.aiops.urls")),
        path("api/v1/identity/", include("apps.identity.urls")),
        path("api/v1/status-pages/", include("apps.statuspage.urls")),
        path("api/v1/public/status/", include("apps.statuspage.public_urls")),
        path("api/v1/workflows/", include("apps.workflows.urls")),
        # =====================================================================
        # bubusentry Control Plane APIs
        # =====================================================================
        path("api/system/", include("core.system.urls")),
        path("api/login/", LoginView.as_view(), name="token_obtain_pair"),
        path("api/logout/", LogoutView.as_view(), name="logout"),
        path("token/refresh/", TokenRefreshView.as_view(), name="token_refresh"),
        path("api/captcha/", CaptchaView.as_view()),
        path("api/init/settings/", InitSettingsViewSet.as_view()),
        path("apiLogin/", ApiLogin.as_view()),
        path("api/token/", LoginTokenView.as_view()),
        path("web/", web_view, name="web_view"),
        path("web/<path:filename>", serve_web_files, name="serve_web_files"),
    ]
    + static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
    + static(settings.STATIC_URL, document_root=settings.STATIC_URL)
    + [
        re_path(ele.get("re_path"), include(ele.get("include")))
        for ele in settings.PLUGINS_URL_PATTERNS
    ]
)
