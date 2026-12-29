from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .sprint6_views import PostmortemViewSet

router = DefaultRouter()
router.register(r"", PostmortemViewSet, basename="postmortem")

urlpatterns = [
    path("", include(router.urls)),
]
