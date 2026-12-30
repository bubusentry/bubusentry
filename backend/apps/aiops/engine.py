"""Sprint 7 AI Ops Diagnosis Engine:
- Multi-Provider Scenario Routing + Automatic Primary -> Fallback Failover
- Persistent AiDiagnosisRun Execution + SSE Push + Adoption / Suggested Title Sync
- Auto-Triage Entrypoints backed by unified `quota.py` & `context_builder.py`

Re-exports context assembly & quota primitives for full backwards compatibility.
"""
from __future__ import annotations

import logging
import time
from typing import Any

from django.utils import timezone

from apps.alerts.broadcaster import publish_alert_event
from apps.alerts.models import Alert, AlertActionLog, AlertActionType
from apps.common.matchers import evaluate_matchers
from apps.incidents.models import Incident
from apps.incidents.service import add_incident_comment, update_incident_details

from .agent_harness import run_agent_harness
from .context_builder import (
    DEFAULT_INCIDENT_TITLE_STYLE,
    DEFAULT_PROMPTS,
    _TITLE_LINE_RE,
    _fmt_dt,
    _system_prompt_for_scenario,
    _to_json_safe,
    alert_to_matcher_dict,
    apply_redaction,
    assemble_alert_context,
    assemble_incident_context,
    correlate_changes_for_alert,
    extract_suggested_title,
    find_related_alerts_for_alert,
    get_or_build_ai_settings,
    incident_to_matcher_dict,
    match_runbooks_for_event,
    redact_structure,
)
from .crypto import decrypt_provider_config
from .evidence import (
    build_run_degradation_info,
    parse_and_verify_evidence_report,
)
from .models import (
    AiDiagnosisRun,
    AiProvider,
    AiRunStatus,
    AiScenario,
    AiTargetType,
    AiTriggerMode,
    WorkspaceAiSettings,
)
from .plugins.registry import ai_provider_registry
from .quota import (
    AUTO_TRIGGER_MODES,
    _auto_triage_admission_lock,
    _check_auto_quota_and_cooldown,
    _check_auto_quota_and_cooldown_locked,
    request_auto_diagnosis,
)

logger = logging.getLogger(__name__)

__all__ = [
    "AUTO_TRIGGER_MODES",
    "DEFAULT_INCIDENT_TITLE_STYLE",
    "DEFAULT_PROMPTS",
    "_TITLE_LINE_RE",
    "_auto_triage_admission_lock",
    "_check_auto_quota_and_cooldown",
    "_check_auto_quota_and_cooldown_locked",
    "_fmt_dt",
    "_publish_run_sse",
    "_system_prompt_for_scenario",
    "_to_json_safe",
    "adopt_diagnosis_run",
    "alert_to_matcher_dict",
    "apply_redaction",
    "apply_run_suggested_title",
    "assemble_alert_context",
    "assemble_incident_context",
    "correlate_changes_for_alert",
    "create_and_run_diagnosis",
    "execute_diagnosis_run",
    "extract_suggested_title",
    "find_related_alerts_for_alert",
    "get_or_build_ai_settings",
    "incident_to_matcher_dict",
    "invoke_ai_text",
    "match_runbooks_for_event",
    "maybe_trigger_auto_diagnosis_for_alert",
    "maybe_trigger_auto_diagnosis_for_incident",
    "redact_structure",
    "request_auto_diagnosis",
    "resolve_provider_chain",
    "run_agent_harness",
]


# =============================================================================
# Provider Routing, Execution, Persistence & Adoption
# =============================================================================
def resolve_provider_chain(
    workspace_id: int, scenario: str, explicit_provider_id: int | None = None
) -> list[AiProvider]:
    if explicit_provider_id:
        prov = AiProvider.objects.filter(
            workspace_id=workspace_id, pk=explicit_provider_id, is_active=True
        ).first()
        if not prov:
            raise ValueError("指定的 AI 模型提供方不存在或已停用。")
        return [prov]

    cfg = get_or_build_ai_settings(workspace_id)
    chain: list[AiProvider] = []
    if scenario == AiScenario.ALERT_TRIAGE:
        primary, fallback = cfg.alert_primary_provider, cfg.alert_fallback_provider
    elif scenario == AiScenario.POSTMORTEM_DRAFT:
        primary, fallback = cfg.postmortem_primary_provider, cfg.postmortem_fallback_provider
    else:
        primary, fallback = cfg.incident_primary_provider, cfg.incident_fallback_provider

    for p in (primary, fallback):
        if p and p.is_active and p.workspace_id == workspace_id and p not in chain:
            chain.append(p)

    if not chain:
        default_prov = (
            AiProvider.objects.filter(workspace_id=workspace_id, is_active=True)
            .order_by("-is_default", "id")
            .first()
        )
        if default_prov:
            chain.append(default_prov)

    return chain


