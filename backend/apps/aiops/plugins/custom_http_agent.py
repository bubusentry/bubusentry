"""Custom HTTP Agent / RAG Gateway plugin (FastGPT, Coze, LangServe, internal SRE Agents)."""
from __future__ import annotations

import json
import time
from typing import Any

import jmespath
import requests

from .base import AiInvokeResult, BaseAiProviderPlugin


class CustomHttpAgentPlugin(BaseAiProviderPlugin):
    plugin_type = "custom_http_agent"
    display_name = "自定义 HTTP Agent 网关"
    description = "通用 JSON Webhook 协议，可对接 FastGPT、Coze、LangServe 或企业自研 SRE Agent / RAG 研判服务，支持 JMESPath 提取响应文本。"
    category = "agent"
    accent_color = "#7C3AED"
    version = "1.0.0"
    sensitive_keys = ("api_key", "authorization")
    config_schema = [
        {
            "key": "endpoint_url",
            "label": "Agent 接口 URL",
            "type": "text",
            "required": True,
            "placeholder": "https://sre-agent.internal.example.com/api/diagnose",
        },
        {
            "key": "api_key",
            "label": "Bearer Token / API Key（可选）",
            "type": "password",
            "required": False,
            "placeholder": "可选鉴权密钥",
        },
        {
            "key": "output_path",
            "label": "响应文本 JMESPath 路径（如 data.answer 或 content）",
            "type": "text",
            "required": False,
            "default": "content",
            "placeholder": "content / data.answer / choices[0].message.content",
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
        url = str(config["endpoint_url"]).strip()
        api_key = str(config.get("api_key") or "").strip()
        output_path = str(config.get("output_path") or "content").strip()

        headers: dict[str, str] = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        for hk, hv in (config.get("extra_headers") or {}).items():
            if str(hk).strip():
                headers[str(hk).strip()] = str(hv)

        payload = {
            "scenario": scenario,
            "system_prompt": system_prompt,
            "prompt": user_prompt,
            "context": context,
            "temperature": float(temperature),
            "max_tokens": int(max_tokens),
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
            raise RuntimeError(f"自定义 Agent 网关返回 HTTP {resp.status_code}: {(resp.text or '')[:300]}")

        try:
            data = resp.json()
        except ValueError:
            return AiInvokeResult(content=(resp.text or "").strip(), model="custom_http_agent", latency_ms=latency_ms)

        extracted = jmespath.search(output_path, data) if output_path else None
        if extracted is None:
            for fallback_key in ("content", "answer", "text", "result", "data.answer", "data.content"):
                extracted = jmespath.search(fallback_key, data)
                if extracted:
                    break
        if isinstance(extracted, str):
            content = extracted.strip()
        elif extracted is not None:
            content = json.dumps(extracted, ensure_ascii=False, indent=2)
        else:
            content = json.dumps(data, ensure_ascii=False, indent=2)

        return AiInvokeResult(
            content=content,
            model=str(data.get("model") or "custom_http_agent"),
            usage=data.get("usage") if isinstance(data.get("usage"), dict) else {},
            latency_ms=latency_ms,
        )
