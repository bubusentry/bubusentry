from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .mcp_server import BubuSentryMcpServerView
from .views import (
    ApiKeyAccessLogViewSet,
    OpenPlatformCatalogView,
    OutboundConnectorViewSet,
    OutboundDeliveryViewSet,
    UnifiedOutboundAuditView,
    WorkspaceApiKeyViewSet,
)

router = DefaultRouter()
router.register(r"api-keys", WorkspaceApiKeyViewSet, basename="workspace-api-key")
router.register(r"api-key-logs", ApiKeyAccessLogViewSet, basename="workspace-api-key-log")
router.register(r"connectors", OutboundConnectorViewSet, basename="outbound-connector")
router.register(r"deliveries", OutboundDeliveryViewSet, basename="outbound-delivery")

urlpatterns = [
    path("catalog/", OpenPlatformCatalogView.as_view(), name="openplatform-catalog"),
    path("outbound-audit/", UnifiedOutboundAuditView.as_view(), name="openplatform-outbound-audit"),
    path("mcp/", BubuSentryMcpServerView.as_view(), name="openplatform-mcp-server"),
    path("", include(router.urls)),
]
