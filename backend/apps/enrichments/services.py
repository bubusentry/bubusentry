"""Domain services for enrichment CSV import, active alert label sync, and tag asset governance.

All Alert label mutations delegate exclusively to `apps.alerts.commands.batch_mutate_alert_labels`
so row locking, inverted index sync, action logging, and on_commit SSE broadcasts have a single owner.
"""
from __future__ import annotations

import csv
import io
from typing import Any

from django.db import transaction
from django.db.models import Count, Q

from apps.alerts.commands import (
    apply_alert_labels_batch,
    remove_alert_label_batch,
    rename_alert_labels_batch,
)
from apps.alerts.models import Alert, AlertHandlingStatus, AlertLabel
from apps.alerts.silence import alert_to_matcher_event

from .matchers import evaluate_matchers
from .models import EnrichmentSource, StaticEnrichmentEntry, TagDefinition, TagRule


def import_static_enrichment_csv(source: EnrichmentSource, csv_text: str) -> dict[str, int]:
    """Parse CSV text and upsert StaticEnrichmentEntry records for a static EnrichmentSource."""
    reader = csv.DictReader(io.StringIO(csv_text.strip()))
    if not reader.fieldnames:
        raise ValueError("CSV 缺少表头行。")

    key_col = "lookup_key" if "lookup_key" in reader.fieldnames else reader.fieldnames[0]
    created_count = 0
    updated_count = 0
    for row in reader:
        lookup_key = (row.get(key_col) or "").strip()
        if not lookup_key:
            continue
        extra_labels = {
            col.strip()[:64]: (val or "").strip()[:255]
            for col, val in row.items()
            if col and col != key_col and val is not None and str(val).strip() != ""
        }
        _, created = StaticEnrichmentEntry.objects.update_or_create(
            source=source,
            lookup_key=lookup_key,
            defaults={"extra_labels": extra_labels},
        )
        if created:
            created_count += 1
        else:
            updated_count += 1

    return {
        "source_id": source.id,
        "created": created_count,
        "updated": updated_count,
        "total": created_count + updated_count,
    }


def sync_static_entry_to_active_alerts(source: EnrichmentSource, entry: StaticEnrichmentEntry) -> int:
    """Propagate updated static CMDB enrichment labels to matching active (non-closed) alerts."""
    if not source.is_active or not isinstance(entry.extra_labels, dict) or not entry.extra_labels:
        return 0
    clean_extra = {
        str(k).strip()[:64]: str(v).strip()[:255]
        for k, v in entry.extra_labels.items()
        if str(k).strip() and v is not None and str(v).strip() != ""
    }
    if not clean_extra:
        return 0

    matched_alert_ids = AlertLabel.objects.filter(
        workspace_id=source.workspace_id,
        label_key=source.match_label_key,
        label_value=entry.lookup_key,
    ).values("alert_id")
    cond = Q(id__in=matched_alert_ids)
    if source.match_label_key == "host":
        cond |= Q(host=entry.lookup_key)

    candidate_ids = list(
        Alert.objects.filter(workspace_id=source.workspace_id)
        .exclude(handling_status=AlertHandlingStatus.CLOSED)
        .filter(cond)
        .distinct()
        .values_list("id", flat=True)
    )
    if not candidate_ids:
        return 0

    updated_ids = apply_alert_labels_batch(
        workspace_id=source.workspace_id,
        alert_ids=candidate_ids,
        add_labels=clean_extra,
        overwrite=True,
        record_log=False,
        broadcast_mode="per_alert",
    )
    return len(updated_ids)


def sync_tag_rule_to_active_alerts(rule: TagRule) -> int:
    """Propagate an active TagRule's add_labels / remove_keys to matching active (non-closed) alerts."""
    if not rule.is_active:
        return 0
    add_labels = rule.add_labels if isinstance(rule.add_labels, dict) else {}
    remove_keys = [str(k).strip() for k in (rule.remove_keys or []) if str(k).strip()]
    if not add_labels and not remove_keys:
        return 0

    alerts = list(
        Alert.objects.select_related("integration")
        .filter(workspace_id=rule.workspace_id)
        .exclude(handling_status=AlertHandlingStatus.CLOSED)
        .order_by("-last_fired_at")[:500]
    )
    matched_ids = [
        alert.id for alert in alerts if evaluate_matchers(rule.matchers, alert_to_matcher_event(alert))
    ]
    if not matched_ids:
        return 0

    updated_ids = apply_alert_labels_batch(
        workspace_id=rule.workspace_id,
        alert_ids=matched_ids,
        add_labels=add_labels,
        remove_keys=remove_keys,
        overwrite=bool(getattr(rule, "overwrite", True)),
        record_log=False,
        broadcast_mode="per_alert",
    )
    return len(updated_ids)


