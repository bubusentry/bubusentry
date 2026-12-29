from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .cmdb_views import (
    CmdbAssetViewSet,
    CmdbPluginCatalogView,
    CmdbSyncRunViewSet,
    CmdbSyncSourceViewSet,
)
from .views import (
    EnrichmentSourceViewSet,
    StaticEnrichmentEntryViewSet,
    TagDefinitionViewSet,
    TagRuleViewSet,
)

router = DefaultRouter()
router.register(r"sources", EnrichmentSourceViewSet, basename="enrichment-source")
router.register(r"tag-rules", TagRuleViewSet, basename="tag-rule")
router.register(r"tags", TagDefinitionViewSet, basename="tag-definition")
router.register(r"cmdb-sources", CmdbSyncSourceViewSet, basename="cmdb-sync-source")
router.register(r"cmdb-assets", CmdbAssetViewSet, basename="cmdb-asset")
router.register(r"cmdb-sync-runs", CmdbSyncRunViewSet, basename="cmdb-sync-run")

entry_list = StaticEnrichmentEntryViewSet.as_view({"get": "list", "post": "create"})
entry_detail = StaticEnrichmentEntryViewSet.as_view(
    {"get": "retrieve", "put": "update", "patch": "partial_update", "delete": "destroy"}
)

urlpatterns = [
    path("cmdb-plugins/", CmdbPluginCatalogView.as_view(), name="cmdb-plugin-catalog"),
    path("sources/<int:source_id>/entries/", entry_list, name="enrichment-entry-list"),
    path("sources/<int:source_id>/entries/<int:pk>/", entry_detail, name="enrichment-entry-detail"),
    path("", include(router.urls)),
]
