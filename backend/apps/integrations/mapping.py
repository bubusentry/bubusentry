"""JMESPath + Regex configurable field mapping & static validation engine."""
import copy
import hashlib
import json
import re
from typing import Any

import jmespath
from jmespath.exceptions import JMESPathError

VALID_SEVERITIES = {"P0", "P1", "P2", "P3", "P4"}
VALID_STATUSES = {"firing", "resolved"}

DEFAULT_SEVERITY_ALIASES = {
    "p0": "P0",
    "disaster": "P0",
    "critical": "P0",
    "emerg": "P0",
    "emergency": "P0",
    "fatal": "P0",
    "5": "P0",
    "p1": "P1",
    "high": "P1",
    "error": "P1",
    "severe": "P1",
    "4": "P1",
    "p2": "P2",
    "average": "P2",
    "warning": "P2",
    "warn": "P2",
    "medium": "P2",
    "3": "P2",
    "p3": "P3",
    "minor": "P3",
    "low": "P3",
    "notice": "P3",
    "2": "P3",
    "p4": "P4",
    "info": "P4",
    "information": "P4",
    "not classified": "P4",
    "1": "P4",
    "0": "P4",
}

DEFAULT_STATUS_ALIASES = {
    "firing": "firing",
    "problem": "firing",
    "alert": "firing",
    "alarm": "firing",
    "triggered": "firing",
    "open": "firing",
    "1": "firing",
    "resolved": "resolved",
    "ok": "resolved",
    "recovery": "resolved",
    "recovered": "resolved",
    "closed": "resolved",
    "0": "resolved",
}


class MappingValidationError(ValueError):
    """Raised when mapping_config contains invalid JMESPath, Regex, or schema."""

    def __init__(self, errors: dict[str, str]):
        self.errors = errors
        super().__init__(json.dumps(errors, ensure_ascii=False))


def _compile_jmespath(expr: Any, field_name: str, errors: dict[str, str]):
    if expr in (None, ""):
        return None
    if not isinstance(expr, str):
        errors[field_name] = "表达式必须为字符串。"
        return None
    try:
        return jmespath.compile(expr)
    except JMESPathError as exc:
        errors[field_name] = f"无效的 JMESPath 表达式: {exc}"
        return None


def validate_mapping_config(config: Any) -> dict[str, Any]:
    """
    Statically validate mapping_config before saving or dry-running.
    Compiles every JMESPath expression and every regex pattern to prevent
    broken rules from ever reaching production.
    """
    if config is None:
        return {}
    if not isinstance(config, dict):
        raise MappingValidationError({"mapping_config": "mapping_config 必须是 JSON 对象。"})

    errors: dict[str, str] = {}

    fields = config.get("fields", {})
    if fields is not None:
        if not isinstance(fields, dict):
            errors["fields"] = "fields 必须是字典对象。"
        else:
            for key, expr in fields.items():
                _compile_jmespath(expr, f"fields.{key}", errors)

    labels_expr = config.get("labels_expr")
    if labels_expr is not None:
        _compile_jmespath(labels_expr, "labels_expr", errors)

    label_mappings = config.get("label_mappings", {})
    if label_mappings is not None:
        if not isinstance(label_mappings, dict):
            errors["label_mappings"] = "label_mappings 必须是字典对象。"
        else:
            for label_key, expr in label_mappings.items():
                _compile_jmespath(expr, f"label_mappings.{label_key}", errors)

    static_labels = config.get("static_labels", {})
    if static_labels is not None and not isinstance(static_labels, dict):
        errors["static_labels"] = "static_labels 必须是键值字典。"

    dedup_key_exprs = config.get("dedup_key_exprs", [])
    if dedup_key_exprs is not None:
        if not isinstance(dedup_key_exprs, list):
            errors["dedup_key_exprs"] = "dedup_key_exprs 必须是 JMESPath 字符串列表。"
        else:
            for idx, expr in enumerate(dedup_key_exprs):
                _compile_jmespath(expr, f"dedup_key_exprs[{idx}]", errors)

    severity_map = config.get("severity_map", {})
    if severity_map is not None:
        if not isinstance(severity_map, dict):
            errors["severity_map"] = "severity_map 必须是字典对象。"
        else:
            for src, target in severity_map.items():
                if str(target).upper() not in VALID_SEVERITIES:
                    errors[f"severity_map.{src}"] = (
                        f"目标告警级别 '{target}' 不合法，仅允许 P0~P4。"
                    )

    default_severity = config.get("default_severity")
    if default_severity is not None and str(default_severity).upper() not in VALID_SEVERITIES:
        errors["default_severity"] = f"默认级别 '{default_severity}' 不合法，仅允许 P0~P4。"

    status_map = config.get("status_map", {})
    if status_map is not None:
        if not isinstance(status_map, dict):
            errors["status_map"] = "status_map 必须是字典对象。"
        else:
            for src, target in status_map.items():
                if str(target).lower() not in VALID_STATUSES:
                    errors[f"status_map.{src}"] = (
                        f"目标状态 '{target}' 不合法，仅允许 firing 或 resolved。"
                    )

    default_status = config.get("default_status")
    if default_status is not None and str(default_status).lower() not in VALID_STATUSES:
        errors["default_status"] = f"默认状态 '{default_status}' 不合法，仅允许 firing 或 resolved。"

    regex_extractors = config.get("regex_extractors", [])
    if regex_extractors is not None:
        if not isinstance(regex_extractors, list):
            errors["regex_extractors"] = "regex_extractors 必须是列表。"
        else:
            for idx, rule in enumerate(regex_extractors):
                prefix = f"regex_extractors[{idx}]"
                if not isinstance(rule, dict):
                    errors[prefix] = "每条正则提取规则必须是字典对象。"
                    continue
                pattern = rule.get("pattern")
                source_field = rule.get("source_field")
                source_expr = rule.get("source_expr")
                if not source_field and not source_expr:
                    errors[f"{prefix}.source_field"] = "必须指定 source_field 或 source_expr。"
                if source_expr:
                    _compile_jmespath(source_expr, f"{prefix}.source_expr", errors)
                if not pattern or not isinstance(pattern, str):
                    errors[f"{prefix}.pattern"] = "pattern 必须是非空正则表达式字符串。"
                else:
                    try:
                        compiled = re.compile(pattern)
                        if not compiled.groupindex:
                            errors[f"{prefix}.pattern"] = (
                                "正则表达式必须包含至少一个命名捕获组，例如 (?P<service>\\w+)。"
                            )
                    except re.error as exc:
                        errors[f"{prefix}.pattern"] = f"无效的正则表达式: {exc}"

    if errors:
        raise MappingValidationError(errors)

    return config