def invoke_ai_text(
    workspace_id: int,
    *,
    scenario: str,
    system_prompt: str,
    user_prompt: str,
    context: dict[str, Any] | None = None,
    provider_id: int | None = None,
    timeout_seconds: int | None = None,
    temperature: float | None = None,
    max_tokens: int | None = None,
    record_audit: bool = True,
    audit_incident=None,
    audit_alert=None,
    audit_scenario: str | None = None,
    actor=None,
    trigger_mode: str = AiTriggerMode.MANUAL,
) -> dict[str, Any] | None:
    """
    Shared lightweight LLM invocation helper with:
      - `resolve_provider_chain()` primary -> fallback -> workspace-default failover
      - `apply_redaction()` outbound secret/PII scrubbing
      - Optional best-effort `AiDiagnosisRun` token/cost/latency audit recording
    Returns `None` if no active AiProvider exists for the workspace.
    """
    providers = resolve_provider_chain(workspace_id, scenario, explicit_provider_id=provider_id)
    if not providers:
        return None

    cfg = get_or_build_ai_settings(workspace_id)
    last_exc: Exception | None = None
    last_provider: AiProvider | None = None

    for provider in providers:
        last_provider = provider
        t0 = time.monotonic()
        prompt_to_send = user_prompt
        redaction_hits = 0
        if provider.enable_redaction:
            prompt_to_send, redaction_hits = apply_redaction(user_prompt, cfg.redaction_rules or [])
        try:
            plugin = ai_provider_registry.get(provider.plugin_type)
            if not plugin:
                raise RuntimeError(f"AI 插件类型 {provider.plugin_type} 未注册")
            decrypted_cfg = decrypt_provider_config(provider.config)
            eff_timeout = timeout_seconds if timeout_seconds is not None else (provider.timeout_seconds or 45)
            eff_temp = (
                temperature
                if temperature is not None
                else (provider.temperature if provider.temperature is not None else 0.2)
            )
            eff_max_tokens = max_tokens if max_tokens is not None else (provider.max_tokens or 1800)
            res = plugin.invoke(
                config=decrypted_cfg,
                system_prompt=system_prompt,
                user_prompt=prompt_to_send,
                context=context or {"scenario": scenario},
                scenario=scenario,
                timeout_seconds=eff_timeout,
                temperature=eff_temp,
                max_tokens=eff_max_tokens,
            )
            latency_ms = int((time.monotonic() - t0) * 1000)
            model_name = res.model or str(decrypted_cfg.get("model") or "")
            usage = res.usage if isinstance(getattr(res, "usage", None), dict) else {}
            tokens_prompt = int(usage.get("prompt_tokens") or 0)
            tokens_completion = int(usage.get("completion_tokens") or 0)
            tokens_total = int(usage.get("total_tokens") or (tokens_prompt + tokens_completion))
            if record_audit:
                try:
                    AiDiagnosisRun.objects.create(
                        workspace_id=workspace_id,
                        target_type=AiTargetType.INCIDENT if audit_incident is not None else AiTargetType.ALERT,
                        incident=audit_incident,
                        alert=audit_alert,
                        scenario=audit_scenario
                        or (scenario if scenario in AiScenario.values else AiScenario.INCIDENT_TRIAGE),
                        trigger_mode=trigger_mode,
                        status=AiRunStatus.SUCCEEDED,
                        provider=provider,
                        provider_name=provider.name[:128],
                        model_name=model_name[:128],
                        context_snapshot=_to_json_safe(context or {"scenario": scenario}),
                        output_markdown=(res.content or ""),
                        tokens_prompt=tokens_prompt,
                        tokens_completion=tokens_completion,
                        tokens_total=tokens_total,
                        latency_ms=latency_ms,
                        redaction_hits=redaction_hits,
                        created_by=actor,
                        completed_at=timezone.now(),
                    )
                except Exception as audit_exc:
                    logger.debug("Best-effort AiDiagnosisRun audit failed: %s", audit_exc)
            return {
                "content": res.content,
                "provider": provider,
                "provider_name": provider.name,
                "model_name": model_name,
                "latency_ms": latency_ms,
                "redaction_hits": redaction_hits,
                "tokens_total": tokens_total,
                "result": res,
            }
        except Exception as exc:
            logger.warning("AI provider %s failed for scenario=%s, trying fallback: %s", provider.id, scenario, exc)
            last_exc = exc

    if last_exc is not None:
        if record_audit and last_provider is not None:
            try:
                AiDiagnosisRun.objects.create(
                    workspace_id=workspace_id,
                    target_type=AiTargetType.INCIDENT if audit_incident is not None else AiTargetType.ALERT,
                    incident=audit_incident,
                    alert=audit_alert,
                    scenario=audit_scenario
                    or (scenario if scenario in AiScenario.values else AiScenario.INCIDENT_TRIAGE),
                    trigger_mode=trigger_mode,
                    status=AiRunStatus.FAILED,
                    provider=last_provider,
                    provider_name=last_provider.name[:128],
                    model_name="",
                    context_snapshot=_to_json_safe(context or {"scenario": scenario}),
                    error_message=str(last_exc)[:2000],
                    created_by=actor,
                    completed_at=timezone.now(),
                )
            except Exception:
                logger.warning("Failed to persist failed AI diagnosis run record", exc_info=True)
        raise last_exc
    return None


