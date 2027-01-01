"""
Platform-agnostic Rich Incident Card Domain Model (`IncidentCardSpec`, S19-01).

Builds a unified, vendor-neutral view model for interactive IM cards across
Feishu, WeCom (App & AI Bot), DingTalk, Slack, and third-party channel plugins.

Design invariants (AGENTS.md Rules 3, 4, 5, 6, 11):
  - ZERO vendor names or `channel_type` conditionals here.
  - All sections & action buttons are governed by explicit user-configurable policy
    (`Workspace.settings["im_card_policy"]` + optional channel override).
  - Optional dependencies (CMDB labels, ChangeEvent, AiDiagnosisRun, WarRoom) are
    cleanly omitted when absent/unconfigured — never crashing or leaving empty placeholders.
  - AI summary is strictly read-only and carries verified/total citation counts.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from datetime import timedelta
import hashlib
import json
import logging
import re
from typing import Any

from django.utils import timezone

from application.url_utils import build_web_url

logger = logging.getLogger(__name__)

ALLOWED_CARD_ACTIONS: tuple[str, ...] = (
    "ack",
    "resolve",
    "snooze",
    "reassign",
    "severity",
    "create_warroom",
    "ai_triage",
)

DEFAULT_CARD_POLICY: dict[str, Any] = {
    "show_cmdb_summary": True,
    "show_recent_change": True,
    "show_ai_summary": True,
    "show_warroom_link": True,
    "change_window_minutes": 30,
    "enabled_actions": list(ALLOWED_CARD_ACTIONS),
}

_OWNERSHIP_LABEL_KEYS: tuple[str, ...] = (
    "service",
    "app",
    "env",
    "cluster",
    "owner",
    "team",
    "host",
    "instance",
)
_MD_STRIP_RE = re.compile(r"[#*_`>\[\]]+")


@dataclass
class CardActionSpec:
    """Platform-agnostic action descriptor rendered into buttons / pickers by channel plugins."""

    key: str
    action_type: str  # ack | resolve | snooze | reassign | severity | create_warroom | ai_triage
    label: str
    style: str = "default"  # primary | danger | default
    read_only: bool = False
    options: list[dict[str, str]] = field(default_factory=list)


@dataclass
class CardChangeSummary:
    """Most recent correlated deployment/config change within the configured window."""

    change_id: int
    title: str
    change_type: str = ""
    service: str = ""
    env: str = ""
    version: str = ""
    operator: str = ""
    occurred_at: str = ""
    external_url: str = ""


@dataclass
class CardAiSummary:
    """Compact read-only AI diagnosis excerpt with citation verification counts."""

    run_id: int
    summary_lines: list[str] = field(default_factory=list)
    verified_citations: int = 0
    total_citations: int = 0
    partial_degraded: bool = False
    read_only_notice: str = "AI 仅提供只读研判参考，不替代人工授权决策"


@dataclass
class CardWarRoomSummary:
    """Active War Room linkage metadata for card display."""

    warroom_id: int
    chat_name: str
    platform: str
    status: str
    join_url: str = ""


@dataclass
class IncidentCardSpec:
    """Canonical vendor-neutral Incident card payload consumed by IM plugins."""

    workspace_id: int
    incident_id: int
    incident_no: str
    title: str
    severity: str
    status: str
    status_display: str
    alert_count: int
    assignee_name: str = ""
    team_name: str = ""
    triggered_at: str = ""
    duration_seconds: int = 0
    mtta_seconds: int | None = None
    mttr_seconds: int | None = None
    snoozed_until: str = ""
    detail_url: str = ""
    postmortem_url: str = ""
    cmdb_summary: dict[str, str] = field(default_factory=dict)
    recent_change: CardChangeSummary | None = None
    ai_summary: CardAiSummary | None = None
    warroom: CardWarRoomSummary | None = None
    allowed_actions: list[CardActionSpec] = field(default_factory=list)
    card_version: int = 0
    content_hash: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def resolve_card_policy(
    workspace_settings: dict[str, Any] | None = None,
    channel_config: dict[str, Any] | None = None,
    explicit_policy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Merge default -> workspace -> channel -> explicit card display/action policy cleanly."""
    merged = dict(DEFAULT_CARD_POLICY)
    merged["enabled_actions"] = list(DEFAULT_CARD_POLICY["enabled_actions"])

    for src in (
        (workspace_settings or {}).get("im_card_policy") if isinstance(workspace_settings, dict) else None,
        (channel_config or {}).get("card_policy") if isinstance(channel_config, dict) else None,
        explicit_policy if isinstance(explicit_policy, dict) else None,
    ):
        if not isinstance(src, dict):
            continue
        for bool_key in ("show_cmdb_summary", "show_recent_change", "show_ai_summary", "show_warroom_link"):
            if isinstance(src.get(bool_key), bool):
                merged[bool_key] = src[bool_key]
        win = src.get("change_window_minutes")
        if isinstance(win, int) and not isinstance(win, bool) and 1 <= win <= 1440:
            merged["change_window_minutes"] = win
        raw_actions = src.get("enabled_actions")
        if isinstance(raw_actions, list):
            allowed = set(ALLOWED_CARD_ACTIONS)
            deduped: list[str] = []
            for a in raw_actions:
                s = str(a or "").strip()
                if s in allowed and s not in deduped:
                    deduped.append(s)
            merged["enabled_actions"] = deduped
    return merged


