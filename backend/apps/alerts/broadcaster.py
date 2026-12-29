"""
Real-time SSE event broadcaster supporting:
  - Cross-process shared workspace event sequence & publisher failure counters (`WorkspaceStreamState`, #12)
    so missed events are detected and reconciled even when a Celery worker fails and exits or no new events follow.
  - Redis Pub/Sub (multi-worker / Celery -> ASGI API cross-process broadcast) with automatic
    degradation signaling (`transport_degraded`), periodic re-subscription, and `resync_required`
    notification upon recovery (R09).
  - In-process async subscriber bus (local SQLite dev & pytest without REDIS_URL).
"""
import asyncio
import json
import logging
import threading
import time
import uuid
from collections import defaultdict
from typing import Any

from asgiref.sync import sync_to_async
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F, Sum

logger = logging.getLogger(__name__)

_lock = threading.Lock()
# workspace_id -> set of (asyncio.AbstractEventLoop, asyncio.Queue)
_local_subscribers: dict[int, set[tuple[asyncio.AbstractEventLoop, asyncio.Queue]]] = defaultdict(set)
_sync_redis_client = None
_sync_redis_next_retry_ts = 0.0
_sse_publish_failed_total = 0
_sse_publish_last_error = ""
# Workspaces that suffered a publisher-side Redis failure and must trigger subscriber resync on recovery (#14)
_sse_publish_needs_resync_workspaces: set[int] = set()


def _advance_workspace_seq(workspace_id: int) -> int:
    """
    Atomically allocate and return a unique monotonically increasing sequence per workspace (#09 + #12).
    Locks the `WorkspaceStreamState` row inside `transaction.atomic()` via `select_for_update()` so two
    concurrent publishers can NEVER read the same sequence number.
    """
    try:
        from apps.alerts.models import WorkspaceStreamState

        with transaction.atomic():
            obj = (
                WorkspaceStreamState.objects.select_for_update()
                .filter(workspace_id=workspace_id)
                .first()
            )
            if obj is None:
                try:
                    with transaction.atomic():
                        obj = WorkspaceStreamState.objects.create(workspace_id=workspace_id, event_seq=1)
                        return int(obj.event_seq)
                except IntegrityError:
                    obj = (
                        WorkspaceStreamState.objects.select_for_update()
                        .get(workspace_id=workspace_id)
                    )
            next_seq = int(obj.event_seq or 0) + 1
            obj.event_seq = next_seq
            obj.save(update_fields=["event_seq", "updated_at"])
            return next_seq
    except Exception:
        return 0


def get_workspace_event_seq(workspace_id: int) -> int:
    """Read current shared cross-process event sequence for `workspace_id` (#12)."""
    try:
        from apps.alerts.models import WorkspaceStreamState

        val = (
            WorkspaceStreamState.objects.filter(workspace_id=workspace_id)
            .values_list("event_seq", flat=True)
            .first()
        )
        return int(val or 0)
    except Exception:
        return 0


def get_sse_health_metrics() -> dict[str, Any]:
    """Return cluster-wide aggregated SSE publish failures across all worker processes (#12)."""
    shared_failed = 0
    try:
        from apps.alerts.models import WorkspaceStreamState

        agg = WorkspaceStreamState.objects.aggregate(total=Sum("publish_failed_count"))
        shared_failed = int(agg.get("total") or 0)
    except Exception:
        shared_failed = 0

    with _lock:
        return {
            "publish_failed_total": max(shared_failed, _sse_publish_failed_total),
            "shared_publish_failed_total": shared_failed,
            "local_publish_failed_total": _sse_publish_failed_total,
            "last_error": _sse_publish_last_error,
            "pending_resync_workspaces": len(_sse_publish_needs_resync_workspaces),
        }