def _publish_run_sse(run: AiDiagnosisRun) -> None:
    try:
        publish_alert_event(
            run.workspace_id,
            "ai.diagnosis_updated",
            {
                "run_id": run.id,
                "target_type": run.target_type,
                "alert_id": run.alert_id,
                "incident_id": run.incident_id,
                "status": run.status,
                "adopted": bool(run.adopted_at),
                "suggested_title": run.suggested_title,
                "provider_name": run.provider_name,
            },
        )
    except Exception:
        logger.debug("Failed to publish AI diagnosis SSE update for run=%s", run.id, exc_info=True)


def execute_diagnosis_run(
    run: AiDiagnosisRun, *, explicit_provider_id: int | None = None
) -> AiDiagnosisRun:
    """Execute a persisted AiDiagnosisRun with context assembly, redaction & primary->fallback failover."""
    cfg = get_or_build_ai_settings(run.workspace_id)
    chain = resolve_provider_chain(run.workspace_id, run.scenario, explicit_provider_id=explicit_provider_id)
    if not chain:
        run.status = AiRunStatus.FAILED
        run.error_msg = "当前协作空间尚未配置启用的 AI 模型或 Agent 提供方，请前往「集成中心 → AI 模型与 MCP 工具」配置。"
        run.completed_at = timezone.now()
        run.save(update_fields=["status", "error_msg", "completed_at"])
        _publish_run_sse(run)
        return run

    run.status = AiRunStatus.RUNNING
    run.save(update_fields=["status"])

    try:
        if run.target_type == AiTargetType.ALERT and run.alert:
            raw_ctx, raw_prompt, stats = assemble_alert_context(run.alert, cfg)
        elif run.target_type == AiTargetType.INCIDENT and run.incident:
            raw_ctx, raw_prompt, stats = assemble_incident_context(run.incident, cfg)
        else:
            run.status = AiRunStatus.FAILED
            run.error_msg = "关联的告警或故障单不存在。"
            run.completed_at = timezone.now()
            run.save(update_fields=["status", "error_msg", "completed_at"])
            return run
        raw_ctx = _to_json_safe(raw_ctx)
        stats = _to_json_safe(stats)
    except Exception as exc:
        logger.exception("Failed assembling AI context for run#%s", run.id)
        run.status = AiRunStatus.FAILED
        run.error_msg = f"上下文装配失败：{exc}"
        run.completed_at = timezone.now()
        run.save(update_fields=["status", "error_msg", "completed_at"])
        _publish_run_sse(run)
        return run

    system_prompt = _system_prompt_for_scenario(cfg, run.scenario)
    errors: list[str] = []

    for idx, provider in enumerate(chain):
        plugin = ai_provider_registry.get(provider.plugin_type)
        if not plugin:
            errors.append(f"{provider.name}: 插件类型 {provider.plugin_type} 未注册")
            continue

        rules = cfg.redaction_rules if provider.enable_redaction else []
        redacted_prompt, prompt_hits = apply_redaction(raw_prompt, rules)
        redacted_ctx, ctx_hits = redact_structure(raw_ctx, rules)
        total_redacted = prompt_hits + ctx_hits

        decrypted_cfg = decrypt_provider_config(provider.config)
        use_agent = bool(
            (run.agent_mode or cfg.agent_mode_enabled)
            and run.scenario in (AiScenario.ALERT_TRIAGE, AiScenario.INCIDENT_TRIAGE)
        )
        try:
            tool_trace: list[dict[str, Any]] = []
            if use_agent:
                agent_res = run_agent_harness(
                    workspace_id=run.workspace_id,
                    cfg=cfg,
                    provider=provider,
                    plugin=plugin,
                    decrypted_cfg=decrypted_cfg,
                    system_prompt=system_prompt,
                    user_prompt=redacted_prompt,
                    context=redacted_ctx,
                    scenario=run.scenario,
                    redaction_rules=rules,
                    redact_fn=apply_redaction,
                )
                raw_content = agent_res.content
                resolved_model = agent_res.model or str(decrypted_cfg.get("model") or provider.plugin_type)
                resolved_usage = agent_res.usage or {}
                resolved_latency = agent_res.latency_ms
                tool_trace = agent_res.tool_trace or []
                total_redacted += agent_res.redacted_hits
            else:
                inv_res = plugin.invoke(
                    decrypted_cfg,
                    system_prompt=system_prompt,
                    user_prompt=redacted_prompt,
                    context=redacted_ctx,
                    scenario=run.scenario,
                    timeout_seconds=provider.timeout_seconds or 45,
                    temperature=provider.temperature if provider.temperature is not None else 0.2,
                    max_tokens=provider.max_tokens or 1800,
                )
                raw_content = inv_res.content
                resolved_model = inv_res.model or str(decrypted_cfg.get("model") or provider.plugin_type)
                resolved_usage = inv_res.usage or {}
                resolved_latency = inv_res.latency_ms

            suggested_title, cleaned_markdown = extract_suggested_title(raw_content)
            cleaned_markdown, evidence_report = parse_and_verify_evidence_report(
                cleaned_markdown,
                workspace_id=run.workspace_id,
                tool_trace=tool_trace,
                context_stats=stats,
            )
            run.provider = provider
            run.provider_name = provider.name
            run.plugin_type = provider.plugin_type
            run.model_name = resolved_model
            run.used_fallback = idx > 0
            run.redacted_count = total_redacted
            run.agent_mode = use_agent
            run.tool_trace_json = _to_json_safe(tool_trace)
            run.tool_steps_count = len(tool_trace)
            run.status = AiRunStatus.SUCCEEDED
            run.error_msg = ""
            degradation_info = build_run_degradation_info(run, evidence_report=evidence_report)
            run.context_snapshot = _to_json_safe(
                {
                    "system_prompt": system_prompt,
                    "user_prompt": redacted_prompt,
                    "structured": redacted_ctx,
                    "evidence_report": evidence_report,
                    "degradation_info": degradation_info,
                }
            )
            run.context_stats = stats
            run.suggested_title = suggested_title
            run.output_markdown = cleaned_markdown
            run.usage_json = _to_json_safe(resolved_usage)
            run.latency_ms = resolved_latency
            run.completed_at = timezone.now()
            run.save()

            # Opt-in: automatically apply suggested title to linked Incident if user enabled it
            linked_inc = run.incident or (run.alert.incident if run.alert_id and run.alert else None)
            if cfg.auto_apply_suggested_title and suggested_title and linked_inc:
                try:
                    update_incident_details(
                        linked_inc,
                        actor=None,
                        title=suggested_title,
                        source_label="ai_auto_title",
                        meta_extra={"ai_diagnosis_run_id": run.id},
                    )
                except Exception:
                    logger.warning("Failed auto-applying suggested title for run#%s", run.id)

            _publish_run_sse(run)
            if linked_inc is not None:
                from apps.notifications.card_sync import enqueue_incident_card_sync

                enqueue_incident_card_sync(linked_inc.id, linked_inc.workspace_id)
            return run
        except Exception as exc:
            logger.warning("AI provider %s failed on run#%s: %s", provider.name, run.id, exc)
            errors.append(f"{provider.name}: {exc}")

    # All providers failed
    last_prov = chain[-1]
    run.provider = last_prov
    run.provider_name = last_prov.name
    run.plugin_type = last_prov.plugin_type
    run.used_fallback = len(chain) > 1
    run.context_stats = stats
    run.status = AiRunStatus.FAILED
    run.error_msg = "；".join(errors)
    run.context_snapshot = _to_json_safe(
        {"degradation_info": build_run_degradation_info(run, evidence_report=None)}
    )
    run.completed_at = timezone.now()
    run.save()
    _publish_run_sse(run)
    return run


