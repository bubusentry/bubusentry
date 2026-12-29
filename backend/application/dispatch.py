#!/usr/bin/env python
# -*- coding: utf-8 -*-
import logging

from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.db.models import Count, Max

from core.utils.validator import CustomValidationError

logger = logging.getLogger(__name__)

dispatch_db_type = getattr(settings, "DISPATCH_DB_TYPE", "memory")  # redis
_SYSTEM_CONFIG_STAMP_BY_SCHEMA: dict[str, tuple[int, str]] = {}


def _get_system_config_db_stamp() -> tuple[int, str]:
    """Lightweight freshness stamp across multi-worker processes and external DB resets."""
    from core.system.models import SystemConfig

    agg = SystemConfig.objects.filter(parent_id__isnull=False).aggregate(
        cnt=Count("id"),
        max_upd=Max("update_datetime"),
    )
    cnt = int(agg.get("cnt") or 0)
    max_upd = agg.get("max_upd")
    return (cnt, max_upd.isoformat() if max_upd is not None else "")


def _schema_cache_key(schema_name=None) -> str:
    if is_tenants_mode():
        return str(schema_name or connection.tenant.schema_name)
    return "__default__"


def is_tenants_mode():
    """判断是否为租户模式"""
    return hasattr(connection, "tenant") and connection.tenant.schema_name


def _get_all_system_config():
    """
    Build system config cache map keeping `enc::` ciphertexts intact so Redis/in-memory cache
    never stores decrypted plaintext credentials. Callers receive decrypted values on read.
    """
    data = {}
    from core.system.models import SystemConfig

    system_config_obj = (
        SystemConfig.objects.filter(parent_id__isnull=False)
        .values("parent__key", "key", "value", "form_item_type")
        .order_by("sort")
    )
    for system_config in system_config_obj:
        value = system_config.get("value", "")
        if value and system_config.get("form_item_type") == 7 and isinstance(value, list):
            first = value[0]
            value = first.get("url") if isinstance(first, dict) else first
        if value and system_config.get("form_item_type") == 11 and isinstance(value, list):
            new_value = []
            for ele in value:
                if isinstance(ele, dict):
                    item_copy = dict(ele)
                    item_copy.setdefault("key", ele.get("key"))
                    item_copy.setdefault("title", ele.get("title"))
                    item_copy.setdefault("value", ele.get("value"))
                    new_value.append(item_copy)
                else:
                    new_value.append(ele)
            new_value.sort(key=lambda s: str(s.get("key") or "") if isinstance(s, dict) else "")
            value = new_value
        data[f"{system_config.get('parent__key')}.{system_config.get('key')}"] = value
    return data


def _decrypt_system_config_map(raw_map: dict | None) -> dict:
    from apps.common.secrets import decrypt_system_config_value

    if not raw_map:
        return {}
    return {k: decrypt_system_config_value(v) for k, v in raw_map.items()}


def init_system_config():
    """初始化系统配置缓存"""
    try:
        if dispatch_db_type == "redis":
            cache.set("init_system_config", _get_all_system_config())
            return
        if is_tenants_mode():
            from django_tenants.utils import get_tenant_model, tenant_context

            for tenant in get_tenant_model().objects.filter():
                with tenant_context(tenant):
                    settings.SYSTEM_CONFIG[connection.tenant.schema_name] = _get_all_system_config()
        else:
            settings.SYSTEM_CONFIG = _get_all_system_config()
    except Exception:
        print("请先进行数据库迁移!")
    return


def schedule_system_config_refresh():
    """
    Refresh SystemConfig cache ONCE after the outermost DB transaction commits.
    Coalesces multiple saves/deletes inside the same transaction (including nested
    savepoints) while automatically discarding callbacks on rollback.
    """
    from django.db import transaction

    if not connection.in_atomic_block:
        refresh_system_config()
        return

    current_sids = list(connection.savepoint_ids)
    tx_token = getattr(connection, "_sys_cfg_tx_token", None)
    if tx_token is None or not connection.run_on_commit:
        tx_token = object()
        connection._sys_cfg_tx_token = tx_token

    for entry in connection.run_on_commit:
        queued_sids, func = entry[0], entry[1]
        if getattr(func, "_sys_cfg_tx_token", None) is tx_token and len(queued_sids) <= len(current_sids):
            if list(queued_sids) == current_sids[: len(queued_sids)]:
                return

    def _coalesced_refresh():
        if getattr(connection, "_sys_cfg_last_refreshed_token", None) is tx_token:
            return
        connection._sys_cfg_last_refreshed_token = tx_token
        if getattr(connection, "_sys_cfg_tx_token", None) is tx_token:
            connection._sys_cfg_tx_token = None
        refresh_system_config()

    _coalesced_refresh._sys_cfg_tx_token = tx_token
    transaction.on_commit(_coalesced_refresh)


