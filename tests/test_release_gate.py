"""
Release Gate Acceptance Suite (G1, G2, G3).

Implements the mandatory release-blocking verification contracts defined in
`docs/architecture-release-audit-2026-12-13.md`:
  - G1: Alert/Incident commit-to-outbound transactional outbox crash consistency
  - G2: OutboundDelivery atomic lease claim + lease_token fenced writeback
  - G3: StatusPage ambiguous receipt enters UNKNOWN on first crash + explicit stop on mark_failed
"""
from __future__ import annotations

import json
import threading
import time
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.db import close_old_connections, connection, transaction
from django.utils import timezone
from rest_framework.test import APIClient

from apps.alerts.models import Alert, RawEvent, RawEventStatus
from apps.common.metrics_store import get_runtime_counter, reset_runtime_counter
from apps.incidents.models import Incident
from apps.incidents.service import route_and_group_alert
from apps.integrations.models import Integration
from apps.openplatform.dispatcher import execute_outbound_delivery
from apps.openplatform.models import (
    OutboundConnector,
    OutboundDelivery,
    OutboundDeliveryStatus,
)
from apps.openplatform.tasks import recover_pending_outbound_deliveries
from apps.pipeline.dedup import upsert_alert_from_event
from apps.pipeline.tasks import process_raw_event
from apps.statuspage.models import (
    NoticeImpact,
    NoticeStatus,
    StatusNotice,
    StatusNoticeUpdate,
    StatusPage,
    StatusSubscriber,
    StatusSubscriberDelivery,
    SubscriberChannelType,
    SubscriberDeliveryStatus,
)
from apps.statuspage.services import (
    enqueue_status_subscriber_deliveries,
    execute_status_subscriber_deliveries,
)
from apps.statuspage.tasks import recover_pending_status_deliveries
from apps.workspace.models import Workspace, WorkspaceMember, WorkspaceRole
from core.system.models import Users


def _setup_gate_workspace(slug_suffix: str):
    user = Users.objects.create_user(
        username=f"gate_owner_{slug_suffix}",
        password="StrongPassword!123",
        name="Gate Owner",
    )
    ws = Workspace.objects.create(
        name=f"Gate WS {slug_suffix}",
        slug=f"gate-ws-{slug_suffix}",
    )
    WorkspaceMember.objects.create(workspace=ws, user=user, role_code=WorkspaceRole.OWNER)
    integ = Integration.objects.create(
        workspace=ws,
        name=f"Prom {slug_suffix}",
        adapter_type="prometheus",
        is_active=True,
    )
    return user, ws, integ


# ---------------------------------------------------------------------------
# G1: Transactional Outbox for Alert & Incident Outbound Deliveries
# ---------------------------------------------------------------------------
@pytest.mark.django_db(transaction=True)
def test_g1_committed_alert_has_outbound_delivery_across_crashes():
    _, ws, integ = _setup_gate_workspace("g1")
    reset_runtime_counter("outbound_enqueue_failed_total")
    conn = OutboundConnector.objects.create(
        workspace=ws,
        name="G1 Outbound",
        plugin_type="generic_webhook",
        config={"url": "https://g1-sink.example.invalid/events"},
        subscribed_events=["alert.created", "incident.created"],
        is_active=True,
    )

    def _raw_alert_payload(fp: str) -> dict:
        return {
            "alerts": [
                {
                    "status": "firing",
                    "labels": {"alertname": f"GateAlert-{fp}", "severity": "critical", "instance": fp},
                    "annotations": {"summary": f"Summary {fp}"},
                }
            ]
        }

    # (a) Normal control: alert commit + outbox staged + delivered once
    http_calls: list[dict] = []

    def _fake_http(method, url, json=None, data=None, headers=None, timeout=None):
        http_calls.append({"url": url, "headers": dict(headers or {}), "body": json or data})
        return MagicMock(status_code=200, text="ok")

    raw_ctrl = RawEvent.objects.create(
        workspace=ws,
        integration=integ,
        payload=_raw_alert_payload("ctrl-1"),
        process_status=RawEventStatus.PENDING,
    )
    with patch("apps.openplatform.dispatcher.requests.request", side_effect=_fake_http):
        process_raw_event(raw_ctrl.id)
    assert Alert.objects.filter(workspace=ws).count() == 1
    assert OutboundDelivery.objects.filter(connector=conn, event_type="alert.created").count() == 1
    assert len(http_calls) == 1

    # (b) Crash right after DB commit (at post-commit wakeup `_schedule_delivery`):
    #     Alert is committed AND OutboundDelivery(PENDING) is ALREADY durably staged!
    #     Beat recovery scanner `recover_pending_outbound_deliveries` delivers it once.
    raw_post_crash = RawEvent.objects.create(
        workspace=ws,
        integration=integ,
        payload=_raw_alert_payload("post-commit-crash"),
        process_status=RawEventStatus.PENDING,
    )
    with (
        patch("apps.openplatform.tasks.deliver_outbound_event_task.delay", side_effect=RuntimeError("broker down")),
        patch("django.conf.settings.CELERY_TASK_ALWAYS_EAGER", False),
    ):
        process_raw_event(raw_post_crash.id)

    assert Alert.objects.filter(workspace=ws).count() == 2
    pending_deliveries = list(
        OutboundDelivery.objects.filter(
            connector=conn,
            event_type="alert.created",
            status=OutboundDeliveryStatus.PENDING,
        )
    )
    assert len(pending_deliveries) == 1
    assert get_runtime_counter("outbound_enqueue_failed_total") >= 1

    # Age the pending row past stale_seconds and let recovery scanner dispatch it
    OutboundDelivery.objects.filter(pk=pending_deliveries[0].pk).update(
        created_at=timezone.now() - timedelta(seconds=60)
    )
    with (
        patch("apps.openplatform.dispatcher.requests.request", side_effect=_fake_http),
        patch(
            "apps.openplatform.tasks.deliver_outbound_event_task.delay",
            side_effect=lambda did: execute_outbound_delivery(did),
        ),
    ):
        stats = recover_pending_outbound_deliveries(stale_seconds=5)
    assert stats["enqueued"] == 1
    pending_deliveries[0].refresh_from_db()
    assert pending_deliveries[0].status == OutboundDeliveryStatus.SUCCESS
    assert len(http_calls) == 2

    # (c) Crash INSIDE the DB transaction during outbox staging:
    #     Entire transaction rolls back cleanly -> 0 extra Alerts, 0 extra OutboundDeliveries!
    #     Re-running produces exactly 1 Alert + 1 OutboundDelivery.
    alert_count_before = Alert.objects.filter(workspace=ws).count()
    delivery_count_before = OutboundDelivery.objects.filter(connector=conn).count()

    with patch("apps.openplatform.dispatcher.stage_outbound_deliveries", side_effect=SystemExit("mid-tx-crash")):
        with pytest.raises(SystemExit, match="mid-tx-crash"):
            upsert_alert_from_event(
                integ,
                None,
                {
                    "title": "Mid Tx Crash Alert",
                    "description": "crash test",
                    "severity": "P1",
                    "status": "firing",
                    "labels": {"alertname": "MidTxCrash", "instance": "n1"},
                    "annotations": {},
                    "starts_at": timezone.now(),
                    "fingerprint": "fp-g1-mid-tx-crash",
                },
            )

    assert Alert.objects.filter(workspace=ws).count() == alert_count_before
    assert OutboundDelivery.objects.filter(connector=conn).count() == delivery_count_before

    # Replay after crash succeeds atomically with 1 Alert + 1 OutboundDelivery
    with patch("apps.openplatform.dispatcher.requests.request", side_effect=_fake_http):
        alert_ok, action_ok = upsert_alert_from_event(
            integ,
            None,
            {
                "title": "Mid Tx Crash Alert",
                "description": "crash test",
                "severity": "P1",
                "status": "firing",
                "labels": {"alertname": "MidTxCrash", "instance": "n1"},
                "annotations": {},
                "starts_at": timezone.now(),
                "fingerprint": "fp-g1-mid-tx-crash",
            },
        )
    assert action_ok == "alert.created"
    assert Alert.objects.filter(workspace=ws).count() == alert_count_before + 1
    assert OutboundDelivery.objects.filter(connector=conn, resource_id=alert_ok.id).count() == 1

    # Also verify Incident routing stages OutboundDelivery inside the incident transaction
    from apps.incidents.models import RoutingRule

    RoutingRule.objects.create(
        workspace=ws,
        name="G1 Default Route",
        priority=10,
        is_default=True,
        is_active=True,
    )
    with (
        patch("apps.openplatform.tasks.deliver_outbound_event_task.delay", side_effect=RuntimeError("broker down")),
        patch("django.conf.settings.CELERY_TASK_ALWAYS_EAGER", False),
        patch("apps.pipeline.tasks.dispatch_incident_initial.apply_async"),
    ):
        inc, inc_created = route_and_group_alert(alert_ok)
    assert inc_created is True
    assert OutboundDelivery.objects.filter(
        connector=conn,
        event_type="incident.created",
        resource_id=inc.id,
        status=OutboundDeliveryStatus.PENDING,
    ).exists()


