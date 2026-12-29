from django.contrib import admin

from .models import EnrichmentSource, StaticEnrichmentEntry, TagRule

admin.site.register(EnrichmentSource)
admin.site.register(StaticEnrichmentEntry)
admin.site.register(TagRule)
