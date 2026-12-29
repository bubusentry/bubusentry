from django.apps import AppConfig
from django.db.backends.signals import connection_created


def _configure_sqlite_wal(sender, connection, **kwargs):
    """Enable WAL mode & 30s busy timeout on file-based SQLite to avoid 'database is locked'."""
    if connection.vendor != "sqlite":
        return
    db_name = str(connection.settings_dict.get("NAME", ""))
    if not db_name or db_name == ":memory:" or db_name.startswith("file:memorydb"):
        return
    with connection.cursor() as cursor:
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA synchronous=NORMAL;")
        cursor.execute("PRAGMA busy_timeout=30000;")


class PipelineConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.pipeline"
    verbose_name = "异步告警处理流水线"

    def ready(self):
        connection_created.connect(_configure_sqlite_wal, dispatch_uid="bubusentry_sqlite_wal")
