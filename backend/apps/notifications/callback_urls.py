from django.urls import path

from .views import PluginCallbackView

urlpatterns = [
    path(
        "<slug:callback_slug>/<int:channel_id>/",
        PluginCallbackView.as_view(),
        name="plugin-callback",
    ),
]
