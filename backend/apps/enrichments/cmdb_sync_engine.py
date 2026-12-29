"""CMDB asynchronous sync engine (Dry-Run diff, local cache upsert, field mapping & hot-path lookup)."""
from __future__ import annotations

import logging
import time
from typing import Any

import jmespath
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .cmdb_crypto import decrypt_cmdb_config
from .cmdb_plugins.base import CmdbAssetRecord
from .cmdb_plugins.registry import cmdb_plugin_registry
from .models import (
    CmdbAsset,
    CmdbMissingAssetPolicy,
    CmdbSyncMode,
    CmdbSyncRun,
    CmdbSyncSource,
    CmdbSyncStatus,
)

logger = logging.getLogger(__name__)


def _stringify(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, (list, tuple)):
        return ",".join(str(x).strip() for x in val if x is not None and str(x).strip())
    return str(val).strip()


def compute_mapped_labels(attributes: dict[str, Any], field_mappings: dict[str, Any] | None) -> dict[str, str]:
    """Evaluate user-configured JMESPath/key field mappings against raw CMDB attributes."""
    mappings = field_mappings if isinstance(field_mappings, dict) else {}
    attrs = attributes if isinstance(attributes, dict) else {}
    result: dict[str, str] = {}
    for target_key, expr in mappings.items():
        tk = str(target_key or "").strip()[:64]
        expr_str = str(expr or "").strip()
        if not tk or not expr_str:
            continue
        if expr_str in attrs:
            val = attrs.get(expr_str)
        else:
            try:
                val = jmespath.search(expr_str, attrs)
            except Exception:
                val = None
        sv = _stringify(val)[:255]
        if sv:
            result[tk] = sv
    return result


def recompute_source_asset_labels(source: CmdbSyncSource) -> int:
    """Recompute mapped_labels on existing cached assets when user edits field_mappings."""
    updated = 0
    for asset in CmdbAsset.objects.filter(source=source).iterator():
        new_labels = compute_mapped_labels(asset.attributes or {}, source.field_mappings)
        if new_labels != (asset.mapped_labels or {}):
            asset.mapped_labels = new_labels
            asset.save(update_fields=["mapped_labels", "updated_at"])
            updated += 1
    return updated


