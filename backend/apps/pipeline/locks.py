"""Distributed per-(workspace, fingerprint) locking & SQLite write serialization."""
from __future__ import annotations

import logging
import threading
import time
from contextlib import contextmanager

from django.conf import settings
from django.db import connection

logger = logging.getLogger(__name__)


class LockAcquisitionError(RuntimeError):
    """Raised when a distributed or local lock cannot be acquired or distributed Redis is unavailable."""


_redis_guard = threading.Lock()
_redis_client = None
_redis_next_retry_ts: float = 0.0
_redis_degraded_count: int = 0
_redis_reconnect_count: int = 0

_local_locks_guard = threading.Lock()
_local_locks: dict[str, threading.Lock] = {}
_sqlite_write_guard = threading.RLock()


def reset_redis_lock_state() -> None:
    """Reset cached Redis client & retry timers (primarily for isolated tests)."""
    global _redis_client, _redis_next_retry_ts, _redis_degraded_count, _redis_reconnect_count
    with _redis_guard:
        _redis_client = None
        _redis_next_retry_ts = 0.0
        _redis_degraded_count = 0
        _redis_reconnect_count = 0
    try:
        from apps.common.metrics_store import reset_runtime_counter

        reset_runtime_counter("pipeline_lock_degraded_total")
        reset_runtime_counter("pipeline_lock_reconnect_total")
    except Exception as exc:
        logger.debug("Skipping runtime lock counter reset: %s", exc)


def get_lock_health_metrics() -> dict[str, int | bool]:
    """Return cross-process lock health telemetry for /metrics and operational diagnostics."""
    shared_degraded = 0
    shared_reconnect = 0
    try:
        from apps.common.metrics_store import get_runtime_counter

        shared_degraded = get_runtime_counter("pipeline_lock_degraded_total")
        shared_reconnect = get_runtime_counter("pipeline_lock_reconnect_total")
    except Exception as exc:
        logger.debug("Unable to read shared lock metrics counters: %s", exc)
    with _redis_guard:
        redis_configured = bool(getattr(settings, "REDIS_URL", ""))
        return {
            "redis_configured": redis_configured,
            "redis_connected": _redis_client is not None,
            "degraded_total": max(_redis_degraded_count, shared_degraded),
            "shared_degraded_total": shared_degraded,
            "reconnect_total": max(_redis_reconnect_count, shared_reconnect),
        }


def _record_lock_counter(name: str) -> None:
    try:
        from apps.common.metrics_store import incr_runtime_counter

        incr_runtime_counter(name, 1)
    except Exception as exc:
        logger.debug("Unable to increment lock metric counter %s: %s", name, exc)


def _invalidate_redis_client(exc: Exception) -> None:
    global _redis_client, _redis_next_retry_ts, _redis_degraded_count
    backoff = float(getattr(settings, "BUBUSENTRY_REDIS_RETRY_BACKOFF_SECONDS", 5.0))
    with _redis_guard:
        _redis_client = None
        _redis_next_retry_ts = time.monotonic() + max(0.0, backoff)
        _redis_degraded_count += 1
    _record_lock_counter("pipeline_lock_degraded_total")
    logger.warning("Redis pipeline lock unavailable (backoff %.1fs): %s", backoff, exc)


@contextmanager
def sqlite_write_lock():
    """Serialize write transactions within the same process when running on SQLite."""
    if connection.vendor == "sqlite":
        with _sqlite_write_guard:
            yield
    else:
        yield


