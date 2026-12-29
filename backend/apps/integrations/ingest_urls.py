from django.urls import path

from apps.alerts.heartbeat_views import HeartbeatPingView

from .views import IngestWebhookView

urlpatterns = [
    path("heartbeat/<str:heartbeat_key>/", HeartbeatPingView.as_view(), name="ingest-heartbeat"),
    path("<str:integration_key>/", IngestWebhookView.as_view(), name="ingest-webhook"),
]
