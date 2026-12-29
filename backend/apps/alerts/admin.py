from django.contrib import admin

from .models import Alert, AlertActionLog, AlertLabel, RawEvent, SilenceRule

admin.site.register(RawEvent)
admin.site.register(Alert)
admin.site.register(AlertLabel)
admin.site.register(AlertActionLog)
admin.site.register(SilenceRule)
