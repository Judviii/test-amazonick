"""Delivery channel: one Redis stream per company.

A message only says "look at handoff X". It carries no state, so a duplicate,
late or lost message can never corrupt anything: Postgres decides what happens.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import cast
from uuid import UUID

from redis.asyncio import Redis
from redis.exceptions import ResponseError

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


class RedisDeliveryQueue:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def backlog(self, company_id: CompanyId) -> int:
        # Acknowledged messages are deleted, so the stream holds exactly the
        # messages that are waiting or in flight.
        return int(await self._redis.xlen(stream_key(company_id)))


CONSUMER_GROUP = "workers"

# The client runs with decode_responses=True, but redis-py types replies as
# bytes | str | Any, so replies are cast to what Redis really returns.
Entries = list[tuple[str, dict[str, str]]]


@dataclass(frozen=True, slots=True)
class ReceivedMessage:
    stream: str
    message_id: str
    handoff_id: HandoffId


class RedisStreamConsumer:
    """Reads company streams through one consumer group.

    `COUNT 1` per stream on every read gives each company at most one message
    per round, so a company with a huge backlog cannot starve the others.
    A message stays pending until it is acknowledged; if its consumer dies,
    another one claims it after `min_idle`.
    """

    def __init__(self, redis: Redis, consumer_name: str, block: timedelta) -> None:
        self._redis = redis
        self._consumer_name = consumer_name
        self._block_ms = int(block.total_seconds() * 1000)
        self._streams_with_group: set[str] = set()

    async def active_companies(self) -> list[CompanyId]:
        members = cast(set[str], await self._redis.smembers(ACTIVE_COMPANIES_KEY))
        return [CompanyId(member) for member in sorted(members)]

    async def read(self, companies: Sequence[CompanyId] | None = None) -> list[ReceivedMessage]:
        """Read at most one new message per company (all active companies by default)."""
        if companies is None:
            companies = await self.active_companies()
        streams = await self._streams(companies)
        if not streams:
            return []
        response = cast(
            list[tuple[str, Entries]] | None,
            await self._redis.xreadgroup(
                CONSUMER_GROUP,
                self._consumer_name,
                dict.fromkeys(streams, ">"),
                count=1,
                block=self._block_ms,
            ),
        )
        return [
            self._message(stream, message_id, fields)
            for stream, entries in response or []
            for message_id, fields in entries
        ]

    async def claim_abandoned(self, min_idle: timedelta) -> list[ReceivedMessage]:
        claimed: list[ReceivedMessage] = []
        for stream in await self._streams(await self.active_companies()):
            _, entries, _ = cast(
                tuple[str, Entries, list[str]],
                await self._redis.xautoclaim(
                    stream,
                    CONSUMER_GROUP,
                    self._consumer_name,
                    min_idle_time=int(min_idle.total_seconds() * 1000),
                    count=100,
                ),
            )
            claimed.extend(
                self._message(stream, message_id, fields) for message_id, fields in entries
            )
        return claimed

    async def ack(self, message: ReceivedMessage) -> None:
        async with self._redis.pipeline(transaction=False) as pipe:
            pipe.xack(message.stream, CONSUMER_GROUP, message.message_id)
            pipe.xdel(message.stream, message.message_id)
            await pipe.execute()

    async def _streams(self, companies: Sequence[CompanyId]) -> list[str]:
        streams = [stream_key(company_id) for company_id in companies]
        for stream in streams:
            if stream not in self._streams_with_group:
                await self._create_group(stream)
        return streams

    async def _create_group(self, stream: str) -> None:
        try:
            await self._redis.xgroup_create(stream, CONSUMER_GROUP, id="0", mkstream=True)
        except ResponseError as error:
            if "BUSYGROUP" not in str(error):
                raise
        self._streams_with_group.add(stream)

    @staticmethod
    def _message(stream: str, message_id: str, fields: dict[str, str]) -> ReceivedMessage:
        return ReceivedMessage(stream, message_id, HandoffId(UUID(fields["handoff_id"])))
