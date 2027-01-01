"""External enrichment (static table & HTTP CMDB with cache/circuit-breaker) and TagRule execution engine."""
import logging
from typing import Any
from urllib.parse import quote

import jmespath
import requests
from django.core.cache import cache

from .cmdb_sync_engine import enrich_from_local_cmdb
from .matchers import evaluate_matchers
from .models import EnrichmentSource, EnrichmentSourceType, StaticEnrichmentEntry, TagRule

logger = logging.getLogger(__name__)

_EMPTY_SENTINEL = "__BUBUSENTRY_EMPTY__"
_CB_FAILURE_THRESHOLD = 5
_CB_OPEN_SECONDS = 30


def _stringify(val: Any) -> str:
    if val is None:
        return ""
    return str(val).strip()


def _lookup_http_enrichment(
    source: EnrichmentSource,
    lookup_value: str,
    *,
    read_only: bool = False,
) -> tuple[dict[str, str], dict[str, Any]]:
    from apps.common.secrets import decrypt_config_dict

    cfg = decrypt_config_dict(source.config or {})
    url_template = cfg.get("url_template") or cfg.get("url") or ""
    if not url_template:
        return {}, {"source_id": source.id, "name": source.name, "status": "skipped", "reason": "未配置 url_template"}

    cache_key = f"bubusentry:enrich:{source.id}:{lookup_value}"
    cached = cache.get(cache_key)
    if cached is not None:
        if cached == _EMPTY_SENTINEL:
            return {}, {"source_id": source.id, "name": source.name, "status": "cache_miss_cached", "added": {}}
        return dict(cached), {"source_id": source.id, "name": source.name, "status": "cache_hit", "added": cached}

    cb_open_key = f"bubusentry:enrich:cb_open:{source.id}"
    cb_fail_key = f"bubusentry:enrich:cb_fail:{source.id}"
    if cache.get(cb_open_key):
        return {}, {
            "source_id": source.id,
            "name": source.name,
            "status": "circuit_open",
            "reason": "外部富化源连续失败触发短时熔断，已降级跳过",
        }

    method = str(cfg.get("method", "GET")).upper()
    if read_only and method not in ("GET", "HEAD"):
        return {}, {
            "source_id": source.id,
            "name": source.name,
            "status": "skipped_non_readonly_method",
            "reason": f"只读仿真禁止执行非只读 HTTP 方法 ({method})",
            "added": {},
        }

    headers = cfg.get("headers") if isinstance(cfg.get("headers"), dict) else {}
    if isinstance(cfg.get("extra_headers"), dict):
        headers = {**headers, **cfg["extra_headers"]}
    if isinstance(cfg.get("custom_headers"), dict):
        headers = {**headers, **cfg["custom_headers"]}
    timeout_connect = float(cfg.get("timeout_connect", 1.0))
    timeout_read = float(cfg.get("timeout_read", 2.0))
    cache_ttl = int(cfg.get("cache_ttl", 600))
    empty_cache_ttl = int(cfg.get("empty_cache_ttl", 60))
    response_mappings = cfg.get("response_mappings") if isinstance(cfg.get("response_mappings"), dict) else {}

    url = url_template.replace("{key}", quote(lookup_value, safe="")).replace(
        "{value}", quote(lookup_value, safe="")
    )

    try:
        resp = requests.request(
            method=method,
            url=url,
            headers=headers,
            timeout=(timeout_connect, timeout_read),
        )
        if resp.status_code >= 500:
            raise requests.HTTPError(f"HTTP {resp.status_code}")
        if resp.status_code == 404:
            if not read_only:
                cache.set(cache_key, _EMPTY_SENTINEL, timeout=empty_cache_ttl)
            return {}, {"source_id": source.id, "name": source.name, "status": "not_found", "added": {}}
        resp.raise_for_status()
        body = resp.json() if resp.content else {}
    except Exception as exc:
        from apps.common.secrets import sanitize_secret_text

        extra_secrets = [str(v) for v in headers.values() if v]
        safe_exc = sanitize_secret_text(exc, max_len=200, extra_secrets=extra_secrets)
        logger.warning("HTTP enrichment source %s (%s) degraded: %s", source.id, source.name, safe_exc)
        if not read_only:
            fails = (cache.get(cb_fail_key) or 0) + 1
            cache.set(cb_fail_key, fails, timeout=60)
            if fails >= _CB_FAILURE_THRESHOLD:
                cache.set(cb_open_key, 1, timeout=_CB_OPEN_SECONDS)
        return {}, {
            "source_id": source.id,
            "name": source.name,
            "status": "degraded",
            "reason": safe_exc,
        }

    # Reset failure counter on healthy response (production only; read-only simulation never mutates shared breaker)
    if not read_only:
        cache.delete(cb_fail_key)

    added: dict[str, str] = {}
    if response_mappings:
        for label_key, expr in response_mappings.items():
            try:
                val = jmespath.search(str(expr), body)
            except Exception:
                val = None
            sval = _stringify(val)
            if sval:
                added[str(label_key)[:64]] = sval[:255]
    elif isinstance(body, dict):
        for k, v in body.items():
            if isinstance(v, (str, int, float, bool)) and str(k).strip():
                added[str(k).strip()[:64]] = _stringify(v)[:255]

    if not read_only:
        if added:
            cache.set(cache_key, added, timeout=cache_ttl)
        else:
            cache.set(cache_key, _EMPTY_SENTINEL, timeout=empty_cache_ttl)

    return added, {"source_id": source.id, "name": source.name, "status": "http_hit", "added": added}


