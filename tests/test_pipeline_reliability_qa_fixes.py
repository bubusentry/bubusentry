"""
Permanent Regression Tests for Production Reliability QA Findings (QA-04 P1 & QA-02 P2):
  - P1: Notification retry (async / manual API / verify+retry) and manual verify (`delivered` / `failed`)
        atomically sync back to `IncidentEscalationExecution`, blocking duplicate Beat re-dispatches.
  - P1+: Ambiguous `UNKNOWN` delivery outcomes are never blindly auto-retried by Beat; stale-epoch
         and older-log anti-downgrade fencing prevents corrupting newer lifecycles.
  - P2: Alert storms arriving before initial dispatch never preempt with `countdown=0` group summaries;
        initial dispatch deducts already-covered pending alerts while preserving in-flight arrivals;
        concurrent group summary workers atomically claim once per `group_interval_seconds` window.
"""
from __future__ import annotations

from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.test import override_settings
from django.utils import timezone

from apps.alerts.models import Alert
from apps.incidents.models import (
    EscalationExecutionStatus,
    Incident,
    IncidentEscalationExecution,
    IncidentStatus,
    IncidentTimeline,
    RoutingRule,
    RoutingTargetType,
)
from apps.incidents.service import route_and_group_alert
from apps.notifications.crypto_config import encrypt_channel_config
from apps.notifications.dispatcher import verify_notification_log
from apps.notifications.models import (
    NotificationChannel,
    NotificationChannelType,
    NotificationLog,
    NotificationLogStatus,
)
from apps.oncall.models import EscalationPolicy, EscalationStep, EscalationTargetType
from apps.pipeline.tasks import (
    dispatch_incident_group_summary,
    dispatch_incident_initial,
    execute_escalation_step,
    recover_due_escalations,
    retry_notification_log,
)


def _mock_http_response(status_code: int = 200, text: str = '{"ok": true}'):
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text
    resp.headers = {}
    return resp


def _create_webhook_channel(ws, name: str, suffix: str) -> NotificationChannel:
    return NotificationChannel.objects.create(
        workspace=ws,
        name=name,
        channel_type=NotificationChannelType.WEBHOOK,
        config=encrypt_channel_config({"webhook_url": f"https://hook.example.test/{suffix}"}),
        is_active=True,
    )


def _create_alert(ws, *, fingerprint: str, title: str, service: str = "payments") -> Alert:
    now = timezone.now()
    return Alert.objects.create(
        workspace=ws,
        fingerprint=fingerprint,
        title=title,
        severity="P1",
        status="firing",
        labels_json={"service": service, "instance": fingerprint},
        first_fired_at=now,
        last_fired_at=now,
    )


@pytest.mark.django_db(transaction=True)
def test_p1_async_retry_syncs_execution_and_prevents_beat_redispatch(workspace_a, alice):
    ch = _create_webhook_channel(workspace_a, "QA04-Async", "qa04-async")
    rule = RoutingRule.objects.create(
        workspace=workspace_a,
        name="QA04 Direct Route",
        is_default=True,
        group_wait_seconds=0,
        target_type=RoutingTargetType.USERS,
        target_user_ids=[alice.id],
        notify_channel_ids=[ch.id],
    )
    inc = Incident.objects.create(
        workspace=workspace_a,
        incident_no="INC-QA04-ASYNC",
        title="Async Retry Sync Test",
        severity="P1",
        status=IncidentStatus.TRIGGERED,
        routing_rule=rule,
        assignee=alice,
        triggered_at=timezone.now(),
    )

    calls: list[int] = []

    def _post_500_then_200(*args, **kwargs):
        calls.append(len(calls) + 1)
        if len(calls) == 1:
            return _mock_http_response(500, '{"error": "upstream 500"}')
        return _mock_http_response(200, '{"ok": true, "message_id": "msg-async-200"}')

    with patch("apps.notifications.notifiers.providers.requests.request", side_effect=_post_500_then_200):
        init_res = dispatch_incident_initial(inc.id, epoch=1)
        assert init_res["status"] == EscalationExecutionStatus.FAILED
        exec_row = IncidentEscalationExecution.objects.get(incident=inc, step_order=0, escalation_epoch=1)
        assert exec_row.status == EscalationExecutionStatus.FAILED
        assert exec_row.failed_count == 1

        fail_log = NotificationLog.objects.filter(incident=inc, channel=ch).order_by("id").first()
        assert fail_log is not None and fail_log.status == NotificationLogStatus.FAILED
        assert fail_log.payload["_retry_meta"]["escalation_ref"]["execution_id"] == exec_row.id

        # Async Celery retry succeeds -> must sync execution ledger to SUCCEEDED & advance last_notified_at
        retry_res = retry_notification_log(fail_log.id)
        assert retry_res["status"] == NotificationLogStatus.SUCCESS

        exec_row.refresh_from_db()
        inc.refresh_from_db()
        assert exec_row.status == EscalationExecutionStatus.SUCCEEDED
        assert exec_row.sent_count == 1
        assert exec_row.failed_count == 0
        assert exec_row.channel_results_json[str(ch.id)]["status"] == "success"
        assert exec_row.channel_results_json[str(ch.id)]["log_id"] == retry_res["new_log_id"]
        assert inc.last_notified_at is not None

        # Subsequent Beat recovery cycle MUST NOT re-dispatch!
        rec = recover_due_escalations()
        assert rec["retried"] == 0
        assert len(calls) == 2


