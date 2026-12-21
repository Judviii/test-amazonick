"""Worker process: takes delivery messages from Redis and runs the delivery process.

Concurrency is bounded by a semaphore: when every slot is busy the worker stops
reading, so messages wait in Redis (backpressure) instead of piling up here.
"""

import asyncio
import logging
import os
import socket
import time
from datetime import timedelta
from uuid import uuid4

from app.application.processes.delivery import DeliveryProcess
from app.bootstrap import build_container
from app.domain.values import WorkerId
from app.infrastructure.redis.streams import ReceivedMessage, RedisStreamConsumer

logger = logging.getLogger("worker")


class Worker:
    def __init__(
        self,
        consumer: RedisStreamConsumer,
        delivery: DeliveryProcess,
        concurrency: int,
        reclaim_after: timedelta,
    ) -> None:
        """`reclaim_after`: how long a message may sit unacknowledged with another
        consumer before we take it over (the lease TTL: by then its owner is gone)."""
        self._consumer = consumer
        self._delivery = delivery
        self._slots = asyncio.Semaphore(concurrency)
        self._reclaim_after = reclaim_after
        self._last_reclaim = time.monotonic()

    async def run(self) -> None:
        async with asyncio.TaskGroup() as tasks:
            while True:
                for message in await self._next_messages():
                    await self._slots.acquire()
                    tasks.create_task(self._handle(message))

    async def handle(self, message: ReceivedMessage) -> None:
        """Deliver, then acknowledge. If delivery crashes the message stays pending
        and another worker reclaims it; Postgres decides whether work remains."""
        await self._delivery.deliver(message.handoff_id)
        await self._consumer.ack(message)

    async def _handle(self, message: ReceivedMessage) -> None:
        try:
            await self.handle(message)
        except Exception:
            logger.exception("delivery of %s failed; left for reclaim", message.handoff_id)
        finally:
            self._slots.release()

    async def _next_messages(self) -> list[ReceivedMessage]:
        try:
            messages = await self._consumer.read()
            if time.monotonic() - self._last_reclaim >= self._reclaim_after.total_seconds():
                self._last_reclaim = time.monotonic()
                messages += await self._consumer.claim_abandoned(self._reclaim_after)
        except Exception:
            logger.exception("reading from Redis failed, retrying")
            await asyncio.sleep(1)
            return []
        if not messages:
            await asyncio.sleep(0.05)
        return messages


async def main() -> None:
    container = build_container()
    worker_id = WorkerId(f"{socket.gethostname()}-{os.getpid()}-{uuid4().hex[:6]}")
    worker = Worker(
        container.consumer(worker_id),
        container.delivery(worker_id),
        container.settings.worker_concurrency,
        container.settings.lease_ttl,
    )
    logger.info("worker %s started", worker_id)
    try:
        await worker.run()
    finally:
        await container.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
