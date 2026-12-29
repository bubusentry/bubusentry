from django.contrib import admin

from .models import NotificationChannel, NotificationLog, UserNotificationProfile

admin.site.register(NotificationChannel)
admin.site.register(NotificationLog)
admin.site.register(UserNotificationProfile)