def refresh_system_config():
    """刷新系统配置缓存"""
    fresh = _get_all_system_config()
    stamp = _get_system_config_db_stamp()
    if dispatch_db_type == "redis":
        try:
            cache.set("init_system_config", fresh)
        except Exception as exc:
            logger.warning("Failed updating Redis system config cache: %s", exc)
        _SYSTEM_CONFIG_STAMP_BY_SCHEMA[_schema_cache_key()] = stamp
        return
    if is_tenants_mode():
        from django_tenants.utils import get_tenant_model, tenant_context

        for tenant in get_tenant_model().objects.filter():
            with tenant_context(tenant):
                skey = connection.tenant.schema_name
                settings.SYSTEM_CONFIG[skey] = _get_all_system_config()
                _SYSTEM_CONFIG_STAMP_BY_SCHEMA[skey] = _get_system_config_db_stamp()
    else:
        settings.SYSTEM_CONFIG = fresh
        _SYSTEM_CONFIG_STAMP_BY_SCHEMA["__default__"] = stamp


def get_system_config(schema_name=None):
    """
    获取系统配置中所有配置（缓存中仅保存密文，读取时按需解密返回）。
    处于未提交事务内时直接读取当前事务数据库视图，不污染跨请求共享缓存。
    多 Worker 或外部重置数据库时通过轻量版本戳自动刷新，避免进程内存脏读。
    """
    if connection.in_atomic_block:
        return _decrypt_system_config_map(_get_all_system_config())
    if dispatch_db_type == "redis":
        try:
            init_cfg_data = cache.get("init_system_config")
            if not init_cfg_data:
                refresh_system_config()
                init_cfg_data = cache.get("init_system_config") or {}
            return _decrypt_system_config_map(init_cfg_data)
        except Exception:
            return _decrypt_system_config_map(_get_all_system_config())
    skey = _schema_cache_key(schema_name)
    current_stamp = _get_system_config_db_stamp()
    cached_stamp = _SYSTEM_CONFIG_STAMP_BY_SCHEMA.get(skey)
    if not settings.SYSTEM_CONFIG or cached_stamp != current_stamp:
        refresh_system_config()
    if is_tenants_mode():
        system_cfg = settings.SYSTEM_CONFIG.get(schema_name or connection.tenant.schema_name)
    else:
        system_cfg = settings.SYSTEM_CONFIG
    return _decrypt_system_config_map(system_cfg or {})


def get_system_config_values(key, schema_name=None):
    """获取系统配置数据（读取时按需解密，避免 Redis 缓存明文或事务未提交脏读）"""
    from apps.common.secrets import decrypt_system_config_value

    if connection.in_atomic_block:
        return decrypt_system_config_value(_get_all_system_config().get(key))
    if dispatch_db_type == "redis":
        try:
            system_config = cache.get("init_system_config")
            if not system_config:
                refresh_system_config()
                system_config = cache.get("init_system_config") or {}
            return decrypt_system_config_value(system_config.get(key))
        except Exception:
            return decrypt_system_config_value(_get_all_system_config().get(key))
    system_config = get_system_config(schema_name)
    return system_config.get(key)


def get_system_config_values_to_dict(key, schema_name=None):
    """获取系统配置数据并转换为字典（仅限于数组类型系统配置）"""
    values_dict = {}
    config_values = get_system_config_values(key, schema_name)
    if not isinstance(config_values, list):
        raise CustomValidationError("该方式仅限于数组类型系统配置")
    for ele in config_values:
        values_dict[ele.get("key")] = ele.get("value")
    return values_dict


def get_system_config_label(key, name, schema_name=None):
    """获取系统配置项 label 值"""
    children = get_system_config_values(key, schema_name) or []
    for ele in children:
        if ele.get("value") == str(name):
            return ele.get("label")
    return ""
