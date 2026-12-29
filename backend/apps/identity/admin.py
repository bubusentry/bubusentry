from django.contrib import admin

from .models import (
    ExternalDeptMapping,
    ExternalUserMapping,
    IdentityProvider,
    IdentitySyncRun,
    SystemLoginPolicy,
)

admin.site.register(IdentityProvider)
admin.site.register(ExternalDeptMapping)
admin.site.register(ExternalUserMapping)
admin.site.register(IdentitySyncRun)
admin.site.register(SystemLoginPolicy)
