"""Anthropic Claude Messages API native plugin."""
from __future__ import annotations

import time
from typing import Any

import requests

from .base import AiInvokeResult, BaseAiProviderPlugin


class AnthropicClaudePlugin(BaseAiProviderPlugin):
    plugin_type = "anthropic"
    display_name = "Anthropic Claude"
    description = "原生接入 Anthropic Messages API（支持官方或企业代理网关的 Claude Sonnet / Opus / Haiku 模型）。"
    category = "llm"
    accent_color = "#D97757"
    version = "1.0.0"
    sensitive_keys = ("api_key",)
    config_schema = [
        {
            "key": "base_url",
            "label": "API Base URL",
            "type": "text",
            "required": True,
            "default": "https://api.anthropic.com/v1",
            "placeholder": "https://api.anthropic.com/v1",
        },
        {
            "key": "model",
            "label": "模型标识 (model)",
            "type": "text",
            "required": True,
            "placeholder": "claude-3-5-sonnet-latest / claude-sonnet-4-20250514",
        },
        {
            "key": "api_key",
            "label": "Anthropic API Key",
            "type": "password",
            "required": True,
            "placeholder": "sk-ant-...",
        },
        {
            "key": "anthropic_version",
            "label": "API Version",
            "type": "text",
            "required": False,
            "default": "2023-06-01",
            "placeholder": "2023-06-01",
        },
    ]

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
        self.validate_config(config)
        base_url = str(config["base_url"]).strip().rstrip("/")
        url = base_url if base_url.endswith("/messages") else f"{base_url}/messages"
        model = str(config["model"]).strip()
        api_key = str(config.get("api_key") or "").strip()
        version = str(config.get("anthropic_version") or "2023-06-01").strip()

        headers = {
            "Content-Type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": version,
        }
        payload = {
            "model": model,
            "max_tokens": int(max_tokens),
            "temperature": float(temperature),
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_prompt}],
        }

        t0 = time.monotonic()
        resp = requests.post(
            url,
            json=payload,
            headers=headers,
            timeout=max(5, min(int(timeout_seconds), 180)),
        )
        latency_ms = int((time.monotonic() - t0) * 1000)

        if resp.status_code >= 400:
            raise RuntimeError(f"Anthropic 接口返回 HTTP {resp.status_code}: {(resp.text or '')[:300]}")

        data = resp.json()
        blocks = data.get("content") or []
        parts = [str(b.get("text") or "") for b in blocks if isinstance(b, dict) and b.get("type") == "text"]
        usage = data.get("usage") or {}
        if "input_tokens" in usage or "output_tokens" in usage:
            usage = {
                "prompt_tokens": usage.get("input_tokens", 0),
                "completion_tokens": usage.get("output_tokens", 0),
                "total_tokens": (usage.get("input_tokens", 0) or 0) + (usage.get("output_tokens", 0) or 0),
            }

        return AiInvokeResult(
            content="\n".join(p for p in parts if p).strip(),
            model=data.get("model") or model,
            usage=usage,
            latency_ms=latency_ms,
        )