def create_and_run_diagnosis(
    *,
    workspace_id: int,
    target_type: str,
    alert: Alert | None = None,
    incident: Incident | None = None,
    scenario: str | None = None,
    provider_id: int | None = None,
    trigger_mode: str = AiTriggerMode.MANUAL,
    trigger_source: str = "",
    trigger_rule_id: int | None = None,
    trigger_rule_name: str = "",
    actor=None,
    async_mode: bool = False,
    agent_mode: bool | None = None,
) -> AiDiagnosisRun:
    resolved_scenario = scenario or (
        AiScenario.ALERT_TRIAGE if target_type == AiTargetType.ALERT else AiScenario.INCIDENT_TRIAGE
    )
    # Fail fast with clear ValueError when manual trigger has zero active providers
    chain = resolve_provider_chain(workspace_id, resolved_scenario, explicit_provider_id=provider_id)
    if not chain:
        raise ValueError("当前协作空间尚未配置启用的 AI 模型或 Agent 提供方，请前往「集成中心 → AI 模型与 MCP 工具」添加模型。")

    primary = chain[0]
    linked_incident = incident
    if linked_incident is None and alert is not None and alert.incident_id:
        linked_incident = alert.incident
    cfg = get_or_build_ai_settings(workspace_id)
    effective_agent_mode = bool(cfg.agent_mode_enabled) if agent_mode is None else bool(agent_mode)
    resolved_source = (trigger_source or str(trigger_mode or AiTriggerMode.MANUAL))[:64]
    run = AiDiagnosisRun.objects.create(
        workspace_id=workspace_id,
        target_type=target_type,
        alert=alert,
        incident=linked_incident,
        scenario=resolved_scenario,
        trigger_mode=trigger_mode,
        trigger_source=resolved_source,
        trigger_rule_id=trigger_rule_id,
        trigger_rule_name=(trigger_rule_name or "")[:128],
        status=AiRunStatus.PENDING,
        provider=primary,
        provider_name=primary.name,
        plugin_type=primary.plugin_type,
        agent_mode=effective_agent_mode,
        created_by=actor,
    )

    if async_mode:
        from apps.common.reliability import schedule_after_commit
        from .tasks import run_ai_diagnosis_task

        schedule_after_commit(run_ai_diagnosis_task.delay, run.id, provider_id)
        return run

    return execute_diagnosis_run(run, explicit_provider_id=provider_id)


