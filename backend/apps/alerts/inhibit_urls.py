from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import InhibitRuleViewSet

router = DefaultRouter()
router.register(r"", InhibitRuleViewSet, basename="inhibit-rule")

urlpatterns = [
    path("", include(router.urls)),
]