def execute_cmdb_sync(
    source: CmdbSyncSource,
    *,
    dry_run: bool = False,
    trigger_mode: str = "manual",
    triggered_by=None,
) -> CmdbSyncRun:
    """Pull assets from the configured CMDB plugin, compute diff, and optionally upsert local cache."""
    plugin = cmdb_plugin_registry.get(source.plugin_type)
    if not plugin:
        raise ValueError(f"未找到 CMDB 插件：{source.plugin_type}")

    run = CmdbSyncRun.objects.create(
        workspace_id=source.workspace_id,
        source=source,
        mode=CmdbSyncMode.DRY_RUN if dry_run else CmdbSyncMode.SYNC,
        trigger_mode=trigger_mode,
        status=CmdbSyncStatus.RUNNING,
        triggered_by=triggered_by,
    )
    t0 = time.monotonic()

    try:
        plain_cfg = decrypt_cmdb_config(source.config or {})
        pull_res = plugin.pull_assets(plain_cfg)
        pulled_assets: list[CmdbAssetRecord] = pull_res.assets or []
        warnings = list(pull_res.warnings or [])

        existing_map: dict[str, CmdbAsset] = {
            a.external_id: a for a in CmdbAsset.objects.filter(source=source)
        }
        seen_ext_ids: set[str] = set()
        now = timezone.now()

        to_create: list[dict[str, Any]] = []
        to_update: list[dict[str, Any]] = []
        unchanged_count = 0

        for rec in pulled_assets:
            ext_id = (rec.external_id or "").strip()[:128]
            if not ext_id or ext_id in seen_ext_ids:
                continue
            seen_ext_ids.add(ext_id)
            mapped = compute_mapped_labels(rec.attributes or {}, source.field_mappings)
            lookup_keys = sorted(
                {str(k).strip().lower() for k in (rec.lookup_keys or []) if str(k).strip()}
                | {
                    k.lower()
                    for k in (rec.primary_ip, rec.hostname, rec.name, ext_id)
                    if k and str(k).strip()
                }
            )
            payload = {
                "external_id": ext_id,
                "asset_type": (rec.asset_type or "host")[:32],
                "name": (rec.name or rec.hostname or rec.primary_ip or ext_id)[:128],
                "primary_ip": (rec.primary_ip or "")[:64],
                "hostname": (rec.hostname or "")[:128],
                "lookup_keys": lookup_keys,
                "attributes": rec.attributes or {},
                "mapped_labels": mapped,
            }
            existing = existing_map.get(ext_id)
            if not existing:
                to_create.append(payload)
            else:
                changed = (
                    existing.is_stale
                    or existing.name != payload["name"]
                    or existing.primary_ip != payload["primary_ip"]
                    or existing.hostname != payload["hostname"]
                    or existing.asset_type != payload["asset_type"]
                    or (existing.mapped_labels or {}) != mapped
                    or (existing.attributes or {}) != payload["attributes"]
                )
                if changed:
                    to_update.append(payload)
                else:
                    unchanged_count += 1

        missing_assets = [
            a for ext_id, a in existing_map.items() if ext_id not in seen_ext_ids and not a.is_stale
        ]

        if not dry_run:
            with transaction.atomic():
                for item in to_create:
                    CmdbAsset.objects.create(
                        workspace_id=source.workspace_id,
                        source=source,
                        last_synced_at=now,
                        is_stale=False,
                        **item,
                    )
                for item in to_update:
                    obj = existing_map[item["external_id"]]
                    for k, v in item.items():
                        setattr(obj, k, v)
                    obj.is_stale = False
                    obj.last_synced_at = now
                    obj.save()
                if missing_assets:
                    missing_ids = [a.id for a in missing_assets]
                    if source.missing_asset_policy == CmdbMissingAssetPolicy.DELETE:
                        CmdbAsset.objects.filter(id__in=missing_ids).delete()
                    else:
                        CmdbAsset.objects.filter(id__in=missing_ids).update(is_stale=True)

        stats = {
            "pulled": len(seen_ext_ids),
            "created": len(to_create),
            "updated": len(to_update),
            "unchanged": unchanged_count,
            "marked_stale": (
                len(missing_assets)
                if source.missing_asset_policy == CmdbMissingAssetPolicy.MARK_STALE
                else 0
            ),
            "deleted": (
                len(missing_assets)
                if source.missing_asset_policy == CmdbMissingAssetPolicy.DELETE
                else 0
            ),
        }
        diff_preview = {
            "to_create": [
                {
                    "external_id": x["external_id"],
                    "name": x["name"],
                    "primary_ip": x["primary_ip"],
                    "hostname": x["hostname"],
                    "mapped_labels": x["mapped_labels"],
                }
                for x in to_create[:50]
            ],
            "to_update": [
                {
                    "external_id": x["external_id"],
                    "name": x["name"],
                    "primary_ip": x["primary_ip"],
                    "hostname": x["hostname"],
                    "mapped_labels": x["mapped_labels"],
                }
                for x in to_update[:50]
            ],
            "missing": [
                {
                    "external_id": a.external_id,
                    "name": a.name,
                    "primary_ip": a.primary_ip,
                    "hostname": a.hostname,
                }
                for a in missing_assets[:50]
            ],
        }

        duration_ms = int((time.monotonic() - t0) * 1000)
        run.status = CmdbSyncStatus.SUCCEEDED
        run.stats_json = stats
        run.diff_preview_json = diff_preview
        run.warnings_json = warnings
        run.completed_at = timezone.now()
        run.duration_ms = duration_ms
        run.save(
            update_fields=[
                "status",
                "stats_json",
                "diff_preview_json",
                "warnings_json",
                "completed_at",
                "duration_ms",
            ]
        )

        if not dry_run:
            source.last_sync_at = run.completed_at
            source.last_sync_status = CmdbSyncStatus.SUCCEEDED
            source.last_sync_summary = stats
            source.save(update_fields=["last_sync_at", "last_sync_status", "last_sync_summary", "updated_at"])

        return run
    except Exception as exc:
        logger.warning("CMDB sync failed for source#%s (%s): %s", source.id, source.name, exc)
        run.status = CmdbSyncStatus.FAILED
        run.error_message = str(exc)[:1000]
        run.completed_at = timezone.now()
        run.duration_ms = int((time.monotonic() - t0) * 1000)
        run.save(update_fields=["status", "error_message", "completed_at", "duration_ms"])
        if not dry_run:
            source.last_sync_at = run.completed_at
            source.last_sync_status = CmdbSyncStatus.FAILED
            source.last_sync_summary = {"error": str(exc)[:300]}
            source.save(update_fields=["last_sync_at", "last_sync_status", "last_sync_summary", "updated_at"])
        return run


