"""Base contract for BubuSentry external CMDB sync plugins (entry_points group: bubusentry.cmdb_plugins)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class CmdbAssetRecord:
    """Normalized asset record returned by a CMDB plugin before local upsert."""

    external_id: str
    asset_type: str = "host"
    name: str = ""
    primary_ip: str = ""
    hostname: str = ""
    lookup_keys: list[str] = field(default_factory=list)
    attributes: dict[str, Any] = field(default_factory=dict)


@dataclass
class CmdbPullResult:
    assets: list[CmdbAssetRecord] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class BaseCmdbPlugin:
    """Abstract base class for pluggable CMDB asset sync connectors."""

    plugin_type: str = ""
    display_name: str = ""
    description: str = ""
    accent_color: str = "#2563EB"
    version: str = "1.0.0"
    sensitive_keys: tuple[str, ...] = ()
    config_schema: list[dict[str, Any]] = []
    default_field_mappings: dict[str, str] = {}

    def get_metadata(self) -> dict[str, Any]:
        return {
            "plugin_type": self.plugin_type,
            "display_name": self.display_name,
            "description": self.description,
            "accent_color": self.accent_color,
            "version": self.version,
            "sensitive_keys": list(self.sensitive_keys),
            "config_schema": self.config_schema,
            "default_field_mappings": dict(self.default_field_mappings),
        }

    def validate_config(self, config: dict[str, Any]) -> None:
        cfg = config or {}
        for field_spec in self.config_schema:
            if field_spec.get("required"):
                key = field_spec["key"]
                val = cfg.get(key)
                if val is None or (isinstance(val, str) and not val.strip()):
                    raise ValueError(f"缺少必填配置项：{field_spec.get('label') or key}")

    def test_connection(self, config: dict[str, Any]) -> tuple[bool, str]:
        raise NotImplementedError

    def pull_assets(self, config: dict[str, Any]) -> CmdbPullResult:
        raise NotImplementedError
