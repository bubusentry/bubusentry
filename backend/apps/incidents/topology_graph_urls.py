from rest_framework.routers import DefaultRouter

from .topology_views import TopologyGraphViewSet

router = DefaultRouter()
router.register(r"", TopologyGraphViewSet, basename="topology-graph")

urlpatterns = router.urls
