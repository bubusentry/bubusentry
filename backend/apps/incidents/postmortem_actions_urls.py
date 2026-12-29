from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .sprint6_views import PostmortemActionItemViewSet

router = DefaultRouter()
router.register(r"", PostmortemActionItemViewSet, basename="postmortem-action-item")

urlpatterns = [
    path("", include(router.urls)),
]
