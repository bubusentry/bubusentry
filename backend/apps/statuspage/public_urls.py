from django.urls import path

from .public_views import (
    PublicStatusPageDetailView,
    PublicStatusPageRssView,
    PublicStatusPageSubscribeView,
    PublicStatusPageUnlockView,
)

urlpatterns = [
    path("<slug:slug>/", PublicStatusPageDetailView.as_view(), name="public-status-detail"),
    path("<slug:slug>/unlock/", PublicStatusPageUnlockView.as_view(), name="public-status-unlock"),
    path("<slug:slug>/subscribe/", PublicStatusPageSubscribeView.as_view(), name="public-status-subscribe"),
    path("<slug:slug>/rss/", PublicStatusPageRssView.as_view(), name="public-status-rss"),
]