def _candidate_values(raw_val: str) -> list[str]:
    v = (raw_val or "").strip()
    if not v:
        return []
    cands = [v]
    # Prometheus-style instance "10.0.1.10:9100" -> also try "10.0.1.10"
    if ":" in v and v.count(":") == 1:
        host_part = v.split(":", 1)[0].strip()
        if host_part and host_part not in cands:
            cands.append(host_part)
    return cands


def enrich_from_local_cmdb(
    workspace_id: int,
    labels: dict[str, str],
    normalized_event: dict[str, Any],
) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """Zero-network-I/O enrichment against locally synced CmdbAsset rows."""
    sources = list(
        CmdbSyncSource.objects.filter(workspace_id=workspace_id, is_active=True).order_by("priority", "id")
    )
    if not sources:
        return {}, []

    total_added: dict[str, str] = {}
    traces: list[dict[str, Any]] = []

    for source in sources:
        keys_to_try = source.match_label_keys or ["host", "host_ip", "ip", "instance", "hostname"]
        matched_asset: CmdbAsset | None = None
        matched_key = ""
        matched_val = ""

        for key in keys_to_try:
            k = str(key or "").strip()
            if not k:
                continue
            raw_val = _stringify(labels.get(k) or normalized_event.get(k))
            if not raw_val:
                continue
            for cand in _candidate_values(raw_val):
                asset = (
                    CmdbAsset.objects.filter(workspace_id=workspace_id, source=source, is_stale=False)
                    .filter(Q(primary_ip__iexact=cand) | Q(hostname__iexact=cand) | Q(name__iexact=cand))
                    .first()
                )
                if asset:
                    matched_asset = asset
                    matched_key = k
                    matched_val = cand
                    break
            if matched_asset:
                break

        if not matched_asset:
            traces.append(
                {
                    "source_id": source.id,
                    "name": source.name,
                    "source_type": "cmdb_local",
                    "plugin_type": source.plugin_type,
                    "status": "miss",
                    "added": {},
                }
            )
            continue

        mapped = matched_asset.mapped_labels if isinstance(matched_asset.mapped_labels, dict) else {}
        if not mapped and source.field_mappings:
            mapped = compute_mapped_labels(matched_asset.attributes or {}, source.field_mappings)

        added: dict[str, str] = {}
        for lk, lv in mapped.items():
            sk = str(lk).strip()[:64]
            sv = _stringify(lv)[:255]
            if not sk or not sv:
                continue
            if not source.overwrite_existing_labels and labels.get(sk):
                continue
            labels[sk] = sv
            added[sk] = sv
            total_added[sk] = sv

        traces.append(
            {
                "source_id": source.id,
                "name": source.name,
                "source_type": "cmdb_local",
                "plugin_type": source.plugin_type,
                "match_key": matched_key,
                "lookup_key": matched_val,
                "asset_id": matched_asset.id,
                "asset_name": matched_asset.name,
                "status": "matched",
                "added": added,
            }
        )

    return total_added, traces