@pytest.mark.django_db(transaction=True)
def test_p1_manual_api_retry_syncs_escalation_step_and_prevents_beat_redispatch(
    workspace_a, alice, client_for
):
    ch = _create_webhook_channel(workspace_a, "QA04-Manual", "qa04-manual")
    policy = EscalationPolicy.objects.create(workspace=workspace_a, name="QA04 Policy", is_active=True)
    EscalationStep.objects.create(
        policy=policy,
        step_order=1,
        delay_minutes=0,
        target_type=EscalationTargetType.USERS,
        target_user_ids=[alice.id],
        notify_channel_ids=[ch.id],
    )
    inc = Incident.objects.create(
        workspace=workspace_a,
        incident_no="INC-QA04-MANUAL",
        title="Manual API Retry Sync Test",
        severity="P1",
        status=IncidentStatus.TRIGGERED,
        escalation_policy=policy,
        assignee=alice,
        triggered_at=timezone.now(),
    )

    calls: list[int] = []

    def _post_500_then_200(*args, **kwargs):
        calls.append(len(calls) + 1)
        if len(calls) == 1:
            return _mock_http_response(500, '{"error": "temporary 500"}')
        return _mock_http_response(200, '{"ok": true, "message_id": "msg-manual-200"}')

    client = client_for(alice, workspace_a.id)
    with patch("apps.notifications.notifiers.providers.requests.request", side_effect=_post_500_then_200):
        step_res = execute_escalation_step(inc.id, 1, repeat_round=0, epoch=1)
        assert step_res["status"] == EscalationExecutionStatus.FAILED
        exec_row = IncidentEscalationExecution.objects.get(incident=inc, step_order=1, escalation_epoch=1)
        fail_log = NotificationLog.objects.filter(incident=inc, channel=ch).order_by("id").first()
        assert fail_log is not None

        resp = client.post(f"/api/v1/notifications/logs/{fail_log.id}/retry/", {}, format="json")
        assert resp.status_code == 200, resp.data
        assert resp.data["status"] == NotificationLogStatus.SUCCESS

        exec_row.refresh_from_db()
        inc.refresh_from_db()
        assert exec_row.status == EscalationExecutionStatus.SUCCEEDED
        assert exec_row.sent_count == 1
        assert exec_row.failed_count == 0
        assert inc.last_notified_at is not None
        assert inc.current_escalation_level == 1

        rec = recover_due_escalations()
        assert rec["retried"] == 0
        assert len(calls) == 2