# ---------------------------------------------------------------------------
# G2: OutboundDelivery Atomic Lease Claim + Lease-Token Fenced Writeback
# ---------------------------------------------------------------------------
@pytest.mark.django_db(transaction=True)
def test_g2_concurrent_outbound_delivery_single_http_call_and_stale_token_noop():
    _, ws, _ = _setup_gate_workspace("g2")
    conn = OutboundConnector.objects.create(
        workspace=ws,
        name="G2 Outbound",
        plugin_type="generic_webhook",
        config={"url": "https://g2-sink.example.invalid/events"},
        subscribed_events=["incident.created"],
        is_active=True,
    )
    delivery = OutboundDelivery.objects.create(
        workspace=ws,
        connector=conn,
        event_id="evt-g2-concurrent-1",
        event_type="incident.created",
        resource_type="incident",
        resource_id=101,
        context_snapshot={"workspace": {"id": ws.id}, "incident": {"id": 101, "title": "G2"}},
        status=OutboundDeliveryStatus.PENDING,
    )

    # Part 1: Deterministic lease-fencing verification (runs on ALL DBs: SQLite + PG):
    # Worker A claims the delivery; while Worker A is slow inside HTTP, its lease expires and
    # Worker B reclaims the row with a new lease_token and finishes with SUCCESS.
    # When Worker A later fails/returns with its STALE lease_token, its writeback MUST be a no-op!
    worker_a_entered = threading.Event()
    allow_worker_a_finish = threading.Event()
    http_calls: list[str] = []

    def _sequenced_http(method, url, **kwargs):
        call_idx = len(http_calls) + 1
        http_calls.append(f"call-{call_idx}")
        if call_idx == 1:
            worker_a_entered.set()
            assert allow_worker_a_finish.wait(timeout=5.0)
            raise RuntimeError("worker A timed out after losing lease")
        return MagicMock(status_code=200, text='{"status": "succeeded", "worker": "B"}')

    def _run_worker_a():
        close_old_connections()
        try:
            execute_outbound_delivery(delivery.id)
        finally:
            close_old_connections()

    with patch("apps.openplatform.dispatcher.requests.request", side_effect=_sequenced_http):
        t_a = threading.Thread(target=_run_worker_a)
        t_a.start()
        assert worker_a_entered.wait(timeout=5.0)

        # Verify delivery is currently SENDING with a non-empty lease_token
        delivery.refresh_from_db()
        assert delivery.status == OutboundDeliveryStatus.SENDING
        worker_a_token = delivery.lease_token
        assert worker_a_token

        # While lease is STILL ACTIVE, a concurrent Worker C cannot claim it (0 extra HTTP calls!)
        res_c = execute_outbound_delivery(delivery.id)
        assert len(http_calls) == 1
        assert res_c is not None and res_c.lease_token == worker_a_token

        # Expire Worker A's lease -> Worker B claims with a fresh token and succeeds
        OutboundDelivery.objects.filter(pk=delivery.pk).update(
            lease_expires_at=timezone.now() - timedelta(seconds=10)
        )
        res_b = execute_outbound_delivery(delivery.id)
        assert res_b is not None
        assert res_b.status == OutboundDeliveryStatus.SUCCESS
        assert res_b.lease_token == ""
        assert len(http_calls) == 2

        # Release Worker A -> its stale-token failure writeback MUST NOT overwrite SUCCESS!
        allow_worker_a_finish.set()
        t_a.join(timeout=5.0)

    delivery.refresh_from_db()
    assert delivery.status == OutboundDeliveryStatus.SUCCESS
    assert delivery.http_status == 200
    assert delivery.error_msg == ""

    # Part 2: True parallel two-thread race on a fresh PENDING row (single HTTP call on PostgreSQL / MySQL)
    if connection.vendor != "sqlite":
        d2 = OutboundDelivery.objects.create(
            workspace=ws,
            connector=conn,
            event_id="evt-g2-parallel-race",
            event_type="incident.created",
            resource_type="incident",
            resource_id=102,
            context_snapshot={"workspace": {"id": ws.id}, "incident": {"id": 102, "title": "G2 Race"}},
            status=OutboundDeliveryStatus.PENDING,
        )
        barrier = threading.Barrier(2)
        race_calls = []

        def _race_http(method, url, **kwargs):
            race_calls.append(url)
            time.sleep(0.05)
            return MagicMock(status_code=200, text="ok")

        def _racer():
            close_old_connections()
            try:
                barrier.wait(timeout=5.0)
                execute_outbound_delivery(d2.id)
            finally:
                close_old_connections()

        with patch("apps.openplatform.dispatcher.requests.request", side_effect=_race_http):
            t1 = threading.Thread(target=_racer)
            t2 = threading.Thread(target=_racer)
            t1.start()
            t2.start()
            t1.join(timeout=10.0)
            t2.join(timeout=10.0)

        assert len(race_calls) == 1
        d2.refresh_from_db()
        assert d2.status == OutboundDeliveryStatus.SUCCESS


