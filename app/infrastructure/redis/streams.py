"""Delivery channel: one Redis stream per company.

A message only says "look at handoff X". It carries no state, so a duplicate,
late or lost message can never corrupt anything: Postgres decides what happens.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from redis.asyncio import Redis

from app.domain.values import CompanyId, HandoffId

ACTIVE_COMPANIES_KEY = "handoffs:companies"


def stream_key(company_id: CompanyId) -> str:
    return f"handoffs:stream:{company_id}"


@dataclass(frozen=True, slots=True)
class DeliveryMessage:
    handoff_id: HandoffId
    company_id: CompanyId


class RedisStreamPublisher:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def publish(self, messages: Sequence[DeliveryMessage]) -> None:
        async with self._redis.pipeline(transaction=False) as pipe:
            for message in messages:
                pipe.sadd(ACTIVE_COMPANIES_KEY, message.company_id)
                pipe.xadd(stream_key(message.company_id), {"handoff_id": str(message.handoff_id)})
            await pipe.execute()