def adopt_diagnosis_run(run: AiDiagnosisRun, actor) -> dict[str, Any]:
    """Write a succeeded AI diagnosis output into AlertActionLog and/or IncidentTimeline (cross-synced)."""
    if not run.output_markdown.strip():
        raise ValueError("该研判记录尚无有效结论可采纳。")
    header = f"【采纳 AI 研判 · {run.provider_name} / {run.model_name}】\n"
    body = f"{header}{run.output_markdown[:3600]}"
    now = timezone.now()

    if run.target_type == AiTargetType.INCIDENT and run.incident:
        entry = add_incident_comment(run.incident, actor=actor, content=body)
        entry.meta = {"source": "ai_diagnosis_adopt", "ai_diagnosis_run_id": run.id}
        entry.save(update_fields=["meta"])
        run.adopted_at = now
        run.save(update_fields=["adopted_at"])
        _publish_run_sse(run)
        return {"target_type": "incident", "timeline_id": entry.id, "adopted_at": now}

    if run.target_type == AiTargetType.ALERT and run.alert:
        actor_name = (getattr(actor, "name", "") or actor.username) if actor else "system"
        log = AlertActionLog.objects.create(
            workspace_id=run.workspace_id,
            alert=run.alert,
            actor=actor,
            actor_name=actor_name,
            action_type=AlertActionType.OBSERVE,
            comment=body,
            meta={"source": "ai_diagnosis_adopt", "run_id": run.id},
        )
        # If this alert belongs to an Incident, cross-sync into the Incident's timeline too!
        timeline_id = None
        linked_inc = run.incident or run.alert.incident
        if linked_inc:
            entry = add_incident_comment(
                linked_inc,
                actor=actor,
                content=f"【来自关联告警 #{run.alert_id} · {run.alert.title}】\n{body}",
            )
            entry.meta = {
                "source": "ai_diagnosis_adopt",
                "ai_diagnosis_run_id": run.id,
                "from_alert_id": run.alert_id,
            }
            entry.save(update_fields=["meta"])
            timeline_id = entry.id
            if not run.incident_id:
                run.incident = linked_inc
        run.adopted_at = now
        run.save(update_fields=["adopted_at", "incident"])
        _publish_run_sse(run)
        return {
            "target_type": "alert",
            "action_log_id": log.id,
            "timeline_id": timeline_id,
            "adopted_at": now,
        }

    raise ValueError("未找到关联的告警或故障单。")


