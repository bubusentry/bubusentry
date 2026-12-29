from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import RoutingRuleViewSet

router = DefaultRouter()
router.register(r"", RoutingRuleViewSet, basename="routing-rule")

urlpatterns = [
    path("", include(router.urls)),
]
