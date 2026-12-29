from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .sprint6_views import ChangeEventViewSet

router = DefaultRouter()
router.register(r"", ChangeEventViewSet, basename="change-event")

urlpatterns = [
    path("", include(router.urls)),
]