def _record_publish_failure(workspace_id: int, exc: Exception | str) -> None:
    global _sse_publish_failed_total, _sse_publish_last_error
    err_str = str(exc)[:255]
    with _lock:
        _sse_publish_failed_total += 1
        _sse_publish_last_error = err_str[:200]
        _sse_publish_needs_resync_workspaces.add(int(workspace_id))
    # Persist failure count to shared cross-process table so Web /metrics aggregates all Celery workers (#12)
    try:
        from apps.alerts.models import WorkspaceStreamState

        updated = WorkspaceStreamState.objects.filter(workspace_id=workspace_id).update(
            publish_failed_count=F("publish_failed_count") + 1,
            last_publish_error=err_str,
        )
        if not updated:
            try:
                WorkspaceStreamState.objects.create(
                    workspace_id=workspace_id,
                    publish_failed_count=1,
                    last_publish_error=err_str,
                )
            except IntegrityError:
                WorkspaceStreamState.objects.filter(workspace_id=workspace_id).update(
                    publish_failed_count=F("publish_failed_count") + 1,
                    last_publish_error=err_str,
                )
    except Exception as db_exc:
        logger.debug("Failed to persist SSE publish failure counter for ws=%s: %s", workspace_id, db_exc)


def _channel_name(workspace_id: int) -> str:
    return f"bubusentry:sse:ws:{workspace_id}"


def _get_sync_redis():
    global _sync_redis_client, _sync_redis_next_retry_ts
    redis_url = getattr(settings, "REDIS_URL", "")
    if not redis_url:
        return None
    if _sync_redis_client is not None:
        return _sync_redis_client
    if time.monotonic() < _sync_redis_next_retry_ts:
        return None
    try:
        import redis

        _sync_redis_client = redis.from_url(
            redis_url,
            socket_connect_timeout=1.5,
            socket_timeout=2.0,
            decode_responses=True,
        )
        return _sync_redis_client
    except Exception as exc:
        _sync_redis_client = None
        _sync_redis_next_retry_ts = time.monotonic() + 5.0
        logger.warning("Redis SSE client init failed (will retry): %s", exc)
        return None


def _reset_sync_redis():
    global _sync_redis_client, _sync_redis_next_retry_ts
    _sync_redis_client = None
    _sync_redis_next_retry_ts = time.monotonic() + 5.0


def register_local_subscriber(workspace_id: int, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue):
    with _lock:
        _local_subscribers[workspace_id].add((loop, queue))


def unregister_local_subscriber(workspace_id: int, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue):
    with _lock:
        subs = _local_subscribers.get(workspace_id)
        if subs:
            subs.discard((loop, queue))
            if not subs:
                _local_subscribers.pop(workspace_id, None)


def _deliver_local(workspace_id: int, message_json: str):
    with _lock:
        targets = list(_local_subscribers.get(workspace_id, ()))

    for loop, queue in targets:
        if loop.is_closed():
            continue

        def _put(q=queue, msg=message_json):
            try:
                if q.full():
                    q.get_nowait()
                q.put_nowait(msg)
            except (asyncio.QueueFull, asyncio.QueueEmpty) as q_exc:
                logger.debug("Local SSE subscriber queue drop for ws=%s: %s", workspace_id, q_exc)

        try:
            loop.call_soon_threadsafe(_put)
        except RuntimeError as loop_exc:
            logger.debug("Local SSE subscriber loop closed for ws=%s: %s", workspace_id, loop_exc)


def publish_alert_event(workspace_id: int, event_type: str, data: dict[str, Any]) -> dict[str, Any]:
    """
    Publish an alert change event for a Workspace with a monotonically increasing shared `seq` (#12).
    Safe to call from synchronous Django views or Celery workers (ideally via transaction.on_commit).
    """
    seq = _advance_workspace_seq(workspace_id)
    envelope = {
        "id": f"{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}",
        "seq": seq,
        "type": event_type,
        "workspace_id": workspace_id,
        "timestamp": int(time.time() * 1000),
        "data": data,
    }
    payload = json.dumps(envelope, ensure_ascii=False, default=str)

    redis_url = getattr(settings, "REDIS_URL", "")
    redis_client = _get_sync_redis()
    if redis_client is not None:
        try:
            with _lock:
                needs_resync = int(workspace_id) in _sse_publish_needs_resync_workspaces
            if needs_resync:
                resync_envelope = {
                    "id": f"{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}",
                    "seq": seq,
                    "type": "resync_required",
                    "workspace_id": workspace_id,
                    "timestamp": int(time.time() * 1000),
                    "data": {"workspace_id": workspace_id, "reason": "publisher_recovered", "latest_seq": seq},
                }
                redis_client.publish(
                    _channel_name(workspace_id),
                    json.dumps(resync_envelope, ensure_ascii=False, default=str),
                )
                with _lock:
                    _sse_publish_needs_resync_workspaces.discard(int(workspace_id))
            redis_client.publish(_channel_name(workspace_id), payload)
        except Exception as exc:
            _reset_sync_redis()
            _record_publish_failure(workspace_id, exc)
            logger.warning("Redis SSE publish failed (reset client, marked resync & fallback local): %s", exc)
            _deliver_local(workspace_id, payload)
    else:
        if redis_url:
            # Redis is configured for cross-process SSE, so publisher being in retry backoff means
            # ASGI subscribers in other processes missed this event -> count & mark resync (#12 + #14).
            _record_publish_failure(workspace_id, "redis_client_unavailable_backoff")
        _deliver_local(workspace_id, payload)

    return envelope