@pytest.mark.django_db(transaction=True)
def test_p1_manual_verify_delivered_and_unknown_guard_block_beat_redispatch(
    workspace_a, alice, client_for
):
    ch = _create_webhook_channel(workspace_a, "QA04-Unknown", "qa04-unknown")
    rule = RoutingRule.objects.create(
        workspace=workspace_a,
        name="QA04 Unknown Route",
        is_default=True,
        target_type=RoutingTargetType.USERS,
        target_user_ids=[alice.id],
        notify_channel_ids=[ch.id],
    )
    inc = Incident.objects.create(
        workspace=workspace_a,
        incident_no="INC-QA04-UNK",
        title="Unknown Timeout Guard Test",
        severity="P1",
        status=IncidentStatus.TRIGGERED,
        routing_rule=rule,
        assignee=alice,
        triggered_at=timezone.now(),
    )

    with patch(
        "apps.notifications.notifiers.providers.requests.request",
        return_value=_mock_http_response(504, "Gateway Timeout"),
    ):
        dispatch_incident_initial(inc.id, epoch=1)

    exec_row = IncidentEscalationExecution.objects.get(incident=inc, step_order=0, escalation_epoch=1)
    unk_log = NotificationLog.objects.filter(incident=inc, channel=ch).order_by("id").first()
    assert unk_log is not None and unk_log.status == NotificationLogStatus.UNKNOWN
    assert exec_row.status == EscalationExecutionStatus.UNKNOWN
    assert exec_row.failed_count == 0
    assert exec_row.channel_results_json[str(ch.id)]["status"] == "unknown"

    # Beat MUST NOT blindly auto-retry UNKNOWN deliveries!
    with patch("apps.pipeline.tasks.dispatch_incident_initial.apply_async") as mock_requeue:
        rec = recover_due_escalations()
        assert rec["retried"] == 0
        assert mock_requeue.call_count == 0

    # Operator verifies delivered via API -> execution turns SUCCEEDED & advances last_notified_at
    client = client_for(alice, workspace_a.id)
    v_resp = client.post(
        f"/api/v1/notifications/logs/{unk_log.id}/verify/",
        {"outcome": "delivered", "note": "Confirmed on IM client"},
        format="json",
    )
    assert v_resp.status_code == 200, v_resp.data
    exec_row.refresh_from_db()
    inc.refresh_from_db()
    assert exec_row.status == EscalationExecutionStatus.SUCCEEDED
    assert exec_row.sent_count == 1
    assert exec_row.failed_count == 0
    assert inc.last_notified_at is not None

    rec2 = recover_due_escalations()
    assert rec2["retried"] == 0


@pytest.mark.django_db(transaction=True)
def test_p1_multi_channel_l2_retry_emits_escalated_event_and_fences_stale_epoch_and_downgrade(
    workspace_a, alice
):
    ch1 = _create_webhook_channel(workspace_a, "QA04-L2-Ch1", "qa04-l2-ch1")
    ch2 = _create_webhook_channel(workspace_a, "QA04-L2-Ch2", "qa04-l2-ch2")
    policy = EscalationPolicy.objects.create(workspace=workspace_a, name="QA04 L2 Policy", is_active=True)
    EscalationStep.objects.create(
        policy=policy,
        step_order=1,
        delay_minutes=0,
        target_type=EscalationTargetType.USERS,
        target_user_ids=[alice.id],
        notify_channel_ids=[ch1.id],
    )
    EscalationStep.objects.create(
        policy=policy,
        step_order=2,
        delay_minutes=5,
        target_type=EscalationTargetType.USERS,
        target_user_ids=[alice.id],
        notify_channel_ids=[ch1.id, ch2.id],
    )
    inc = Incident.objects.create(
        workspace=workspace_a,
        incident_no="INC-QA04-L2",
        title="Multi-channel L2 Sync Test",
        severity="P1",
        status=IncidentStatus.TRIGGERED,
        escalation_policy=policy,
        current_escalation_level=1,
        assignee=alice,
        triggered_at=timezone.now(),
    )

    with patch(
        "apps.notifications.notifiers.providers.requests.request",
        return_value=_mock_http_response(500, '{"error": "both failed"}'),
    ):
        execute_escalation_step(inc.id, 2, repeat_round=0, epoch=1)

    exec_l2 = IncidentEscalationExecution.objects.get(incident=inc, step_order=2, escalation_epoch=1)
    assert exec_l2.status == EscalationExecutionStatus.FAILED
    assert exec_l2.failed_count == 2
    assert exec_l2.escalated_event_emitted_at is None

    log_ch1 = NotificationLog.objects.filter(incident=inc, channel=ch1).order_by("id").first()
    log_ch2 = NotificationLog.objects.filter(incident=inc, channel=ch2).order_by("id").first()
    assert log_ch1 is not None and log_ch2 is not None

    with patch(
        "apps.notifications.notifiers.providers.requests.request",
        return_value=_mock_http_response(200, '{"ok": true, "message_id": "ok-l2"}'),
    ):
        r1 = retry_notification_log(log_ch1.id)
        assert r1["status"] == NotificationLogStatus.SUCCESS
        exec_l2.refresh_from_db()
        inc.refresh_from_db()
        assert exec_l2.status == EscalationExecutionStatus.PARTIAL
        assert exec_l2.sent_count == 1 and exec_l2.failed_count == 1
        assert inc.current_escalation_level == 2
        assert exec_l2.escalated_event_emitted_at is not None

        r2 = retry_notification_log(log_ch2.id)
        assert r2["status"] == NotificationLogStatus.SUCCESS
        exec_l2.refresh_from_db()
        assert exec_l2.status == EscalationExecutionStatus.SUCCEEDED
        assert exec_l2.sent_count == 2 and exec_l2.failed_count == 0

    # Anti-downgrade: marking old failed log_ch1 as failed MUST NOT downgrade newer succeeded ch1!
    verify_notification_log(log_ch1, actor=alice, outcome="failed", note="old attempt check")
    exec_l2.refresh_from_db()
    assert exec_l2.status == EscalationExecutionStatus.SUCCEEDED
    assert exec_l2.sent_count == 2 and exec_l2.failed_count == 0

    # Stale epoch fence: reopen increments epoch to 2; verifying old epoch-1 log cannot mutate epoch 2
    Incident.objects.filter(pk=inc.id).update(escalation_epoch=2, last_notified_at=None)
    verify_notification_log(log_ch1, actor=alice, outcome="delivered", note="late verify")
    inc.refresh_from_db()
    assert inc.last_notified_at is None


