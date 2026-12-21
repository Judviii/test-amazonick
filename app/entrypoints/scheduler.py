"""Background process that keeps work moving:

- relays the outbox to Redis;
- settles handoffs whose worker lost its lease;
- re-sends delivery messages that were lost (e.g. Redis lost data).

Run several copies if needed: every job is safe to run concurrently.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable

from app.bootstrap import build_container

logger = logging.getLogger("scheduler")

Job = Callable[[], Awaitable[int]]


async def keep_running(name: str, job: Job, idle_pause: float) -> None:
    """Run `job` back to back while it finds work, pause when it finds none."""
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
