"""Shared parsing, sanitization, and normalization helpers for all 4 Aliyun inbound adapters."""
from __future__ import annotations

import copy
import json
from typing import Any

_NULL_STRINGS = {"null", "none", "nil", "undefined", ""}
_DEDUP_IGNORED_DIMS = {"userId", "userid", "regionId", "region", "aliyun_mode", "sls_alert_instance_id"}

ALIYUN_SEVERITY_MAP: dict[str, str] = {
    "p0": "P0",
    "critical": "P0",
    "10": "P0",
    "p1": "P1",
    "high": "P1",
    "error": "P1",
    "8": "P1",
    "p2": "P2",
    "warn": "P2",
    "warning": "P2",
    "medium": "P2",
    "6": "P2",
    "p3": "P3",
    "info": "P3",
    "low": "P3",
    "4": "P3",
    "p4": "P4",
    "2": "P4",
}

ALIYUN_STATUS_MAP: dict[str, str] = {
    "alert": "firing",
    "firing": "firing",
    "triggered": "firing",
    "occurred": "firing",
    "persistent": "firing",
    "insufficient_data": "firing",
    "ok": "resolved",
    "resolved": "resolved",
    "recovered": "resolved",
}


def clean_str(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, str):
        s = val.strip()
        if s.lower() in _NULL_STRINGS:
            return None
        return s
    return str(val)


def extract_region_from_arn(arn: str | None) -> str | None:
    """Parse region from Aliyun ARN like acs:rds:cn-beijing:123456:instance/rm-xxx."""
    if not arn or not arn.startswith("acs:"):
        return None
    parts = arn.split(":")
    if len(parts) >= 4 and parts[2] and parts[2] != "*":
        return parts[2]
    return None


def build_dim_dedup_target(dims: dict[str, Any], fallback_host: str | None) -> str | None:
    """
    Build a deterministic multi-dimension dedup target so alerts sharing the same
    instanceId but different device / ip / port / database / pod never collide.
    """
    meaningful = sorted(
        (str(k), str(v))
        for k, v in dims.items()
        if k not in _DEDUP_IGNORED_DIMS and clean_str(v) is not None
    )
    if meaningful:
        return ",".join(f"{k}={v}" for k, v in meaningful)
    return fallback_host


def parse_aliyun_dimensions(raw_dims: Any) -> dict[str, Any]:
    if isinstance(raw_dims, dict):
        return {str(k).strip(): v for k, v in raw_dims.items() if clean_str(v) is not None}
    if isinstance(raw_dims, str):
        text = raw_dims.strip()
        if not text or text.lower() in _NULL_STRINGS:
            return {}
        if text.startswith("{") and text.endswith("}"):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    return {str(k).strip(): v for k, v in parsed.items() if clean_str(v) is not None}
            except json.JSONDecodeError:
                parsed = None
        cleaned = text.strip("{}")
        result: dict[str, str] = {}
        for pair in cleaned.split(","):
            if "=" in pair:
                k, v = pair.split("=", 1)
                val = clean_str(v.strip().strip("'\""))
                if k.strip() and val is not None:
                    result[k.strip()] = val
            elif ":" in pair:
                k, v = pair.split(":", 1)
                val = clean_str(v.strip().strip("'\""))
                if k.strip() and val is not None:
                    result[k.strip()] = val
        return result
    return {}


def sanitize_cms1_nulls(ev: dict[str, Any]) -> None:
    """Aliyun CMS 1.0 x-www-form-urlencoded sends literal 'null' for unset fields."""
    for key in (
        "instanceName",
        "regionId",
        "regionName",
        "groupId",
        "productGroupName",
        "preTriggerLevel",
        "unit",
    ):
        if key in ev and isinstance(ev[key], str) and ev[key].strip().lower() in _NULL_STRINGS:
            ev[key] = None


