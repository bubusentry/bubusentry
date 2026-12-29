"""Read-only selector & aggregation layer for AIOps evaluation metrics and 14-day trend (S18.8-02)."""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.utils import timezone


def _row_tokens(usage: dict | None) -> int:
    if not isinstance(usage, dict):
        return 0
    if usage.get("total_tokens"):
        return int(usage["total_tokens"])
    return int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0) + int(
        usage.get("completion_tokens") or usage.get("output_tokens") or 0
    )


def _pct(num: int, den: int) -> float:
    return round((num / den) * 100, 1) if den > 0 else 0.0


def build_ai_eval_stats(queryset, *, days: int | None = None) -> dict[str, Any]:
    """Compute AIOps evaluation summary, provider/scenario breakdowns, and 14-day daily trend."""
    base = queryset
    if days is not None and days > 0:
        base = base.filter(created_at__gte=timezone.now() - timedelta(days=days))

    rows = list(
        base.values(
            "status",
            "adopted_at",
            "feedback",
            "latency_ms",
            "usage_json",
            "agent_mode",
            "tool_steps_count",
            "provider_name",
            "model_name",
            "scenario",
            "used_fallback",
            "context_snapshot",
            "created_at",
        )
    )
    total = len(rows)
    succeeded = sum(1 for r in rows if r["status"] == "succeeded")
    failed = sum(1 for r in rows if r["status"] == "failed")
    skipped = sum(1 for r in rows if r["status"] == "skipped")
    adopted = sum(1 for r in rows if r["adopted_at"] is not None)
    up = sum(1 for r in rows if r["feedback"] == "up")
    down = sum(1 for r in rows if r["feedback"] == "down")
    agent_runs = sum(1 for r in rows if r["agent_mode"])
    latencies = [int(r["latency_ms"]) for r in rows if r["latency_ms"] is not None]
    agent_steps = [int(r["tool_steps_count"] or 0) for r in rows if r["agent_mode"]]
    total_tokens = sum(_row_tokens(r["usage_json"]) for r in rows)

    evidence_runs = 0
    total_refs = 0
    verified_refs = 0
    invalid_refs = 0
    degraded_runs = 0

    by_provider_map: dict[str, dict[str, Any]] = {}
    by_scenario_map: dict[str, dict[str, Any]] = {}
    daily_map: dict[str, dict[str, Any]] = {}

    for r in rows:
        tok = _row_tokens(r["usage_json"])
        snap = r.get("context_snapshot") if isinstance(r.get("context_snapshot"), dict) else {}
        ev_rep = snap.get("evidence_report") if isinstance(snap.get("evidence_report"), dict) else None
        ev_stats = (ev_rep.get("stats") or {}) if ev_rep else {}
        r_total_refs = int(ev_stats.get("total_refs") or 0)
        r_ver_refs = int(ev_stats.get("verified_refs") or 0)
        r_inv_refs = int(ev_stats.get("invalid_refs") or 0)
        if ev_rep:
            evidence_runs += 1
            total_refs += r_total_refs
            verified_refs += r_ver_refs
            invalid_refs += r_inv_refs

        is_degraded = (
            r["status"] in ("failed", "skipped")
            or bool(r.get("used_fallback"))
            or bool(ev_stats.get("has_tool_failures"))
            or r_inv_refs > 0
        )
        if is_degraded:
            degraded_runs += 1

        pkey = f"{r['provider_name'] or '未命名'} / {r['model_name'] or '-'}"
        bp = by_provider_map.setdefault(
            pkey,
            {
                "label": pkey,
                "total": 0,
                "succeeded": 0,
                "adopted": 0,
                "up": 0,
                "down": 0,
                "tokens": 0,
                "latency_sum": 0,
                "latency_cnt": 0,
                "verified_refs": 0,
                "total_refs": 0,
            },
        )
        bp["total"] += 1
        if r["status"] == "succeeded":
            bp["succeeded"] += 1
        if r["adopted_at"] is not None:
            bp["adopted"] += 1
        if r["feedback"] == "up":
            bp["up"] += 1
        elif r["feedback"] == "down":
            bp["down"] += 1
        bp["tokens"] += tok
        bp["verified_refs"] += r_ver_refs
        bp["total_refs"] += r_total_refs
        if r["latency_ms"] is not None:
            bp["latency_sum"] += int(r["latency_ms"])
            bp["latency_cnt"] += 1

        skey = r["scenario"] or "alert_triage"
        bs = by_scenario_map.setdefault(
            skey,
            {"scenario": skey, "total": 0, "succeeded": 0, "adopted": 0, "up": 0, "down": 0, "tokens": 0},
        )
        bs["total"] += 1
        if r["status"] == "succeeded":
            bs["succeeded"] += 1
        if r["adopted_at"] is not None:
            bs["adopted"] += 1
        if r["feedback"] == "up":
            bs["up"] += 1
        elif r["feedback"] == "down":
            bs["down"] += 1
        bs["tokens"] += tok

        created_dt = r.get("created_at")
        if created_dt is not None:
            local_dt = timezone.localtime(created_dt) if timezone.is_aware(created_dt) else created_dt
            day_key = local_dt.strftime("%Y-%m-%d")
            bd = daily_map.setdefault(
                day_key,
                {
                    "date": day_key,
                    "total": 0,
                    "succeeded": 0,
                    "failed": 0,
                    "skipped": 0,
                    "adopted": 0,
                    "feedback_up": 0,
                    "feedback_down": 0,
                    "latency_sum": 0,
                    "latency_cnt": 0,
                    "total_tokens": 0,
                    "verified_refs": 0,
                    "invalid_refs": 0,
                },
            )
            bd["total"] += 1
            if r["status"] == "succeeded":
                bd["succeeded"] += 1
            elif r["status"] == "failed":
                bd["failed"] += 1
            elif r["status"] == "skipped":
                bd["skipped"] += 1
            if r["adopted_at"] is not None:
                bd["adopted"] += 1
            if r["feedback"] == "up":
                bd["feedback_up"] += 1
            elif r["feedback"] == "down":
                bd["feedback_down"] += 1
            if r["latency_ms"] is not None:
                bd["latency_sum"] += int(r["latency_ms"])
                bd["latency_cnt"] += 1
            bd["total_tokens"] += tok
            bd["verified_refs"] += r_ver_refs
            bd["invalid_refs"] += r_inv_refs

    by_provider = [
        {
            "label": v["label"],
            "total": v["total"],
            "succeeded": v["succeeded"],
            "adoption_rate": _pct(v["adopted"], v["succeeded"]),
            "positive_rate": _pct(v["up"], v["up"] + v["down"]),
            "avg_latency_ms": int(v["latency_sum"] / v["latency_cnt"]) if v["latency_cnt"] else 0,
            "total_tokens": v["tokens"],
            "evidence_ref_accuracy_rate": _pct(v["verified_refs"], v["total_refs"]) if v["total_refs"] else None,
        }
        for v in sorted(by_provider_map.values(), key=lambda x: -x["total"])
    ]
    by_scenario = [
        {
            "scenario": v["scenario"],
            "total": v["total"],
            "succeeded": v["succeeded"],
            "adoption_rate": _pct(v["adopted"], v["succeeded"]),
            "positive_rate": _pct(v["up"], v["up"] + v["down"]),
            "total_tokens": v["tokens"],
        }
        for v in by_scenario_map.values()
    ]
    daily_trend = [
        {
            "date": v["date"],
            "total": v["total"],
            "succeeded": v["succeeded"],
            "failed": v["failed"],
            "skipped": v["skipped"],
            "adopted": v["adopted"],
            "feedback_up": v["feedback_up"],
            "feedback_down": v["feedback_down"],
            "avg_latency_ms": int(v["latency_sum"] / v["latency_cnt"]) if v["latency_cnt"] else 0,
            "total_tokens": v["total_tokens"],
            "verified_refs": v["verified_refs"],
            "invalid_refs": v["invalid_refs"],
        }
        for v in sorted(daily_map.values(), key=lambda x: x["date"])[-14:]
    ]

    return {
        "total": total,
        "succeeded": succeeded,
        "failed": failed,
        "skipped": skipped,
        "success_rate": _pct(succeeded, total),
        "adopted": adopted,
        "adoption_rate": _pct(adopted, succeeded),
        "feedback_up": up,
        "feedback_down": down,
        "positive_rate": _pct(up, up + down),
        "agent_runs": agent_runs,
        "avg_tool_steps": round(sum(agent_steps) / len(agent_steps), 2) if agent_steps else 0.0,
        "avg_latency_ms": int(sum(latencies) / len(latencies)) if latencies else 0,
        "total_tokens": total_tokens,
        "avg_tokens": int(total_tokens / succeeded) if succeeded else 0,
        "evidence_runs": evidence_runs,
        "total_refs": total_refs,
        "verified_refs": verified_refs,
        "invalid_refs": invalid_refs,
        "evidence_ref_accuracy_rate": _pct(verified_refs, total_refs) if total_refs > 0 else None,
        "degraded_runs": degraded_runs,
        "by_provider": by_provider,
        "by_scenario": by_scenario,
        "daily_trend": daily_trend,
    }
