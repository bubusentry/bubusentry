from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    AgentToolSourceViewSet,
    AiDiagnosisRunViewSet,
    AiOpsCatalogView,
    AiProviderViewSet,
    RunbookViewSet,
    WorkspaceAiSettingsView,
)

router = DefaultRouter()
router.register(r"providers", AiProviderViewSet, basename="ai-provider")
router.register(r"runbooks", RunbookViewSet, basename="ai-runbook")
router.register(r"runs", AiDiagnosisRunViewSet, basename="ai-diagnosis-run")
router.register(r"agent-tools", AgentToolSourceViewSet, basename="agent-tool-source")

urlpatterns = [
    path("catalog/", AiOpsCatalogView.as_view(), name="aiops-catalog"),
    path("settings/", WorkspaceAiSettingsView.as_view(), name="aiops-settings"),
    path("", include(router.urls)),
]
