from django.urls import path

from .config_health_views import PipelineConfigHealthView
from .simulator_views import PipelineSimulateView

urlpatterns = [
    path("simulate/", PipelineSimulateView.as_view(), name="pipeline-simulate"),
    path("config-health/", PipelineConfigHealthView.as_view(), name="pipeline-config-health"),
]