@pytest.mark.django_db(transaction=True)
@override_settings(CELERY_TASK_ALWAYS_EAGER=False)
def test_p2_storm_before_initial_dispatch_has_zero_preemptive_summary_and_deducts_covered(
    workspace_a, alice
):
    ch = _create_webhook_channel(workspace_a, "QA02-Storm", "qa02-storm")
    RoutingRule.objects.create(
        workspace=workspace_a,
        name="QA02 Storm Rule",
        is_default=True,
        group_by_keys=["service"],
        group_wait_seconds=10,
        group_interval_seconds=60,
        target_type=RoutingTargetType.USERS,
        target_user_ids=[alice.id],
        notify_channel_ids=[ch.id],
    )

    with (
        patch("apps.pipeline.tasks.dispatch_incident_initial.apply_async") as mock_init_async,
        patch("apps.pipeline.tasks.dispatch_incident_group_summary.apply_async") as mock_sum_async,
    ):
        a1 = _create_alert(workspace_a, fingerprint="storm-1", title="Storm Alert 1")
        inc, created = route_and_group_alert(a1)
        assert created is True and inc is not None
        assert mock_init_async.call_count == 1

        # 19 more storm alerts arrive BEFORE initial dispatch completes
        for idx in range(2, 21):
            ax = _create_alert(workspace_a, fingerprint=f"storm-{idx}", title=f"Storm Alert {idx}")
            same_inc, same_created = route_and_group_alert(ax)
            assert same_created is False and same_inc.id == inc.id

        # ZERO preemptive group summary tasks enqueued!
        assert mock_sum_async.call_count == 0

        # Direct invocation of summary task before initial dispatch MUST also defer
        early_res = dispatch_incident_group_summary(inc.id)
        assert early_res["status"] == "waiting_initial_dispatch"

        # Now run initial dispatch -> reports alert_count=20 and deducts all 19 covered pending alerts!
        with patch(
            "apps.notifications.notifiers.providers.requests.request",
            return_value=_mock_http_response(200, '{"ok": true, "message_id": "storm-init-ok"}'),
        ) as mock_post:
            init_res = dispatch_incident_initial(inc.id, epoch=1)
            assert init_res["status"] == EscalationExecutionStatus.SUCCEEDED
            assert mock_post.call_count == 1

        inc.refresh_from_db()
        assert inc.last_notified_at is not None
        assert inc.alert_count == 20
        assert inc.pending_group_alerts == 0
        assert mock_sum_async.call_count == 0


@pytest.mark.django_db(transaction=True)
@override_settings(CELERY_TASK_ALWAYS_EAGER=False)
def test_p2_inflight_alert_during_initial_dispatch_preserves_pending_and_schedules_one_summary(
    workspace_a, alice
):
    ch = _create_webhook_channel(workspace_a, "QA02-Inflight", "qa02-inflight")
    RoutingRule.objects.create(
        workspace=workspace_a,
        name="QA02 Inflight Rule",
        is_default=True,
        group_by_keys=["service"],
        group_wait_seconds=5,
        group_interval_seconds=45,
        target_type=RoutingTargetType.USERS,
        target_user_ids=[alice.id],
        notify_channel_ids=[ch.id],
    )

    with (
        patch("apps.pipeline.tasks.dispatch_incident_initial.apply_async"),
        patch("apps.pipeline.tasks.dispatch_incident_group_summary.apply_async") as mock_sum_async,
    ):
        a1 = _create_alert(workspace_a, fingerprint="inflight-1", title="Inflight Alert 1")
        inc, _ = route_and_group_alert(a1)
        assert inc is not None

        def _post_with_inflight_arrival(*args, **kwargs):
            # Alert 2 arrives while initial HTTP dispatch is mid-flight!
            a2 = _create_alert(workspace_a, fingerprint="inflight-2", title="Inflight Alert 2")
            route_and_group_alert(a2)
            return _mock_http_response(200, '{"ok": true, "message_id": "inflight-init-ok"}')

        with patch(
            "apps.notifications.notifiers.providers.requests.request",
            side_effect=_post_with_inflight_arrival,
        ):
            init_res = dispatch_incident_initial(inc.id, epoch=1)
            assert init_res["status"] == EscalationExecutionStatus.SUCCEEDED

        inc.refresh_from_db()
        assert inc.alert_count == 2
        assert inc.pending_group_alerts == 1
        assert mock_sum_async.call_count == 1
        assert mock_sum_async.call_args.kwargs["args"] == [inc.id]
        assert mock_sum_async.call_args.kwargs["countdown"] == 45