# ---------------------------------------------------------------------------
# G3: StatusPage Ambiguous Delivery Contract & Manual Stop on mark_failed
# ---------------------------------------------------------------------------
@pytest.mark.django_db(transaction=True)
def test_g3_statuspage_first_crash_ambiguous_receipt_enters_unknown_and_mark_failed_stops_auto_retry():
    owner, ws, _ = _setup_gate_workspace("g3")
    page = StatusPage.objects.create(
        workspace=ws,
        name="G3 Status Page",
        slug="g3-status-page",
        title="G3 Service Status",
    )
    sub = StatusSubscriber.objects.create(
        workspace=ws,
        status_page=page,
        channel_type=SubscriberChannelType.WEBHOOK,
        target="https://g3-sub.example.invalid/hook",
        is_active=True,
    )
    notice = StatusNotice.objects.create(
        workspace=ws,
        status_page=page,
        title="G3 Payment Latency",
        status=NoticeStatus.INVESTIGATING,
        impact=NoticeImpact.MAJOR,
        is_published=True,
        publish_version=0,
    )
    StatusNoticeUpdate.objects.create(
        notice=notice,
        status=NoticeStatus.INVESTIGATING,
        message="Investigating elevated latency",
        is_public=True,
    )

    with patch("apps.statuspage.services.schedule_status_delivery_task", return_value=(True, "")):
        enqueue_status_subscriber_deliveries(page, notice, "Investigating elevated latency")

    delivery = StatusSubscriberDelivery.objects.get(notice=notice, subscriber=sub, publish_version=1)
    received_headers: list[dict] = []
    received_bodies: list[dict] = []

    def _sink_accepted_then_worker_crashed(url, data=None, headers=None, timeout=None):
        received_headers.append(dict(headers or {}))
        received_bodies.append(json.loads(data.decode("utf-8")))
        # Simulate worker hard crash (OOM/SIGKILL) AFTER remote receiver already accepted HTTP POST!
        raise SystemExit("worker killed after remote accepted")

    with patch("apps.statuspage.services.requests.post", side_effect=_sink_accepted_then_worker_crashed):
        with pytest.raises(SystemExit, match="worker killed"):
            execute_status_subscriber_deliveries(notice.id, 1)

    assert len(received_headers) == 1
    expected_delivery_id = f"notice-{notice.id}-v1-sub-{sub.id}"
    assert received_headers[0]["X-BubuSentry-Delivery-ID"] == expected_delivery_id
    assert received_bodies[0]["delivery_id"] == expected_delivery_id

    delivery.refresh_from_db()
    assert delivery.status == SubscriberDeliveryStatus.SENDING
    assert delivery.attempt_count == 1  # First attempt only!

    # Expire lease and run Beat recovery scanner -> MUST enter UNKNOWN on FIRST crash (never blind re-send!)
    StatusSubscriberDelivery.objects.filter(pk=delivery.pk).update(
        lease_expires_at=timezone.now() - timedelta(seconds=10)
    )
    with patch("apps.statuspage.tasks.deliver_status_notice_subscribers_task.delay") as mock_delay:
        rec_stats = recover_pending_status_deliveries(stale_seconds=5)
    assert rec_stats["marked_unknown"] == 1
    assert rec_stats["enqueued"] == 0
    assert mock_delay.call_count == 0

    delivery.refresh_from_db()
    assert delivery.status == SubscriberDeliveryStatus.UNKNOWN
    assert len(received_headers) == 1

    # Running executor directly while UNKNOWN also sends 0 requests
    with patch("apps.statuspage.services.requests.post", side_effect=_sink_accepted_then_worker_crashed):
        res_after = execute_status_subscriber_deliveries(notice.id, 1)
    assert res_after["sent"] == 0
    assert len(received_headers) == 1

    # Operator resolves UNKNOWN -> mark_failed sets auto_retry_disabled=True so Beat NEVER auto-retries it!
    client = APIClient()
    client.force_authenticate(user=owner)
    client.credentials(HTTP_X_WORKSPACE_ID=str(ws.id))

    resp = client.post(
        f"/api/v1/status-pages/notices/{notice.id}/resolve-delivery/",
        {
            "delivery_id": delivery.id,
            "action": "mark_failed",
            "reason": "确认对方未收到，但本版本已过期无需重投",
            "expected_revision": delivery.revision,
        },
        format="json",
    )
    assert resp.status_code == 200
    delivery.refresh_from_db()
    assert delivery.status == SubscriberDeliveryStatus.FAILED
    assert delivery.auto_retry_disabled is True

    StatusSubscriberDelivery.objects.filter(pk=delivery.pk).update(
        created_at=timezone.now() - timedelta(seconds=120)
    )
    with patch("apps.statuspage.tasks.deliver_status_notice_subscribers_task.delay") as mock_delay2:
        rec_after_stop = recover_pending_status_deliveries(stale_seconds=5)
    assert rec_after_stop["enqueued"] == 0
    assert mock_delay2.call_count == 0

    # Contrast: explicit HTTP 500 rejection (known non-delivery, auto_retry_disabled=False) CAN retry cleanly!
    with patch("apps.statuspage.services.schedule_status_delivery_task", return_value=(True, "")):
        enqueue_status_subscriber_deliveries(page, notice, "Update v2")
    d2 = StatusSubscriberDelivery.objects.get(notice=notice, subscriber=sub, publish_version=2)

    with patch("apps.statuspage.services.requests.post", return_value=MagicMock(status_code=503, text="unavailable")):
        res_503 = execute_status_subscriber_deliveries(notice.id, 2)
    assert res_503["failed"] == 1
    d2.refresh_from_db()
    assert d2.status == SubscriberDeliveryStatus.FAILED
    assert d2.auto_retry_disabled is False

    StatusSubscriberDelivery.objects.filter(pk=d2.pk).update(
        created_at=timezone.now() - timedelta(seconds=60)
    )
    with patch("apps.statuspage.tasks.deliver_status_notice_subscribers_task.delay") as mock_delay3:
        rec_retryable = recover_pending_status_deliveries(stale_seconds=5)
    assert rec_retryable["enqueued"] == 1
    mock_delay3.assert_called_once_with(notice.id, 2)