def _extract_cmdb_summary(labels: dict[str, Any] | None, *, max_items: int = 6) -> dict[str, str]:
    if not isinstance(labels, dict) or not labels:
        return {}
    out: dict[str, str] = {}
    # Prioritize cmdb_* enriched ownership keys, then standard service/env/cluster/owner keys.
    for k in sorted(labels.keys()):
        if len(out) >= max_items:
            break
        ks = str(k or "").strip()
        if ks.startswith("cmdb_"):
            val = str(labels.get(k) or "").strip()
            if val:
                out[ks] = val[:120]
    for k in _OWNERSHIP_LABEL_KEYS:
        if len(out) >= max_items:
            break
        val = str(labels.get(k) or "").strip()
        if val and k not in out:
            out[k] = val[:120]
    return out


def _find_recent_change(incident, *, window_minutes: int, now) -> CardChangeSummary | None:
    """Reuse authoritative `correlate_changes_for_incident` and accept only high/medium matches (P2-2)."""
    from apps.incidents.insights import correlate_changes_for_incident

    corr = correlate_changes_for_incident(
        incident,
        window_before_minutes=window_minutes,
        window_after_minutes=0,
        limit=5,
    )
    items = corr.get("results") if isinstance(corr, dict) else []
    best = next(
        (item for item in (items or []) if item.get("match_level") in ("high", "medium")),
        None,
    )
    if best is None:
        return None
    occ = best.get("occurred_at")
    occ_iso = occ.isoformat() if hasattr(occ, "isoformat") else str(occ or "")
    return CardChangeSummary(
        change_id=int(best["id"]),
        title=str(best.get("title") or "")[:160],
        change_type=str(best.get("change_type") or ""),
        service=str(best.get("service") or ""),
        env=str(best.get("env") or ""),
        version=str(best.get("version") or ""),
        operator=str(best.get("operator") or ""),
        occurred_at=occ_iso,
        external_url=str(best.get("external_url") or ""),
    )


def _extract_concise_lines(text: str, *, max_lines: int = 2, max_chars: int = 140) -> list[str]:
    lines: list[str] = []
    for raw in (text or "").splitlines():
        cleaned = _MD_STRIP_RE.sub("", raw).strip(" -•\t")
        if not cleaned or len(cleaned) < 4:
            continue
        lines.append(cleaned[:max_chars])
        if len(lines) >= max_lines:
            break
    return lines


def _find_latest_ai_summary(incident) -> CardAiSummary | None:
    try:
        from apps.aiops.models import AiDiagnosisRun, AiRunStatus
    except Exception:
        logger.debug("aiops app unavailable while building IncidentCardSpec", exc_info=True)
        return None

    run = (
        AiDiagnosisRun.objects.filter(
            workspace_id=incident.workspace_id,
            incident_id=incident.id,
            status=AiRunStatus.SUCCEEDED,
        )
        .order_by("-completed_at", "-id")
        .first()
    )
    if run is None:
        return None

    snap = run.context_snapshot if isinstance(run.context_snapshot, dict) else {}
    ev_rep = snap.get("evidence_report") if isinstance(snap.get("evidence_report"), dict) else {}
    stats = ev_rep.get("stats") if isinstance(ev_rep.get("stats"), dict) else {}
    verified = int(stats.get("verified_citations") or 0)
    total = int(stats.get("total_citations") or 0)
    degraded = bool(snap.get("degradation_info")) or (total > 0 and verified < total)

    lines: list[str] = []
    inferences = ev_rep.get("inferences")
    if isinstance(inferences, list):
        for item in inferences:
            txt = item.get("text") if isinstance(item, dict) else str(item or "")
            cleaned = _MD_STRIP_RE.sub("", str(txt or "")).strip()
            if cleaned:
                lines.append(cleaned[:140])
            if len(lines) >= 2:
                break
    if not lines:
        lines = _extract_concise_lines(run.output_markdown or "", max_lines=2)
    if not lines:
        return None
    return CardAiSummary(
        run_id=run.id,
        summary_lines=lines,
        verified_citations=verified,
        total_citations=total,
        partial_degraded=degraded,
    )


