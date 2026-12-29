"""Built-in GitLab CI Pipeline Trigger connector plugin."""
from __future__ import annotations

import json
from typing import Any

from .base import BaseOutboundPlugin, OutboundHttpRequest, OutboundParseResult


class GitLabPipelinePlugin(BaseOutboundPlugin):
    plugin_type = "gitlab_pipeline"
    display_name = "GitLab CI 流水线"
    category = "cicd"
    icon_key = "gitlab"
    accent_color = "#FC6D26"
    description = "通过 GitLab Pipeline Trigger Token 自动拉起应急回滚、诊断收集或自愈流水线并回存 Pipeline 链接。"
    default_events = ["incident.created", "alert.created"]
    sensitive_keys = ["trigger_token"]
    config_schema = [
        {
            "key": "base_url",
            "label": "GitLab 地址",
            "type": "url",
            "required": True,
            "placeholder": "https://gitlab.example.com",
        },
        {
            "key": "project_id",
            "label": "Project ID",
            "type": "text",
            "required": True,
            "placeholder": "例如：1024",
        },
        {
            "key": "ref",
            "label": "目标分支 / Tag (ref)",
            "type": "text",
            "required": True,
            "default": "main",
            "placeholder": "main",
        },
        {
            "key": "trigger_token",
            "label": "Pipeline Trigger Token",
            "type": "password",
            "required": True,
            "placeholder": "glptt-...",
        },
        {
            "key": "extra_variables",
            "label": "附加流水线变量",
            "type": "kv",
            "required": False,
            "placeholder": "例如 RUNBOOK=restart_nginx",
        },
    ]

    def build_request(
        self,
        *,
        config: dict[str, Any],
        event_type: str,
        context: dict[str, Any],
        event_id: str,
        existing_external_ref: str = "",
    ) -> OutboundHttpRequest:
        base_url = str(config.get("base_url") or "").strip().rstrip("/")
        project_id = str(config.get("project_id") or "").strip()
        ref = str(config.get("ref") or "main").strip() or "main"
        trigger_token = str(config.get("trigger_token") or "").strip()

        url = f"{base_url}/api/v4/projects/{project_id}/trigger/pipeline"
        inc = context.get("incident") or {}
        alert = context.get("alert") or {}

        form_data: dict[str, Any] = {
            "token": trigger_token,
            "ref": ref,
            "variables[BUBUSENTRY_EVENT]": event_type,
            "variables[BUBUSENTRY_EVENT_ID]": event_id,
            "variables[BUBUSENTRY_SEVERITY]": inc.get("severity") or alert.get("severity") or "",
            "variables[BUBUSENTRY_HOST]": alert.get("host") or (inc.get("labels_json") or {}).get("host", ""),
            "variables[BUBUSENTRY_TITLE]": inc.get("title") or alert.get("title") or "",
            "variables[BUBUSENTRY_INCIDENT_NO]": inc.get("incident_no") or "",
        }
        extra = config.get("extra_variables")
        if isinstance(extra, dict):
            for k, v in extra.items():
                if str(k).strip():
                    form_data[f"variables[{str(k).strip()}]"] = str(v)

        return OutboundHttpRequest(
            method="POST",
            url=url,
            headers={
                "X-BubuSentry-Event": event_type,
                "X-BubuSentry-Delivery": event_id,
            },
            form_data=form_data,
        )

    def parse_response(
        self,
        *,
        config: dict[str, Any],
        status_code: int,
        response_text: str,
        event_type: str,
        context: dict[str, Any],
        existing_external_ref: str = "",
        response_headers=None,
    ) -> OutboundParseResult:
        if status_code in (408, 504):
            return OutboundParseResult(
                ok=False,
                external_ref=existing_external_ref,
                error_msg=f"GitLab 返回 HTTP {status_code}（超时，流水线触发结果未知）",
                delivery_status="unknown",
                evidence={"source": "http_timeout_status", "http_status": status_code, "manual_verification_required": True},
            )
        ok = 200 <= status_code < 300
        if not ok:
            return OutboundParseResult(
                ok=False,
                error_msg=f"GitLab 返回 HTTP {status_code}",
                delivery_status="failed",
                evidence={"source": "gitlab_http_error", "http_status": status_code},
            )
        ext_ref = existing_external_ref
        ext_url = ""
        has_pipeline_id = False
        try:
            data = json.loads(response_text or "{}")
            if isinstance(data, dict):
                if data.get("id"):
                    ext_ref = f"pipeline#{data['id']}"
                    has_pipeline_id = True
                if data.get("web_url"):
                    ext_url = str(data["web_url"])
        except Exception:
            pass
        if status_code == 202:
            return OutboundParseResult(
                ok=True,
                external_ref=ext_ref,
                external_url=ext_url,
                delivery_status="accepted",
                evidence={"source": "gitlab_http_202_accepted", "http_status": 202},
            )
        if status_code == 201 or has_pipeline_id:
            return OutboundParseResult(
                ok=True,
                external_ref=ext_ref,
                external_url=ext_url,
                delivery_status="success",
                evidence={"source": "gitlab_pipeline_created", "http_status": status_code},
            )
        return super().parse_response(
            config=config,
            status_code=status_code,
            response_text=response_text,
            event_type=event_type,
            context=context,
            existing_external_ref=ext_ref,
            response_headers=response_headers,
        )