async def _async_get_workspace_seq(workspace_id: int) -> int:
    return await sync_to_async(get_workspace_event_seq, thread_sensitive=False)(workspace_id)


async def subscribe_workspace_events(
    workspace_id: int,
    heartbeat_seconds: int = 25,
    reconnect_interval_seconds: float = 5.0,
):
    """
    Async generator yielding formatted SSE frames for a given workspace_id:
      - Tracks cross-process `WorkspaceStreamState.event_seq` on connect & every heartbeat tick (#12):
        if `latest_seq > last_forwarded_seq` (e.g. a Celery worker failed to publish to Redis and exited,
        or no subsequent events arrived), immediately emits `event: resync_required` so clients reconcile
        against authoritative DB state.
      - When `REDIS_URL` is configured, stays in a Redis re-subscription loop with `transport_degraded`
        and automatic `resync_required` upon reconnect (R09).
      - When `REDIS_URL` is empty (local single-process dev/test), uses the in-process async bus.
    """
    redis_url = getattr(settings, "REDIS_URL", "")
    if redis_url:
        import redis.asyncio as aioredis

        ever_degraded = False
        last_forwarded_seq = await _async_get_workspace_seq(workspace_id)
        while True:
            client = None
            pubsub = None
            try:
                client = aioredis.from_url(
                    redis_url,
                    decode_responses=True,
                    socket_connect_timeout=2.0,
                    socket_timeout=max(5.0, float(heartbeat_seconds) + 5.0),
                )
                pubsub = client.pubsub()
                await pubsub.subscribe(_channel_name(workspace_id))
                latest_seq = await _async_get_workspace_seq(workspace_id)
                seq_gap = latest_seq > last_forwarded_seq
                connected_payload = json.dumps(
                    {
                        "workspace_id": workspace_id,
                        "transport": "redis",
                        "degraded": False,
                        "resync_required": ever_degraded or seq_gap,
                        "latest_seq": latest_seq,
                    },
                    ensure_ascii=False,
                )
                yield f"event: connected\ndata: {connected_payload}\n\n"
                if ever_degraded or seq_gap:
                    resync_payload = json.dumps(
                        {
                            "workspace_id": workspace_id,
                            "reason": "redis_reconnected" if ever_degraded else "seq_gap_detected",
                            "latest_seq": latest_seq,
                        },
                        ensure_ascii=False,
                    )
                    yield f"event: resync_required\ndata: {resync_payload}\n\n"
                    ever_degraded = False
                last_forwarded_seq = max(last_forwarded_seq, latest_seq)

                while True:
                    msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=heartbeat_seconds)
                    if msg and msg.get("type") == "message":
                        raw = msg["data"]
                        drop_stale = False
                        try:
                            parsed = json.loads(raw)
                            ev_id = parsed.get("id", "")
                            ev_type = parsed.get("type", "alert.updated")
                            ev_seq = int(parsed.get("seq") or 0)
                            if ev_seq > 0:
                                # Detect gap even when starting from seq=0 (missed first event #09!)
                                if ev_seq > last_forwarded_seq + 1:
                                    gap_payload = json.dumps(
                                        {
                                            "workspace_id": workspace_id,
                                            "reason": "seq_gap_detected",
                                            "latest_seq": ev_seq,
                                            "last_seen_seq": last_forwarded_seq,
                                        },
                                        ensure_ascii=False,
                                    )
                                    yield f"event: resync_required\ndata: {gap_payload}\n\n"
                                    last_forwarded_seq = ev_seq
                                elif ev_seq <= last_forwarded_seq and ev_type != "resync_required":
                                    # Duplicate or out-of-order frame -> resync instead of overwriting state (#09)
                                    ooo_payload = json.dumps(
                                        {
                                            "workspace_id": workspace_id,
                                            "reason": "seq_out_of_order",
                                            "latest_seq": last_forwarded_seq,
                                            "received_seq": ev_seq,
                                        },
                                        ensure_ascii=False,
                                    )
                                    yield f"event: resync_required\ndata: {ooo_payload}\n\n"
                                    drop_stale = True
                                else:
                                    last_forwarded_seq = ev_seq
                        except Exception:
                            ev_id = ""
                            ev_type = "message"
                        if not drop_stale:
                            yield f"id: {ev_id}\nevent: {ev_type}\ndata: {raw}\n\n"
                    else:
                        latest_seq = await _async_get_workspace_seq(workspace_id)
                        if latest_seq > last_forwarded_seq:
                            resync_payload = json.dumps(
                                {
                                    "workspace_id": workspace_id,
                                    "reason": "seq_gap_detected",
                                    "latest_seq": latest_seq,
                                },
                                ensure_ascii=False,
                            )
                            last_forwarded_seq = latest_seq
                            yield f"event: resync_required\ndata: {resync_payload}\n\n"
                        else:
                            hb_payload = json.dumps(
                                {"workspace_id": workspace_id, "latest_seq": latest_seq},
                                ensure_ascii=False,
                            )
                            yield f"event: heartbeat\ndata: {hb_payload}\n\n"
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                ever_degraded = True
                logger.warning("Async Redis Pub/Sub interrupted (ws=%s), retrying in %.1fs: %s", workspace_id, reconnect_interval_seconds, exc)
                degraded_payload = json.dumps(
                    {
                        "workspace_id": workspace_id,
                        "transport": "degraded",
                        "degraded": True,
                        "reason": str(exc)[:160],
                    },
                    ensure_ascii=False,
                )
                yield f"event: transport_degraded\ndata: {degraded_payload}\n\n"
                await asyncio.sleep(max(0.1, float(reconnect_interval_seconds)))
            finally:
                if pubsub is not None:
                    try:
                        await pubsub.unsubscribe(_channel_name(workspace_id))
                        await pubsub.close()
                    except Exception as close_exc:
                        logger.debug("Redis SSE pubsub cleanup error (ws=%s): %s", workspace_id, close_exc)
                if client is not None:
                    try:
                        await client.close()
                    except Exception as close_exc:
                        logger.debug("Redis SSE client cleanup error (ws=%s): %s", workspace_id, close_exc)

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue(maxsize=256)
    register_local_subscriber(workspace_id, loop, queue)
    last_forwarded_seq = await _async_get_workspace_seq(workspace_id)
    connected_payload = json.dumps(
        {"workspace_id": workspace_id, "transport": "local", "degraded": False, "latest_seq": last_forwarded_seq},
        ensure_ascii=False,
    )
    try:
        yield f"event: connected\ndata: {connected_payload}\n\n"
        while True:
            try:
                raw = await asyncio.wait_for(queue.get(), timeout=heartbeat_seconds)
                try:
                    parsed = json.loads(raw)
                    ev_id = parsed.get("id", "")
                    ev_type = parsed.get("type", "alert.updated")
                    ev_seq = int(parsed.get("seq") or 0)
                    if ev_seq > last_forwarded_seq:
                        last_forwarded_seq = ev_seq
                except Exception:
                    ev_id = ""
                    ev_type = "message"
                yield f"id: {ev_id}\nevent: {ev_type}\ndata: {raw}\n\n"
            except asyncio.TimeoutError:
                latest_seq = await _async_get_workspace_seq(workspace_id)
                if latest_seq > last_forwarded_seq:
                    resync_payload = json.dumps(
                        {
                            "workspace_id": workspace_id,
                            "reason": "seq_gap_detected",
                            "latest_seq": latest_seq,
                        },
                        ensure_ascii=False,
                    )
                    last_forwarded_seq = latest_seq
                    yield f"event: resync_required\ndata: {resync_payload}\n\n"
                else:
                    yield ": heartbeat\n\n"
    finally:
        unregister_local_subscriber(workspace_id, loop, queue)
