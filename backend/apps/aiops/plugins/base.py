"""Base class for pluggable BubuSentry AI Model & Agent Platform providers."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass
class AiInvokeResult:
    content: str
    model: str = ""
    usage: dict[str, Any] = field(default_factory=dict)
    latency_ms: int = 0
    raw_meta: dict[str, Any] = field(default_factory=dict)


class BaseAiProviderPlugin(ABC):
    """Abstract base class for built-in and external AI Model / Agent plugins."""

    plugin_type: str = ""
    display_name: str = ""
    description: str = ""
    category: str = "llm"  # llm | agent | custom
    accent_color: str = "#2563EB"
    version: str = "1.0.0"
    source: str = "builtin"
    sensitive_keys: tuple[str, ...] = ("api_key",)
    config_schema: list[dict[str, Any]] = []

    def get_metadata(self) -> dict[str, Any]:
        return {
            "plugin_type": self.plugin_type,
            "display_name": self.display_name or self.plugin_type,
            "description": self.description,
            "category": self.category,
            "accent_color": self.accent_color,
            "version": self.version,
            "source": self.source,
            "config_schema": self.config_schema,
            "sensitive_keys": list(self.sensitive_keys),
        }

    def validate_config(self, config: dict[str, Any]) -> None:
        """Validate required fields declared in config_schema."""
        for field_def in self.config_schema:
            if field_def.get("required"):
                key = field_def["key"]
                val = (config or {}).get(key)
                if val is None or (isinstance(val, str) and not val.strip()):
                    raise ValueError(f"缺少必填配置项：{field_def.get('label', key)} ({key})")

    @abstractmethod
    def invoke(
        self,
        config: dict[str, Any],
        *,
        system_prompt: str,
        user_prompt: str,
        context: dict[str, Any],
        scenario: str = "alert_triage",
        timeout_seconds: int = 45,
        temperature: float = 0.2,
        max_tokens: int = 1800,
    ) -> AiInvokeResult:
        """Execute a diagnosis/generation request against the configured LLM or Agent platform."""

    def test_connection(self, config: dict[str, Any], timeout_seconds: int = 15) -> dict[str, Any]:
        """Default health check calling invoke with a minimal ping prompt."""
        self.validate_config(config)
        res = self.invoke(
            config,
            system_prompt="You are a concise health-check responder.",
            user_prompt="Reply with OK.",
            context={"ping": True},
            scenario="ping",
            timeout_seconds=timeout_seconds,
            temperature=0.0,
            max_tokens=16,
        )
        return {
            "ok": True,
            "model": res.model,
            "latency_ms": res.latency_ms,
            "reply": res.content[:120],
            "error": "",
        }
