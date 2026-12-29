"""Built-in Jenkins Auto-Remediation connector plugin."""
from __future__ import annotations

import re
from typing import Any

from .base import BaseOutboundPlugin, OutboundHttpRequest, OutboundParseResult


class JenkinsJobPlugin(BaseOutboundPlugin):
    plugin_type = "jenkins_job"
    display_name = "Jenkins 自动自愈"
    category = "cicd"
    icon_key = "jenkins"
    accent_color = "#D33833"
    description = "命中特定告警或故障条件时自动触发 Jenkins 参数化构建任务（如清理磁盘、重启实例、扩容自愈）。"
    default_events = ["alert.created", "incident.created"]
    sensitive_keys = ["api_token", "job_token"]
    config_schema = [
        {
            "key": "job_url",
            "label": "Jenkins Job 地址",
            "type": "url",
            "required": True,
            "placeholder": "https://jenkins.example.com/job/sre-auto-heal",
        },
        {
            "key": "username",
            "label": "Jenkins 用户名",
            "type": "text",
            "required": True,
            "placeholder": "sre-bot",
        },
        {
            "key": "api_token",
            "label": "Jenkins API Token",
            "type": "password",
            "required": True,
            "placeholder": "用户 API Token",
        },
        {
            "key": "job_token",
            "label": "Job 触发 Token（可选）",
            "type": "password",
            "required": False,
            "placeholder": "远程构建令牌",
        },
        {
            "key": "extra_params",
            "label": "附加构建参数",
            "type": "kv",
            "required": False,
            "placeholder": "例如 ACTION=clean_disk",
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
        job_url = str(config.get("job_url") or "").strip().rstrip("/")
        url = job_url if job_url.endswith("/buildWithParameters") else f"{job_url}/buildWithParameters"
        username = str(config.get("username") or "").strip()
        api_token = str(config.get("api_token") or "").strip()

        inc = context.get("incident") or {}
        alert = context.get("alert") or {}

        params: dict[str, Any] = {
            "BUBUSENTRY_EVENT": event_type,
            "BUBUSENTRY_EVENT_ID": event_id,
            "BUBUSENTRY_SEVERITY": inc.get("severity") or alert.get("severity") or "",
            "BUBUSENTRY_HOST": alert.get("host") or (inc.get("labels_json") or {}).get("host", ""),
            "BUBUSENTRY_TITLE": inc.get("title") or alert.get("title") or "",
            "BUBUSENTRY_INCIDENT_NO": inc.get("incident_no") or "",
        }
        job_token = str(config.get("job_token") or "").strip()
        if job_token:
            params["token"] = job_token
        extra = config.get("extra_params")
        if isinstance(extra, dict):
            for k, v in extra.items():
                if str(k).strip():
                    params[str(k).strip()] = str(v)

        return OutboundHttpRequest(
            method="POST",
            url=url,
            headers={
                "X-BubuSentry-Event": event_type,
                "X-BubuSentry-Delivery": event_id,
            },
            params=params,
            auth=(username, api_token),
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
                error_msg=f"Jenkins 返回 HTTP {status_code}（超时，构建触发结果未知）",
                delivery_status="unknown",
                evidence={"source": "http_timeout_status", "http_status": status_code, "manual_verification_required": True},
            )
        if status_code < 200 or status_code >= 300:
            return OutboundParseResult(
                ok=False,
                error_msg=f"Jenkins 返回 HTTP {status_code}",
                delivery_status="failed",
                evidence={"source": "jenkins_http_error", "http_status": status_code},
            )
        location = ""
        if response_headers and hasattr(response_headers, "items"):
            for k, v in response_headers.items():
                if str(k).lower() == "location" and str(v or "").strip():
                    location = str(v).strip()
                    break
        ext_ref = existing_external_ref
        if location:
            m = re.search(r"/queue/item/(\d+)", location)
            if m:
                ext_ref = f"queue#{m.group(1)}"
        # Jenkins /buildWithParameters queues an asynchronous build item (201 Created / 202 Accepted)
        return OutboundParseResult(
            ok=True,
            external_ref=ext_ref,
            external_url=location,
            delivery_status="accepted",
            evidence={
                "source": "jenkins_build_queued",
                "http_status": status_code,
                "confirmed_delivery": False,
            },
        )
