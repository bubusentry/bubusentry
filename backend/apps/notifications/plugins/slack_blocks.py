"""
Slack Block Kit Rendering & Inbound Payload Parsing Helpers (S19-06).

Consumes vendor-neutral `IncidentCardSpec` (and `build_incident_card_spec_from_context` for
retry content fidelity) to produce rich Slack Block Kit interactive cards with buttons,
`static_select` pickers (workspace MEMBER+ only), and postmortem links.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any

from application.url_utils import build_web_url
from apps.notifications.card_spec import (
    IncidentCardSpec,
    build_incident_card_spec_from_context,
    list_workspace_reassign_candidates,
)
from apps.notifications.notifiers.base import render_template

logger = logging.getLogger(__name__)

DEFAULT_SLACK_API_BASE = "https://slack.com/api"
DEFAULT_SLACK_CAPTURE_EMOJI_TYPES = "pushpin"

_SLACK_MENTION_RE = re.compile(r"<@[A-Za-z0-9_|.-]+>\s*")
_CAPTURE_ACTION_RE = re.compile(
    r"^(?:记入改进项|记入改进|加入改进|转改进|转待办|action_item|action-item)[:：\s]+(.+)$",
    re.IGNORECASE | re.DOTALL,
)
_CAPTURE_TIMELINE_RE = re.compile(
    r"^(?:收录|记入时间线|加入时间线|写入时间线|/capture|capture)[:：\s]+(.+)$",
    re.IGNORECASE | re.DOTALL,
)


def _format_duration_short(seconds: int | None) -> str:
    if seconds is None:
        return "-"
    secs = max(0, int(seconds))
    if secs < 60:
        return f"{secs}s"
    mins, rem = divmod(secs, 60)
    if mins < 60:
        return f"{mins}m {rem}s" if rem else f"{mins}m"
    hours, rem_m = divmod(mins, 60)
    return f"{hours}h {rem_m}m" if rem_m else f"{hours}h"


_RESOLVED_PREFIX_RE = re.compile(
    r"^\s*(?:[\[\(【（]?\s*(?:已解决|已恢复|已关闭|resolved|done|closed)\s*[\]\)】）]?[\s:：\-_]*)+",
    re.IGNORECASE,
)


def _is_valid_slack_http_url(url: str) -> bool:
    u = str(url or "").strip().lower()
    return u.startswith("http://") or u.startswith("https://")


def sanitize_slack_channel_name(raw_name: str, *, suffix: str = "") -> str:
    """
    Convert an arbitrary incident/warroom title into a deterministic valid Slack channel name:
    lowercase ASCII letters, digits, hyphens, <= 80 chars, unique-safe prefix `inc-` (or
    `resolved-` when a resolved prefix is present, S19-R10).
    """
    text = str(raw_name or "").strip()
    is_resolved_prefixed = bool(_RESOLVED_PREFIX_RE.match(text))
    core_text = _RESOLVED_PREFIX_RE.sub("", text).strip() if is_resolved_prefixed else text

    ascii_slug = re.sub(r"[^a-z0-9-]+", "-", core_text.lower()).strip("-")
    ascii_slug = re.sub(r"-{2,}", "-", ascii_slug)
    if not ascii_slug:
        stable_seed = core_text or text or "warroom"
        short_hash = hashlib.sha256(stable_seed.encode("utf-8")).hexdigest()[:8]
        ascii_slug = f"warroom-{short_hash}"

    if is_resolved_prefixed:
        if not ascii_slug.startswith("resolved-"):
            ascii_slug = f"resolved-{ascii_slug}"
    elif not ascii_slug.startswith("inc-"):
        ascii_slug = f"inc-{ascii_slug}"

    if suffix:
        clean_suffix = re.sub(r"[^a-z0-9-]+", "", suffix.lower())[:12]
        if clean_suffix and not ascii_slug.endswith(clean_suffix):
            ascii_slug = f"{ascii_slug[: 79 - len(clean_suffix)].rstrip('-')}-{clean_suffix}"
    fallback_hash = hashlib.sha256((text or "warroom").encode("utf-8")).hexdigest()[:8]
    return ascii_slug[:80].rstrip("-") or f"inc-{fallback_hash}"


def build_slack_blocks_from_spec(
    spec: IncidentCardSpec,
    *,
    template_override: str = "",
    context: dict[str, Any] | None = None,
    reassign_candidates: list[dict[str, str]] | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Render a vendor-neutral `IncidentCardSpec` into `(fallback_text, slack_blocks)`."""
    sev = spec.severity or "P2"
    status_val = spec.status or "triggered"
    is_resolved = status_val == "resolved"
    status_emoji = "✅" if is_resolved else ("🛠️" if status_val == "acknowledged" else "🚨")
    header_txt = f"{status_emoji} [{sev}] {spec.title}"[:148]

    assignee_txt = spec.assignee_name or "Unassigned"
    if spec.team_name:
        assignee_txt = f"{assignee_txt} ({spec.team_name})"

    blocks: list[dict[str, Any]] = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": header_txt, "emoji": True},
        }
    ]

    if (template_override or "").strip() and isinstance(context, dict):
        rendered_md = render_template(template_override, context)
        blocks.append(
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": rendered_md[:2900]},
            }
        )
    else:
        fields = [
            {"type": "mrkdwn", "text": f"*Incident*\n`{spec.incident_no}`"},
            {"type": "mrkdwn", "text": f"*Status*\n{spec.status_display}"},
            {"type": "mrkdwn", "text": f"*Assignee*\n{assignee_txt}"},
            {
                "type": "mrkdwn",
                "text": f"*Alerts / Duration*\n{spec.alert_count} · {_format_duration_short(spec.duration_seconds)}",
            },
        ]
        blocks.append({"type": "section", "fields": fields})

        meta_lines: list[str] = []
        if is_resolved and (spec.mtta_seconds is not None or spec.mttr_seconds is not None):
            meta_lines.append(
                f"*MTTA / MTTR:* {_format_duration_short(spec.mtta_seconds)} / {_format_duration_short(spec.mttr_seconds)}"
            )
        if spec.snoozed_until and not is_resolved:
            meta_lines.append(f"*Snoozed Until:* `{spec.snoozed_until[:19].replace('T', ' ')}`")
        if spec.cmdb_summary:
            cmdb_pairs = " · ".join(f"{k}={v}" for k, v in list(spec.cmdb_summary.items())[:6])
            meta_lines.append(f"*Assets / Scope:* {cmdb_pairs}")
        if spec.recent_change is not None:
            chg = spec.recent_change
            ver = f" ({chg.version})" if chg.version else ""
            meta_lines.append(f"*Recent Change:* {chg.title}{ver}")
        if spec.warroom is not None:
            meta_lines.append(f"*War Room:* {spec.warroom.chat_name}")
        if meta_lines:
            blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": "\n".join(meta_lines)[:2900]}})

    if spec.ai_summary is not None and spec.ai_summary.summary_lines:
        ai = spec.ai_summary
        cite_txt = (
            f"verified {ai.verified_citations}/{ai.total_citations} citations"
            if ai.total_citations > 0
            else "no external citations"
        )
        ai_lines = [f"*🤖 AI Read-Only Triage* ({cite_txt})"]
        for line in ai.summary_lines[:2]:
            ai_lines.append(f"• {line}")
        ai_lines.append(f"_{ai.read_only_notice}_")
        blocks.append({"type": "divider"})
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": "\n".join(ai_lines)[:2900]}})

    button_elements: list[dict[str, Any]] = []
    picker_elements: list[dict[str, Any]] = []

    for act in spec.allowed_actions:
        if act.action_type in ("ack", "resolve", "create_warroom", "ai_triage"):
            btn: dict[str, Any] = {
                "type": "button",
                "action_id": f"bubu_{act.action_type}_{spec.incident_id}",
                "text": {"type": "plain_text", "text": act.label[:72], "emoji": True},
                "value": act.key,
            }
            if act.style == "primary":
                btn["style"] = "primary"
            elif act.style == "danger":
                btn["style"] = "danger"
            button_elements.append(btn)
        elif act.action_type in ("snooze", "severity") and act.options:
            placeholder = "Snooze..." if act.action_type == "snooze" else "Severity..."
            picker_elements.append(
                {
                    "type": "static_select",
                    "action_id": f"bubu_{act.action_type}_{spec.incident_id}",
                    "placeholder": {"type": "plain_text", "text": placeholder, "emoji": True},
                    "options": [
                        {
                            "text": {"type": "plain_text", "text": str(opt["label"])[:72]},
                            "value": str(opt["value"])[:75],
                        }
                        for opt in act.options[:20]
                    ],
                }
            )
        elif act.action_type == "reassign":
            cands = (
                reassign_candidates
                if reassign_candidates is not None
                else list_workspace_reassign_candidates(spec.workspace_id, limit=20)
            )
            if cands:
                picker_elements.append(
                    {
                        "type": "static_select",
                        "action_id": f"bubu_reassign_{spec.incident_id}",
                        "placeholder": {"type": "plain_text", "text": "Reassign...", "emoji": True},
                        "options": [
                            {
                                "text": {"type": "plain_text", "text": c["label"][:72]},
                                "value": f"reassign:{spec.incident_id}:user:{c['user_id']}",
                            }
                            for c in cands[:20]
                        ],
                    }
                )

    detail_url = spec.detail_url or build_web_url(f"/bubusentry/incidents?incident_id={spec.incident_id}")
    cta_url = (spec.postmortem_url or detail_url) if is_resolved else detail_url
    cta_label = "View Postmortem" if is_resolved else "View Details"
    if _is_valid_slack_http_url(cta_url):
        button_elements.append(
            {
                "type": "button",
                "action_id": f"bubu_link_{spec.incident_id}",
                "text": {"type": "plain_text", "text": cta_label, "emoji": True},
                "url": cta_url,
            }
        )

    if button_elements:
        blocks.append({"type": "actions", "block_id": f"bubu_btns_{spec.incident_id}", "elements": button_elements[:5]})
    if picker_elements:
        blocks.append({"type": "actions", "block_id": f"bubu_picks_{spec.incident_id}", "elements": picker_elements[:5]})

    fallback_text = f"[{sev}] {spec.incident_no} {spec.title}"
    return fallback_text[:300], blocks


