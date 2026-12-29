from django.contrib import admin

from .models import (
    EscalationPolicy,
    EscalationStep,
    OnCallLayer,
    OnCallOverride,
    OnCallSchedule,
)

admin.site.register(OnCallSchedule)
admin.site.register(OnCallLayer)
admin.site.register(OnCallOverride)
admin.site.register(EscalationPolicy)
admin.site.register(EscalationStep)
