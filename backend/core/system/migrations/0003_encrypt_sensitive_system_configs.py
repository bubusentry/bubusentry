from django.db import migrations


def _collect_plaintext_secrets(key, parent_id, val, form_item_type, out: set[str]):
    from apps.common.secrets import ENC_PREFIX, decrypt_prefixed_secret, is_sensitive_key_name

    if parent_id is not None and is_sensitive_key_name(key) and form_item_type != 11:
        if isinstance(val, str) and val:
            plain = decrypt_prefixed_secret(val) if val.startswith(ENC_PREFIX) else val
            if len(plain.strip()) >= 4:
                out.add(plain.strip())
    if isinstance(val, list):
        for elem in val:
            _collect_plaintext_secrets(None, parent_id, elem, None, out)
    elif isinstance(val, dict):
        rec_key = val.get("key")
        rec_sens = isinstance(rec_key, str) and is_sensitive_key_name(rec_key)
        for k, v in val.items():
            if (rec_sens and k == "value") or is_sensitive_key_name(str(k)):
                if isinstance(v, str) and v:
                    plain = decrypt_prefixed_secret(v) if v.startswith(ENC_PREFIX) else v
                    if len(plain.strip()) >= 4:
                        out.add(plain.strip())
            elif isinstance(v, (dict, list)):
                _collect_plaintext_secrets(None, parent_id, v, None, out)


def encrypt_existing_sensitive_configs_and_scrub_logs(apps, schema_editor):
    from apps.common.secrets import encrypt_system_config_value, sanitize_secret_text
    from core.system.views.operation_log import _sanitize_stored_log_field

    SystemConfig = apps.get_model("system", "SystemConfig")
    known_secrets: set[str] = set()

    for cfg in SystemConfig.objects.filter(parent_id__isnull=False).iterator():
        _collect_plaintext_secrets(cfg.key, cfg.parent_id, cfg.value, cfg.form_item_type, known_secrets)
        try:
            encrypted_val = encrypt_system_config_value(
                cfg.key,
                cfg.parent_id,
                cfg.value,
                cfg.value,
                form_item_type=cfg.form_item_type,
            )
        except ValueError:
            # Legacy invalid non-string object stored on scalar sensitive key -> clear to avoid leaving plaintext
            encrypted_val = ""
        if encrypted_val != cfg.value:
            cfg.value = encrypted_val
            cfg.save(update_fields=["value"])

    OperationLog = apps.get_model("system", "OperationLog")
    for log in OperationLog.objects.all().iterator():
        req_path = log.request_path or ""
        new_body = _sanitize_stored_log_field(
            log.request_body, request_path=req_path, extra_secrets=known_secrets or None
        )
        new_res = _sanitize_stored_log_field(
            log.json_result, request_path=req_path, extra_secrets=known_secrets or None
        )
        new_msg = (
            sanitize_secret_text(log.request_msg, extra_secrets=known_secrets or None)
            if log.request_msg
            else log.request_msg
        )
        if new_body != log.request_body or new_res != log.json_result or new_msg != log.request_msg:
            log.request_body = new_body
            log.json_result = new_res
            log.request_msg = new_msg
            log.save(update_fields=["request_body", "json_result", "request_msg"])


class Migration(migrations.Migration):

    dependencies = [
        ("system", "0002_remove_messagecenter_creator_and_more"),
    ]

    operations = [
        migrations.RunPython(encrypt_existing_sensitive_configs_and_scrub_logs, migrations.RunPython.noop),
    ]