def apply_run_suggested_title(
    run: AiDiagnosisRun, actor, custom_title: str | None = None
) -> tuple[Incident, AiDiagnosisRun]:
    """Apply an AI run's suggested title (or user-edited override) to its linked Incident with audit trail."""
    linked_inc = run.incident or (run.alert.incident if run.alert_id and run.alert else None)
    if not linked_inc:
        raise ValueError("该研判记录尚未关联故障单，无法应用为工单标题。")
    target_title = (custom_title if custom_title is not None else run.suggested_title or "").strip()[:255]
    if not target_title:
        raise ValueError("工单标题不能为空。")

    updated_inc = update_incident_details(
        linked_inc,
        actor=actor,
        title=target_title,
        source_label="ai_apply_title",
        meta_extra={"ai_diagnosis_run_id": run.id},
    )
    update_fields: list[str] = []
    if not run.incident_id:
        run.incident = updated_inc
        update_fields.append("incident")
    if target_title != run.suggested_title:
        run.suggested_title = target_title
        update_fields.append("suggested_title")
    if update_fields:
        run.save(update_fields=update_fields)
    _publish_run_sse(run)
    return updated_inc, run


def maybe_trigger_auto_diagnosis_for_alert(alert: Alert) -> AiDiagnosisRun | None:
    """Trigger background AI triage for a newly created alert ONLY if admin explicitly enabled auto_alert_enabled."""
    cfg = WorkspaceAiSettings.objects.filter(workspace_id=alert.workspace_id, auto_alert_enabled=True).first()
    if not cfg:
        return None
    if alert.is_silenced or alert.is_inhibited:
        return None
    if not evaluate_matchers(cfg.auto_alert_matchers or [], alert_to_matcher_dict(alert)):
        return None
    try:
        run, _ = request_auto_diagnosis(
            workspace_id=alert.workspace_id,
            target_type=AiTargetType.ALERT,
            alert=alert,
            scenario=AiScenario.ALERT_TRIAGE,
            trigger_mode=AiTriggerMode.AUTO_POLICY,
            trigger_source="auto_policy:alert",
            trigger_rule_name="空间自动研判策略（新告警）",
            async_mode=True,
        )
        return run
    except Exception as exc:
        logger.warning("Auto alert AI diagnosis failed for alert#%s: %s", alert.id, exc, exc_info=True)
        return None


def maybe_trigger_auto_diagnosis_for_incident(incident: Incident) -> AiDiagnosisRun | None:
    """Trigger background AI triage for a newly created incident ONLY if admin explicitly enabled auto_incident_enabled."""
    cfg = WorkspaceAiSettings.objects.filter(workspace_id=incident.workspace_id, auto_incident_enabled=True).first()
    if not cfg:
        return None
    if not evaluate_matchers(cfg.auto_incident_matchers or [], incident_to_matcher_dict(incident)):
        return None
    try:
        run, _ = request_auto_diagnosis(
            workspace_id=incident.workspace_id,
            target_type=AiTargetType.INCIDENT,
            incident=incident,
            scenario=AiScenario.INCIDENT_TRIAGE,
            trigger_mode=AiTriggerMode.AUTO_POLICY,
            trigger_source="auto_policy:incident",
            trigger_rule_name="空间自动研判策略（新故障）",
            async_mode=True,
        )
        return run
    except Exception as exc:
        logger.warning("Auto incident AI diagnosis failed for inc#%s: %s", incident.id, exc, exc_info=True)
        return None
