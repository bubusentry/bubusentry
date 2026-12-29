from django.apps import AppConfig


class IdentityConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.identity"
    verbose_name = "组织与身份源同步"

    def ready(self):
        from .plugins.registry import identity_plugin_registry

        identity_plugin_registry.autodiscover()