# ---------------------------------------------------------------------------
# G2 Extended: Single-Table Outer UPDATE SQL Guard + PostgreSQL Lock-Wait Probe
# ---------------------------------------------------------------------------
@pytest.mark.django_db(transaction=True)
def test_g2_single_table_outer_update_sql_and_pg_lock_wait_race():
    from concurrent.futures import ThreadPoolExecutor

    from django.db import connections
    from django.test.utils import CaptureQueriesContext

    _, ws, _ = _setup_gate_workspace("g2-sql")
    conn = OutboundConnector.objects.create(
        workspace=ws,
        name="G2 SQL Conn",
        plugin_type="generic_webhook",
        config={"url": "https://g2-sql.example.invalid/hook"},
        subscribed_events=["incident.created"],
        is_active=True,
    )
    d_out = OutboundDelivery.objects.create(
        workspace=ws,
        connector=conn,
        event_id="evt-g2-sql-check",
        event_type="incident.created",
        context_snapshot={},
        status=OutboundDeliveryStatus.PENDING,
    )
    page = StatusPage.objects.create(workspace=ws, name="G2 SQL Page", slug="g2-sql-page", title="G2 SQL")
    notice = StatusNotice.objects.create(
        workspace=ws, status_page=page, title="G2 SQL Notice", is_published=True, publish_version=1
    )
    sub = StatusSubscriber.objects.create(
        workspace=ws,
        status_page=page,
        channel_type=SubscriberChannelType.WEBHOOK,
        target="https://g2-sql-sub.example.invalid/hook",
        is_active=True,
    )
    d_sub = StatusSubscriberDelivery.objects.create(
        workspace=ws,
        status_page=page,
        subscriber=sub,
        notice=notice,
        publish_version=1,
        status=SubscriberDeliveryStatus.PENDING,
    )

    # 1. Verify BOTH claim UPDATEs compile as single-table outer UPDATEs (ZERO `IN (SELECT` JOIN subquery!)
    with CaptureQueriesContext(connection) as ctx_out:
        with patch("apps.openplatform.dispatcher.requests.request", return_value=MagicMock(status_code=200, text="ok")):
            execute_outbound_delivery(d_out.id)
    out_updates = [
        q["sql"]
        for q in ctx_out.captured_queries
        if q["sql"].lstrip().upper().startswith("UPDATE") and "outbound_deliveries" in q["sql"]
    ]
    assert out_updates, "Expected outbound claim UPDATE query"
    claim_out_sql = out_updates[0].upper()
    assert "IN (SELECT" not in claim_out_sql, f"G2 regression: JOIN subquery in UPDATE: {out_updates[0]}"
    assert "EXISTS" in claim_out_sql and "STATUS" in claim_out_sql

    with CaptureQueriesContext(connection) as ctx_sub:
        with patch("apps.statuspage.services.requests.post", return_value=MagicMock(status_code=200, text="ok")):
            execute_status_subscriber_deliveries(notice.id, 1)
    sub_updates = [
        q["sql"]
        for q in ctx_sub.captured_queries
        if q["sql"].lstrip().upper().startswith("UPDATE") and "status_subscriber_deliveries" in q["sql"]
    ]
    assert sub_updates, "Expected status subscriber claim UPDATE query"
    claim_sub_sql = sub_updates[0].upper()
    assert "IN (SELECT" not in claim_sub_sql, f"G2 regression: JOIN subquery in UPDATE: {sub_updates[0]}"
    assert "EXISTS" in claim_sub_sql and "STATUS" in claim_sub_sql

    # 2. On PostgreSQL, execute the exact lock-wait concurrent UPDATE race probe for BOTH outbound & statuspage
    if connection.vendor == "postgresql":
        for kind in ("outbound", "sub"):
            if kind == "outbound":
                row = OutboundDelivery.objects.create(
                    workspace=ws,
                    connector=conn,
                    event_id="evt-g2-pg-lock-race",
                    event_type="incident.created",
                    context_snapshot={},
                    status=OutboundDeliveryStatus.PENDING,
                )
                http_path = "apps.openplatform.dispatcher.requests.request"

                def _worker(r=row):
                    try:
                        execute_outbound_delivery(r.id)
                    finally:
                        connections.close_all()
            else:
                n2 = StatusNotice.objects.create(
                    workspace=ws, status_page=page, title="PG Race", is_published=True, publish_version=1
                )
                row = StatusSubscriberDelivery.objects.create(
                    workspace=ws,
                    status_page=page,
                    subscriber=sub,
                    notice=n2,
                    publish_version=1,
                    status=SubscriberDeliveryStatus.PENDING,
                )
                http_path = "apps.statuspage.services.requests.post"

                def _worker(r=row):
                    try:
                        execute_status_subscriber_deliveries(r.notice_id, 1)
                    finally:
                        connections.close_all()

            with patch(http_path, return_value=MagicMock(status_code=200, text="ok")) as mock_http, ThreadPoolExecutor(2) as pool:
                with transaction.atomic():
                    type(row).objects.select_for_update().get(pk=row.pk)
                    jobs = [pool.submit(_worker) for _ in range(2)]
                    with connection.cursor() as cur:
                        blocked = []
                        for _ in range(100):
                            cur.execute("select pg_stat_clear_snapshot()")
                            cur.execute(
                                "select query from pg_stat_activity "
                                "where datname=current_database() and wait_event_type='Lock' and query like 'UPDATE %'"
                            )
                            blocked = cur.fetchall()
                            if len(blocked) == 2:
                                break
                            time.sleep(0.04)
                        assert len(blocked) == 2
                for j in jobs:
                    j.result()
                row.refresh_from_db()
                assert mock_http.call_count == 1
                assert row.attempt_count == 1
                assert row.status == "success"


