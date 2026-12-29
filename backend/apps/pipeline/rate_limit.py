"""Redis-backed webhook ingest rate limiter with safe local-cache fallback."""
import logging
import time
from dataclasses import dataclass

from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)

_redis_client = None


def get_redis_client():
    """Lazily initialize a shared Redis client when REDIS_URL is configured."""
    global _redis_client
    redis_url = getattr(settings, "REDIS_URL", "")
    if not redis_url:
        return None
    if _redis_client is None:
        import redis

        _redis_client = redis.from_url(
            redis_url,
            socket_connect_timeout=1,
            socket_timeout=1,
            decode_responses=True,
        )
    return _redis_client


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    limit: int
    remaining: int
    reset_seconds: int


def check_ingest_rate_limit(integration_key: str, limit_rpm: int) -> RateLimitResult:
    """
    Enforce per-integration requests-per-minute (RPM) limit using fixed 60s window.
    - limit_rpm <= 0 disables rate limiting.
    - Uses Redis INCR+EXPIRE when REDIS_URL is configured, falling back to Django cache.
    - Fails open if Redis is transiently unreachable so critical alerts aren't lost.
    """
    if limit_rpm <= 0:
        return RateLimitResult(allowed=True, limit=0, remaining=0, reset_seconds=0)

    now = int(time.time())
    window = now // 60
    reset_seconds = 60 - (now % 60)
    bucket_key = f"bubusentry:rl:ingest:{integration_key}:{window}"

    client = get_redis_client()
    if client is not None:
        try:
            pipe = client.pipeline()
            pipe.incr(bucket_key, 1)
            pipe.expire(bucket_key, 70)
            count, _ = pipe.execute()
            count = int(count)
            allowed = count <= limit_rpm
            return RateLimitResult(
                allowed=allowed,
                limit=limit_rpm,
                remaining=max(0, limit_rpm - count),
                reset_seconds=reset_seconds,
            )
        except Exception as exc:
            logger.warning("Redis rate-limit check failed (failing open): %s", exc)
            return RateLimitResult(
                allowed=True,
                limit=limit_rpm,
                remaining=limit_rpm,
                reset_seconds=reset_seconds,
            )

    # Local cache fallback (dev without Redis / unit tests)
    cache.add(bucket_key, 0, timeout=70)
    try:
        count = cache.incr(bucket_key)
    except ValueError:
        cache.set(bucket_key, 1, timeout=70)
        count = 1
    allowed = count <= limit_rpm
    return RateLimitResult(
        allowed=allowed,
        limit=limit_rpm,
        remaining=max(0, limit_rpm - count),
        reset_seconds=reset_seconds,
    )
