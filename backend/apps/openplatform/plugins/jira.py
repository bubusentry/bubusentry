"""Built-in Jira ITSM connector plugin: auto-create issue on incident trigger and comment on updates/resolve."""
from __future__ import annotations

import json
from typing import Any

from .base import BaseOutboundPlugin, OutboundHttpRequest, OutboundParseResult


def _adf_paragraph(text: str) -> dict[str, Any]:
    return {
        "type": "doc",
        "version": 1,
        "content": [
            {
                "type": "paragraph",
                "content": [{"type": "text", "text": text or "BubuSentry Event"}],
            }
        ],
    }


class JiraIssuePlugin(BaseOutboundPlugin):
    plugin_type = "jira"
    display_name = "Jira 工单同步"
    category = "itsm"
    icon_key = "jira"
    accent_color = "#0052CC"
    description = "故障触发自动在 Jira 创建工单并回存单号；后续认领、转派、解决事件自动同步评论到同一张 Jira 工单。"
    default_events = ["incident.created", "incident.acknowledged", "incident.reassigned", "incident.resolved"]
    sensitive_keys = ["api_token"]
    config_schema = [
        {
            "key": "base_url",
            "label": "Jira 站点地址",
            "type": "url",
            "required": True,
            "placeholder": "https://your-company.atlassian.net",
        },
        {
            "key": "email",
            "label": "Jira 账号邮箱",
            "type": "text",
            "required": True,
            "placeholder": "sre-bot@company.com",
        },
        {
            "key": "api_token",
            "label": "Jira API Token",
            "type": "password",
            "required": True,
            "placeholder": "Atlassian API Token",
        },
        {
            "key": "project_key",
            "label": "目标项目 Key",
            "type": "text",
            "required": True,
            "placeholder": "例如：OPS",
        },
        {
            "key": "issue_type",
            "label": "工单类型 (Issue Type)",
            "type": "text",
            "required": False,
            "default": "Task",
            "placeholder": "Incident / Bug / Task",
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
        email = str(config.get("email") or "").strip()
        api_token = str(config.get("api_token") or "").strip()
        project_key = str(config.get("project_key") or "").strip()
        issue_type = str(config.get("issue_type") or "Task").strip() or "Task"

        inc = context.get("incident") or {}
        alert = context.get("alert") or {}
        actor = (context.get("actor") or {}).get("name") or "BubuSentry"
        severity = inc.get("severity") or alert.get("severity") or "P2"
        title = inc.get("title") or alert.get("title") or "BubuSentry 事件通知"
        inc_no = inc.get("incident_no") or ""
        desc_text = inc.get("description") or alert.get("description") or ""
        comment_text = (context.get("meta") or {}).get("comment") or ""

        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
            "X-BubuSentry-Event": event_type,
            "X-BubuSentry-Delivery": event_id,
        }

        # If an external Jira issue already exists for this incident and event is an update, append comment
        if existing_external_ref and event_type != "incident.created":
            url = f"{base_url}/rest/api/3/issue/{existing_external_ref}/comment"
            lines = [
                f"[BubuSentry {event_type}] 操作人：{actor}",
                f"故障单：{inc_no} [{severity}] {title}",
            ]
            if comment_text:
                lines.append(f"处理说明：{comment_text}")
            body = json.dumps({"body": _adf_paragraph("\n".join(lines))}, ensure_ascii=False)
            return OutboundHttpRequest(method="POST", url=url, headers=headers, body=body, auth=(email, api_token))

        # Otherwise create a new Jira issue
        url = f"{base_url}/rest/api/3/issue"
        summary = f"[{severity}] {inc_no} {title}".strip()[:250]
        detail_lines = [
            f"事件类型：{event_type}",
            f"所属空间：{(context.get('workspace') or {}).get('name', '')}",
            f"故障单号：{inc_no or '-'}",
            f"严重级别：{severity}",
            f"负责人：{inc.get('assignee_name') or '待指派'}",
            f"详情：{desc_text or '无'}",
        ]
        payload = {
            "fields": {
                "project": {"key": project_key},
                "summary": summary,
                "description": _adf_paragraph("\n".join(detail_lines)),
                "issuetype": {"name": issue_type},
                "labels": ["bubusentry", severity.lower()],
            }
        }
        return OutboundHttpRequest(
            method="POST",
            url=url,
            headers=headers,
            body=json.dumps(payload, ensure_ascii=False),
            auth=(email, api_token),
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
                error_msg=f"Jira 返回 HTTP {status_code}（超时，工单状态未知，请核对后再决定是否重放）",
                delivery_status="unknown",
                evidence={"source": "http_timeout_status", "http_status": status_code, "manual_verification_required": True},
            )
        ok = 200 <= status_code < 300
        if not ok:
            return OutboundParseResult(
                ok=False,
                error_msg=f"Jira 返回 HTTP {status_code}",
                delivery_status="failed",
                evidence={"source": "jira_http_error", "http_status": status_code},
            )

        base_url = str(config.get("base_url") or "").strip().rstrip("/")
        ext_ref = existing_external_ref
        has_jira_id = False
        try:
            data = json.loads(response_text or "{}")
            if isinstance(data, dict):
                if data.get("key"):
                    ext_ref = str(data["key"])
                    has_jira_id = True
                elif data.get("id"):
                    has_jira_id = True
                    if not ext_ref:
                        ext_ref = str(data["id"])
        except Exception:
            pass
        ext_url = f"{base_url}/browse/{ext_ref}" if (base_url and ext_ref) else ""
        if status_code == 202:
            return OutboundParseResult(
                ok=True,
                external_ref=ext_ref,
                external_url=ext_url,
                delivery_status="accepted",
                evidence={"source": "jira_http_202_accepted", "http_status": 202},
            )
        if status_code == 201 or has_jira_id:
            return OutboundParseResult(
                ok=True,
                external_ref=ext_ref,
                external_url=ext_url,
                delivery_status="success",
                evidence={"source": "jira_receipt_confirmed", "http_status": status_code},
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
