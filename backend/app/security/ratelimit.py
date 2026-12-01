import time

from app.core.errors import RateLimited
from app.core.logging import get_logger
from app.core.redis import get_redis

log = get_logger(__name__)

_LUA = """
local tokens = tonumber(redis.call('HGET', KEYS[1], 't') or ARGV[1])
local ts = tonumber(redis.call('HGET', KEYS[1], 'ts') or ARGV[3])
tokens = math.min(tonumber(ARGV[1]), tokens + (tonumber(ARGV[3]) - ts) * tonumber(ARGV[2]))
local allowed = 0
if tokens >= 1 then tokens = tokens - 1; allowed = 1 end
redis.call('HSET', KEYS[1], 't', tokens, 'ts', ARGV[3])
redis.call('EXPIRE', KEYS[1], 120)
return allowed
"""


async def check(key: str, per_minute: int, fail_open: bool = True) -> None:
    """Token bucket. General traffic fails open if Redis is down; sign-in fails closed."""
    try:
        allowed = await get_redis().eval(_LUA, 1, f"rl:{key}", per_minute, per_minute / 60, time.time())
    except Exception as exc:
        log.warning("rate limiter unavailable")
        if not fail_open:
            raise RateLimited("Sign-in is temporarily unavailable") from exc
        return
    if not allowed:
        raise RateLimited("Too many requests. Slow down and retry.", {"limit_per_minute": per_minute})
