from rest_framework.routers import DefaultRouter

from .topology_views import TopologyEdgeViewSet

router = DefaultRouter()
router.register(r"", TopologyEdgeViewSet, basename="topology-edge")

urlpatterns = router.urls
