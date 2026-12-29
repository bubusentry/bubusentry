"""Regression tests for Code Review Round 2 Batch 2 (P1: R02, R03, R04, R05, R06)."""
from __future__ import annotations

from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.contrib.auth import get_user_model
from django.db import transaction
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.alerts.models import (
    Alert,
    RawEvent,
    RawEventStatus,
    RawEventSubItem,
    RawEventSubItemOutcome,
)
from apps.incidents.models import (
    EscalationExecutionStatus,
    Incident,
    IncidentEscalationExecution,
    IncidentStatus,
    RoutingRule,
    RoutingTargetType,
)
from apps.integrations.models import AdapterType, Integration
from apps.notifications.models import (
    NotificationChannel,
    NotificationChannelType,
    NotificationLog,
    NotificationLogStatus,
)
from apps.oncall.models import EscalationPolicy, EscalationStep, EscalationTargetType
from apps.pipeline.dedup import upsert_alert_from_event
from apps.pipeline.locks import (
    LockAcquisitionError,
    fingerprint_lock,
    get_lock_health_metrics,
    get_redis_client,
    reset_redis_lock_state,
)
from apps.pipeline.tasks import (
    execute_escalation_step,
    process_raw_event,
    recover_due_escalations,
    recover_stalled_raw_events,
)
from apps.workflows.models import EventWorkflow, WorkflowExecutionLog, WorkflowExecutionStatus
from apps.workspace.models import Workspace, WorkspaceMember, WorkspaceRole

User = get_user_model()


@pytest.fixture
def r2b2_env(db):
    admin = User.objects.create_user(username="r2b2_admin", password="Password123!", name="R2B2管理员")
    ws = Workspace.objects.create(name="R2B2 Space", slug="r2b2-space")
    WorkspaceMember.objects.create(workspace=ws, user=admin, role_code=WorkspaceRole.OWNER)
    integ = Integration.objects.create(workspace=ws, name="Prom-R2B2", adapter_type=AdapterType.PROMETHEUS)

    client = APIClient()
    client.force_authenticate(user=admin)
    client.credentials(HTTP_X_WORKSPACE_ID=str(ws.id))
    return {"admin": admin, "ws": ws, "integ": integ, "client": client}


