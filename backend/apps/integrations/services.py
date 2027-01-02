"""Shared ingestion & dry-run mapping/enrichment/silence execution service."""
import time
from typing import Any

from apps.alerts.drop import match_drop_rule
from apps.alerts.inhibit import match_inhibit_rule
from apps.alerts.silence import match_silence_rule
from apps.enrichments.engine import run_enrichment, run_tag_rules
from apps.incidents.service import preview_routing_decision

from .adapters import get_adapter
from .headers import prepare_adapter_headers
from .mapping import execute_mapping, merge_mapping_config, validate_mapping_config


def run_mapping_pipeline(
    integration,
    payload: Any,
    headers: dict[str, str] | None = None,
    mapping_config_override: dict[str, Any] | None = None,
    include_enrichment: bool = True,
    allow_http_enrichment: bool = True,
    read_only_enrichment: bool = False,
) -> dict[str, Any]:
    """
    Execute Stages 1~5 of the BubuSentry pipeline:
      1. Adapter unpack (`split_events`)
      2. JMESPath + Regex mapping + normalization + SHA256 fingerprint
      3. External Enrichment (static table / HTTP CMDB with Redis cache & fallback)
      4. Dynamic Key:Value TagRule engine
      5. Silence rule prediction (once / cron / eternal)

    Used identically by both Celery `process_raw_event` and `/dry-run/` API so
    online preview matches production execution 100%.
    """
    started = time.perf_counter()
    adapter = get_adapter(integration.adapter_type)

    effective_override = (
        mapping_config_override
        if mapping_config_override is not None
        else integration.mapping_config
    )
    if effective_override:
        validate_mapping_config(effective_override)

    effective_mapping = merge_mapping_config(adapter.default_mapping(), effective_override)
    safe_headers = prepare_adapter_headers(
        headers or {},
        extra_sensitive_names=adapter.sensitive_header_names(),
    )
    split_items = adapter.split_events(payload, safe_headers)

    events_trace: list[dict[str, Any]] = []
    for index, raw_item in enumerate(split_items):
        mapped = execute_mapping(
            raw_event=raw_item,
            mapping_config=effective_mapping,
            workspace_id=integration.workspace_id,
            integration_id=integration.id,
        )
        normalized = mapped["normalized"]
        # Align canonical integration_id, integration_name, source & adapter_type fields with
        # `alert_to_matcher_event` so DropRule / SilenceRule / InhibitRule / RoutingRule match identically.
        normalized.setdefault("integration_id", str(integration.id) if getattr(integration, "id", None) else "")
        normalized.setdefault("integration_name", getattr(integration, "name", "") or "")
        normalized.setdefault("source", getattr(integration, "name", "") or "")
        normalized.setdefault("adapter_type", getattr(integration, "adapter_type", "") or "")

        enrichment_trace: dict[str, Any] = {"added_labels": {}, "traces": []}
        tag_rules_trace: dict[str, Any] = {"added_labels": {}, "matched_rules": []}
        drop_match_info = None
        silence_match_info = None
        inhibit_match_info = None
        routing_preview = None

        if include_enrichment:
            enrichment_trace = run_enrichment(
                integration.workspace_id,
                normalized,
                allow_http=allow_http_enrichment,
                read_only=read_only_enrichment,
            )
            tag_rules_trace = run_tag_rules(integration.workspace_id, normalized)
            mapped["labels"] = dict(normalized["labels"])

            is_resolved_ev = str(normalized.get("status") or "").lower() == "resolved"
            matched_drop = match_drop_rule(integration.workspace_id, normalized)
            if matched_drop is not None:
                drop_match_info = {
                    "rule_id": matched_drop.id,
                    "name": matched_drop.name,
                    "description": matched_drop.description,
                }
            elif not is_resolved_ev:
                matched_silence = match_silence_rule(integration.workspace_id, normalized)
                if matched_silence is not None:
                    silence_match_info = {
                        "rule_id": matched_silence.id,
                        "name": matched_silence.name,
                        "mode": matched_silence.mode,
                        "reason": matched_silence.reason,
                    }
                else:
                    inhibit_hit = match_inhibit_rule(integration.workspace_id, normalized)
                    if inhibit_hit is not None:
                        inh_rule, src_alert = inhibit_hit
                        inhibit_match_info = {
                            "rule_id": inh_rule.id,
                            "name": inh_rule.name,
                            "source_alert_id": src_alert.id,
                            "source_alert_title": src_alert.title,
                        }
                    else:
                        routing_preview = preview_routing_decision(integration.workspace_id, normalized)

        events_trace.append(
            {
                "index": index,
                **mapped,
                "enrichment": enrichment_trace,
                "tag_rules": tag_rules_trace,
                "drop_match": drop_match_info,
                "silence_match": silence_match_info,
                "inhibit_match": inhibit_match_info,
                "routing_preview": routing_preview,
            }
        )

    duration_ms = round((time.perf_counter() - started) * 1000, 2)
    return {
        "adapter_type": integration.adapter_type,
        "adapter_name": adapter.display_name,
        "split_count": len(split_items),
        "effective_mapping": effective_mapping,
        "events": events_trace,
        "duration_ms": duration_ms,
    }
