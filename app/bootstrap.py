"""Composition root: the only place that knows which implementation backs which port."""

from dataclasses import dataclass, field

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.application.ports import Clock
from app.application.processes.delivery import DeliveryProcess
from app.application.processes.intake import IntakeProcess
from app.application.processes.reconciliation import ReconciliationProcess
from app.application.processes.recovery import RecoveryProcess
from app.config import Settings
from app.domain.policies import (
    AdmissionPolicy,
    DeliveryPolicy,
    IdempotencyWindow,
    RecoveryPolicy,
    RetryPolicy,
)
from app.domain.values import WorkerId
from app.infrastructure.clock import SystemClock
from app.infrastructure.crm.directory import FakeCrmDirectory
from app.infrastructure.db.api_keys import ApiKeyAuthenticator
from app.infrastructure.db.unit_of_work import SqlUnitOfWork
from app.infrastructure.operator_tokens import OperatorTokens
from app.infrastructure.outbox_dispatcher import OutboxDispatcher
from app.infrastructure.redis.streams import (
    RedisDeliveryQueue,
    RedisStreamConsumer,
    RedisStreamPublisher,
)
from app.infrastructure.redis.throttle import RedisCrmThrottle


@dataclass(frozen=True, slots=True)
class Container:
    settings: Settings
    engine: AsyncEngine
    redis: Redis
    clock: Clock
    crm: FakeCrmDirectory
    delivery_policy: DeliveryPolicy = field(
        default_factory=lambda: DeliveryPolicy(RetryPolicy(), IdempotencyWindow())
    )

    def unit_of_work(self) -> SqlUnitOfWork:
        return SqlUnitOfWork(self.engine)

    def intake(self) -> IntakeProcess:
        return IntakeProcess(self.unit_of_work, self.clock, AdmissionPolicy())

    def delivery(self, worker_id: WorkerId) -> DeliveryProcess:
        return DeliveryProcess(
            self.unit_of_work,
            self.crm,
            self.throttle(),
            self.delivery_policy,
            self.clock,
            worker_id,
            self.settings.lease_ttl,
        )

    def reconciliation(self) -> ReconciliationProcess:
        return ReconciliationProcess(
            self.unit_of_work,
            self.crm,
            RedisDeliveryQueue(self.redis),
            self.delivery_policy,
            self.clock,
        )

    def recovery(self) -> RecoveryProcess:
        return RecoveryProcess(
            self.unit_of_work, self.crm, RecoveryPolicy(IdempotencyWindow()), self.clock
        )

    def operator_tokens(self) -> OperatorTokens:
        return OperatorTokens(self.settings.jwt_secret)

    def throttle(self) -> RedisCrmThrottle:
        return RedisCrmThrottle(self.redis, slot_ttl=self.settings.lease_ttl)

    def authenticator(self) -> ApiKeyAuthenticator:
        return ApiKeyAuthenticator(self.engine)

    def dispatcher(self) -> OutboxDispatcher:
        return OutboxDispatcher(self.engine, RedisStreamPublisher(self.redis), self.clock)

    def consumer(self, worker_id: WorkerId) -> RedisStreamConsumer:
        return RedisStreamConsumer(self.redis, worker_id, self.settings.stream_block)

    async def close(self) -> None:
        await self.redis.aclose()
        await self.engine.dispose()


def build_container(settings: Settings | None = None, clock: Clock | None = None) -> Container:
    settings = settings or Settings()
    clock = clock or SystemClock()
    return Container(
        settings=settings,
        engine=create_async_engine(settings.database_url, pool_size=20, max_overflow=10),
        redis=Redis.from_url(settings.redis_url, decode_responses=True),
        clock=clock,
        crm=FakeCrmDirectory(clock, settings.crm_call_timeout),
    )