# ---------------------------------------------------------------------------
# G1-A: Atomic Outbox Across Alert Handle, Batch Handle/Close & Incident Comments
# ---------------------------------------------------------------------------
@pytest.mark.django_db(transaction=True)
def test_g1a_alert_actions_and_incident_comments_atomic_outbox_and_non_dup_integrity_error():
    from django.db import IntegrityError

    from apps.alerts.models import AlertActionLog, AlertHandlingStatus
    from apps.incidents.models import IncidentTimeline
    from apps.incidents.service import add_incident_comment

    owner, ws, _ = _setup_gate_workspace("g1a")
    conn = OutboundConnector.objects.create(
        workspace=ws,
        name="G1A Outbound",
        plugin_type="generic_webhook",
        config={"url": "https://g1a.example.invalid/events"},
        subscribed_events=["alert.handled", "alert.closed", "incident.commented"],
        is_active=True,
    )
    client = APIClient()
    client.force_authenticate(user=owner)
    client.credentials(HTTP_X_WORKSPACE_ID=str(ws.id))

    a1 = Alert.objects.create(
        workspace=ws,
        title="G1A Alert 1",
        fingerprint="g1a-fp-1",
        first_fired_at=timezone.now(),
        last_fired_at=timezone.now(),
    )
    a2 = Alert.objects.create(
        workspace=ws,
        title="G1A Alert 2",
        fingerprint="g1a-fp-2",
        first_fired_at=timezone.now(),
        last_fired_at=timezone.now(),
    )

    # 1. Single /handle/ with non-duplicate IntegrityError MUST roll back alert status and NOT return 200!
    with patch("apps.openplatform.dispatcher.OutboundDelivery.objects.create", side_effect=IntegrityError("not a duplicate")):
        r_single = client.post(
            f"/api/v1/alerts/{a1.pk}/handle/",
            {"action": "process", "comment": "taking ownership"},
            format="json",
        )
    assert r_single.status_code == 503
    a1.refresh_from_db()
    assert a1.handling_status == AlertHandlingStatus.UNHANDLED
    assert AlertActionLog.objects.filter(alert=a1).count() == 0
    assert OutboundDelivery.objects.filter(connector=conn, event_type="alert.handled").count() == 0

    # 2. Batch /batch-handle/ with non-duplicate IntegrityError MUST roll back ALL alerts!
    with patch("apps.openplatform.dispatcher.OutboundDelivery.objects.create", side_effect=IntegrityError("batch fail")):
        r_batch = client.post(
            "/api/v1/alerts/batch-handle/",
            {"alert_ids": [a1.pk, a2.pk], "action": "process", "comment": "batch own"},
            format="json",
        )
    assert r_batch.status_code == 503
    a1.refresh_from_db()
    a2.refresh_from_db()
    assert a1.handling_status == AlertHandlingStatus.UNHANDLED
    assert a2.handling_status == AlertHandlingStatus.UNHANDLED
    assert OutboundDelivery.objects.filter(connector=conn).count() == 0

    # 3. Normal single /handle/ with broker down commits alert + PENDING outbox -> Beat recovers once
    with (
        patch("apps.openplatform.tasks.deliver_outbound_event_task.delay", side_effect=RuntimeError("broker down")),
        patch("django.conf.settings.CELERY_TASK_ALWAYS_EAGER", False),
    ):
        r_ok = client.post(
            f"/api/v1/alerts/{a1.pk}/handle/",
            {"action": "process", "comment": "taking ownership"},
            format="json",
        )
    assert r_ok.status_code == 200
    a1.refresh_from_db()
    assert a1.handling_status == AlertHandlingStatus.PROCESSING
    assert OutboundDelivery.objects.filter(
        connector=conn, event_type="alert.handled", status=OutboundDeliveryStatus.PENDING
    ).count() == 1

    # 4. Incident comment: crash during _emit_incident_outbound MUST roll back IncidentTimeline!
    inc = Incident.objects.create(
        workspace=ws,
        title="G1A Incident",
        severity="P1",
        incident_no="INC-G1A-01",
        triggered_at=timezone.now(),
    )
    with patch("apps.incidents.service._emit_incident_outbound", side_effect=SystemExit("crash after timeline")):
        with pytest.raises(SystemExit, match="crash after timeline"):
            add_incident_comment(inc, owner, "should rollback")
    assert IncidentTimeline.objects.filter(incident=inc).count() == 0
    assert OutboundDelivery.objects.filter(connector=conn, event_type="incident.commented").count() == 0

    # Non-duplicate IntegrityError during comment outbox staging also rolls back timeline cleanly
    with patch("apps.openplatform.dispatcher.OutboundDelivery.objects.create", side_effect=IntegrityError("bad insert")):
        with pytest.raises(IntegrityError, match="bad insert"):
            add_incident_comment(inc, owner, "should rollback on integrity error")
    assert IncidentTimeline.objects.filter(incident=inc).count() == 0

    # Normal comment commits 1 timeline + 1 PENDING outbound delivery atomically
    with (
        patch("apps.openplatform.tasks.deliver_outbound_event_task.delay", side_effect=RuntimeError("broker down")),
        patch("django.conf.settings.CELERY_TASK_ALWAYS_EAGER", False),
    ):
        entry = add_incident_comment(inc, owner, "valid comment")
    assert entry.pk is not None
    assert IncidentTimeline.objects.filter(incident=inc).count() == 1
    assert OutboundDelivery.objects.filter(
        connector=conn, event_type="incident.commented", status=OutboundDeliveryStatus.PENDING
    ).count() == 1


