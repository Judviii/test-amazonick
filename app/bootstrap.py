"""Composition root: the only place that knows which implementation backs which port."""

from dataclasses import dataclass

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.application.ports import Clock
from app.application.processes.intake import IntakeProcess
from app.config import Settings
from app.domain.policies import AdmissionPolicy
from app.infrastructure.clock import SystemClock
from app.infrastructure.db.api_keys import ApiKeyAuthenticator
from app.infrastructure.db.unit_of_work import SqlUnitOfWork
from app.infrastructure.outbox_dispatcher import OutboxDispatcher
from app.infrastructure.redis.streams import RedisStreamPublisher


@dataclass(frozen=True, slots=True)
class Container:
    settings: Settings
    engine: AsyncEngine
    redis: Redis
    clock: Clock

    def unit_of_work(self) -> SqlUnitOfWork:
        return SqlUnitOfWork(self.engine)

    def intake(self) -> IntakeProcess:
        return IntakeProcess(self.unit_of_work, self.clock, AdmissionPolicy())

    def authenticator(self) -> ApiKeyAuthenticator:
        return ApiKeyAuthenticator(self.engine)

    def dispatcher(self) -> OutboxDispatcher:
        return OutboxDispatcher(self.engine, RedisStreamPublisher(self.redis), self.clock)

    async def close(self) -> None:
        await self.redis.aclose()
        await self.engine.dispose()


def build_container(settings: Settings | None = None, clock: Clock | None = None) -> Container:
    settings = settings or Settings()
    return Container(
        settings=settings,
        engine=create_async_engine(settings.database_url, pool_size=20, max_overflow=10),
        redis=Redis.from_url(settings.redis_url, decode_responses=True),
        clock=clock or SystemClock(),
    )