def _find_active_warroom(incident) -> CardWarRoomSummary | None:
    from apps.incidents.models import IncidentWarRoom, WarRoomStatus

    wr = (
        IncidentWarRoom.objects.filter(
            workspace_id=incident.workspace_id,
            incident_id=incident.id,
            status=WarRoomStatus.ACTIVE,
        )
        .order_by("-id")
        .first()
    )
    if wr is None:
        return None
    return CardWarRoomSummary(
        warroom_id=wr.id,
        chat_name=str(wr.chat_name or ""),
        platform=str(wr.platform or ""),
        status=str(wr.status or ""),
        join_url=str(wr.join_url or ""),
    )


def _build_allowed_actions(
    incident,
    *,
    enabled_actions: list[str],
    has_active_warroom: bool,
    capabilities: set[str] | None = None,
) -> list[CardActionSpec]:
    from apps.incidents.models import IncidentStatus

    enabled = set(enabled_actions)
    status = incident.status
    iid = incident.id
    actions: list[CardActionSpec] = []

    if status == IncidentStatus.TRIGGERED and "ack" in enabled:
        actions.append(CardActionSpec(key=f"ack:{iid}", action_type="ack", label="认领接手", style="primary"))
    if status != IncidentStatus.RESOLVED and "resolve" in enabled:
        actions.append(CardActionSpec(key=f"resolve:{iid}", action_type="resolve", label="标记解决", style="danger"))
    if status != IncidentStatus.RESOLVED and "snooze" in enabled:
        actions.append(
            CardActionSpec(
                key=f"snooze:{iid}",
                action_type="snooze",
                label="暂缓静默",
                options=[
                    {"label": "15 分钟", "value": f"snooze:{iid}:15"},
                    {"label": "1 小时", "value": f"snooze:{iid}:60"},
                    {"label": "4 小时", "value": f"snooze:{iid}:240"},
                ],
            )
        )
    if status != IncidentStatus.RESOLVED and "severity" in enabled:
        actions.append(
            CardActionSpec(
                key=f"severity:{iid}",
                action_type="severity",
                label="调整级别",
                options=[
                    {"label": sev, "value": f"severity:{iid}:{sev}"}
                    for sev in ("P0", "P1", "P2", "P3")
                    if sev != incident.severity
                ],
            )
        )
    if status != IncidentStatus.RESOLVED and "reassign" in enabled:
        actions.append(CardActionSpec(key=f"reassign:{iid}", action_type="reassign", label="转派处理人"))
    if (
        status != IncidentStatus.RESOLVED
        and not has_active_warroom
        and "create_warroom" in enabled
        and (capabilities is None or "warroom" in capabilities)
    ):
        actions.append(
            CardActionSpec(
                key=f"create_warroom:{iid}",
                action_type="create_warroom",
                label="拉起作战室",
            )
        )
    if "ai_triage" in enabled:
        actions.append(
            CardActionSpec(
                key=f"ai_triage:{iid}",
                action_type="ai_triage",
                label="AI 只读研判",
                read_only=True,
            )
        )
    return actions