# ---------------------------------------------------------------------------
# G3-A: StatusPage ReadTimeout / Post-Send Disconnect Enters UNKNOWN (HTTP + Email)
# ---------------------------------------------------------------------------
@pytest.mark.django_db(transaction=True)
def test_g3a_statuspage_read_timeout_and_smtp_disconnect_enter_unknown_without_auto_resend():
    import smtplib

    import requests as req_lib

    _, ws, _ = _setup_gate_workspace("g3a")
    from apps.notifications.models import NotificationChannel, NotificationChannelType

    smtp_ch = NotificationChannel.objects.create(
        workspace=ws,
        name="G3A SMTP",
        channel_type=NotificationChannelType.EMAIL,
        config={"smtp_host": "smtp.g3a.invalid", "smtp_port": 465, "from_addr": "status@g3a.invalid"},
        is_active=True,
    )
    page = StatusPage.objects.create(
        workspace=ws, name="G3A Page", slug="g3a-page", title="G3A", email_channel=smtp_ch
    )
    notice = StatusNotice.objects.create(
        workspace=ws, status_page=page, title="G3A Outage", is_published=True, publish_version=1
    )
    sub_http = StatusSubscriber.objects.create(
        workspace=ws,
        status_page=page,
        channel_type=SubscriberChannelType.WEBHOOK,
        target="https://g3a-http.example.invalid/hook",
        is_active=True,
    )
    sub_email = StatusSubscriber.objects.create(
        workspace=ws,
        status_page=page,
        channel_type=SubscriberChannelType.EMAIL,
        target="ops-g3a@example.invalid",
        is_active=True,
    )
    d_http = StatusSubscriberDelivery.objects.create(
        workspace=ws,
        status_page=page,
        subscriber=sub_http,
        notice=notice,
        publish_version=1,
        status=SubscriberDeliveryStatus.PENDING,
    )
    d_email = StatusSubscriberDelivery.objects.create(
        workspace=ws,
        status_page=page,
        subscriber=sub_email,
        notice=notice,
        publish_version=1,
        status=SubscriberDeliveryStatus.PENDING,
    )

    # 1. HTTP ReadTimeout -> UNKNOWN immediately; Beat recovery MUST NOT resend (call_count == 1)
    with patch(
        "apps.statuspage.services.requests.post",
        side_effect=[req_lib.ReadTimeout("response lost"), MagicMock(status_code=200)],
    ) as mock_http:
        res_http = execute_status_subscriber_deliveries(notice.id, 1, delivery_id=d_http.id)
        assert res_http["unknown"] == 1
        d_http.refresh_from_db()
        assert d_http.status == SubscriberDeliveryStatus.UNKNOWN

        with patch(
            "apps.statuspage.tasks.deliver_status_notice_subscribers_task.delay",
            side_effect=lambda nid, ver: execute_status_subscriber_deliveries(nid, ver, delivery_id=d_http.id),
        ):
            rec = recover_pending_status_deliveries(stale_seconds=0)
        assert rec["enqueued"] == 0
        assert mock_http.call_count == 1

    # 2. Email SMTPServerDisconnected -> UNKNOWN immediately; Beat recovery MUST NOT resend
    with patch(
        "apps.notifications.notifiers.providers.send_smtp_message",
        side_effect=[smtplib.SMTPServerDisconnected("connection lost after DATA"), {}],
    ) as mock_mail:
        res_mail = execute_status_subscriber_deliveries(notice.id, 1, delivery_id=d_email.id)
        assert res_mail["unknown"] == 1
        d_email.refresh_from_db()
        assert d_email.status == SubscriberDeliveryStatus.UNKNOWN

        with patch("apps.statuspage.tasks.deliver_status_notice_subscribers_task.delay") as mock_delay:
            rec_mail = recover_pending_status_deliveries(stale_seconds=0)
        assert rec_mail["enqueued"] == 0
        assert mock_delay.call_count == 0
        assert mock_mail.call_count == 1

    # 3. Contrast: HTTP ConnectTimeout & Email SMTPRecipientsRefused -> EXPLICIT_REJECT -> FAILED (retriable!)
    d_http_conn = StatusSubscriberDelivery.objects.create(
        workspace=ws,
        status_page=page,
        subscriber=sub_http,
        notice=notice,
        publish_version=2,
        status=SubscriberDeliveryStatus.PENDING,
    )
    d_email_ref = StatusSubscriberDelivery.objects.create(
        workspace=ws,
        status_page=page,
        subscriber=sub_email,
        notice=notice,
        publish_version=2,
        status=SubscriberDeliveryStatus.PENDING,
    )
    with patch("apps.statuspage.services.requests.post", side_effect=req_lib.ConnectTimeout("connect timed out")):
        execute_status_subscriber_deliveries(notice.id, 2, delivery_id=d_http_conn.id)
    d_http_conn.refresh_from_db()
    assert d_http_conn.status == SubscriberDeliveryStatus.FAILED

    with patch("apps.notifications.notifiers.providers.send_smtp_message", side_effect=smtplib.SMTPRecipientsRefused({"ops-g3a@example.invalid": (550, b"rejected")})):
        execute_status_subscriber_deliveries(notice.id, 2, delivery_id=d_email_ref.id)
    d_email_ref.refresh_from_db()
    assert d_email_ref.status == SubscriberDeliveryStatus.FAILED


# ---------------------------------------------------------------------------
# S1: Plugin-Declared Header Secret Protection Round-Trip (`custom_headers`)
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_s1_outbound_custom_headers_encrypted_masked_preserved_and_clearable():
    from apps.common.secrets import ENC_PREFIX
    from apps.openplatform.crypto import (
        decrypt_connector_config,
        encrypt_connector_config,
        mask_connector_config,
    )

    # 1. Direct contract check matching Astra's `test_header_contract`
    fixture = {"custom_headers": {"Authorization": "synthetic-marker", "X-Env": "prod"}}
    stored = encrypt_connector_config(fixture)
    public = mask_connector_config(stored)
    assert stored["custom_headers"]["Authorization"].startswith(ENC_PREFIX)
    assert stored["custom_headers"]["Authorization"] != "synthetic-marker"
    assert public["custom_headers"]["Authorization"] != "synthetic-marker"
    assert "****" in public["custom_headers"]["Authorization"]
    assert public["custom_headers"]["X-Env"] == "prod"
    assert decrypt_connector_config(stored)["custom_headers"]["Authorization"] == "synthetic-marker"

    # 2. Full API round-trip: OWNER creates, VIEWER reads masked, OWNER preserves on blank/masked edit, explicit clears
    owner, ws, _ = _setup_gate_workspace("s1")
    viewer = Users.objects.create_user(username="s1_viewer", password="StrongPassword!123")
    WorkspaceMember.objects.create(workspace=ws, user=viewer, role_code=WorkspaceRole.VIEWER)

    owner_client = APIClient()
    owner_client.force_authenticate(user=owner)
    owner_client.credentials(HTTP_X_WORKSPACE_ID=str(ws.id))

    viewer_client = APIClient()
    viewer_client.force_authenticate(user=viewer)
    viewer_client.credentials(HTTP_X_WORKSPACE_ID=str(ws.id))

    r_create = owner_client.post(
        "/api/v1/openplatform/connectors/",
        {
            "name": "S1 Webhook",
            "plugin_type": "generic_webhook",
            "config": {
                "url": "https://s1.example.invalid/hook",
                "secret": "webhook-hmac-secret-9999",
                "custom_headers": {
                    "Authorization": "Bearer live-secret-token-8888",
                    "X-Team": "sre",
                },
            },
            "subscribed_events": ["incident.created"],
        },
        format="json",
    )
    assert r_create.status_code == 201
    conn_id = r_create.data["id"]

    db_conn = OutboundConnector.objects.get(pk=conn_id)
    assert db_conn.config["custom_headers"]["Authorization"].startswith(ENC_PREFIX)
    assert "live-secret-token-8888" not in json.dumps(db_conn.config)

    # VIEWER list & retrieve MUST only see masked headers
    r_list = viewer_client.get("/api/v1/openplatform/connectors/")
    assert r_list.status_code == 200
    assert "live-secret-token-8888" not in json.dumps(r_list.data)
    r_detail = viewer_client.get(f"/api/v1/openplatform/connectors/{conn_id}/")
    assert r_detail.status_code == 200
    masked_auth = r_detail.data["config"]["custom_headers"]["Authorization"]
    assert "****" in masked_auth and "live-secret-token-8888" not in masked_auth

    # Partial PATCH with masked placeholder & blank secret preserves original ciphertext
    r_patch = owner_client.patch(
        f"/api/v1/openplatform/connectors/{conn_id}/",
        {
            "config": {
                "url": "https://s1.example.invalid/hook",
                "secret": "",
                "custom_headers": {"Authorization": masked_auth, "X-Team": "platform"},
            }
        },
        format="json",
    )
    assert r_patch.status_code == 200
    db_conn.refresh_from_db()
    dec_after_patch = decrypt_connector_config(db_conn.config)
    assert dec_after_patch["secret"] == "webhook-hmac-secret-9999"
    assert dec_after_patch["custom_headers"]["Authorization"] == "Bearer live-secret-token-8888"
    assert dec_after_patch["custom_headers"]["X-Team"] == "platform"

    # Explicit clear via `clear_secret_keys` deletes the nested header cleanly
    r_clear = owner_client.patch(
        f"/api/v1/openplatform/connectors/{conn_id}/",
        {"clear_secret_keys": ["custom_headers.Authorization"]},
        format="json",
    )
    assert r_clear.status_code == 200
    db_conn.refresh_from_db()
    assert "Authorization" not in db_conn.config.get("custom_headers", {})
    assert db_conn.config["custom_headers"]["X-Team"] == "platform"

    # S1-A: Re-set Authorization, then in ONE combined PATCH update `url` (omitting `custom_headers`)
    # AND pass `clear_secret_keys=["custom_headers.Authorization"]` -> MUST remove Authorization from
    # BOTH DB and built outbound HTTP request while keeping `X-Team` intact!
    from apps.openplatform.plugins.registry import outbound_plugin_registry

    assert (
        owner_client.patch(
            f"/api/v1/openplatform/connectors/{conn_id}/",
            {
                "config": {
                    "url": "https://s1.example.invalid/hook",
                    "custom_headers": {"Authorization": "Bearer rotate-me-1234", "X-Team": "platform"},
                }
            },
            format="json",
        ).status_code
        == 200
    )
    db_conn.refresh_from_db()
    assert db_conn.config["custom_headers"]["Authorization"].startswith(ENC_PREFIX)

    r_combo = owner_client.patch(
        f"/api/v1/openplatform/connectors/{conn_id}/",
        {
            "config": {"url": "https://s1.example.invalid/updated"},
            "clear_secret_keys": ["custom_headers.Authorization"],
        },
        format="json",
    )
    assert r_combo.status_code == 200
    db_conn.refresh_from_db()
    assert db_conn.config["url"] == "https://s1.example.invalid/updated"
    assert "Authorization" not in db_conn.config.get("custom_headers", {})
    assert db_conn.config["custom_headers"]["X-Team"] == "platform"

    plugin = outbound_plugin_registry.get("generic_webhook")
    built = plugin.build_request(
        config=decrypt_connector_config(db_conn.config),
        event_type="incident.created",
        context={"workspace": {"id": ws.id}},
        event_id="evt-s1a-check",
    )
    assert built.url == "https://s1.example.invalid/updated"
    assert "Authorization" not in built.headers
    assert built.headers.get("X-Team") == "platform"


