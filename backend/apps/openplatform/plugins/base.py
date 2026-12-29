"""Base interface & dataclasses for pluggable Outbound Event Connectors."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Mapping

from apps.common.reliability import classify_http_delivery_receipt


@dataclass
class OutboundHttpRequest:
    method: str
    url: str
    headers: dict[str, str] = field(default_factory=dict)
    body: str = ""
    params: dict[str, Any] | None = None
    form_data: dict[str, Any] | None = None
    auth: tuple[str, str] | None = None


@dataclass
class OutboundParseResult:
    ok: bool
    external_ref: str = ""
    external_url: str = ""
    error_msg: str = ""
    delivery_status: str = ""  # "success" | "accepted" | "failed" | "unknown"
    evidence: dict[str, Any] = field(default_factory=dict)


class BaseOutboundPlugin(ABC):
    """
    Plugin contract for external system connectors (Generic Webhook, Jira, Jenkins, GitLab,
    or custom enterprise connectors loaded via `entry_points(group='bubusentry.outbound_plugins')`).
    """

    plugin_type: str = ""
    display_name: str = ""
    category: str = "webhook"  # webhook | itsm | cicd | custom
    icon_key: str = "webhook"
    accent_color: str = "#4F46E5"
    description: str = ""
    default_events: list[str] = ["incident.created", "incident.resolved"]
    sensitive_keys: list[str] = []
    header_dict_keys: list[str] = []
    config_schema: list[dict[str, Any]] = []

    def get_metadata(self) -> dict[str, Any]:
        return {
            "plugin_type": self.plugin_type,
            "display_name": self.display_name,
            "category": self.category,
            "icon_key": self.icon_key,
            "accent_color": self.accent_color,
            "description": self.description,
            "default_events": list(self.default_events),
            "sensitive_keys": list(self.sensitive_keys),
            "header_dict_keys": list(self.header_dict_keys),
            "config_schema": list(self.config_schema),
        }

    def validate_config(self, config: dict[str, Any]) -> dict[str, Any]:
        """Validate required schema fields & sanitize values."""
        cleaned = dict(config or {})
        errors: dict[str, str] = {}
        for field_def in self.config_schema:
            key = field_def["key"]
            required = bool(field_def.get("required"))
            val = cleaned.get(key)
            if required and (val is None or (isinstance(val, str) and not val.strip())):
                errors[key] = f"请填写「{field_def['label']}」"
            if isinstance(val, str) and field_def.get("type") == "url" and val.strip():
                if not val.strip().startswith(("http://", "https://")):
                    errors[key] = f"「{field_def['label']}」必须以 http:// 或 https:// 开头"
        if errors:
            raise ValueError(errors)
        return cleaned

    @abstractmethod
    def build_request(
        self,
        *,
        config: dict[str, Any],
        event_type: str,
        context: dict[str, Any],
        event_id: str,
        existing_external_ref: str = "",
    ) -> OutboundHttpRequest:
        raise NotImplementedError

    def parse_response(
        self,
        *,
        config: dict[str, Any],
        status_code: int,
        response_text: str,
        event_type: str,
        context: dict[str, Any],
        existing_external_ref: str = "",
        response_headers: Mapping[str, str] | None = None,
    ) -> OutboundParseResult:
        receipt = classify_http_delivery_receipt(status_code, response_text or "", response_headers)
        ext_ref = receipt.external_id or existing_external_ref
        return OutboundParseResult(
            ok=receipt.ok,
            external_ref=ext_ref,
            error_msg=receipt.error_msg,
            delivery_status=receipt.delivery_status,
            evidence=dict(receipt.evidence),
        )