@pytest.mark.django_db(transaction=True)
def test_p2_concurrent_group_summary_workers_send_strictly_once(workspace_a, alice):
    ch = _create_webhook_channel(workspace_a, "QA02-Conc", "qa02-conc")
    rule = RoutingRule.objects.create(
        workspace=workspace_a,
        name="QA02 Concurrent Summary Rule",
        is_default=True,
        group_interval_seconds=60,
        target_type=RoutingTargetType.USERS,
        target_user_ids=[alice.id],
        notify_channel_ids=[ch.id],
    )
    inc = Incident.objects.create(
        workspace=workspace_a,
        incident_no="INC-QA02-CONC",
        title="Concurrent Summary Atomic Claim Test",
        severity="P1",
        status=IncidentStatus.TRIGGERED,
        routing_rule=rule,
        assignee=alice,
        triggered_at=timezone.now() - timedelta(minutes=5),
        last_notified_at=timezone.now() - timedelta(minutes=2),
        pending_group_alerts=12,
    )

    reentrant_results: list[dict] = []
    send_count = 0

    def _reentrant_dispatch(channel, **kwargs):
        nonlocal send_count
        send_count += 1
        # Second worker runs BEFORE first worker's HTTP call finishes!
        if send_count == 1:
            reentrant_results.append(dispatch_incident_group_summary(inc.id))
        return MagicMock(status=NotificationLogStatus.SUCCESS)

    with patch("apps.pipeline.tasks.dispatch_channel_notification", side_effect=_reentrant_dispatch):
        res1 = dispatch_incident_group_summary(inc.id)

    assert res1["sent_count"] == 1
    assert res1["pending_group_alerts"] == 12
    assert len(reentrant_results) == 1
    assert reentrant_results[0]["status"] == "no_pending_alerts"
    assert send_count == 1


@pytest.mark.django_db(transaction=True)
def test_p1_120_unknown_rows_in_ws_a_never_starve_ws_b_failed_recovery(
    workspace_a, workspace_b, alice, bob
):
    ch_a = _create_webhook_channel(workspace_a, "Starve-A", "starve-a")
    ch_b = _create_webhook_channel(workspace_b, "Starve-B", "starve-b")
    old_ts = timezone.now() - timedelta(hours=2)

    # Seed 120 older UNKNOWN executions in workspace_a (> default LIMIT 100)
    # Re-fetch after bulk_create so PKs are populated on MySQL 8.0 as well as SQLite/PostgreSQL.
    Incident.objects.bulk_create(
        [
            Incident(
                workspace=workspace_a,
                incident_no=f"INC-UNK-A-{idx:04d}",
                title=f"Unknown A {idx}",
                severity="P1",
                status=IncidentStatus.TRIGGERED,
                assignee=alice,
                triggered_at=old_ts,
            )
            for idx in range(120)
        ]
    )
    incs_a = list(
        Incident.objects.filter(workspace=workspace_a, incident_no__startswith="INC-UNK-A-").order_by("id")
    )
    IncidentEscalationExecution.objects.bulk_create(
        [
            IncidentEscalationExecution(
                workspace=workspace_a,
                incident=inc_a,
                escalation_epoch=1,
                repeat_round=0,
                step_order=0,
                is_initial_dispatch=True,
                status=EscalationExecutionStatus.UNKNOWN,
                channel_results_json={str(ch_a.id): {"status": "unknown", "log_id": 1000 + idx}},
                sent_count=0,
                failed_count=0,
                attempt_count=1,
                last_error="HTTP 504 Gateway Timeout",
            )
            for idx, inc_a in enumerate(incs_a)
        ]
    )
    IncidentEscalationExecution.objects.filter(
        workspace=workspace_a,
        status=EscalationExecutionStatus.UNKNOWN,
    ).update(updated_at=old_ts)

    # Create 1 newer FAILED execution in workspace_b
    inc_b = Incident.objects.create(
        workspace=workspace_b,
        incident_no="INC-FAIL-B-0001",
        title="Failed B Must Recover",
        severity="P1",
        status=IncidentStatus.TRIGGERED,
        assignee=bob,
        triggered_at=timezone.now(),
    )
    IncidentEscalationExecution.objects.create(
        workspace=workspace_b,
        incident=inc_b,
        escalation_epoch=1,
        repeat_round=0,
        step_order=0,
        is_initial_dispatch=True,
        status=EscalationExecutionStatus.FAILED,
        channel_results_json={str(ch_b.id): {"status": "failed", "log_id": 9999}},
        sent_count=0,
        failed_count=1,
        attempt_count=1,
        last_error="HTTP 500",
    )

    enqueued_incident_ids: list[int] = []
    with patch(
        "apps.pipeline.tasks.dispatch_incident_initial.apply_async",
        side_effect=lambda args, countdown=0: enqueued_incident_ids.append(args[0]),
    ):
        rec = recover_due_escalations(limit=100)

    assert rec["retried"] == 1
    assert enqueued_incident_ids == [inc_b.id]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("use_policy", [False, True])
