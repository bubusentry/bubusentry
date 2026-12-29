from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .sla_views import (
    AnalyticsSlaExportView,
    AnalyticsSlaMetricsView,
    GovernanceReportRunViewSet,
    GovernanceReportSubscriptionViewSet,
    WorkspaceSlaConfigView,
)
from .views import (
    AnalyticsCleanupTriggerView,
    AnalyticsOverviewView,
    AnalyticsTeamPerformanceView,
    AnalyticsTopNoiseView,
    AnalyticsTrendView,
)

router = DefaultRouter()
router.register(r"report-subscriptions", GovernanceReportSubscriptionViewSet, basename="governance-report-sub")
router.register(r"report-runs", GovernanceReportRunViewSet, basename="governance-report-run")

urlpatterns = [
    path("overview/", AnalyticsOverviewView.as_view(), name="analytics-overview"),
    path("trend/", AnalyticsTrendView.as_view(), name="analytics-trend"),
    path("top-noise/", AnalyticsTopNoiseView.as_view(), name="analytics-top-noise"),
    path("team-performance/", AnalyticsTeamPerformanceView.as_view(), name="analytics-team-performance"),
    path("cleanup/", AnalyticsCleanupTriggerView.as_view(), name="analytics-cleanup"),
    path("sla-config/", WorkspaceSlaConfigView.as_view(), name="analytics-sla-config"),
    path("sla-metrics/", AnalyticsSlaMetricsView.as_view(), name="analytics-sla-metrics"),
    path("sla-export/", AnalyticsSlaExportView.as_view(), name="analytics-sla-export"),
    path("", include(router.urls)),
]
