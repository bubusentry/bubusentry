"""Unified BaseNotifier abstraction & Jinja2 sandboxed template renderer."""
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from jinja2.sandbox import SandboxedEnvironment

_jinja_env = SandboxedEnvironment(autoescape=False)

DEFAULT_MARKDOWN_TEMPLATE = """{% if event_type == 'incident.acknowledged' %}**✅ [已认领 · {{ incident.severity }}] {{ incident.title }}**
- **故障单号**：{{ incident.incident_no }}
- **认领处理人**：{{ actor_name or assignee_name }}
{% if incident.mtta_seconds is not none %}- **响应耗时 (MTTA)**：{{ incident.mtta_seconds }} 秒
{% endif %}{% if action_comment %}- **备注**：{{ action_comment }}
{% endif %}- **详情链接**：{{ detail_url }}{% elif event_type == 'incident.resolved' %}**🎉 [已恢复/已解决 · {{ incident.severity }}] {{ incident.title }}**
- **故障单号**：{{ incident.incident_no }}
- **关闭方式 / 处理人**：{{ actor_name or '系统自动恢复' }}
{% if incident.mttr_seconds is not none %}- **恢复耗时 (MTTR)**：{{ incident.mttr_seconds }} 秒
{% endif %}{% if action_comment %}- **关闭说明**：{{ action_comment }}
{% endif %}- **详情链接**：{{ detail_url }}{% else %}**[BubuSentry {{ incident.severity }}] {{ incident.title }}**
- **故障单号**：{{ incident.incident_no }}
- **状态**：{{ incident.status }}（升级阶梯 L{{ incident.current_escalation_level }}）
- **关联告警数**：{{ incident.alert_count }}
- **值班负责人**：{{ assignee_name }}
{% if incident.host %}- **主机**：`{{ incident.host }}`
{% endif %}{% if incident.description %}- **详情**：{{ incident.description[:300] }}
{% endif %}- **详情链接**：{{ detail_url }}{% endif %}"""


def render_template(template_str: str | None, context: dict[str, Any], fallback: str = DEFAULT_MARKDOWN_TEMPLATE) -> str:
    tpl = (template_str or "").strip() or fallback
    return _jinja_env.from_string(tpl).render(**context)


@dataclass
class NotificationResult:
    success: bool
    recipient: str = ""
    payload: dict[str, Any] = field(default_factory=dict)
    response_body: str = ""
    error: str = ""
    delivery_status: str = ""  # Optional explicit override: accepted / success / failed / unknown
    external_message_id: str = ""
    evidence: dict[str, Any] = field(default_factory=dict)
    receipt_meta: dict[str, Any] = field(default_factory=dict)


class BaseNotifier(ABC):
    channel_type: str = ""

    @abstractmethod
    def send(
        self,
        config: dict[str, Any],
        context: dict[str, Any],
        recipients: list | None = None,
        template_override: str = "",
    ) -> NotificationResult:
        """Send notification via concrete channel and return structured NotificationResult."""