def compute_card_content_hash(spec: IncidentCardSpec) -> str:
    """Deterministic SHA-256 over semantic card fields (excluding version/hash itself) for no-op refresh detection."""
    data = spec.to_dict()
    data.pop("card_version", None)
    data.pop("content_hash", None)
    data.pop("duration_seconds", None)
    canonical = json.dumps(data, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_incident_card_display_snapshot(
    incident,
    *,
    channel_config: dict[str, Any] | None = None,
    now=None,
) -> dict[str, Any]:
    """
    Freeze all dynamic auxiliary card display facts at initial notification dispatch time (QA19-06 / S20-01).
    Explicitly records `None` when warroom / AI summary / recent change did not exist at send time,
    and tracks `change_window_minutes` so per-channel policy overrides match initial, retry, and live refresh.
    """
    now = now or timezone.now()
    ws_settings = getattr(getattr(incident, "workspace", None), "settings", None)
    eff_policy = resolve_card_policy(ws_settings, channel_config)
    win = eff_policy["change_window_minutes"]
    recent_change = _find_recent_change(incident, window_minutes=win, now=now)
    ai_summary = _find_latest_ai_summary(incident)
    warroom = _find_active_warroom(incident)
    return {
        "frozen": True,
        "change_window_minutes": win,
        "recent_change": asdict(recent_change) if recent_change is not None else None,
        "ai_summary": asdict(ai_summary) if ai_summary is not None else None,
        "warroom": asdict(warroom) if warroom is not None else None,
        "snoozed_until": incident.snoozed_until.isoformat() if getattr(incident, "snoozed_until", None) else "",
        "mtta_seconds": getattr(incident, "mtta_seconds", None),
        "mttr_seconds": getattr(incident, "mttr_seconds", None),
    }


def resolve_channel_frozen_context(
    context: dict[str, Any],
    *,
    incident=None,
    channel_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Align frozen `card_display_snapshot.recent_change` with a channel's effective `change_window_minutes`
    on initial dispatch without mutating the caller's shared context dict (QA19-06 / S20-01).
    """
    if incident is None or not isinstance(context, dict):
        return context
    raw_snap = context.get("card_display_snapshot")
    if not isinstance(raw_snap, dict) or raw_snap.get("frozen") is not True:
        return context
    ws_settings = getattr(getattr(incident, "workspace", None), "settings", None)
    eff_win = resolve_card_policy(ws_settings, channel_config)["change_window_minutes"]
    if raw_snap.get("change_window_minutes") == eff_win:
        return context
    recent_change = _find_recent_change(incident, window_minutes=eff_win, now=timezone.now())
    new_snap = dict(raw_snap)
    new_snap["change_window_minutes"] = eff_win
    new_snap["recent_change"] = asdict(recent_change) if recent_change is not None else None
    new_ctx = dict(context)
    new_ctx["card_display_snapshot"] = new_snap
    return new_ctx


def _hydrate_frozen_dataclass(cls, raw: Any):
    if isinstance(raw, cls):
        return raw
    if not isinstance(raw, dict):
        return None
    try:
        return cls(**raw)
    except (TypeError, ValueError):
        return None


def build_incident_card_spec(
    incident,
    *,
    policy: dict[str, Any] | None = None,
    channel_config: dict[str, Any] | None = None,
    capabilities: set[str] | list[str] | None = None,
    detail_url: str = "",
    postmortem_url: str = "",
    card_version: int | None = None,
    now=None,
    frozen_display_snapshot: dict[str, Any] | None = None,
) -> IncidentCardSpec:
    """Construct a complete, policy-governed `IncidentCardSpec` for an Incident."""
    now = now or timezone.now()
    ws_settings = getattr(getattr(incident, "workspace", None), "settings", None)
    eff_policy = resolve_card_policy(ws_settings, channel_config, policy)
    cap_set = set(capabilities) if capabilities is not None else None
    use_frozen = isinstance(frozen_display_snapshot, dict) and frozen_display_snapshot.get("frozen") is True

    assignee_name = ""
    if incident.assignee:
        assignee_name = getattr(incident.assignee, "name", "") or getattr(incident.assignee, "username", "")
    team_name = getattr(incident.team, "name", "") if incident.team else ""

    end_ref = incident.resolved_at or now
    duration_seconds = (
        max(0, int((end_ref - incident.triggered_at).total_seconds()))
        if incident.triggered_at
        else 0
    )

    cmdb_summary = (
        _extract_cmdb_summary(incident.labels_json)
        if eff_policy["show_cmdb_summary"]
        else {}
    )
    if use_frozen:
        recent_change = (
            _hydrate_frozen_dataclass(CardChangeSummary, frozen_display_snapshot.get("recent_change"))
            if eff_policy["show_recent_change"]
            else None
        )
        ai_summary = (
            _hydrate_frozen_dataclass(CardAiSummary, frozen_display_snapshot.get("ai_summary"))
            if eff_policy["show_ai_summary"]
            else None
        )
        warroom = (
            _hydrate_frozen_dataclass(CardWarRoomSummary, frozen_display_snapshot.get("warroom"))
            if eff_policy["show_warroom_link"]
            else None
        )
        mtta_seconds = frozen_display_snapshot.get("mtta_seconds")
        mttr_seconds = frozen_display_snapshot.get("mttr_seconds")
        snoozed_until = str(frozen_display_snapshot.get("snoozed_until") or "")
    else:
        recent_change = (
            _find_recent_change(incident, window_minutes=eff_policy["change_window_minutes"], now=now)
            if eff_policy["show_recent_change"]
            else None
        )
        ai_summary = _find_latest_ai_summary(incident) if eff_policy["show_ai_summary"] else None
        warroom = _find_active_warroom(incident) if eff_policy["show_warroom_link"] else None
        mtta_seconds = incident.mtta_seconds
        mttr_seconds = incident.mttr_seconds
        snoozed_until = incident.snoozed_until.isoformat() if incident.snoozed_until else ""

    actions = _build_allowed_actions(
        incident,
        enabled_actions=eff_policy["enabled_actions"],
        has_active_warroom=warroom is not None,
        capabilities=cap_set,
    )

    eff_version = (
        int(card_version)
        if card_version is not None
        else int((incident.updated_at or now).timestamp() * 1000)
    )
    spec = IncidentCardSpec(
        workspace_id=incident.workspace_id,
        incident_id=incident.id,
        incident_no=str(incident.incident_no or ""),
        title=str(incident.title or ""),
        severity=str(incident.severity or ""),
        status=str(incident.status or ""),
        status_display=str(incident.get_status_display() if hasattr(incident, "get_status_display") else incident.status),
        alert_count=int(incident.alert_count or 0),
        assignee_name=assignee_name,
        team_name=team_name,
        triggered_at=incident.triggered_at.isoformat() if incident.triggered_at else "",
        duration_seconds=duration_seconds,
        mtta_seconds=mtta_seconds,
        mttr_seconds=mttr_seconds,
        snoozed_until=snoozed_until,
        detail_url=detail_url or build_web_url(f"/bubusentry/incidents?incident_id={incident.id}"),
        postmortem_url=postmortem_url or build_web_url(f"/bubusentry/postmortems?incident_id={incident.id}"),
        cmdb_summary=cmdb_summary,
        recent_change=recent_change,
        ai_summary=ai_summary,
        warroom=warroom,
        allowed_actions=actions,
        card_version=eff_version,
    )
    spec.content_hash = compute_card_content_hash(spec)
    return spec


def build_incident_card_spec_from_context(
    context: dict[str, Any] | None,
    *,
    channel_config: dict[str, Any] | None = None,
    capabilities: set[str] | list[str] | None = None,
) -> IncidentCardSpec | None:
    """
    Shared plugin helper (S19-03+): resolve an `IncidentCardSpec` from a notification `context`
    while preserving frozen delivery-snapshot fidelity (title/severity/status/incident_no/alert_count)
    so retries never leak post-mutation Incident DB fields (AGENTS.md Rule 11).
    """
    if not isinstance(context, dict):
        return None
    raw_spec = context.get("card_spec")
    if isinstance(raw_spec, IncidentCardSpec):
        return raw_spec

    inc_dict = context.get("incident")
    if not isinstance(inc_dict, dict):
        return None
    inc_id = inc_dict.get("id")
    if not inc_id or not str(inc_id).isdigit():
        return None

    from apps.incidents.models import Incident, IncidentStatus

    inc_obj = (
        Incident.objects.select_related("workspace", "assignee", "team")
        .filter(pk=int(inc_id))
        .first()
    )
    if inc_obj is None:
        return None

    raw_display_snap = context.get("card_display_snapshot")
    spec = build_incident_card_spec(
        inc_obj,
        channel_config=channel_config,
        capabilities=capabilities,
        detail_url=str(context.get("detail_url") or ""),
        frozen_display_snapshot=raw_display_snap if isinstance(raw_display_snap, dict) else None,
    )

    overrides: dict[str, Any] = {}
    if inc_dict.get("title"):
        overrides["title"] = str(inc_dict["title"])
    if inc_dict.get("incident_no"):
        overrides["incident_no"] = str(inc_dict["incident_no"])
    if inc_dict.get("severity"):
        overrides["severity"] = str(inc_dict["severity"])
    if inc_dict.get("status"):
        frozen_status = str(inc_dict["status"])
        overrides["status"] = frozen_status
        status_labels = dict(IncidentStatus.choices)
        if frozen_status in status_labels:
            overrides["status_display"] = str(status_labels[frozen_status])
    if inc_dict.get("alert_count") is not None:
        try:
            overrides["alert_count"] = int(inc_dict["alert_count"])
        except (TypeError, ValueError):
            logger.debug("Ignoring non-integer frozen alert_count=%r", inc_dict.get("alert_count"))
    if context.get("assignee_name"):
        overrides["assignee_name"] = str(context["assignee_name"])
    if "team_name" in inc_dict or "team_name" in context:
        overrides["team_name"] = str(inc_dict.get("team_name") or context.get("team_name") or "")
    # QA19-06: Preserve frozen ownership/labels snapshot on retries so post-mutation DB edits never leak
    frozen_labels = inc_dict.get("labels") if isinstance(inc_dict.get("labels"), dict) else (
        inc_dict.get("labels_json") if isinstance(inc_dict.get("labels_json"), dict) else None
    )
    if frozen_labels is not None:
        policy_for_labels = resolve_card_policy(
            getattr(getattr(inc_obj, "workspace", None), "settings", None),
            channel_config,
        )
        overrides["cmdb_summary"] = (
            _extract_cmdb_summary(frozen_labels) if policy_for_labels["show_cmdb_summary"] else {}
        )

    if overrides:
        if "status" in overrides or "severity" in overrides:
            policy = resolve_card_policy(
                getattr(getattr(inc_obj, "workspace", None), "settings", None),
                channel_config,
            )
            cap_set = set(capabilities) if capabilities is not None else None
            frozen_proxy = type(
                "FrozenIncidentProxy",
                (),
                {
                    "id": inc_obj.id,
                    "status": overrides.get("status", spec.status),
                    "severity": overrides.get("severity", spec.severity),
                },
            )()
            overrides["allowed_actions"] = _build_allowed_actions(
                frozen_proxy,
                enabled_actions=policy["enabled_actions"],
                has_active_warroom=spec.warroom is not None,
                capabilities=cap_set,
            )
        spec = replace(spec, **overrides)
        spec.content_hash = compute_card_content_hash(spec)
    return spec


def list_workspace_reassign_candidates(workspace_id: int, *, limit: int = 20) -> list[dict[str, str]]:
    """
    Shared plugin helper (S19-03/04+): return active workspace MEMBER+ users only
    (including both direct `WorkspaceMember` and dynamic RBAC `rbac_grants`, never VIEWER,
    inactive users, or cross-workspace users) for IM card reassign pickers.
    """
    from apps.workspace.grants import normalize_rbac_grants
    from apps.workspace.models import WORKSPACE_ROLE_RANK, Workspace, WorkspaceMember, WorkspaceRole
    from apps.workspace.org_resolver import resolve_users_by_dept_ids, resolve_users_by_role_ids

    min_rank = WORKSPACE_ROLE_RANK[WorkspaceRole.MEMBER]
    allowed_roles = {role for role, rank in WORKSPACE_ROLE_RANK.items() if rank >= min_rank}
    members = (
        WorkspaceMember.objects.select_related("user")
        .filter(
            workspace_id=workspace_id,
            role_code__in=allowed_roles,
            user__is_active=True,
        )
        .order_by("user_id")[:limit]
    )
    out: list[dict[str, str]] = []
    seen: set[int] = set()
    for m in members:
        u = m.user
        if not u or u.id in seen:
            continue
        seen.add(u.id)
        label = (getattr(u, "name", "") or u.username or f"User#{u.id}")[:40]
        out.append({"user_id": str(u.id), "label": label})

    if len(out) < limit:
        ws = Workspace.objects.filter(pk=workspace_id).only("settings").first()
        raw_grants = (ws.settings or {}).get("rbac_grants") if (ws and isinstance(ws.settings, dict)) else None
        if isinstance(raw_grants, list) and raw_grants:
            extra_users: dict[int, Any] = {}
            for g in normalize_rbac_grants(raw_grants):
                if g.get("role_code") not in allowed_roles:
                    continue
                sid = g.get("subject_id")
                if not sid:
                    continue
                if g.get("subject_type") == "dept":
                    for u in resolve_users_by_dept_ids([int(sid)], include_children=bool(g.get("include_children", True))):
                        if getattr(u, "is_active", False):
                            extra_users[u.id] = u
                elif g.get("subject_type") == "role":
                    for u in resolve_users_by_role_ids([int(sid)]):
                        if getattr(u, "is_active", False):
                            extra_users[u.id] = u
            for uid in sorted(extra_users):
                if len(out) >= limit:
                    break
                if uid in seen:
                    continue
                u = extra_users[uid]
                seen.add(uid)
                label = (getattr(u, "name", "") or u.username or f"User#{uid}")[:40]
                out.append({"user_id": str(uid), "label": label})
    return out