def test_p2_inflight_manual_retry_holds_lease_blocking_beat_and_concurrent_retry(
    use_policy, workspace_a, alice, client_for
):
    ch = _create_webhook_channel(workspace_a, f"Lease-{use_policy}", f"lease-{use_policy}")
    policy = None
    rule = None
    if use_policy:
        policy = EscalationPolicy.objects.create(workspace=workspace_a, name="Lease Policy", is_active=True)
        EscalationStep.objects.create(
            policy=policy,
            step_order=1,
            delay_minutes=0,
            target_type=EscalationTargetType.USERS,
            target_user_ids=[alice.id],
            notify_channel_ids=[ch.id],
        )
    else:
        rule = RoutingRule.objects.create(
            workspace=workspace_a,
            name="Lease Direct Route",
            is_default=True,
            target_type=RoutingTargetType.USERS,
            target_user_ids=[alice.id],
            notify_channel_ids=[ch.id],
        )

    inc = Incident.objects.create(
        workspace=workspace_a,
        incident_no=f"INC-LEASE-{'POL' if use_policy else 'DIR'}",
        title="Retry Lease Fencing Test",
        severity="P1",
        status=IncidentStatus.TRIGGERED,
        routing_rule=rule,
        escalation_policy=policy,
        assignee=alice,
        triggered_at=timezone.now(),
    )

    client = client_for(alice, workspace_a.id)
    with patch(
        "apps.notifications.notifiers.providers.requests.request",
        return_value=_mock_http_response(500, '{"error": "initial 500"}'),
    ):
        if use_policy:
            execute_escalation_step(inc.id, 1, repeat_round=0, epoch=1)
        else:
            dispatch_incident_initial(inc.id, epoch=1)

    step_order = 1 if use_policy else 0
    exec_row = IncidentEscalationExecution.objects.get(incident=inc, step_order=step_order, escalation_epoch=1)
    assert exec_row.status == EscalationExecutionStatus.FAILED
    assert exec_row.attempt_count == 1
    fail_log = NotificationLog.objects.filter(incident=inc, channel=ch).order_by("id").first()
    assert fail_log is not None

    midflight_checks: dict[str, object] = {}
    retry_http_calls = 0

    def _slow_retry_post(*args, **kwargs):
        nonlocal retry_http_calls
        retry_http_calls += 1
        # While manual retry HTTP is IN FLIGHT:
        live_row = IncidentEscalationExecution.objects.get(pk=exec_row.pk)
        midflight_checks["status"] = live_row.status
        midflight_checks["has_token"] = bool(live_row.lease_token)
        midflight_checks["attempt_count"] = live_row.attempt_count

        # 1) Beat recovery MUST skip (retried=0)
        midflight_checks["beat_retried"] = recover_due_escalations()["retried"]
        # 2) Direct task invocation MUST see in_progress
        if use_policy:
            midflight_checks["task_status"] = execute_escalation_step(inc.id, 1, repeat_round=0, epoch=1)["status"]
        else:
            midflight_checks["task_status"] = dispatch_incident_initial(inc.id, epoch=1)["status"]
        # 3) Second concurrent manual retry MUST be rejected with 400
        dup_resp = client.post(f"/api/v1/notifications/logs/{fail_log.id}/retry/", {}, format="json")
        midflight_checks["dup_status_code"] = dup_resp.status_code
        return _mock_http_response(200, '{"ok": true, "message_id": "lease-200"}')

    with patch("apps.notifications.notifiers.providers.requests.request", side_effect=_slow_retry_post):
        resp = client.post(f"/api/v1/notifications/logs/{fail_log.id}/retry/", {}, format="json")

    assert resp.status_code == 200, resp.data
    assert retry_http_calls == 1
    assert midflight_checks == {
        "status": EscalationExecutionStatus.RUNNING,
        "has_token": True,
        "attempt_count": 1,
        "beat_retried": 0,
        "task_status": "in_progress",
        "dup_status_code": 400,
    }

    exec_row.refresh_from_db()
    assert exec_row.status == EscalationExecutionStatus.SUCCEEDED
    assert exec_row.lease_token == ""
    assert exec_row.lease_expires_at is None


