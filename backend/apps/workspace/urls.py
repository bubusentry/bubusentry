from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .saved_views import SavedFilterViewSet
from .views import (
    TeamMemberViewSet,
    TeamViewSet,
    WorkspaceMemberViewSet,
    WorkspaceViewSet,
)

router = DefaultRouter()
router.register(r"", WorkspaceViewSet, basename="workspace")

member_list = WorkspaceMemberViewSet.as_view({"get": "list", "post": "create"})
member_batch_import = WorkspaceMemberViewSet.as_view({"post": "batch_import"})
member_detail = WorkspaceMemberViewSet.as_view(
    {"get": "retrieve", "put": "update", "patch": "partial_update", "delete": "destroy"}
)

team_list = TeamViewSet.as_view({"get": "list", "post": "create"})
team_detail = TeamViewSet.as_view(
    {"get": "retrieve", "put": "update", "patch": "partial_update", "delete": "destroy"}
)

team_member_list = TeamMemberViewSet.as_view({"get": "list", "post": "create"})
team_member_detail = TeamMemberViewSet.as_view(
    {"get": "retrieve", "put": "update", "patch": "partial_update", "delete": "destroy"}
)

saved_view_list = SavedFilterViewSet.as_view({"get": "list", "post": "create"})
saved_view_detail = SavedFilterViewSet.as_view(
    {"get": "retrieve", "put": "update", "patch": "partial_update", "delete": "destroy"}
)

urlpatterns = [
    path("saved-views/", saved_view_list, name="saved-filter-view-list"),
    path("saved-views/<int:pk>/", saved_view_detail, name="saved-filter-view-detail"),
    path("<int:workspace_id>/members/", member_list, name="workspace-member-list"),
    path("<int:workspace_id>/members/batch-import/", member_batch_import, name="workspace-member-batch-import"),
    path("<int:workspace_id>/members/<int:pk>/", member_detail, name="workspace-member-detail"),
    path("<int:workspace_id>/teams/", team_list, name="workspace-team-list"),
    path("<int:workspace_id>/teams/<int:pk>/", team_detail, name="workspace-team-detail"),
    path(
        "<int:workspace_id>/teams/<int:team_id>/members/",
        team_member_list,
        name="team-member-list",
    ),
    path(
        "<int:workspace_id>/teams/<int:team_id>/members/<int:pk>/",
        team_member_detail,
        name="team-member-detail",
    ),
    path("", include(router.urls)),
]
