"""Dify Workflow / Chatflow enterprise Agent plugin."""
from __future__ import annotations

import json
import time
from typing import Any

import requests

from .base import AiInvokeResult, BaseAiProviderPlugin


class DifyWorkflowPlugin(BaseAiProviderPlugin):
    plugin_type = "dify_workflow"
    display_name = "Dify Workflow / Chatflow"
    description = "直接调用企业私有部署的 Dify 工作流或知识库问答应用，无缝复用内部 CMDB / RAG / SOP 编排能力。"
    category = "agent"
    accent_color = "#155EEF"
    version = "1.0.0"
    sensitive_keys = ("api_key",)
    config_schema = [
        {
            "key": "base_url",
            "label": "Dify API Base URL",
            "type": "text",
            "required": True,
            "placeholder": "https://dify.internal.example.com/v1",
        },
        {
            "key": "api_key",
            "label": "Dify App API Key",
            "type": "password",
            "required": True,
            "placeholder": "app-...",
        },
        {
            "key": "app_mode",
            "label": "应用类型",
            "type": "select",
            "required": False,
            "default": "workflow",
            "options": [
                {"label": "Workflow (/workflows/run)", "value": "workflow"},
                {"label": "Chatflow / Agent (/chat-messages)", "value": "chat"},
            ],
        },
        {
            "key": "input_var_name",
            "label": "Workflow 输入变量名（默认 prompt）",
            "type": "text",
            "required": False,
            "default": "prompt",
            "placeholder": "prompt",
        },
        {
            "key": "output_var_name",
            "label": "Workflow 输出变量名（留空自动取首个文本字段）",
            "type": "text",
            "required": False,
            "placeholder": "text / answer / result",
        },
        {
            "key": "user_id",
            "label": "调用主体标识 (user)",
            "type": "text",
            "required": False,
            "default": "bubusentry-sre",
            "placeholder": "bubusentry-sre",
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
        api_key = str(config.get("api_key") or "").strip()
        app_mode = str(config.get("app_mode") or "workflow").strip().lower()
        user_id = str(config.get("user_id") or "bubusentry-sre").strip()

        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        }

        if app_mode == "chat":
            url = f"{base_url}/chat-messages"
            payload = {
                "inputs": {
                    "scenario": scenario,
                    "context_json": json.dumps(context, ensure_ascii=False, default=str)[:8000],
                },
                "query": f"{system_prompt}\n\n{user_prompt}",
                "response_mode": "blocking",
                "user": user_id,
            }
        else:
            url = f"{base_url}/workflows/run"
            in_var = str(config.get("input_var_name") or "prompt").strip()
            payload = {
                "inputs": {
                    in_var: user_prompt,
                    "system_prompt": system_prompt,
                    "scenario": scenario,
                    "context_json": json.dumps(context, ensure_ascii=False, default=str)[:8000],
                },
                "response_mode": "blocking",
                "user": user_id,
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
            raise RuntimeError(f"Dify 接口返回 HTTP {resp.status_code}: {(resp.text or '')[:300]}")

        data = resp.json()
        if app_mode == "chat":
            content = str(data.get("answer") or "").strip()
            usage = (data.get("metadata") or {}).get("usage") or {}
        else:
            wf_data = data.get("data") or {}
            if wf_data.get("status") == "failed":
                raise RuntimeError(f"Dify Workflow 执行失败：{wf_data.get('error') or 'unknown error'}")
            outputs = wf_data.get("outputs") or {}
            out_var = str(config.get("output_var_name") or "").strip()
            if out_var and out_var in outputs:
                val = outputs[out_var]
                content = val if isinstance(val, str) else json.dumps(val, ensure_ascii=False, indent=2)
            else:
                content = ""
                for candidate in ("text", "answer", "result", "output", "markdown"):
                    if candidate in outputs and outputs[candidate]:
                        val = outputs[candidate]
                        content = val if isinstance(val, str) else json.dumps(val, ensure_ascii=False, indent=2)
                        break
                if not content and outputs:
                    first_val = next(iter(outputs.values()))
                    content = first_val if isinstance(first_val, str) else json.dumps(outputs, ensure_ascii=False, indent=2)
            usage = {"total_tokens": wf_data.get("total_tokens", 0)} if wf_data.get("total_tokens") else {}

        return AiInvokeResult(
            content=content.strip(),
            model=f"dify:{app_mode}",
            usage=usage,
            latency_ms=latency_ms,
        )