def get_redis_client():
    """
    Lazily create and maintain a shared redis-py client when `REDIS_URL` is configured.
    - Sets explicit `socket_connect_timeout` AND `socket_timeout` (read timeout).
    - On transient connection/ping failure, backs off for `BUBUSENTRY_REDIS_RETRY_BACKOFF_SECONDS`
      and automatically probes again on subsequent calls rather than disabling Redis forever.
    """
    global _redis_client, _redis_next_retry_ts, _redis_degraded_count, _redis_reconnect_count
    redis_url = getattr(settings, "REDIS_URL", "")
    if not redis_url:
        return None

    now_mono = time.monotonic()
    with _redis_guard:
        if _redis_client is not None:
            return _redis_client
        if now_mono < _redis_next_retry_ts:
            return None

    connect_timeout = float(getattr(settings, "BUBUSENTRY_REDIS_CONNECT_TIMEOUT", 1.5))
    socket_timeout = float(getattr(settings, "BUBUSENTRY_REDIS_SOCKET_TIMEOUT", 2.0))
    backoff = float(getattr(settings, "BUBUSENTRY_REDIS_RETRY_BACKOFF_SECONDS", 5.0))

    try:
        import redis

        client = redis.Redis.from_url(
            redis_url,
            decode_responses=True,
            socket_connect_timeout=connect_timeout,
            socket_timeout=socket_timeout,
        )
        client.ping()
        with _redis_guard:
            was_degraded = _redis_degraded_count > 0
            _redis_client = client
            _redis_next_retry_ts = 0.0
            if was_degraded:
                _redis_reconnect_count += 1
        if was_degraded:
            _record_lock_counter("pipeline_lock_reconnect_total")
        return client
    except Exception as exc:
        with _redis_guard:
            _redis_client = None
            _redis_next_retry_ts = time.monotonic() + max(0.0, backoff)
            _redis_degraded_count += 1
        _record_lock_counter("pipeline_lock_degraded_total")
        logger.warning("Redis unavailable for pipeline locks (will retry after %.1fs): %s", backoff, exc)
        return None


def _get_local_lock(key: str) -> threading.Lock:
    with _local_locks_guard:
        lock = _local_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _local_locks[key] = lock
        return lock


@contextmanager
def fingerprint_lock(
    workspace_id: int,
    fingerprint: str,
    ttl_seconds: int = 15,
    wait_timeout: float = 5.0,
):
    """
    Acquire per-(workspace, fingerprint) lock:
    - Distributed mode (`REDIS_URL` configured): requires Redis distributed lock (`lock:fp:{ws}:{fp}`).
      If Redis is temporarily unreachable or errors during acquire, invalidates the client for
      backoff reconnection and raises `LockAcquisitionError` (pausing this key instead of silently
      falling back to an unsafe in-process lock across multi-worker deployments).
      Single-process deployments may explicitly set `BUBUSENTRY_ALLOW_LOCAL_LOCK_FALLBACK=True`.
    - Local single-process mode (`REDIS_URL` empty): uses per-key in-process `threading.Lock`.
    Never masks business exceptions thrown inside the `with` block.
    """
    lock_key = f"lock:fp:{workspace_id}:{fingerprint}"
    redis_configured = bool(getattr(settings, "REDIS_URL", ""))
    allow_local_fallback = bool(getattr(settings, "BUBUSENTRY_ALLOW_LOCAL_LOCK_FALLBACK", False))

    client = get_redis_client()
    if client is not None:
        try:
            redis_lock = client.lock(lock_key, timeout=ttl_seconds, blocking_timeout=wait_timeout)
            acquired = bool(redis_lock.acquire(blocking=True))
        except Exception as exc:
            _invalidate_redis_client(exc)
            if redis_configured and not allow_local_fallback:
                raise LockAcquisitionError(f"分布式锁 Redis 获取异常: {lock_key} ({exc})") from exc
        else:
            if not acquired:
                raise LockAcquisitionError(f"获取分布式锁超时: {lock_key} (wait={wait_timeout}s)")
            try:
                yield
            finally:
                try:
                    redis_lock.release()
                except Exception as exc:
                    logger.warning("Failed to release Redis lock %s: %s", lock_key, exc)
            return
    elif redis_configured and not allow_local_fallback:
        raise LockAcquisitionError(
            f"分布式锁 Redis 暂不可用，已暂停处理以防跨进程并发写冲突: {lock_key}"
        )

    local_lock = _get_local_lock(lock_key)
    acquired = local_lock.acquire(timeout=wait_timeout)
    if not acquired:
        raise LockAcquisitionError(f"获取本地并发锁超时: {lock_key} (wait={wait_timeout}s)")
    try:
        yield
    finally:
        try:
            local_lock.release()
        except RuntimeError as exc:
            logger.debug("Local lock %s already released: %s", lock_key, exc)
