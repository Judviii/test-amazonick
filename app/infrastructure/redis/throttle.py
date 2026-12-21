"""Per-company CRM limits shared by every worker, enforced atomically in Redis.

State per company (hash tag `{company}` keeps both keys on one cluster slot):
- `throttle:{c}:state`  token bucket (tokens, updated) and the company's limits;
- `throttle:{c}:slots`  calls in flight, scored by when their slot expires, so a
  crashed worker's slot frees itself after the lease TTL.
"""

from collections.abc import Sequence
from datetime import datetime, timedelta

from redis.asyncio import Redis

from app.domain.company import Company
from app.domain.values import CompanyId, HandoffId

IN_FLIGHT_FULL_RETRY_MS = 1000

_ACQUIRE = """
local state, slots = KEYS[1], KEYS[2]
local now, rate, burst = tonumber(ARGV[1]), tonumber(ARGV[2]), tonumber(ARGV[3])
local max_in_flight, member, slot_ttl = tonumber(ARGV[4]), ARGV[5], tonumber(ARGV[6])

redis.call('HSET', state, 'rate', rate, 'burst', burst, 'max_in_flight', max_in_flight)
redis.call('ZREMRANGEBYSCORE', slots, '-inf', now)
if redis.call('ZCARD', slots) >= max_in_flight then
  return tonumber(ARGV[7])
end

local tokens = tonumber(redis.call('HGET', state, 'tokens') or burst)
local updated = tonumber(redis.call('HGET', state, 'updated') or now)
tokens = math.min(burst, tokens + math.max(0, now - updated) / 1000 * rate)
if tokens < 1 then
  redis.call('HSET', state, 'tokens', tokens, 'updated', now)
  return math.ceil((1 - tokens) / rate * 1000)
end

redis.call('HSET', state, 'tokens', tokens - 1, 'updated', now)
redis.call('ZADD', slots, now + slot_ttl, member)
return 0
"""

_HAS_CAPACITY = """
local state, slots = KEYS[1], KEYS[2]
local now = tonumber(ARGV[1])
local limits = redis.call('HMGET', state, 'rate', 'burst', 'max_in_flight', 'tokens', 'updated')
if not limits[1] then
  return 1
end
local rate, burst, max_in_flight = tonumber(limits[1]), tonumber(limits[2]), tonumber(limits[3])
if redis.call('ZCOUNT', slots, now, '+inf') >= max_in_flight then
  return 0
end
local tokens = tonumber(limits[4] or burst)
local updated = tonumber(limits[5] or now)
if math.min(burst, tokens + math.max(0, now - updated) / 1000 * rate) < 1 then
  return 0
end
return 1
"""


def _keys(company_id: CompanyId) -> list[str]:
    return [f"throttle:{{{company_id}}}:state", f"throttle:{{{company_id}}}:slots"]


def _ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


class RedisCrmThrottle:
    def __init__(self, redis: Redis, slot_ttl: timedelta) -> None:
        self._redis = redis
        self._slot_ttl_ms = int(slot_ttl.total_seconds() * 1000)
        self._acquire = redis.register_script(_ACQUIRE)
        self._has_capacity = redis.register_script(_HAS_CAPACITY)

    async def acquire(
        self, company: Company, handoff_id: HandoffId, now: datetime
    ) -> timedelta | None:
        limits = company.limits
        wait_ms = await self._acquire(
            keys=_keys(company.id),
            args=[
                _ms(now),
                limits.requests_per_second,
                limits.burst,
                limits.max_in_flight,
                str(handoff_id),
                self._slot_ttl_ms,
                IN_FLIGHT_FULL_RETRY_MS,
            ],
        )
        return timedelta(milliseconds=int(wait_ms)) if int(wait_ms) else None

    async def release(self, company_id: CompanyId, handoff_id: HandoffId) -> None:
        await self._redis.zrem(_keys(company_id)[1], str(handoff_id))

    async def with_capacity(
        self, company_ids: Sequence[CompanyId], now: datetime
    ) -> list[CompanyId]:
        """Companies that could make a CRM call right now. Read-only: the worker
        uses it to skip throttled companies' streams, so their messages wait in
        Redis instead of being read and bounced back."""
        async with self._redis.pipeline(transaction=False) as pipe:
            for company_id in company_ids:
                await self._has_capacity(keys=_keys(company_id), args=[_ms(now)], client=pipe)
            answers = await pipe.execute()
        return [company_id for company_id, ok in zip(company_ids, answers, strict=True) if ok]
