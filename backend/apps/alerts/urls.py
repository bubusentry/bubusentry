from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .stream import alert_sse_stream_view
from .views import AlertViewSet

router = DefaultRouter()
router.register(r"", AlertViewSet, basename="alert")

urlpatterns = [
    path("stream/", alert_sse_stream_view, name="alert-sse-stream"),
    path("", include(router.urls)),
]