def build_slack_message_from_context(
    context: dict[str, Any],
    *,
    template_override: str = "",
    channel_config: dict[str, Any] | None = None,
    capabilities: list[str] | set[str] | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Build Slack `(fallback_text, blocks)` preserving frozen-context retry fidelity."""
    try:
        spec = build_incident_card_spec_from_context(
            context,
            channel_config=channel_config,
            capabilities=capabilities,
        )
        if spec is not None:
            return build_slack_blocks_from_spec(
                spec,
                template_override=template_override,
                context=context,
            )
    except Exception:
        logger.debug("Fallback to lightweight Slack blocks for context", exc_info=True)

    inc = (context or {}).get("incident") or {}
    sev = str(inc.get("severity") or "P2")
    title = str(inc.get("title") or "BubuSentry Notification")
    detail_url = str((context or {}).get("detail_url") or "") or build_web_url("/bubusentry/incidents")
    body_md = (
        render_template(template_override, context)
        if (template_override or "").strip() and isinstance(context, dict)
        else f"*[{sev}] {title}*\nIncident: `{inc.get('incident_no', '-')}` | Assignee: {(context or {}).get('assignee_name', 'Unassigned')}"
    )
    blocks: list[dict[str, Any]] = [
        {"type": "section", "text": {"type": "mrkdwn", "text": body_md[:2900]}},
    ]
    if _is_valid_slack_http_url(detail_url):
        blocks.append(
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "action_id": "bubu_link_0",
                        "text": {"type": "plain_text", "text": "View Details"},
                        "url": detail_url,
                    }
                ],
            }
        )
    return f"[{sev}] {title}"[:300], blocks


def parse_slack_block_action_key(payload: dict[str, Any] | None) -> tuple[str, str, str, str]:
    """
    Parse Slack `block_actions` payload.
    Returns `(action_key, user_id, channel_id, message_ts)`.
    """
    if not isinstance(payload, dict) or payload.get("type") != "block_actions":
        return "", "", "", ""
    user_id = str(((payload.get("user") or {}).get("id")) or "").strip()
    channel_id = str(((payload.get("channel") or {}).get("id")) or "").strip()
    msg_obj = payload.get("message") if isinstance(payload.get("message"), dict) else {}
    container_obj = payload.get("container") if isinstance(payload.get("container"), dict) else {}
    message_ts = str(msg_obj.get("ts") or container_obj.get("message_ts") or "").strip()
    actions = payload.get("actions") if isinstance(payload.get("actions"), list) else []
    for act in actions:
        if not isinstance(act, dict):
            continue
        selected = act.get("selected_option")
        if isinstance(selected, dict):
            val = str(selected.get("value") or "").strip()
            if val and ":" in val:
                return val, user_id, channel_id, message_ts
        btn_val = str(act.get("value") or "").strip()
        if btn_val and ":" in btn_val:
            return btn_val, user_id, channel_id, message_ts
    return "", user_id, channel_id, message_ts


def parse_slack_capture_emoji_types(config: dict[str, Any] | None) -> set[str]:
    """Return normalized lower-case Slack reaction emoji set (default `{'pushpin'}`; empty string disables)."""
    cfg = config if isinstance(config, dict) else {}
    if "capture_emoji_types" not in cfg or cfg.get("capture_emoji_types") is None:
        raw = DEFAULT_SLACK_CAPTURE_EMOJI_TYPES
    else:
        raw = str(cfg.get("capture_emoji_types") or "")
    return {tok.strip().strip(":").lower() for tok in raw.split(",") if tok.strip()}


def detect_slack_evidence_capture(raw_text: str) -> tuple[str | None, str]:
    """Detect explicit War Room evidence capture directives in Slack messages (ordinary chat ignored)."""
    cleaned = _SLACK_MENTION_RE.sub("", (raw_text or "").strip()).strip()
    if not cleaned:
        return None, ""
    m_act = _CAPTURE_ACTION_RE.match(cleaned)
    if m_act:
        content = m_act.group(1).strip()
        if content:
            return "action_item", content
    m_tl = _CAPTURE_TIMELINE_RE.match(cleaned)
    if m_tl:
        content = m_tl.group(1).strip()
        if content:
            return "timeline", content
    return None, ""
