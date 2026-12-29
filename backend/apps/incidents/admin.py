from django.contrib import admin

from .models import Incident, IncidentLabel, IncidentTimeline, RoutingRule

admin.site.register(RoutingRule)
admin.site.register(Incident)
admin.site.register(IncidentLabel)
admin.site.register(IncidentTimeline)
