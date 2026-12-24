from functools import lru_cache

import redis

from app.core.config import get_settings


@lru_cache
def get_redis() -> redis.Redis:
    s = get_settings()
    return redis.Redis.from_url(
        s.redis_url, socket_timeout=s.redis_timeout_s, socket_connect_timeout=s.redis_timeout_s
    )


def check_redis() -> dict[str, str]:
    client = get_redis()
    client.ping()
    return {"redis_version": str(client.info("server").get("redis_version", "unknown"))}
