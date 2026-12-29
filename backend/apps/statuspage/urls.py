from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    StatusComponentViewSet,
    StatusNoticeViewSet,
    StatusPageViewSet,
    StatusSubscriberViewSet,
)

router = DefaultRouter()
router.register(r"pages", StatusPageViewSet, basename="status-page")
router.register(r"components", StatusComponentViewSet, basename="status-component")
router.register(r"notices", StatusNoticeViewSet, basename="status-notice")
router.register(r"subscribers", StatusSubscriberViewSet, basename="status-subscriber")

urlpatterns = [
    path("", include(router.urls)),
]