def build_tag_catalog(
    workspace_id: int,
    *,
    search: str = "",
    category_filter: str = "",
    source_filter: str = "all",
    page_param: str | None = None,
    page_size_param: str | None = None,
) -> dict[str, Any]:
    """Merge managed TagDefinitions with live AlertLabel inverted index counts."""
    defs = list(TagDefinition.objects.filter(workspace_id=workspace_id).order_by("label_key", "label_value", "id"))
    key_level_defs: dict[str, TagDefinition] = {}
    categories_set: set[str] = set()
    for d in defs:
        if d.label_value == "":
            key_level_defs[d.label_key] = d
        if d.category:
            categories_set.add(d.category)

    kv_counts_rows = (
        AlertLabel.objects.filter(workspace_id=workspace_id)
        .values("label_key", "label_value")
        .annotate(
            total_count=Count("alert_id", distinct=True),
            active_count=Count(
                "alert_id",
                filter=~Q(alert__handling_status=AlertHandlingStatus.CLOSED),
                distinct=True,
            ),
        )
    )
    kv_counts: dict[tuple[str, str], tuple[int, int]] = {
        (row["label_key"], row["label_value"]): (row["active_count"], row["total_count"])
        for row in kv_counts_rows
    }

    key_counts_rows = (
        AlertLabel.objects.filter(workspace_id=workspace_id)
        .values("label_key")
        .annotate(
            total_count=Count("alert_id", distinct=True),
            active_count=Count(
                "alert_id",
                filter=~Q(alert__handling_status=AlertHandlingStatus.CLOSED),
                distinct=True,
            ),
        )
    )
    key_counts: dict[str, tuple[int, int]] = {
        row["label_key"]: (row["active_count"], row["total_count"]) for row in key_counts_rows
    }

    items: list[dict[str, Any]] = []
    seen_kv: set[tuple[str, str]] = set()
    for d in defs:
        seen_kv.add((d.label_key, d.label_value))
        if d.label_value == "":
            active_cnt, total_cnt = key_counts.get(d.label_key, (0, 0))
        else:
            active_cnt, total_cnt = kv_counts.get((d.label_key, d.label_value), (0, 0))
        key_def = key_level_defs.get(d.label_key)
        items.append(
            {
                "id": d.id,
                "managed": True,
                "is_key_only": d.label_value == "",
                "label_key": d.label_key,
                "label_value": d.label_value,
                "label": f"{d.label_key}:{d.label_value}" if d.label_value else d.label_key,
                "display_name": d.display_name,
                "color": d.color or (key_def.color if key_def else ""),
                "category": d.category or (key_def.category if key_def else ""),
                "description": d.description,
                "is_active": d.is_active,
                "active_alert_count": active_cnt,
                "total_alert_count": total_cnt,
                "updated_at": d.updated_at.isoformat() if d.updated_at else None,
            }
        )

    for (k, v), (active_cnt, total_cnt) in kv_counts.items():
        if (k, v) in seen_kv:
            continue
        key_def = key_level_defs.get(k)
        items.append(
            {
                "id": None,
                "managed": False,
                "is_key_only": False,
                "label_key": k,
                "label_value": v,
                "label": f"{k}:{v}",
                "display_name": "",
                "color": key_def.color if key_def and key_def.is_active else "",
                "category": key_def.category if key_def and key_def.is_active else "",
                "description": "",
                "is_active": True,
                "active_alert_count": active_cnt,
                "total_alert_count": total_cnt,
                "updated_at": None,
            }
        )

    summary = {
        "total": len(items),
        "managed": sum(1 for it in items if it["managed"]),
        "discovered": sum(1 for it in items if not it["managed"]),
    }

    filtered = items
    if source_filter == "managed":
        filtered = [it for it in filtered if it["managed"]]
    elif source_filter == "discovered":
        filtered = [it for it in filtered if not it["managed"]]
    if category_filter:
        filtered = [it for it in filtered if it["category"] == category_filter]
    if search:
        filtered = [
            it
            for it in filtered
            if search in it["label"].lower()
            or search in (it["display_name"] or "").lower()
            or search in (it["category"] or "").lower()
            or search in (it["description"] or "").lower()
        ]

    filtered.sort(
        key=lambda it: (
            0 if it["managed"] else 1,
            -it["active_alert_count"],
            -it["total_alert_count"],
            it["label_key"],
            it["label_value"],
        )
    )

    total_filtered = len(filtered)
    if page_param or page_size_param:
        try:
            page = max(1, int(page_param or 1))
        except (TypeError, ValueError):
            page = 1
        try:
            page_size = min(200, max(1, int(page_size_param or 20)))
        except (TypeError, ValueError):
            page_size = 20
        start = (page - 1) * page_size
        paged_results = filtered[start : start + page_size]
    else:
        page = 1
        page_size = total_filtered or 20
        paged_results = filtered

    return {
        "count": total_filtered,
        "page": page,
        "page_size": page_size,
        "summary": summary,
        "categories": sorted(categories_set),
        "results": paged_results,
    }