def merge_mapping_config(default_cfg: dict[str, Any], user_cfg: dict[str, Any] | None) -> dict[str, Any]:
    """Deep-merge user mapping_config overrides onto adapter defaults."""
    merged = copy.deepcopy(default_cfg or {})
    if not user_cfg:
        return merged

    for key, value in user_cfg.items():
        if value is None:
            continue
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key].update(value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def _eval_jmespath(expr: str | None, data: dict[str, Any], warnings: list[str], name: str) -> Any:
    if not expr:
        return None
    try:
        return jmespath.search(expr, data)
    except JMESPathError as exc:
        warnings.append(f"表达式 {name} ({expr}) 执行异常: {exc}")
        return None


def _stringify(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, (dict, list)):
        return json.dumps(val, ensure_ascii=False, sort_keys=True)
    return str(val).strip()


def _normalize_severity(raw_val: Any, severity_map: dict[str, str], default_severity: str) -> str:
    if raw_val is None or str(raw_val).strip() == "":
        return default_severity
    key = str(raw_val).strip().lower()
    lower_map = {str(k).strip().lower(): str(v).upper() for k, v in (severity_map or {}).items()}
    if key in lower_map and lower_map[key] in VALID_SEVERITIES:
        return lower_map[key]
    if key in DEFAULT_SEVERITY_ALIASES:
        return DEFAULT_SEVERITY_ALIASES[key]
    upper = key.upper()
    if upper in VALID_SEVERITIES:
        return upper
    return default_severity


def _normalize_status(raw_val: Any, status_map: dict[str, str], default_status: str) -> str:
    if raw_val is None or str(raw_val).strip() == "":
        return default_status
    key = str(raw_val).strip().lower()
    lower_map = {str(k).strip().lower(): str(v).lower() for k, v in (status_map or {}).items()}
    if key in lower_map and lower_map[key] in VALID_STATUSES:
        return lower_map[key]
    if key in DEFAULT_STATUS_ALIASES:
        return DEFAULT_STATUS_ALIASES[key]
    return default_status


def _extract_labels_from_value(val: Any) -> dict[str, str]:
    labels: dict[str, str] = {}
    if isinstance(val, dict):
        for k, v in val.items():
            if v is not None and str(k).strip():
                labels[str(k).strip()[:64]] = _stringify(v)[:255]
    elif isinstance(val, list):
        for item in val:
            if isinstance(item, dict):
                k = item.get("tag") or item.get("key") or item.get("name")
                v = item.get("value")
                if k is not None and v is not None:
                    labels[str(k).strip()[:64]] = _stringify(v)[:255]
            elif isinstance(item, str) and ":" in item:
                k, v = item.split(":", 1)
                if k.strip():
                    labels[k.strip()[:64]] = v.strip()[:255]
    return labels


def compute_fingerprint(workspace_id: int, integration_id: int, dedup_key: str) -> str:
    raw = f"{workspace_id}:{integration_id}:{dedup_key}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def execute_mapping(
    raw_event: dict[str, Any],
    mapping_config: dict[str, Any],
    workspace_id: int,
    integration_id: int,
) -> dict[str, Any]:
    """
    Execute field extraction, label extraction (JMESPath + Regex), normalization,
    and fingerprint calculation for a single split event.
    """
    warnings: list[str] = []
    fields_cfg = mapping_config.get("fields", {})

    extracted_fields: dict[str, Any] = {}
    for field_name in ("title", "description", "severity", "status", "host", "external_url", "occurred_at"):
        expr = fields_cfg.get(field_name)
        extracted_fields[field_name] = _eval_jmespath(expr, raw_event, warnings, f"fields.{field_name}")

    default_severity = str(mapping_config.get("default_severity", "P2")).upper()
    if default_severity not in VALID_SEVERITIES:
        default_severity = "P2"
    default_status = str(mapping_config.get("default_status", "firing")).lower()
    if default_status not in VALID_STATUSES:
        default_status = "firing"

    title = _stringify(extracted_fields.get("title")) or "Untitled Alert"
    description = _stringify(extracted_fields.get("description"))
    severity = _normalize_severity(
        extracted_fields.get("severity"),
        mapping_config.get("severity_map", {}),
        default_severity,
    )
    status = _normalize_status(
        extracted_fields.get("status"),
        mapping_config.get("status_map", {}),
        default_status,
    )
    host = _stringify(extracted_fields.get("host"))[:128]
    external_url = _stringify(extracted_fields.get("external_url"))[:512]
    occurred_at = _stringify(extracted_fields.get("occurred_at"))

    # 1. Base labels from labels_expr
    labels: dict[str, str] = {}
    labels_expr = mapping_config.get("labels_expr")
    if labels_expr:
        raw_labels = _eval_jmespath(labels_expr, raw_event, warnings, "labels_expr")
        labels.update(_extract_labels_from_value(raw_labels))

    # 2. Explicit per-label JMESPath mappings
    for label_key, expr in (mapping_config.get("label_mappings") or {}).items():
        val = _eval_jmespath(expr, raw_event, warnings, f"label_mappings.{label_key}")
        sval = _stringify(val)
        if sval:
            labels[str(label_key).strip()[:64]] = sval[:255]

    # 3. Regex named-group extractors
    regex_matches: list[dict[str, Any]] = []
    normalized_lookup = {
        "title": title,
        "description": description,
        "host": host,
        "external_url": external_url,
    }
    for idx, rule in enumerate(mapping_config.get("regex_extractors") or []):
        pattern = rule.get("pattern")
        if not pattern:
            continue
        if rule.get("source_expr"):
            target_text = _stringify(
                _eval_jmespath(rule["source_expr"], raw_event, warnings, f"regex_extractors[{idx}].source_expr")
            )
        else:
            src_field = rule.get("source_field", "title")
            target_text = normalized_lookup.get(src_field) or _stringify(raw_event.get(src_field))

        try:
            match = re.search(pattern, target_text)
        except re.error as exc:
            warnings.append(f"regex_extractors[{idx}] 正则执行失败: {exc}")
            continue

        if match:
            groups = {
                k[:64]: str(v).strip()[:255]
                for k, v in match.groupdict().items()
                if v is not None and str(v).strip() != ""
            }
            labels.update(groups)
            regex_matches.append(
                {
                    "index": idx,
                    "source": rule.get("source_expr") or rule.get("source_field"),
                    "matched": True,
                    "groups": groups,
                }
            )
        else:
            regex_matches.append(
                {
                    "index": idx,
                    "source": rule.get("source_expr") or rule.get("source_field"),
                    "matched": False,
                    "groups": {},
                }
            )

    # 4. Static labels (applied without clobbering explicit dynamic labels unless set)
    for k, v in (mapping_config.get("static_labels") or {}).items():
        if v is not None and str(k).strip():
            labels.setdefault(str(k).strip()[:64], _stringify(v)[:255])

    if host and "host" not in labels:
        labels["host"] = host

    # 5. Deduplication key & SHA256 fingerprint
    dedup_parts: list[str] = []
    for idx, expr in enumerate(mapping_config.get("dedup_key_exprs") or []):
        val = _eval_jmespath(expr, raw_event, warnings, f"dedup_key_exprs[{idx}]")
        sval = _stringify(val)
        if sval:
            dedup_parts.append(sval)

    if dedup_parts:
        dedup_key = "|".join(dedup_parts)
    else:
        dedup_key = f"{title}|{host}"

    fingerprint = compute_fingerprint(workspace_id, integration_id, dedup_key)

    normalized = {
        "title": title[:512],
        "description": description,
        "severity": severity,
        "status": status,
        "host": host,
        "external_url": external_url,
        "occurred_at": occurred_at,
        "labels": labels,
        "dedup_key": dedup_key,
        "fingerprint": fingerprint,
    }

    return {
        "raw_event": raw_event,
        "extracted_fields": extracted_fields,
        "regex_matches": regex_matches,
        "labels": labels,
        "dedup_key": dedup_key,
        "fingerprint": fingerprint,
        "normalized": normalized,
        "warnings": warnings,
    }
