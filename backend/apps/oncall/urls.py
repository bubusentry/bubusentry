from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    EscalationPolicyViewSet,
    OnCallLayerViewSet,
    OnCallOverrideViewSet,
    OnCallScheduleViewSet,
    ServiceCalendarExceptionViewSet,
    ServiceCalendarViewSet,
)

router = DefaultRouter()
router.register(r"schedules", OnCallScheduleViewSet, basename="oncall-schedule")
router.register(r"escalation-policies", EscalationPolicyViewSet, basename="escalation-policy")
router.register(r"calendars", ServiceCalendarViewSet, basename="service-calendar")

layer_list = OnCallLayerViewSet.as_view({"get": "list", "post": "create"})
layer_detail = OnCallLayerViewSet.as_view(
    {"get": "retrieve", "put": "update", "patch": "partial_update", "delete": "destroy"}
)

override_list = OnCallOverrideViewSet.as_view({"get": "list", "post": "create"})
override_detail = OnCallOverrideViewSet.as_view(
    {"get": "retrieve", "put": "update", "patch": "partial_update", "delete": "destroy"}
)

cal_ex_list = ServiceCalendarExceptionViewSet.as_view({"get": "list", "post": "create"})
cal_ex_detail = ServiceCalendarExceptionViewSet.as_view(
    {"get": "retrieve", "put": "update", "patch": "partial_update", "delete": "destroy"}
)

urlpatterns = [
    path("schedules/<int:schedule_id>/layers/", layer_list, name="oncall-layer-list"),
    path("schedules/<int:schedule_id>/layers/<int:pk>/", layer_detail, name="oncall-layer-detail"),
    path("schedules/<int:schedule_id>/overrides/", override_list, name="oncall-override-list"),
    path("schedules/<int:schedule_id>/overrides/<int:pk>/", override_detail, name="oncall-override-detail"),
    path("calendars/<int:calendar_id>/exceptions/", cal_ex_list, name="service-calendar-exception-list"),
    path("calendars/<int:calendar_id>/exceptions/<int:pk>/", cal_ex_detail, name="service-calendar-exception-detail"),
    path("", include(router.urls)),
]
