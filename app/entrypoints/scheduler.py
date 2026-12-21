"""Background process that moves work along: relays the outbox to Redis.

Run several copies if needed: every step is safe to run concurrently.
"""

import asyncio
import logging

from app.bootstrap import build_container

logger = logging.getLogger("scheduler")

IDLE_PAUSE_SECONDS = 0.2


async def run() -> None:
    container = build_container()
    dispatcher = container.dispatcher()
    try:
        while True:
            try:
                published = await dispatcher.dispatch_due()
            except Exception:
                logger.exception("outbox dispatch failed, will retry")
                published = 0
            if not published:
                await asyncio.sleep(IDLE_PAUSE_SECONDS)
    finally:
        await container.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run())