# ---------------------------------------------------------------------------
# R1: Unified Outbound Retry Budget & `next_retry_at` Arbitration
# ---------------------------------------------------------------------------
@pytest.mark.django_db(transaction=True)
def test_r1_unified_outbound_retry_budget_and_backoff_arbitration():
    from apps.openplatform.dispatcher import replay_outbound_delivery, test_outbound_connector
    from apps.openplatform.tasks import deliver_outbound_event_task

    _, ws, _ = _setup_gate_workspace("r1")
    conn = OutboundConnector.objects.create(
        workspace=ws,
        name="R1 Sink",
        plugin_type="generic_webhook",
        config={"url": "https://r1-sink.example.invalid/events"},
        subscribed_events=["incident.created"],
        max_retries=1,  # Max total attempts = 1 + 1 = 2
        is_active=True,
    )
    row = OutboundDelivery.objects.create(
        workspace=ws,
        connector=conn,
        event_id="evt-r1-budget",
        event_type="incident.created",
        context_snapshot={},
        status=OutboundDeliveryStatus.PENDING,
    )

    with patch("apps.openplatform.dispatcher.requests.request", return_value=MagicMock(status_code=503, text="err")) as mock_http:
        # 1. Attempt 1 fails 503 -> schedules countdown=10, persists next_retry_at > now
        with (
            patch("django.conf.settings.CELERY_TASK_ALWAYS_EAGER", False),
            patch.object(deliver_outbound_event_task, "retry", return_value=RuntimeError("scheduled")) as mock_retry,
        ):
            with pytest.raises(RuntimeError, match="scheduled"):
                deliver_outbound_event_task.run(row.id)
            assert mock_retry.call_args.kwargs["countdown"] == 10

        row.refresh_from_db()
        assert row.attempt_count == 1
        assert row.next_retry_at is not None and row.next_retry_at > timezone.now()

        # 2. Beat recovery AND an early direct task call INSIDE the 10s backoff window MUST execute 0 HTTP calls (R1-B)!
        with patch("apps.openplatform.tasks.deliver_outbound_event_task.delay", side_effect=execute_outbound_delivery):
            rec_early = recover_pending_outbound_deliveries(stale_seconds=0)
        assert rec_early["enqueued"] == 0
        assert mock_http.call_count == 1

        with (
            patch("django.conf.settings.CELERY_TASK_ALWAYS_EAGER", False),
            patch.object(deliver_outbound_event_task, "retry") as mock_early_retry,
        ):
            early_res = deliver_outbound_event_task.run(row.id)
        assert early_res["claimed"] is False
        assert mock_early_retry.call_count == 0
        assert mock_http.call_count == 1
        row.refresh_from_db()
        assert row.attempt_count == 1

        # 3. Once `next_retry_at` elapses, Attempt 2 runs -> fails 503 -> budget exhausted (attempt_count == 2), NO further retry!
        OutboundDelivery.objects.filter(pk=row.pk).update(
            next_retry_at=timezone.now() - timedelta(seconds=1)
        )
        with patch("django.conf.settings.CELERY_TASK_ALWAYS_EAGER", False):
            deliver_outbound_event_task.run(row.id)
        row.refresh_from_db()
        assert row.attempt_count == 2
        assert row.next_retry_at is None
        assert mock_http.call_count == 2

        # 4. Any further task call or Beat scan MUST execute 0 extra HTTP calls!
        deliver_outbound_event_task.run(row.id)
        with patch("apps.openplatform.tasks.deliver_outbound_event_task.delay", side_effect=execute_outbound_delivery):
            rec_after = recover_pending_outbound_deliveries(stale_seconds=0)
        assert rec_after["enqueued"] == 0
        assert mock_http.call_count == 2

        # 5. Beat scanner MUST NOT auto-retry synchronous `connector.ping` or workflow `wf_*` deliveries
        ping_row = test_outbound_connector(conn)
        assert ping_row.status == OutboundDeliveryStatus.FAILED
        wf_row = OutboundDelivery.objects.create(
            workspace=ws,
            connector=conn,
            event_id="wf_step_99",
            event_type="incident.created",
            context_snapshot={},
            status=OutboundDeliveryStatus.FAILED,
            attempt_count=1,
            next_retry_at=timezone.now() - timedelta(seconds=60),
        )
        with patch("apps.openplatform.tasks.deliver_outbound_event_task.delay") as mock_delay_skip:
            rec_skip = recover_pending_outbound_deliveries(stale_seconds=0)
        assert rec_skip["enqueued"] == 0
        assert mock_delay_skip.call_count == 0
        assert wf_row.status == OutboundDeliveryStatus.FAILED

        # 6. Manual replay creates an independent delivery record and runs once
        replayed = replay_outbound_delivery(row)
        assert replayed.id != row.id
        assert replayed.attempt_count == 1