def assert_can_manage_tag_rules(*, workspace_id: int, actor) -> None:
    """Enforce single authoritative ADMIN+ permission check for creating/modifying TagRules."""
    from rest_framework.exceptions import PermissionDenied
    from apps.workspace.models import WorkspaceRole
    from apps.workspace.permissions import has_workspace_role

    if not actor or not has_workspace_role(actor, workspace_id, WorkspaceRole.ADMIN):
        raise PermissionDenied("创建或修改标签映射规则需要协作空间管理员（ADMIN）及以上权限。")


def create_tag_rule_for_workspace(
    *,
    workspace_id: int,
    actor,
    rule_data: dict[str, Any],
    sync_active_alerts: bool = False,
) -> TagRule:
    """Single domain entry for TagRule creation (enforces ADMIN+ role & TagRuleSerializer validation)."""
    from .serializers import TagRuleSerializer

    assert_can_manage_tag_rules(workspace_id=workspace_id, actor=actor)
    serializer = TagRuleSerializer(data=rule_data, context={"workspace_id": workspace_id})
    serializer.is_valid(raise_exception=True)
    rule = serializer.save(workspace_id=workspace_id)
    if sync_active_alerts:
        sync_tag_rule_to_active_alerts(rule)
    return rule


def rename_tag_assets(
    *,
    workspace_id: int,
    old_key: str,
    old_value: str,
    new_key: str,
    new_value: str,
    include_closed: bool,
    update_definition: bool,
    create_mapping_rule: bool,
    mapping_rule_name: str,
    mapping_rule_priority: int = 50,
    mapping_rule_overwrite: bool = True,
    mapping_rule_is_active: bool = True,
    mapping_rule_stop_on_match: bool = False,
    actor,
) -> dict[str, Any]:
    """Atomically rename/merge alert labels via `alerts.commands` and optionally update definitions/rules."""
    if create_mapping_rule and not old_value and not new_value:
        raise ValueError("自动映射规则需要明确的新标签值（new_value），或指定原标签值（old_value）。")

    label_qs = AlertLabel.objects.filter(workspace_id=workspace_id, label_key=old_key)
    if old_value:
        label_qs = label_qs.filter(label_value=old_value)

    if create_mapping_rule:
        assert_can_manage_tag_rules(workspace_id=workspace_id, actor=actor)
        matcher = (
            {"key": old_key, "op": "=", "value": old_value}
            if old_value
            else {"key": old_key, "op": "=~", "value": ".+"}
        )
        rule_name = mapping_rule_name or f"标签映射: {old_key}:{old_value or '*'} -> {new_key}:{new_value}"
        remove_keys = [old_key] if old_key != new_key else []
        pending_rule_data: dict[str, Any] | None = {
            "name": rule_name[:128],
            "description": f"由标签重命名/映射自动创建（{old_key}:{old_value or '*'} -> {new_key}:{new_value}）",
            "priority": mapping_rule_priority,
            "matchers": [matcher],
            "add_labels": {new_key: new_value},
            "remove_keys": remove_keys,
            "overwrite": mapping_rule_overwrite,
            "stop_on_match": mapping_rule_stop_on_match,
            "is_active": mapping_rule_is_active,
        }
        from .serializers import TagRuleSerializer

        pre_ser = TagRuleSerializer(data=pending_rule_data, context={"workspace_id": workspace_id})
        pre_ser.is_valid(raise_exception=True)
    else:
        pending_rule_data = None

    alert_qs = Alert.objects.filter(workspace_id=workspace_id, id__in=label_qs.values("alert_id"))
    if not include_closed:
        alert_qs = alert_qs.exclude(handling_status=AlertHandlingStatus.CLOSED)
    candidate_ids = list(alert_qs.values_list("id", flat=True)[:1000])

    definition_id = None
    mapping_rule_id = None
    with transaction.atomic():
        updated_ids = rename_alert_labels_batch(
            workspace_id=workspace_id,
            alert_ids=candidate_ids,
            old_key=old_key,
            old_value=old_value,
            new_key=new_key,
            new_value=new_value,
            actor=actor,
            broadcast_action="rename",
        )

        if update_definition:
            old_def = TagDefinition.objects.filter(
                workspace_id=workspace_id, label_key=old_key, label_value=old_value
            ).first()
            new_def = TagDefinition.objects.filter(
                workspace_id=workspace_id, label_key=new_key, label_value=new_value
            ).first()
            if old_def and not new_def:
                old_def.label_key = new_key
                old_def.label_value = new_value
                old_def.save(update_fields=["label_key", "label_value", "updated_at"])
                definition_id = old_def.id
            elif old_def and new_def:
                if not new_def.color and old_def.color:
                    new_def.color = old_def.color
                if not new_def.category and old_def.category:
                    new_def.category = old_def.category
                if not new_def.description and old_def.description:
                    new_def.description = old_def.description
                new_def.save(update_fields=["color", "category", "description", "updated_at"])
                old_def.delete()
                definition_id = new_def.id
            elif new_def:
                definition_id = new_def.id
            else:
                created_def = TagDefinition.objects.create(
                    workspace_id=workspace_id,
                    label_key=new_key,
                    label_value=new_value,
                )
                definition_id = created_def.id

        if pending_rule_data is not None:
            rule = create_tag_rule_for_workspace(
                workspace_id=workspace_id,
                actor=actor,
                rule_data=pending_rule_data,
                sync_active_alerts=False,
            )
            mapping_rule_id = rule.id

    return {
        "updated_alert_count": len(updated_ids),
        "alert_ids": updated_ids,
        "definition_id": definition_id,
        "mapping_rule_id": mapping_rule_id,
    }


