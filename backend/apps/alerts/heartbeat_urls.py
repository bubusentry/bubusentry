from rest_framework.routers import DefaultRouter

from .heartbeat_views import HeartbeatMonitorViewSet

router = DefaultRouter()
router.register(r"", HeartbeatMonitorViewSet, basename="heartbeat-monitor")

urlpatterns = router.urls