# ---------------------------------------------------------------------------
# R1-A: Exhausted Expired-Lease SENDING Finalizes to UNKNOWN + Audit API Parity
# ---------------------------------------------------------------------------
@pytest.mark.django_db(transaction=True)
def test_r1a_exhausted_expired_sending_finalizes_to_unknown_and_audit_filter_parity():
    from apps.common.reliability import finalize_leased_row
    from apps.openplatform.tasks import deliver_outbound_event_task

    owner, ws, _ = _setup_gate_workspace("r1a")
    conn = OutboundConnector.objects.create(
        workspace=ws,
        name="R1A ZeroRetry",
        plugin_type="generic_webhook",
        config={"url": "https://r1a.example.invalid/events"},
        subscribed_events=["incident.created"],
        max_retries=0,  # Only 1 attempt total
        is_active=True,
    )
    row = OutboundDelivery.objects.create(
        workspace=ws,
        connector=conn,
        event_id="evt-r1a-final-crash",
        event_type="incident.created",
        context_snapshot={},
        status=OutboundDeliveryStatus.PENDING,
    )

    with patch("apps.openplatform.dispatcher.requests.request", side_effect=SystemExit("worker crashed")):
        with pytest.raises(SystemExit, match="worker crashed"):
            execute_outbound_delivery(row.pk)

    row.refresh_from_db()
    assert row.status == OutboundDeliveryStatus.SENDING
    stale_token = row.lease_token
    assert stale_token

    # While active SENDING, audit API `?status=pending` MUST include it (matching `_serialize_connector`)
    client = APIClient()
    client.force_authenticate(user=owner)
    client.credentials(HTTP_X_WORKSPACE_ID=str(ws.id))
    r_pending = client.get("/api/v1/openplatform/outbound-audit/?category=connector&status=pending")
    assert r_pending.status_code == 200
    assert any(item["source_id"] == row.id for item in r_pending.data["results"])

    # Expire lease by 5 minutes -> Beat scan finalizes exhausted SENDING -> UNKNOWN (never hangs in sending!)
    OutboundDelivery.objects.filter(pk=row.pk).update(
        lease_expires_at=timezone.now() - timedelta(minutes=5)
    )
    with patch.object(deliver_outbound_event_task, "delay") as mock_delay:
        stats = recover_pending_outbound_deliveries()
        deliver_outbound_event_task.run(row.pk)
    assert stats["marked_unknown"] == 1
    assert mock_delay.call_count == 0

    row.refresh_from_db()
    assert row.status == OutboundDeliveryStatus.UNKNOWN
    assert row.lease_token == ""
    assert row.attempt_count == 1

    # Stale worker token writeback MUST affect 0 rows
    assert (
        finalize_leased_row(
            OutboundDelivery,
            row.pk,
            stale_token,
            running_status=OutboundDeliveryStatus.SENDING,
            target_status=OutboundDeliveryStatus.FAILED,
        )
        is False
    )
    row.refresh_from_db()
    assert row.status == OutboundDeliveryStatus.UNKNOWN

    # Audit API `?status=unknown` returns the UNKNOWN row cleanly
    r_unk = client.get("/api/v1/openplatform/outbound-audit/?category=connector&status=unknown")
    assert r_unk.status_code == 200
    assert any(item["source_id"] == row.id and item["status"] == "unknown" for item in r_unk.data["results"])


# ---------------------------------------------------------------------------
# Q1: Batch Close & Batch Handle Constant O(1) Connector & Workspace Reads
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_q1_batch_close_and_handle_avoid_per_alert_connector_and_workspace_queries():
    from django.test.utils import CaptureQueriesContext

    owner, ws, _ = _setup_gate_workspace("q1")
    client = APIClient()
    client.force_authenticate(user=owner)
    client.credentials(HTTP_X_WORKSPACE_ID=str(ws.id))

    def _measure_batch_close(batch_n: int, prefix: str) -> tuple[int, int]:
        now = timezone.now()
        Alert.objects.bulk_create(
            [
                Alert(
                    workspace=ws,
                    title=f"Q1 {prefix}-{j}",
                    fingerprint=f"q1-{prefix}-{j}",
                    first_fired_at=now,
                    last_fired_at=now,
                )
                for j in range(batch_n)
            ]
        )
        alert_ids = list(
            Alert.objects.filter(workspace=ws, fingerprint__startswith=f"q1-{prefix}-")
            .order_by("id")
            .values_list("id", flat=True)
        )
        with CaptureQueriesContext(connection) as ctx:
            r = client.post(
                "/api/v1/alerts/batch-close/",
                {"alert_ids": alert_ids, "comment": "close batch"},
                format="json",
            )
        assert r.status_code == 200
        assert r.data["closed_count"] == batch_n
        selects = [q["sql"] for q in ctx.captured_queries if q["sql"].lstrip().upper().startswith("SELECT")]
        conn_tbl = connection.ops.quote_name("outbound_connectors")
        ws_tbl = connection.ops.quote_name("workspaces")
        conn_q = sum(conn_tbl in q for q in selects)
        ws_q = sum(ws_tbl in q for q in selects)
        return conn_q, ws_q

    # 1. Workspace with ZERO outbound connectors: 1 vs 25 alerts MUST NOT scale connector or workspace reads linearly!
    c1, w1 = _measure_batch_close(1, "empty-1")
    c25, w25 = _measure_batch_close(25, "empty-25")
    assert c1 == 1 and c25 == 1, f"Expected 1 connector query, got {c1} vs {c25}"
    assert w1 == w25, f"Workspace SELECT count scaled with batch size: {w1} vs {w25}"

    # 2. Workspace WITH an active outbound connector subscribed to `alert.closed`: still O(1) reads + 25 deliveries!
    conn = OutboundConnector.objects.create(
        workspace=ws,
        name="Q1 Subscribed",
        plugin_type="generic_webhook",
        config={"url": "https://q1.example.invalid/events"},
        subscribed_events=["alert.closed"],
        is_active=True,
    )
    with patch("apps.openplatform.dispatcher._schedule_delivery"):
        sc1, sw1 = _measure_batch_close(1, "sub-1")
        sc25, sw25 = _measure_batch_close(25, "sub-25")
    assert sc1 == 1 and sc25 == 1, f"Expected 1 connector query with subscription, got {sc1} vs {sc25}"
    assert sw1 == sw25, f"Workspace SELECT count scaled with subscription: {sw1} vs {sw25}"
    assert OutboundDelivery.objects.filter(connector=conn, event_type="alert.closed").count() == 26
