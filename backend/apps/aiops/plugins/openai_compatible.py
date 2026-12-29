"""OpenAI-compatible LLM plugin (OpenAI, DeepSeek, Qwen/DashScope, Zhipu, vLLM, local Ollama)."""
from __future__ import annotations

import time
from typing import Any

import requests

from .base import AiInvokeResult, BaseAiProviderPlugin


def post_openai_chat_completions(
    config: dict[str, Any],
    *,
    messages: list[dict[str, Any]],
    temperature: float = 0.2,
    max_tokens: int = 1800,
    timeout_seconds: int = 45,
    max_timeout: int = 180,
    tools: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], int]:
    """Shared HTTP transport for OpenAI-compatible Chat Completions (used by plugin & Agent Harness)."""
    base_url = str(config["base_url"]).strip().rstrip("/")
    url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
    model = str(config["model"]).strip()
    api_key = str(config.get("api_key") or "").strip()

    headers: dict[str, str] = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    for hk, hv in (config.get("extra_headers") or {}).items():
        if str(hk).strip():
            headers[str(hk).strip()] = str(hv)

    payload: dict[str, Any] = {
        "model": model,
        "temperature": float(temperature),
        "max_tokens": int(max_tokens),
        "messages": messages,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"

    t0 = time.monotonic()
    resp = requests.post(
        url,
        json=payload,
        headers=headers,
        timeout=max(5, min(int(timeout_seconds), int(max_timeout))),
    )
    latency_ms = int((time.monotonic() - t0) * 1000)

    if resp.status_code >= 400:
        raise RuntimeError(f"OpenAI 兼容接口返回 HTTP {resp.status_code}: {(resp.text or '')[:300]}")

    return resp.json(), latency_ms


class OpenAICompatiblePlugin(BaseAiProviderPlugin):
    plugin_type = "openai_compatible"
    display_name = "OpenAI 兼容大模型"
    description = "通用 OpenAI Chat Completions 协议，兼容 OpenAI、DeepSeek、通义千问、智谱、SiliconFlow 及私有部署的 vLLM / Ollama。"
    category = "llm"
    accent_color = "#10A37F"
    version = "1.0.0"
    sensitive_keys = ("api_key",)
    config_schema = [
        {
            "key": "base_url",
            "label": "API Base URL",
            "type": "text",
            "required": True,
            "placeholder": "https://api.deepseek.com/v1 或 http://127.0.0.1:11434/v1",
        },
        {
            "key": "model",
            "label": "模型标识 (model)",
            "type": "text",
            "required": True,
            "placeholder": "deepseek-chat / gpt-4o-mini / qwen-plus / qwen2.5:14b",
        },
        {
            "key": "api_key",
            "label": "API Key（本地 Ollama 可留空）",
            "type": "password",
            "required": False,
            "placeholder": "sk-...",
        },
        {
            "key": "extra_headers",
            "label": "附加请求头 (可选)",
            "type": "kv",
            "required": False,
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
        model = str(config["model"]).strip()
        data, latency_ms = post_openai_chat_completions(
            config,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=temperature,
            max_tokens=max_tokens,
            timeout_seconds=timeout_seconds,
            max_timeout=180,
        )
        choices = data.get("choices") or []
        content = ""
        if choices and isinstance(choices[0], dict):
            msg = choices[0].get("message") or {}
            content = (msg.get("content") or "").strip()

        return AiInvokeResult(
            content=content,
            model=data.get("model") or model,
            usage=data.get("usage") or {},
            latency_ms=latency_ms,
        )
