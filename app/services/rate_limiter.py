import logging

import redis

from app.core.config import settings
from app.core.redis_client import redis_client

logger = logging.getLogger(__name__)


def check_rate_limit(user_id: str, channel: str) -> tuple[bool, int]:
    """Returns (allowed, retry_after_seconds)."""
    key = f"rate_limit:{user_id}:{channel}"

    try:
        pipe = redis_client.pipeline()  # transaction=True by default (MULTI/EXEC)
        pipe.incr(key)
        pipe.expire(key, settings.RATE_LIMIT_WINDOW_SECONDS, nx=True)
        count, _ = pipe.execute()

        if count <= settings.RATE_LIMIT_MAX_REQUESTS:
            return True, 0

        ttl = redis_client.ttl(key)
        # ttl is -1 (no expiry) or -2 (key gone) in edge cases; never return < 1
        return False, max(ttl, 1)

    # Decision: fail OPEN. The limiter is a protective layer, not core
    # functionality, so a Redis outage shouldn't take down the whole
    # notification API. Trade-off: while Redis is down, abuse or a runaway
    # client can burn SendGrid/Twilio quota, so we log loudly to make the
    # outage visible.
    except redis.RedisError as e:
        logger.error(f"Rate limiter unavailable, failing open: {e}")
        return True, 0