@pytest.mark.django_db(transaction=True)
def test_p2_retry_exception_releases_lease_back_to_previous_status(workspace_a, alice):
    from apps.notifications.dispatcher import execute_retry_notification_log

    ch = _create_webhook_channel(workspace_a, "Lease-Err", "lease-err")
    rule = RoutingRule.objects.create(
        workspace=workspace_a,
        name="Lease Error Route",
        is_default=True,
        target_type=RoutingTargetType.USERS,
        target_user_ids=[alice.id],
        notify_channel_ids=[ch.id],
    )
    inc = Incident.objects.create(
        workspace=workspace_a,
        incident_no="INC-LEASE-ERR",
        title="Retry Exception Lease Release",
        severity="P1",
        status=IncidentStatus.TRIGGERED,
        routing_rule=rule,
        assignee=alice,
        triggered_at=timezone.now(),
    )
    with patch(
        "apps.notifications.notifiers.providers.requests.request",
        return_value=_mock_http_response(500, '{"error": "initial 500"}'),
    ):
        dispatch_incident_initial(inc.id, epoch=1)

    exec_row = IncidentEscalationExecution.objects.get(incident=inc, step_order=0, escalation_epoch=1)
    fail_log = NotificationLog.objects.filter(incident=inc, channel=ch).order_by("id").first()
    assert fail_log is not None

    with pytest.raises(RuntimeError, match="boom"):
        execute_retry_notification_log(
            fail_log,
            dispatch_fn=MagicMock(side_effect=RuntimeError("boom")),
        )

    exec_row.refresh_from_db()
    assert exec_row.status == EscalationExecutionStatus.FAILED
    assert exec_row.lease_token == ""
    assert exec_row.lease_expires_at is None


@pytest.mark.django_db(transaction=True)
def test_p2_group_summary_reports_honest_evidence_for_unknown_failed_and_mixed_outcomes(
    workspace_a, alice
):
    ch_ok = _create_webhook_channel(workspace_a, "Sum-OK", "sum-ok")
    ch_unk = _create_webhook_channel(workspace_a, "Sum-UNK", "sum-unk")
    ch_fail = _create_webhook_channel(workspace_a, "Sum-FAIL", "sum-fail")

    # 1) Single-channel 504 UNKNOWN must NOT count sent_count=1 or claim "触达 1 个渠道"
    rule_unk = RoutingRule.objects.create(
        workspace=workspace_a,
        name="Summary Unknown Rule",
        matchers=[],
        group_interval_seconds=60,
        target_type=RoutingTargetType.USERS,
        target_user_ids=[alice.id],
        notify_channel_ids=[ch_unk.id],
    )
    inc_unk = Incident.objects.create(
        workspace=workspace_a,
        incident_no="INC-SUM-UNK",
        title="Summary 504 Unknown",
        severity="P1",
        status=IncidentStatus.TRIGGERED,
        routing_rule=rule_unk,
        assignee=alice,
        triggered_at=timezone.now() - timedelta(minutes=5),
        last_notified_at=timezone.now() - timedelta(minutes=2),
        pending_group_alerts=7,
    )
    with patch(
        "apps.notifications.notifiers.providers.requests.request",
        return_value=_mock_http_response(504, "Gateway Timeout"),
    ):
        res_unk = dispatch_incident_group_summary(inc_unk.id)
    assert res_unk["sent_count"] == 0
    assert res_unk["unknown_count"] == 1
    assert res_unk["failed_count"] == 0
    tl_unk = IncidentTimeline.objects.filter(incident=inc_unk).order_by("-id").first()
    assert tl_unk is not None
    assert "投递结果未知" in tl_unk.content
    assert "触达" not in tl_unk.content
    assert tl_unk.meta["sent_count"] == 0 and tl_unk.meta["unknown_count"] == 1

    # 2) Multi-channel mixed outcomes (OK + UNKNOWN + raised exception) isolates error & counts honestly
    rule_mix = RoutingRule.objects.create(
        workspace=workspace_a,
        name="Summary Mixed Rule",
        matchers=[],
        group_interval_seconds=60,
        target_type=RoutingTargetType.USERS,
        target_user_ids=[alice.id],
        notify_channel_ids=[ch_ok.id, ch_unk.id, ch_fail.id],
    )
    inc_mix = Incident.objects.create(
        workspace=workspace_a,
        incident_no="INC-SUM-MIX",
        title="Summary Mixed Evidence",
        severity="P1",
        status=IncidentStatus.TRIGGERED,
        routing_rule=rule_mix,
        assignee=alice,
        triggered_at=timezone.now() - timedelta(minutes=5),
        last_notified_at=timezone.now() - timedelta(minutes=2),
        pending_group_alerts=5,
    )

    def _mixed_dispatch(channel, **kwargs):
        if channel.id == ch_ok.id:
            return MagicMock(status=NotificationLogStatus.SUCCESS)
        if channel.id == ch_unk.id:
            return MagicMock(status=NotificationLogStatus.UNKNOWN)
        raise RuntimeError("channel down")

    with patch("apps.pipeline.tasks.dispatch_channel_notification", side_effect=_mixed_dispatch):
        res_mix = dispatch_incident_group_summary(inc_mix.id)
    assert res_mix["sent_count"] == 1
    assert res_mix["unknown_count"] == 1
    assert res_mix["failed_count"] == 1
    tl_mix = IncidentTimeline.objects.filter(incident=inc_mix).order_by("-id").first()
    assert tl_mix is not None
    assert "触达 1 个渠道" in tl_mix.content
    assert "结果未知 1 个" in tl_mix.content
    assert "失败 1 个" in tl_mix.content