def bind_tag_to_alerts(
    *,
    workspace_id: int,
    alert_ids: list[int],
    new_labels: dict[str, str],
    ensure_definition: bool,
    actor,
) -> dict[str, Any]:
    """Bind tag key/value pairs to selected alerts via `alerts.commands` and optionally ensure TagDefinitions."""
    with transaction.atomic():
        updated_ids = apply_alert_labels_batch(
            workspace_id=workspace_id,
            alert_ids=alert_ids,
            add_labels=new_labels,
            overwrite=True,
            force_update=True,
            actor=actor,
            record_log=True,
            broadcast_mode="auto",
            broadcast_action="bind",
        )
        if ensure_definition:
            for k, v in new_labels.items():
                TagDefinition.objects.get_or_create(
                    workspace_id=workspace_id,
                    label_key=k,
                    label_value=v,
                )

    return {"updated_count": len(updated_ids), "alert_ids": updated_ids}


def unbind_tag_from_alerts(
    *,
    workspace_id: int,
    label_key: str,
    label_value: str,
    alert_ids: list[int],
    apply_all_active: bool,
    include_closed: bool,
    actor,
) -> tuple[int, list[int]]:
    """Unbind a tag key (or exact key=value) from selected or active alerts via `alerts.commands`."""
    qs = Alert.objects.filter(workspace_id=workspace_id)
    if alert_ids:
        qs = qs.filter(id__in=alert_ids)
    else:
        label_qs = AlertLabel.objects.filter(workspace_id=workspace_id, label_key=label_key)
        if label_value:
            label_qs = label_qs.filter(label_value=label_value)
        qs = qs.filter(id__in=label_qs.values("alert_id"))
        if apply_all_active and not include_closed:
            qs = qs.exclude(handling_status=AlertHandlingStatus.CLOSED)

    candidate_ids = list(qs.values_list("id", flat=True)[:1000])
    updated_ids = remove_alert_label_batch(
        workspace_id=workspace_id,
        alert_ids=candidate_ids,
        label_key=label_key,
        label_value=label_value,
        actor=actor,
        broadcast_action="unbind",
    )
    return len(updated_ids), updated_ids