def run_enrichment(
    workspace_id: int,
    normalized_event: dict[str, Any],
    *,
    allow_http: bool = True,
    read_only: bool = False,
) -> dict[str, Any]:
    """Run all active EnrichmentSources for the workspace and merge extra labels into normalized_event."""
    labels = dict(normalized_event.get("labels") or {})
    sources = list(
        EnrichmentSource.objects.filter(workspace_id=workspace_id, is_active=True).order_by("priority", "id")
    )
    total_added: dict[str, str] = {}
    traces: list[dict[str, Any]] = []

    for source in sources:
        lookup_value = _stringify(labels.get(source.match_label_key) or normalized_event.get(source.match_label_key))
        if not lookup_value:
            traces.append(
                {
                    "source_id": source.id,
                    "name": source.name,
                    "source_type": source.source_type,
                    "status": "no_key",
                    "match_label_key": source.match_label_key,
                }
            )
            continue

        if source.source_type == EnrichmentSourceType.STATIC_TABLE:
            entry = StaticEnrichmentEntry.objects.filter(
                source=source, lookup_key=lookup_value
            ).first()
            if entry and isinstance(entry.extra_labels, dict):
                added = {
                    str(k).strip()[:64]: _stringify(v)[:255]
                    for k, v in entry.extra_labels.items()
                    if v is not None and str(k).strip()
                }
                labels.update(added)
                total_added.update(added)
                traces.append(
                    {
                        "source_id": source.id,
                        "name": source.name,
                        "source_type": source.source_type,
                        "lookup_key": lookup_value,
                        "status": "matched",
                        "added": added,
                    }
                )
            else:
                traces.append(
                    {
                        "source_id": source.id,
                        "name": source.name,
                        "source_type": source.source_type,
                        "lookup_key": lookup_value,
                        "status": "miss",
                        "added": {},
                    }
                )
        elif source.source_type == EnrichmentSourceType.HTTP_API:
            if not allow_http:
                traces.append(
                    {
                        "source_id": source.id,
                        "name": source.name,
                        "source_type": source.source_type,
                        "lookup_key": lookup_value,
                        "status": "skipped_http_disabled",
                        "reason": "仿真默认跳过外部 HTTP 富化源（可勾选试探）",
                        "added": {},
                    }
                )
                continue
            added, info = _lookup_http_enrichment(source, lookup_value, read_only=read_only)
            if added:
                labels.update(added)
                total_added.update(added)
            traces.append({"source_type": source.source_type, "lookup_key": lookup_value, **info})

    # Local synced CMDB asset enrichment (zero external network I/O on ingest hot path)
    cmdb_added, cmdb_traces = enrich_from_local_cmdb(workspace_id, labels, normalized_event)
    if cmdb_added:
        total_added.update(cmdb_added)
    if cmdb_traces:
        traces.extend(cmdb_traces)

    normalized_event["labels"] = labels
    return {"added_labels": total_added, "traces": traces}


def run_tag_rules(workspace_id: int, normalized_event: dict[str, Any]) -> dict[str, Any]:
    """Evaluate active TagRules in priority order and apply matching labels (add / rename / map)."""
    labels = dict(normalized_event.get("labels") or {})
    rules = list(
        TagRule.objects.filter(workspace_id=workspace_id, is_active=True).order_by("priority", "id")
    )
    total_added: dict[str, str] = {}
    total_removed: list[str] = []
    matched_rules: list[dict[str, Any]] = []

    for rule in rules:
        # Always evaluate against latest enriched labels
        normalized_event["labels"] = labels
        if evaluate_matchers(rule.matchers, normalized_event):
            removed: list[str] = []
            for raw_rk in (rule.remove_keys or []):
                rk = str(raw_rk).strip()
                if rk and rk in labels:
                    labels.pop(rk, None)
                    removed.append(rk)
                    if rk not in total_removed:
                        total_removed.append(rk)

            added: dict[str, str] = {}
            for k, v in (rule.add_labels or {}).items():
                sk = str(k).strip()[:64]
                if not sk or v is None:
                    continue
                if not getattr(rule, "overwrite", True) and labels.get(sk):
                    continue
                sv = _stringify(v)[:255]
                labels[sk] = sv
                added[sk] = sv

            total_added.update(added)
            matched_rules.append(
                {
                    "rule_id": rule.id,
                    "name": rule.name,
                    "priority": rule.priority,
                    "added": added,
                    "removed_keys": removed,
                    "stop_on_match": rule.stop_on_match,
                }
            )
            if rule.stop_on_match:
                break

    normalized_event["labels"] = labels
    return {
        "added_labels": total_added,
        "removed_keys": total_removed,
        "matched_rules": matched_rules,
    }
