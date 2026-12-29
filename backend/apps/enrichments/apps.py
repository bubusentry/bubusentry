from django.apps import AppConfig


class EnrichmentsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.enrichments"
    verbose_name = "资产富化与动态标签引擎"