def is_sls_payload(item: dict[str, Any]) -> bool:
    if item.get("alert_type") == "sls_alert":
        return True
    if any(k in item for k in ("告警标题", "告警规则名称", "告警规则所在Project", "告警严重度")):
        return True
    if item.get("alert_id") and item.get("project") and ("fire_results" in item or "alert_instance_id" in item):
        return True
    return False


def is_cms2_payload(item: dict[str, Any]) -> bool:
    if isinstance(item.get("alerts"), list):
        return True
    if item.get("incidentId") is not None:
        return True
    if isinstance(item.get("labels"), dict) and (
        isinstance(item.get("annotations"), dict) or "state" in item or "severity" in item
    ):
        return True
    return False


def is_system_event(item: dict[str, Any]) -> bool:
    if isinstance(item.get("alert"), dict) and (
        item["alert"].get("source") == "SYS_EVENT" or item["alert"].get("eventName")
    ):
        return True
    if item.get("product") and (item.get("name") or item.get("eventName") or item.get("eventType")):
        return True
    return False


def enrich_cms1_metric(raw: dict[str, Any]) -> dict[str, Any]:
    ev = copy.deepcopy(raw)
    sanitize_cms1_nulls(ev)

    dims = parse_aliyun_dimensions(ev.get("dimensions"))
    dims_orig = parse_aliyun_dimensions(ev.get("dimensionsOriginal"))
    merged_dims = {**dims, **dims_orig}
    ev["_dimensions"] = merged_dims
    ev["_aliyun_mode"] = "cms1_metric"

    expr = clean_str(ev.get("expression"))
    cur_val = clean_str(ev.get("curValue"))
    metric = clean_str(ev.get("metricName") or ev.get("rawMetricName"))
    unit = clean_str(ev.get("unit")) or ""
    sub_hint = ", ".join(
        f"{k}={merged_dims[k]}"
        for k in ("device", "mountpoint", "ip", "port", "database", "diskId", "pod")
        if k in merged_dims
    )
    if expr and cur_val is not None:
        prefix = f"{metric}" if metric else ""
        if sub_hint:
            prefix = f"{prefix}[{sub_hint}]" if prefix else f"[{sub_hint}]"
        prefix = f"{prefix}: " if prefix else ""
        ev["_description"] = f"{prefix}{expr} (当前值: {cur_val}{unit})"
    else:
        ev["_description"] = expr or clean_str(ev.get("rawMessage")) or cur_val

    ev["_title"] = clean_str(ev.get("alertName") or ev.get("ruleName") or metric)
    ev["_severity"] = clean_str(ev.get("triggerLevel") or ev.get("level"))
    ev["_status"] = clean_str(ev.get("alertState"))
    ev["_host"] = clean_str(
        ev.get("instanceName")
        or merged_dims.get("instanceId")
        or merged_dims.get("ip")
        or merged_dims.get("clusterId")
    )
    ev["_occurred_at"] = clean_str(ev.get("timestamp"))
    ev["_dedup_primary"] = clean_str(ev.get("ruleId") or ev.get("alertName"))
    ev["_dedup_target"] = build_dim_dedup_target(merged_dims, ev["_host"])
    return ev


