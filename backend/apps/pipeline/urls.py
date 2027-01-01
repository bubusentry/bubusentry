from django.urls import path

from .simulator_views import PipelineSimulateView

urlpatterns = [
    path("simulate/", PipelineSimulateView.as_view(), name="pipeline-simulate"),
]
