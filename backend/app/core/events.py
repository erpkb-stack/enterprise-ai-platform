"""EventBus port with a Redis implementation.

Live progress goes over pub/sub; a short replay list per topic lets late subscribers (an SSE client that
connects after the first step) see everything. A Kafka adapter only has to implement this protocol.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any, Protocol

from app.core.logging import get_logger
from app.core.redis import get_redis

log = get_logger(__name__)
TERMINAL = {"completed", "failed", "cancelled", "waiting_approval"}


class EventBus(Protocol):
    async def publish(self, topic: str, event: dict[str, Any]) -> None: ...
    def subscribe(self, topic: str, replay: bool = True) -> AsyncIterator[dict[str, Any]]: ...


class RedisEventBus:
    async def publish(self, topic: str, event: dict[str, Any]) -> None:
        try:
            r = get_redis()
            seq = await r.incr(f"evseq:{topic}")
            raw = json.dumps({**event, "seq": seq}, default=str)
            async with r.pipeline(transaction=False) as pipe:
                pipe.expire(f"evseq:{topic}", 3600)
                pipe.rpush(f"evlog:{topic}", raw)
                pipe.ltrim(f"evlog:{topic}", -500, -1)
                pipe.expire(f"evlog:{topic}", 3600)
                pipe.publish(f"ev:{topic}", raw)
                await pipe.execute()
        except Exception:  # progress events are best effort; durable state lives in PostgreSQL
            log.warning("event publish failed", exc_info=True)

    async def subscribe(self, topic: str, replay: bool = True) -> AsyncIterator[dict[str, Any]]:
        r = get_redis()
        pubsub = r.pubsub()
        await pubsub.subscribe(f"ev:{topic}")
        last = 0
        try:
            if replay:
                for raw in await r.lrange(f"evlog:{topic}", 0, -1):
                    event = json.loads(raw)
                    last = event["seq"]
                    yield event
            while True:
                msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=10)
                if msg is None:
                    yield {"type": "ping", "seq": last}
                    continue
                event = json.loads(msg["data"])
                if event["seq"] > last:
                    last = event["seq"]
                    yield event
        finally:
            await asyncio.shield(pubsub.aclose())


bus: EventBus = RedisEventBus()
