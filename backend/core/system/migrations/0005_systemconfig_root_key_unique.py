# Generated for R4 cross-DB (PostgreSQL 15 / MySQL 8 / SQLite) root-key uniqueness

from django.db import migrations, models


def _backfill_root_keys(apps, schema_editor):
    SystemConfig = apps.get_model("system", "SystemConfig")
    SystemConfig.objects.filter(parent_id__isnull=False).update(root_key=None)
    seen = set()
    for cfg in SystemConfig.objects.filter(parent_id__isnull=True).order_by("id"):
        if cfg.key and cfg.key not in seen:
            seen.add(cfg.key)
            if cfg.root_key != cfg.key:
                SystemConfig.objects.filter(pk=cfg.pk).update(root_key=cfg.key)


class Migration(migrations.Migration):

    dependencies = [
        ("system", "0004_remove_legacy_rbac_dict_file_models"),
    ]

    operations = [
        migrations.AddField(
            model_name="systemconfig",
            name="root_key",
            field=models.CharField(
                blank=True,
                help_text="仅当 parent 为空时等于 key，用于跨数据库（PG/MySQL/SQLite）强制根级键唯一性",
                max_length=100,
                null=True,
                verbose_name="根级唯一键",
            ),
        ),
        migrations.RunPython(_backfill_root_keys, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="systemconfig",
            name="root_key",
            field=models.CharField(
                blank=True,
                help_text="仅当 parent 为空时等于 key，用于跨数据库（PG/MySQL/SQLite）强制根级键唯一性",
                max_length=100,
                null=True,
                unique=True,
                verbose_name="根级唯一键",
            ),
        ),
    ]