def enrich_system_event(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize Aliyun CMS 1.0 System Events across RDS / ECS / SLB / Redis / DTS / ACK."""
    ev = copy.deepcopy(raw)
    alert_obj = ev.get("alert") if isinstance(ev.get("alert"), dict) else None
    src = alert_obj if alert_obj is not None else ev

    raw_content = src.get("content")
    content_str = clean_str(raw_content) if isinstance(raw_content, str) else None
    content = raw_content if isinstance(raw_content, dict) else {}

    nested_content = content.get("content")
    if isinstance(nested_content, str):
        content_str = content_str or clean_str(nested_content)
        inner_content = content
    elif isinstance(nested_content, dict):
        inner_content = nested_content
    else:
        inner_content = content

    extra = inner_content.get("extra") if isinstance(inner_content.get("extra"), dict) else {}
    cloud_event = extra.get("cloudEvent") if isinstance(extra.get("cloudEvent"), dict) else {}
    ce_data = cloud_event.get("data") if isinstance(cloud_event.get("data"), dict) else {}

    product = clean_str(src.get("product") or content.get("product") or ce_data.get("cmsProduct")) or "Aliyun"
    event_name = clean_str(src.get("name") or src.get("eventName") or content.get("name")) or "SystemEvent"
    event_type = clean_str(src.get("eventType") or inner_content.get("eventType") or ce_data.get("eventType"))
    event_status = clean_str(
        src.get("status")
        or src.get("alertStatus")
        or inner_content.get("eventStatus")
        or ce_data.get("eventStatus")
    )
    resource_id = clean_str(src.get("resourceId") or src.get("arn") or content.get("resourceId"))
    region_id = clean_str(
        src.get("regionId")
        or content.get("regionId")
        or extra.get("region")
        or ce_data.get("regionId")
        or cloud_event.get("region")
        or extract_region_from_arn(resource_id)
    )

    content_inst = clean_str(
        inner_content.get("instanceId")
        or inner_content.get("ecsInstanceId")
        or inner_content.get("dbInstanceId")
        or inner_content.get("clusterId")
        or inner_content.get("jobId")
        or inner_content.get("dtsJobId")
        or inner_content.get("podName")
        or inner_content.get("InstanceName")
        or inner_content.get("ecsInstanceName")
        or ce_data.get("instanceId")
        or ce_data.get("resourceId")
    )
    top_inst = clean_str(src.get("instanceName") or content.get("instanceName"))
    if top_inst == "instanceName" and (content_inst or resource_id):
        host = content_inst or resource_id
    else:
        host = content_inst or top_inst or resource_id

    disk_id = clean_str(inner_content.get("diskId") or ce_data.get("diskId"))
    cluster_id = clean_str(inner_content.get("clusterId") or ce_data.get("clusterId"))
    job_id = clean_str(inner_content.get("jobId") or inner_content.get("dtsJobId") or ce_data.get("jobId"))

    raw_desc_candidates = [
        content_str,
        clean_str(extra.get("reasonZh")),
        clean_str(extra.get("impactZh")),
        clean_str(extra.get("reasonEn")),
        clean_str(extra.get("impactEn")),
        clean_str(inner_content.get("reason")),
        clean_str(ce_data.get("detailReason")),
        clean_str(ce_data.get("detailImpact")),
        clean_str(ce_data.get("eventReason")),
        clean_str(ce_data.get("eventImpact")),
    ]
    desc_parts: list[str] = []
    for part in raw_desc_candidates:
        if part and part not in desc_parts:
            desc_parts.append(part)
    if not desc_parts:
        fallback_bits = [f"{product} {event_name}"]
        if disk_id:
            fallback_bits.append(f"diskId={disk_id}")
        if host:
            fallback_bits.append(f"resource={host}")
        if event_status:
            fallback_bits.append(f"status={event_status}")
        desc = " | ".join(fallback_bits)
    else:
        desc = " | ".join(desc_parts)

    dims: dict[str, Any] = {
        "aliyun_mode": "cms1_system_event",
        "product": product,
        "event_name": event_name,
    }
    for k, v in {
        "event_type": event_type,
        "event_status": event_status,
        "resource_id": resource_id,
        "regionId": region_id,
        "instanceId": content_inst,
        "diskId": disk_id,
        "clusterId": cluster_id,
        "jobId": job_id,
        "db_type": clean_str(ce_data.get("dbType")),
        "event_code": clean_str(ce_data.get("eventCode")),
        "event_category": clean_str(ce_data.get("eventCategory")),
    }.items():
        if v is not None:
            dims[k] = v

    ev["_aliyun_mode"] = "cms1_system_event"
    ev["_title"] = f"[{product}] {event_name}"
    ev["_description"] = desc
    ev["_severity"] = clean_str(
        src.get("level")
        or src.get("severity")
        or content.get("level")
        or ce_data.get("eventLevel")
    )
    is_recovery_name = event_name.lower().endswith(("recovered", "unlock", "resumed"))
    is_recovery_status = bool(event_status and event_status.lower() in {"ok", "resolved", "recovered"})
    ev["_status"] = "resolved" if (is_recovery_name or is_recovery_status) else "firing"
    ev["_host"] = host
    ev["_occurred_at"] = clean_str(
        inner_content.get("publishTime")
        or inner_content.get("executeStartTime")
        or extra.get("eventTime")
        or ce_data.get("startTime")
        or cloud_event.get("time")
        or src.get("timestamp")
        or src.get("eventTime")
    )
    ev["_dedup_primary"] = clean_str(src.get("ruleName")) or f"{product}:{event_name}"
    dedup_bits = [b for b in (product, event_name, host, disk_id, job_id) if b]
    ev["_dedup_target"] = "|".join(dedup_bits) if dedup_bits else clean_str(src.get("id") or inner_content.get("eventId"))
    ev["_dimensions"] = dims
    return ev


def enrich_sls_alert(raw: dict[str, Any]) -> dict[str, Any]:
    """
    Normalize both real Aliyun SLS webhook formats:
      1. Built-in Chinese template (`sls.builtin.cn`): literal Chinese JSON keys + 2/4/6/8/10 severity
      2. Raw SLS Alert object (`alert_type="sls_alert"` / `{{ . | toJson }}`)
    """
    ev = copy.deepcopy(raw)
    is_cn_builtin = any(k in ev for k in ("告警标题", "告警规则名称", "告警规则所在Project"))

    if is_cn_builtin:
        rule_name = clean_str(ev.get("告警规则名称"))
        title = clean_str(ev.get("告警标题")) or rule_name or "Aliyun SLS Alert"
        desc = clean_str(ev.get("告警内容")) or title
        project = clean_str(ev.get("告警规则所在Project"))
        alert_inst_id = clean_str(ev.get("触发告警的实例ID"))
        status = clean_str(ev.get("告警状态")) or "firing"
        severity = clean_str(ev.get("告警严重度"))
        occurred_at = clean_str(ev.get("此次评估的触发时间") or ev.get("告警首次触发时间"))
        uid = clean_str(ev.get("阿里云账号"))

        dims: dict[str, Any] = {"aliyun_mode": "sls_builtin"}
        if project:
            dims["project"] = project
        if rule_name:
            dims["rule_name"] = rule_name
        if alert_inst_id:
            dims["sls_alert_instance_id"] = alert_inst_id
        if uid:
            dims["aliuid"] = uid

        ev["_aliyun_mode"] = "sls_builtin"
        ev["_title"] = title
        ev["_description"] = desc
        ev["_severity"] = severity
        ev["_status"] = status
        ev["_host"] = project or rule_name
        ev["_occurred_at"] = occurred_at
        ev["_dedup_primary"] = rule_name or title
        ev["_dedup_target"] = "|".join(p for p in (project, title) if p) or title
        ev["_dimensions"] = dims
        return ev

    labels = dict(ev.get("labels")) if isinstance(ev.get("labels"), dict) else {}
    annos = dict(ev.get("annotations")) if isinstance(ev.get("annotations"), dict) else {}
    fire_results = ev.get("fire_results") if isinstance(ev.get("fire_results"), list) else []
    first_row = fire_results[0] if fire_results and isinstance(fire_results[0], dict) else {}

    project = clean_str(ev.get("project"))
    region = clean_str(ev.get("region"))
    store = clean_str(ev.get("store"))
    if not store and isinstance(ev.get("results"), list) and ev["results"] and isinstance(ev["results"][0], dict):
        store = clean_str(ev["results"][0].get("store"))
    alert_id = clean_str(ev.get("alert_id"))
    alert_name = clean_str(ev.get("alert_name"))
    host = clean_str(
        first_row.get("instance")
        or annos.get("instance")
        or labels.get("instance")
        or first_row.get("host")
        or first_row.get("service")
        or store
        or project
    )
    title = clean_str(annos.get("title") or alert_name or alert_id) or "Aliyun SLS Alert"
    desc = clean_str(annos.get("desc") or annos.get("description") or annos.get("message") or ev.get("condition")) or title

    dims = dict(labels)
    dims["aliyun_mode"] = "sls_raw"
    if project:
        dims.setdefault("project", project)
    if store:
        dims.setdefault("logstore", store)
    if region:
        dims.setdefault("regionId", region)
    if alert_id:
        dims.setdefault("alert_id", alert_id)
    if first_row.get("service"):
        dims.setdefault("service", str(first_row["service"]))

    ev["_aliyun_mode"] = "sls_raw"
    ev["_title"] = title
    ev["_description"] = desc
    ev["_severity"] = clean_str(ev.get("severity"))
    ev["_status"] = clean_str(ev.get("status")) or "firing"
    ev["_host"] = host
    ev["_occurred_at"] = clean_str(ev.get("alert_time") or ev.get("fire_time"))
    ev["_dedup_primary"] = alert_id or alert_name or title
    ev["_dedup_target"] = build_dim_dedup_target(dims, host)
    ev["_dimensions"] = dims
    return ev


def split_cms2_events(payload: dict[str, Any], mode_tag: str = "cms2") -> list[dict[str, Any]]:
    """Normalize CloudMonitor 2.0 / ARMS Alertmanager (`alerts[]`) or Incident (`events[]`) payloads."""
    if isinstance(payload.get("alerts"), list):
        common_labels = payload.get("commonLabels") if isinstance(payload.get("commonLabels"), dict) else {}
        common_annos = payload.get("commonAnnotations") if isinstance(payload.get("commonAnnotations"), dict) else {}
        out: list[dict[str, Any]] = []
        for alert in payload["alerts"]:
            if not isinstance(alert, dict):
                continue
            ev = copy.deepcopy(alert)
            labels = dict(common_labels)
            if isinstance(ev.get("labels"), dict):
                labels.update(ev["labels"])
            annos = dict(common_annos)
            if isinstance(ev.get("annotations"), dict):
                annos.update(ev["annotations"])
            labels.setdefault("aliyun_mode", mode_tag)
            ev["_aliyun_mode"] = mode_tag
            ev["_dimensions"] = labels
            ev["_title"] = clean_str(annos.get("summary") or annos.get("title") or labels.get("alertname"))
            ev["_description"] = clean_str(annos.get("description") or annos.get("message") or annos.get("_aliyun_arms_alert_value"))
            ev["_severity"] = clean_str(labels.get("severity") or ev.get("severity"))
            ev["_status"] = clean_str(ev.get("status") or payload.get("status"))
            ev["_host"] = clean_str(
                labels.get("instance")
                or labels.get("instanceId")
                or labels.get("_aliyun_arms_involvedObject_name")
                or labels.get("_aliyun_arms_involvedObject_id")
                or labels.get("host")
                or labels.get("pod")
            )
            ev["_external_url"] = clean_str(ev.get("generatorURL") or payload.get("externalURL") or annos.get("runbook_url"))
            ev["_occurred_at"] = clean_str(ev.get("startsAt"))
            ev["_dedup_primary"] = clean_str(ev.get("fingerprint") or labels.get("alertname") or payload.get("groupKey"))
            ev["_dedup_target"] = build_dim_dedup_target(labels, ev["_host"])
            out.append(ev)
        return out

    top_labels = payload.get("labels") if isinstance(payload.get("labels"), dict) else {}
    top_annos = payload.get("annotations") if isinstance(payload.get("annotations"), dict) else {}
    sub_events = (
        payload.get("events")
        if isinstance(payload.get("events"), list) and payload["events"]
        else (
            payload.get("alertEvents")
            if isinstance(payload.get("alertEvents"), list) and payload["alertEvents"]
            else [None]
        )
    )

    out = []
    for sub in sub_events:
        ev = copy.deepcopy(sub) if isinstance(sub, dict) else copy.deepcopy(payload)
        labels = dict(top_labels)
        if isinstance(ev.get("labels"), dict):
            labels.update(ev["labels"])
        if isinstance(ev.get("dimensions"), dict):
            labels.update(ev["dimensions"])
        annos = dict(top_annos)
        if isinstance(ev.get("annotations"), dict):
            annos.update(ev["annotations"])

        labels.setdefault("aliyun_mode", mode_tag)
        if payload.get("incidentId"):
            labels.setdefault("incident_id", str(payload["incidentId"]))
        if payload.get("alertId"):
            labels.setdefault("alert_id", str(payload["alertId"]))

        ev["_aliyun_mode"] = mode_tag
        ev["_dimensions"] = labels
        ev["_title"] = clean_str(
            ev.get("title")
            or payload.get("title")
            or ev.get("alertName")
            or payload.get("alertName")
            or labels.get("alertname")
        )
        ev["_description"] = clean_str(
            annos.get("message")
            or annos.get("description")
            or annos.get("summary")
            or ev.get("message")
            or payload.get("message")
        )
        ev["_severity"] = clean_str(
            ev.get("severity")
            or ev.get("level")
            or payload.get("severity")
            or payload.get("level")
            or labels.get("severity")
        )
        ev["_status"] = clean_str(
            ev.get("state")
            or ev.get("status")
            or payload.get("state")
            or payload.get("status")
        )
        ev["_host"] = clean_str(
            labels.get("instance")
            or labels.get("instanceId")
            or labels.get("_aliyun_arms_involvedObject_name")
            or labels.get("_aliyun_arms_involvedObject_id")
            or labels.get("host")
            or labels.get("pod")
            or labels.get("service")
            or labels.get("logstore")
        )
        ev["_external_url"] = clean_str(
            annos.get("runbook_url")
            or annos.get("console_url")
            or ev.get("alertUrl")
            or payload.get("consoleUrl")
        )
        ev["_occurred_at"] = clean_str(
            ev.get("time")
            or ev.get("timestamp")
            or ev.get("startTime")
            or payload.get("timestamp")
            or payload.get("alertTime")
        )
        ev["_dedup_primary"] = clean_str(
            payload.get("incidentId")
            or payload.get("alertId")
            or ev.get("alertName")
            or payload.get("alertName")
            or ev["_title"]
        )
        ev["_dedup_target"] = build_dim_dedup_target(labels, ev["_host"])
        out.append(ev)
    return out


def base_aliyun_mapping(source_label: str) -> dict[str, Any]:
    return {
        "fields": {
            "title": "_title || alertName || ruleName || metricName || title",
            "description": "_description || expression || rawMessage || curValue",
            "severity": "_severity || triggerLevel || level || severity",
            "status": "_status || alertState || state || status",
            "host": "_host || instanceName || _dimensions.instanceId",
            "external_url": "_external_url || alertUrl || consoleUrl",
            "occurred_at": "_occurred_at || timestamp || eventTime",
        },
        "severity_map": dict(ALIYUN_SEVERITY_MAP),
        "default_severity": "P2",
        "status_map": dict(ALIYUN_STATUS_MAP),
        "default_status": "firing",
        "dedup_key_exprs": [
            "_dedup_primary || ruleId || alertName",
            "_dedup_target || instanceName || _dimensions.instanceId",
        ],
        "labels_expr": "_dimensions",
        "label_mappings": {
            "aliyun_mode": "_aliyun_mode",
            "metric": "rawMetricName || metricName",
            "namespace": "namespace",
            "product": "product",
            "region": "regionId || _dimensions.regionId || _dimensions.region",
            "instance_id": "_dimensions.instanceId",
        },
        "static_labels": {"source": source_label, "cloud": "aliyun"},
        "regex_extractors": [],
    }
