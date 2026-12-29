from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import EventWorkflowViewSet, WorkflowCatalogView, WorkflowExecutionLogViewSet

router = DefaultRouter()
router.register(r"executions", WorkflowExecutionLogViewSet, basename="workflow-execution")
router.register(r"", EventWorkflowViewSet, basename="event-workflow")

urlpatterns = [
    path("catalog/", WorkflowCatalogView.as_view(), name="workflow-catalog"),
    path("", include(router.urls)),
]
