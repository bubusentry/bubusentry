from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    NotificationChannelViewSet,
    NotificationLogViewSet,
    NotificationTemplateViewSet,
    UserNotificationProfileViewSet,
)

router = DefaultRouter()
router.register(r"templates", NotificationTemplateViewSet, basename="notification-template")
router.register(r"channels", NotificationChannelViewSet, basename="notification-channel")
router.register(r"logs", NotificationLogViewSet, basename="notification-log")
router.register(r"profiles", UserNotificationProfileViewSet, basename="notification-profile")

urlpatterns = [
    path("", include(router.urls)),
]
