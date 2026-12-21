import asyncio
import logging
from collections.abc import Awaitable, Callable

from app.bootstrap import build_container

logger = logging.getLogger("scheduler")

Job = Callable[[], Awaitable[int]]


async def keep_running(name: str, job: Job, idle_pause: float) -> None:
    while True:
        try:
            done = await job()
        except Exception:
            logger.exception("%s failed, will retry", name)
            done = 0
        if not done:
            await asyncio.sleep(idle_pause)


async def main() -> None:
    container = build_container()
    reconciliation = container.reconciliation()
    try:
        async with asyncio.TaskGroup() as jobs:
            jobs.create_task(keep_running("outbox", container.dispatcher().dispatch_due, 0.2))
            jobs.create_task(
                keep_running("expired leases", reconciliation.recover_expired_leases, 5)
            )
            jobs.create_task(
                keep_running("lost messages", reconciliation.redeliver_lost_messages, 30)
            )
    finally:
        await container.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