@pytest.mark.django_db
class TestReviewR2Batch2:
    # -------------------------------------------------------------------------
    # R02: Atomic RawEvent lease & same-tx RawEventSubItem (zero double-count)
    # -------------------------------------------------------------------------
    def test_r02_active_lease_blocks_duplicate_claim_and_routing_crash_never_double_counts(self, r2b2_env):
        ws, integ = r2b2_env["ws"], r2b2_env["integ"]
        payload = {
            "alerts": [
                {
                    "status": "firing",
                    "labels": {"alertname": "DiskFull", "host": "node-1", "severity": "critical"},
                    "annotations": {"summary": "Disk 99% on node-1"},
                }
            ]
        }
        raw1 = RawEvent.objects.create(workspace=ws, integration=integ, payload=payload)

        # 1. Simulate another worker holding an active lease -> second worker must skip!
        RawEvent.objects.filter(pk=raw1.pk).update(
            process_status=RawEventStatus.PROCESSING,
            claimed_by="worker-A",
            lease_expires_at=timezone.now() + timedelta(seconds=120),
        )
        res_dup = process_raw_event.run(raw1.id)
        assert res_dup.get("skipped_already_claimed") is True
        assert Alert.objects.filter(workspace=ws).count() == 0

        # 2. Expire lease and inject LockAcquisitionError during routing AFTER alert upsert commits!
        RawEvent.objects.filter(pk=raw1.pk).update(lease_expires_at=timezone.now() - timedelta(seconds=5))
        with patch("apps.pipeline.tasks.route_and_group_alert", side_effect=LockAcquisitionError("route lock timeout")):
            res_fail = process_raw_event.run(raw1.id)

        assert res_fail["status"] == "lock_retry_exhausted"
        raw1.refresh_from_db()
        # R03: lock_retry_exhausted persists explicit FAILED state (NOT stuck PROCESSING!)
        assert raw1.process_status == RawEventStatus.FAILED
        assert "lock_retry_exhausted" in raw1.error_msg
        assert raw1.lease_expires_at is None
        assert raw1.processed_at is not None

        alert = Alert.objects.get(workspace=ws)
        assert alert.trigger_count == 1
        sub = RawEventSubItem.objects.get(raw_event=raw1, sub_index=0)
        assert sub.outcome == RawEventSubItemOutcome.INGESTED
        assert sub.ingested_at is not None and sub.routed_at is None

        # 3. Retry the SAME RawEvent -> skips upsert (trigger_count STAYS 1!) and completes routing!
        res_ok = process_raw_event.run(raw1.id)
        assert res_ok["status"] == RawEventStatus.DONE
        alert.refresh_from_db()
        sub.refresh_from_db()
        assert alert.trigger_count == 1
        assert sub.outcome == RawEventSubItemOutcome.ROUTED
        assert sub.routed_at is not None

        # 4. A DIFFERENT RawEvent with the same fingerprint STILL increments trigger_count normally (1 -> 2)!
        raw2 = RawEvent.objects.create(workspace=ws, integration=integ, payload=payload)
        res_ev2 = process_raw_event.run(raw2.id)
        assert res_ev2["status"] == RawEventStatus.DONE
        alert.refresh_from_db()
        assert alert.trigger_count == 2

    # -------------------------------------------------------------------------
    # R03: Stalled PENDING / expired-lease PROCESSING recovery & ops metrics
    # -------------------------------------------------------------------------
    def test_r03_stalled_raw_event_recovery_and_metrics_exposure(self, r2b2_env):
        ws, integ, client = r2b2_env["ws"], r2b2_env["integ"], r2b2_env["client"]
        payload = {
            "alerts": [
                {
                    "status": "firing",
                    "labels": {"alertname": "StalledEvt", "host": "h1", "severity": "warning"},
                    "annotations": {"summary": "Stalled"},
                }
            ]
        }
        old_ts = timezone.now() - timedelta(minutes=5)
        ev_pending = RawEvent.objects.create(workspace=ws, integration=integ, payload=payload)
        RawEvent.objects.filter(pk=ev_pending.pk).update(received_at=old_ts)

        ev_expired = RawEvent.objects.create(
            workspace=ws,
            integration=integ,
            payload=payload,
            process_status=RawEventStatus.PROCESSING,
            claimed_by="dead-worker",
            lease_expires_at=timezone.now() - timedelta(seconds=30),
        )
        ev_exhausted = RawEvent.objects.create(
            workspace=ws,
            integration=integ,
            payload=payload,
            process_status=RawEventStatus.PROCESSING,
            claimed_by="dead-worker",
            lease_expires_at=timezone.now() - timedelta(seconds=30),
            attempt_count=5,
        )

        # Metrics endpoint exposes processing_stalled and lock degraded counter
        m_resp = client.get("/metrics")
        assert m_resp.status_code == 200
        body = m_resp.content.decode("utf-8")
        assert 'bubusentry_raw_events_backlog{status="processing_stalled"} 2' in body
        assert "bubusentry_pipeline_lock_degraded_total" in body

        # Recovery scanner re-enqueues recoverable ones and marks exhausted one FAILED
        rec = recover_stalled_raw_events(pending_stale_seconds=60, max_recovery_attempts=5)
        assert rec["requeued"] == 2
        assert rec["exhausted"] == 1

        ev_pending.refresh_from_db()
        ev_expired.refresh_from_db()
        ev_exhausted.refresh_from_db()
        assert ev_pending.process_status == RawEventStatus.DONE
        assert ev_expired.process_status == RawEventStatus.DONE
        assert ev_exhausted.process_status == RawEventStatus.FAILED
        assert "max_recovery_attempts_exceeded" in ev_exhausted.error_msg

    # -------------------------------------------------------------------------
    # R04: Redis lock reconnects after transient failure, sets socket_timeout,
    #      and refuses silent local fallback in distributed mode
    # -------------------------------------------------------------------------
    def test_r04_redis_lock_reconnects_sets_read_timeout_and_blocks_silent_fallback(self):
        reset_redis_lock_state()
        call_kwargs: list[dict] = []
        attempt = {"n": 0}

        fake_lock = MagicMock()
        fake_lock.acquire.return_value = True

        def fake_from_url(url, **kwargs):
            attempt["n"] += 1
            call_kwargs.append(kwargs)
            cli = MagicMock()
            if attempt["n"] == 1:
                cli.ping.side_effect = TimeoutError("initial redis ping timeout")
            else:
                cli.ping.return_value = True
                cli.lock.return_value = fake_lock
            return cli

        with override_settings(
            REDIS_URL="redis://fake-redis:6379/0",
            BUBUSENTRY_REDIS_RETRY_BACKOFF_SECONDS=0.0,
            BUBUSENTRY_ALLOW_LOCAL_LOCK_FALLBACK=False,
        ), patch("redis.Redis.from_url", side_effect=fake_from_url):
            # 1st attempt fails -> raises LockAcquisitionError (NO silent fallback to local lock!)
            with pytest.raises(LockAcquisitionError):
                with fingerprint_lock(1, "fp-r04"):
                    pass
            metrics1 = get_lock_health_metrics()
            assert metrics1["degraded_total"] >= 1
            assert metrics1["redis_connected"] is False

            # 2nd attempt after Redis recovers -> reconnects & acquires distributed lock!
            entered = False
            with fingerprint_lock(1, "fp-r04"):
                entered = True
            assert entered is True
            assert attempt["n"] == 2
            assert call_kwargs[0].get("socket_connect_timeout") is not None
            assert call_kwargs[0].get("socket_timeout") is not None
            assert fake_lock.acquire.called and fake_lock.release.called
            metrics2 = get_lock_health_metrics()
            assert metrics2["redis_connected"] is True
            assert metrics2["reconnect_total"] == 1

        reset_redis_lock_state()

    # -------------------------------------------------------------------------
    # R05: Inline workflow mutations stay in-tx for final SSE snapshot;
    #      external side effects defer outside tx & outside 15s lock; rollback emits 0 calls
    # -------------------------------------------------------------------------
    def test_r05_workflow_inline_vs_post_commit_external_and_rollback_safety(
        self, r2b2_env, django_capture_on_commit_callbacks
    ):
        ws, integ = r2b2_env["ws"], r2b2_env["integ"]
        ch = NotificationChannel.objects.create(
            workspace=ws,
            name="R05 Hook",
            channel_type=NotificationChannelType.WEBHOOK,
            config={"url": "https://example.invalid/r05"},
            is_active=True,
        )
        EventWorkflow.objects.create(
            workspace=ws,
            name="Split Inline + External WF",
            trigger_event="alert.ingested",
            matchers=[],
            match_all=True,
            steps_json=[
                {"id": "s1", "type": "set_severity", "name": "Upgrade P0", "config": {"severity": "P0"}},
                {"id": "s2", "type": "send_notification", "name": "Notify", "config": {"channel_id": ch.id, "message": "hi"}},
            ],
            is_active=True,
        )

        # Track whether fingerprint_lock is currently held when external dispatch runs
        lock_state = {"held": False}
        from apps.pipeline import locks as locks_mod

        real_fp_lock = locks_mod.fingerprint_lock

        from contextlib import contextmanager

        @contextmanager
        def tracking_fp_lock(*args, **kwargs):
            with real_fp_lock(*args, **kwargs):
                lock_state["held"] = True
                try:
                    yield
                finally:
                    lock_state["held"] = False

        external_called_while_locked: list[bool] = []
        sse_events: list[dict] = []

        def fake_send(channel, ctx, **kwargs):
            external_called_while_locked.append(lock_state["held"])
            return NotificationLog.objects.create(
                workspace=ws,
                channel=channel,
                channel_type=channel.channel_type,
                status=NotificationLogStatus.SUCCESS,
            )

        norm = {
            "fingerprint": "fp-r05-1",
            "title": "Latency Spike",
            "description": "p99 > 2s",
            "severity": "P2",
            "status": "firing",
            "host": "app-1",
            "labels": {"service": "pay"},
        }

        # 1. Enclosing transaction rollback -> ZERO external notifications emitted!
        with patch("apps.pipeline.dedup.fingerprint_lock", side_effect=tracking_fp_lock), patch(
            "apps.notifications.dispatcher.dispatch_channel_notification", side_effect=fake_send
        ):
            try:
                with transaction.atomic():
                    upsert_alert_from_event(integ, None, norm)
                    raise RuntimeError("force rollback")
            except RuntimeError:
                pass
        assert external_called_while_locked == []
        assert not Alert.objects.filter(workspace=ws, fingerprint="fp-r05-1").exists()

        # 2. Normal commit -> SSE sees final mutated severity P0 AND external action runs AFTER lock release!
        with patch("apps.pipeline.dedup.fingerprint_lock", side_effect=tracking_fp_lock), patch(
            "apps.notifications.dispatcher.dispatch_channel_notification", side_effect=fake_send
        ), patch(
            "apps.pipeline.dedup.publish_alert_event",
            side_effect=lambda wid, et, payload: sse_events.append(payload),
        ):
            with django_capture_on_commit_callbacks(execute=True):
                alert, _ = upsert_alert_from_event(integ, None, norm)

        assert alert.severity == "P0"
        assert len(sse_events) == 1 and sse_events[0]["alert"]["severity"] == "P0"
        assert external_called_while_locked == [False], "External side effect must NOT run while fingerprint_lock is held!"
        wf_log = WorkflowExecutionLog.objects.filter(workspace=ws, target_id=alert.id).first()
        assert wf_log is not None and wf_log.status == WorkflowExecutionStatus.SUCCEEDED

    # -------------------------------------------------------------------------
    # R06: Escalation step atomic ledger: exception/failure does NOT lose L1 retry
    #      or kill L2 scheduling; partial retry skips already-succeeded channels
    # -------------------------------------------------------------------------
    def test_r06_escalation_exception_and_partial_retry_never_break_chain(self, r2b2_env):
        ws, admin = r2b2_env["ws"], r2b2_env["admin"]
        ch1 = NotificationChannel.objects.create(
            workspace=ws,
            name="Primary Hook",
            channel_type=NotificationChannelType.WEBHOOK,
            config={"url": "https://example.invalid/ch1"},
            is_active=True,
        )
        ch2 = NotificationChannel.objects.create(
            workspace=ws,
            name="Backup Hook",
            channel_type=NotificationChannelType.WEBHOOK,
            config={"url": "https://example.invalid/ch2"},
            is_active=True,
        )
        pol = EscalationPolicy.objects.create(workspace=ws, name="R06 Policy", is_active=True)
        EscalationStep.objects.create(
            policy=pol,
            step_order=1,
            delay_minutes=0,
            target_type=EscalationTargetType.USERS,
            target_user_ids=[admin.id],
            notify_channel_ids=[ch1.id, ch2.id],
        )
        EscalationStep.objects.create(
            policy=pol,
            step_order=2,
            delay_minutes=5,
            target_type=EscalationTargetType.USERS,
            target_user_ids=[admin.id],
            notify_channel_ids=[ch1.id],
        )
        inc = Incident.objects.create(
            workspace=ws,
            incident_no="INC-R06-001",
            title="Checkout Down",
            severity="P0",
            status=IncidentStatus.TRIGGERED,
            triggered_at=timezone.now(),
            escalation_policy=pol,
            escalation_epoch=1,
        )

        # 1. L1 throws exception on ALL channels -> L1 is FAILED (not marked executed), last_notified_at stays None,
        #    AND L2 is STILL scheduled!
        with patch.object(execute_escalation_step, "apply_async") as mock_async, patch(
            "apps.pipeline.tasks.settings.CELERY_TASK_ALWAYS_EAGER", False
        ), patch(
            "apps.pipeline.tasks.dispatch_channel_notification",
            side_effect=RuntimeError("IM network timeout"),
        ):
            r_fail = execute_escalation_step(inc.id, 1, 0, 1)

        assert r_fail["status"] == EscalationExecutionStatus.FAILED
        assert r_fail["sent_count"] == 0
        assert r_fail["failed_count"] == 2
        assert r_fail["next_enqueued"] is True
        mock_async.assert_called_once_with(args=[inc.id, 2, 0, 1], countdown=300)

        inc.refresh_from_db()
        assert inc.current_escalation_level == 0
        assert inc.last_notified_at is None

        # 2. Retry L1: ch1 succeeds, ch2 returns FAILED NotificationLog -> PARTIAL (sent=1, failed=1)
        called_on_retry1: list[int] = []

        def partial_dispatch(channel, **kwargs):
            called_on_retry1.append(channel.id)
            st = NotificationLogStatus.SUCCESS if channel.id == ch1.id else NotificationLogStatus.FAILED
            return NotificationLog.objects.create(
                workspace=ws,
                channel=channel,
                channel_type=channel.channel_type,
                status=st,
                response_body="ok" if st == NotificationLogStatus.SUCCESS else "HTTP 500",
            )

        with patch("apps.pipeline.tasks.dispatch_channel_notification", side_effect=partial_dispatch):
            r_part = execute_escalation_step(inc.id, 1, 0, 1)
        assert r_part["status"] == EscalationExecutionStatus.PARTIAL
        assert r_part["sent_count"] == 1
        assert r_part["failed_count"] == 1
        assert set(called_on_retry1) == {ch1.id, ch2.id}

        # 3. Second retry of L1 -> MUST ONLY call ch2 (ch1 already succeeded!) and finalize SUCCEEDED
        called_on_retry2: list[int] = []

        def ok_dispatch(channel, **kwargs):
            called_on_retry2.append(channel.id)
            return NotificationLog.objects.create(
                workspace=ws,
                channel=channel,
                channel_type=channel.channel_type,
                status=NotificationLogStatus.SUCCESS,
            )

        with patch("apps.pipeline.tasks.dispatch_channel_notification", side_effect=ok_dispatch):
            r_done = execute_escalation_step(inc.id, 1, 0, 1)
        assert r_done["status"] == EscalationExecutionStatus.SUCCEEDED
        assert r_done["sent_count"] == 2
        assert called_on_retry2 == [ch2.id]

        # 4. Duplicate L1 after SUCCEEDED -> returns already_executed without re-sending
        with patch("apps.pipeline.tasks.dispatch_channel_notification", side_effect=ok_dispatch):
            r_dup = execute_escalation_step(inc.id, 1, 0, 1)
        assert r_dup["status"] == "already_executed"

        # 5. DB-based recovery of due L2 when next_due_at has elapsed
        IncidentEscalationExecution.objects.filter(incident=inc, step_order=1).update(
            next_due_at=timezone.now() - timedelta(seconds=10),
            next_enqueued_at=None,
        )
        with patch.object(execute_escalation_step, "apply_async") as mock_rec_async:
            rec = recover_due_escalations()
        assert rec["next_enqueued"] == 1
        mock_rec_async.assert_called_once_with(args=[inc.id, 2, 0, 1], countdown=0)