@pytest.mark.django_db(transaction=True)
def test_incident_alert_count_default_zero_and_stays_synced_on_reassign_and_cleanup(
    workspace_a, alice
):
    from apps.alerts.models import AlertHandlingStatus
    from apps.incidents.commands import attach_alerts_to_incident, create_manual_incident
    from apps.pipeline.tasks import cleanup_historical_data

    # 1. Default alert_count on a standalone Incident with no alerts MUST be 0 (not 1)
    inc_standalone = Incident.objects.create(
        workspace=workspace_a,
        incident_no="INC-CNT-ZERO",
        title="Standalone Incident",
        severity="P2",
        status=IncidentStatus.TRIGGERED,
        assignee=alice,
        triggered_at=timezone.now(),
    )
    assert inc_standalone.alert_count == 0

    # 2. attach_alerts_to_incident moving an alert from inc_a -> inc_b must sync BOTH counts
    inc_a = Incident.objects.create(
        workspace=workspace_a,
        incident_no="INC-CNT-A",
        title="Source Incident A",
        severity="P1",
        status=IncidentStatus.TRIGGERED,
        assignee=alice,
        alert_count=1,
        triggered_at=timezone.now(),
    )
    inc_b = Incident.objects.create(
        workspace=workspace_a,
        incident_no="INC-CNT-B",
        title="Target Incident B",
        severity="P2",
        status=IncidentStatus.TRIGGERED,
        assignee=alice,
        triggered_at=timezone.now(),
    )
    alert_move = _create_alert(workspace_a, fingerprint="cnt-move-1", title="Move Alert")
    alert_move.incident = inc_a
    alert_move.save(update_fields=["incident", "updated_at"])

    attach_alerts_to_incident(inc_b, [alert_move.id], actor=alice)
    inc_a.refresh_from_db()
    inc_b.refresh_from_db()
    assert inc_a.alert_count == 0
    assert inc_b.alert_count == 1

    # 3. create_manual_incident taking an alert from inc_b must decrement inc_b to 0
    inc_manual = create_manual_incident(
        workspace_id=workspace_a.id,
        title="Manual Re-linked Incident",
        actor=alice,
        alert_ids=[alert_move.id],
    )
    inc_b.refresh_from_db()
    assert inc_b.alert_count == 0
    assert inc_manual.alert_count == 1

    # 4. Historical closed-alert cleanup must decrement affected Incident.alert_count to 0
    old_closed_at = timezone.now() - timedelta(days=30)
    Alert.objects.filter(pk=alert_move.pk).update(
        handling_status=AlertHandlingStatus.CLOSED,
        closed_at=old_closed_at,
    )
    res = cleanup_historical_data(closed_alert_days=7, workspace_id=workspace_a.id)
    assert res["closed_alerts_deleted"] >= 1
    inc_manual.refresh_from_db()
    assert inc_manual.alert_count == 0
